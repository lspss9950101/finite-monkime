from monkime.completion import STOP, CompletionModel, Lexicon
from monkime.learning import UserModel

EN = Lexicon("en", [("additional", 900), ("addition", 300), ("addict", 100), ("add", 5000), ("addis", 1), ("email", 800)])
ZH = Lexicon("zh", [("迫不及待", 78), ("迫不得已", 22), ("資訊", 500), ("資訊科技", 20)])


def test_prior_from_the_word_list():
    g = CompletionModel().guess(EN, "addi")
    assert g.word.startswith("addition") and g.seen == 0
    assert CompletionModel().guess(EN, "Addi").word == "additional"  # case does not matter
    assert CompletionModel().guess(EN, "ad").word == ""  # too short
    assert CompletionModel().guess(ZH, "迫不").word == "迫不及待"
    assert CompletionModel().guess(EN, "xyz").stop == 1.0  # nothing under the key


def test_nothing_longer_is_stop():
    g = CompletionModel().guess(EN, "addis")
    assert g.word == "" and g.stop == 1.0  # addis ends here


def test_one_letter_is_enough_and_more_typed_is_surer():
    m = CompletionModel()
    assert m.guess(EN, "emai").word == "email"
    assert m.guess(EN, "addit").p > m.guess(EN, "addi").p
    # a suggestion is right for every word under it: addition covers additional too
    g = m.guess(EN, "addi")
    assert g.word.startswith("addition") and g.p > 0.55
    assert m.guess(EN, "additio").p > g.p


def test_typed_words_take_over():
    m = CompletionModel()
    for _ in range(6):
        m.observe_word(EN, "addition")
    g = m.guess(EN, "addi")
    assert g.word == "addition" and g.p > 0.6
    assert m.counts["en:additi"]["addition"] > 0  # every start of the word


def test_ending_right_away_turns_it_off_and_back_on_faster():
    m = CompletionModel()
    for _ in range(4):
        m.observe_word(EN, "addi")  # the user meant just "addi"
    g = m.guess(EN, "addi")
    assert g.stop > g.p and g.p < 0.5
    back_on = 0
    while m.guess(EN, "addi").p < 0.5:
        m.observe_word(EN, "additional")
        back_on += 1
    assert back_on <= 2  # 4 words to learn it off, at most 2 to learn it back on


def test_word_not_in_the_list():
    m = CompletionModel()
    for _ in range(3):
        m.observe_word(EN, "addiction")
    assert m.guess(EN, "addic").word == "addiction"


def test_undo_takes_the_word_back():
    m = CompletionModel()
    m.observe_word(EN, "addition")
    before = {k: dict(v) for k, v in m.counts.items()}
    undo = m.observe_word(EN, "addict")
    undo()
    assert m.counts == before
    m2 = CompletionModel()
    m2.observe_word(EN, "addition")()
    assert m2.counts == {}


def test_counts_are_capped():
    m = CompletionModel()
    for _ in range(100):
        m.observe_word(EN, "addition")
    assert sum(m.counts["en:addi"].values()) <= 30.001


def test_usefulness_and_saving():
    m = CompletionModel()
    m.shown("additional", True, "additional")
    m.shown("additional", False, "additional")
    m.shown("additional", False, "addict")
    undo = m.shown("additional", False, "addi")
    assert m.useful.counts == [1, 1, 1, 1]
    undo()
    assert m.useful.counts == [1, 1, 1, 0]
    m.observe_word(ZH, "迫不及待")
    u = UserModel()
    u.completion = m
    back = UserModel.from_json(u.to_json())
    assert back.completion.counts == m.counts and back.completion.useful.counts == m.useful.counts
    assert back.completion.counts["zh:迫不"] == {"迫不及待": 1.0}
    assert back.completion.counts["zh:迫不及"] == {"迫不及待": 1.0}
    assert STOP in back.completion.counts["zh:迫不及待"]


def test_built_lists_load():
    en = Lexicon.load("en")
    if en.words:
        assert CompletionModel().guess(en, "addi").word.startswith("addi")


# ---- spelling correction in the same model ----

def _speller():
    from monkime.english import EnglishLexicon
    from monkime.spell import Speller

    return Speller(EnglishLexicon.load())


def test_one_model_for_completion_and_correction():
    en, sp, m = Lexicon.load("en"), _speller(), CompletionModel()
    if not en.words:
        return
    cases = {"tomor": ("tomorrow", False), "teh": ("the", True), "recieve": ("receive", True), "recie": ("receive", True),
             "dont": ("don't", True), "im": ("i'm", True), "becuase": ("because", True), "emai": ("email", False)}
    for typed, (word, fix) in cases.items():
        g = m.guess(en, typed, sp)
        assert (g.word, g.fix) == (word, fix), (typed, g)
    assert m.guess(en, "cfg", sp).word == ""
    g = m.guess(en, "form", sp)
    assert g.stop > g.p  # spelled right: form is not changed to from


def test_kept_as_typed_turns_the_correction_off():
    en, sp, m = Lexicon.load("en"), _speller(), CompletionModel()
    if not en.words:
        return
    assert m.guess(en, "repo", sp).word == "report"
    for _ in range(3):
        m.observe_word(en, "repo")
    g = m.guess(en, "repo", sp)
    assert g.stop > g.p


def test_typed_correction_is_learned():
    en, sp, m = Lexicon.load("en"), _speller(), CompletionModel()
    if not en.words:
        return
    before = m.guess(en, "thier", sp).p
    undo = m.observe_typed(en, "thier", "their")
    m.observe_typed(en, "thier", "their")
    g = m.guess(en, "thier", sp)
    assert g.word == "their" and g.p > before + 0.1
    m2 = CompletionModel()
    m2.observe_typed(en, "thier", "their")()
    assert m2.counts == {}
