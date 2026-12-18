from monkime.completion import STOP, CompletionModel, Lexicon, reading
from monkime.learning import UserModel

EN = Lexicon("en", [("additional", 900), ("addition", 300), ("addict", 100), ("add", 5000), ("addis", 1), ("email", 800)])
# Chinese is keyed by reading (syllables without tones)
PBJD, PBDY = reading("ㄆㄛ ㄅㄨ ㄐㄧ ㄉㄞ".split()), reading("ㄆㄛ ㄅㄨ ㄉㄜ ㄧ".split())
ZH = Lexicon("zh", [(PBJD, 78), (PBDY, 22), (reading(["ㄗ", "ㄒㄩㄣ"]), 500), (reading("ㄗ ㄒㄩㄣ ㄎㄜ ㄐㄧ".split()), 20)])


def test_prior_from_the_word_list():
    g = CompletionModel().guess(EN, "addi")
    assert g.word.startswith("addition") and g.seen == 0
    assert CompletionModel().guess(EN, "Addi").word == g.word  # case does not matter
    assert CompletionModel().guess(EN, "ad").word == ""  # too short
    assert CompletionModel().guess(ZH, reading(["ㄆㄛ", "ㄅㄨ"])).word == PBJD  # 迫不 (or 破布: the reading is what counts)
    assert CompletionModel().guess(ZH, reading(["ㄆㄛ"])).word == ""  # one syllable is too short
    assert CompletionModel().guess(EN, "xyz").stop == 1.0  # nothing under the key


def test_nothing_longer_is_stop():
    g = CompletionModel().guess(EN, "addis")
    assert g.word == "" and g.stop == 1.0  # addis ends here


def test_one_letter_is_enough_and_more_typed_is_surer():
    m = CompletionModel()
    assert m.guess(EN, "emai").word == "email"
    # a suggestion is right for every word under it: addition covers additional too
    g = m.guess(EN, "addi")
    assert g.word.startswith("addition") and g.p > 0.55
    assert m.guess(EN, "additio").p > m.guess(EN, "addit").p  # (both additional: addition would save no key after the Tab)


def test_typed_words_take_over():
    m = CompletionModel()
    for _ in range(6):
        m.observe_word(EN, "addition")
    g = m.guess(EN, "addi")
    assert g.word == "addition" and g.p > 0.6
    assert m.counts["en:additi"]["addition"] > 0  # every start of the word


def test_ending_right_away_turns_it_off_and_back_on():
    """Both ways by the counts alone (a STOP once shrank when a word came after it, to turn hints back on quicker: on the
    forum and WikiText that only made the outcomes less likely, fit_completion_prior.py)."""
    m = CompletionModel()
    m.session_layer = False  # (the user's counts alone)
    for _ in range(4):
        m.observe_word(EN, "addi")  # the user meant just "addi"
    g = m.guess(EN, "addi")
    assert g.stop > g.p and g.p < 0.5
    back_on = 0
    while m.guess(EN, "addi").p < 0.5:
        m.observe_word(EN, "additional")
        back_on += 1
    assert back_on <= 4  # 4 words to learn it off, no more to learn it back on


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
    assert m.useful["en"].counts[:4] == [1, 1, 1, 1]
    undo()
    assert m.useful["en"].counts[:4] == [1, 1, 1, 0]
    m.observe_word(ZH, PBJD)
    u = UserModel()
    u.completion = m
    back = UserModel.from_json(u.to_json())
    assert back.completion.counts == m.counts and all(back.completion.useful[k].counts == m.useful[k].counts for k in m.useful)
    assert back.completion.counts["zh:ㄆㄛ ㄅㄨ "] == {PBJD: 1.0}  # every start of two syllables or more
    assert back.completion.counts["zh:ㄆㄛ ㄅㄨ ㄐㄧ "] == {PBJD: 1.0}
    assert STOP in back.completion.counts["zh:" + PBJD] and "zh:ㄆㄛ " not in back.completion.counts


def test_chinese_lengths_count_syllables():
    from monkime.completion import saved, starts, units

    assert units("zh", PBJD) == 4 and saved(reading(["ㄆㄛ", "ㄅㄨ"]), PBJD, "zh") == 6  # keys: ㄐㄧ + tone, ㄉㄞ + tone
    assert starts("zh", PBJD) == ["ㄆㄛ ㄅㄨ ", "ㄆㄛ ㄅㄨ ㄐㄧ ", PBJD]


def test_built_lists_load():
    en = _english()[0]
    if en.words:
        assert CompletionModel().guess(en, "addi").word.startswith("addi")


# ---- spelling correction in the same model ----

def _english():
    from monkime.english import EnglishLexicon
    from monkime.spell import Speller

    sp = Speller(EnglishLexicon.load())
    return Lexicon.from_english(sp.lex, sp), sp


def test_one_model_for_completion_and_correction():
    (en, sp), m = _english(), CompletionModel()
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
    (en, sp), m = _english(), CompletionModel()
    if not en.words:
        return
    assert m.guess(en, "repo", sp).word == "report"
    for _ in range(3):
        m.observe_word(en, "repo")
    g = m.guess(en, "repo", sp)
    assert g.stop > g.p


def test_typed_correction_is_learned():
    (en, sp), m = _english(), CompletionModel()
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


def test_tones_typed_are_evidence():
    """Tones typed weigh in: a word whose tones differ from them is far less likely (背景大 typed with tones is not 北京大學);
    a syllable typed without a tone says nothing."""
    from monkime.dictionary import Dictionary

    lex = Lexicon.from_dictionary(Dictionary.load())
    m = CompletionModel()
    typed = reading("ㄅㄟ ㄐㄧㄥ ㄉㄚ".split())
    bjdx = reading("ㄅㄟ ㄐㄧㄥ ㄉㄚ ㄒㄩㄝ".split())
    plain = m.guess(lex, typed)
    assert plain.word == bjdx
    wrong = m.guess(lex.toned((4, 3, 4)), typed)  # 背ˋ 景ˇ 大ˋ
    right = m.guess(lex.toned((3, None, 4)), typed)  # 北ˇ 京 大ˋ
    assert wrong.p < plain.p / 4 and right.p >= plain.p * 0.9
    assert lex.toned((None, None, None)) is lex


def test_word_list_frequencies_from_wikipedia():
    """libchewing makes long words far too common next to their start (交通大學 66412, 交通 8992): the word list counts them from
    Wikipedia instead, so 交通 is not completed to 交通大學."""
    import pytest

    from monkime.completion import DEFAULT_COUNTS, fallback_scale, word_counts
    from monkime.dictionary import Dictionary

    if not DEFAULT_COUNTS.exists():
        pytest.skip("no data/chinese/bigram.tsv")
    d = Dictionary.load()
    counts = word_counts()
    assert counts["交通"] > counts["交通大學"] and "<s>" not in counts
    assert set(fallback_scale(d, counts)) >= {1, 2, 3, 4}
    m = CompletionModel()
    jt = reading(["ㄐㄧㄠ", "ㄊㄨㄥ"])
    assert m.guess(Lexicon.from_dictionary(d, counts={}), jt).word == reading("ㄐㄧㄠ ㄊㄨㄥ ㄉㄚ ㄒㄩㄝ".split())  # as before
    assert m.suggest_zh(Lexicon.from_dictionary(d, counts), jt) is None


def test_a_wrong_hint_on_syllables_typed_as_single_characters_is_learned():
    """亞特 typed as 亞 + 特: no finished word covers the key, so the hint 亞特蘭大 came back every time. learn_chinese learns at
    the key what it turned out to be."""
    from monkime.completion import learn_chinese

    yt, ytld = reading(["ㄧㄚ", "ㄊㄜ"]), reading("ㄧㄚ ㄊㄜ ㄌㄢ ㄉㄚ".split())
    lex = Lexicon("zh", [(ytld, 100), (reading(["ㄏㄣ"]), 50)])
    m = CompletionModel()
    assert m.suggest_zh(lex, yt).word == ytld
    segs = [(0, ["ㄧㄚ"]), (3, ["ㄊㄜ"]), (6, None), (7, ["ㄏㄣ"])]  # 亞 特 (English) 很
    for _ in range(3):
        undo = learn_chinese(m, lex, segs, [(0, yt, ytld)])
    assert m.suggest_zh(lex, yt) is None and m.counts["zh:" + yt][STOP] > 0
    assert m.useful["zh"].counts[3] == 3  # ended before it (Usefulness)
    for u in reversed(undo):
        u()
    # it ran into a longer segment: the syllables up to its end
    m2 = CompletionModel()
    learn_chinese(m2, lex, [(0, ["ㄧㄚ"]), (3, ["ㄊㄜ", "ㄏㄣ"])], [(0, yt, ytld)])
    assert m2.counts["zh:" + yt] == {reading(["ㄧㄚ", "ㄊㄜ", "ㄏㄣ"]): 1.0}
    # right (typed out by hand): what was typed on is learned at the key (observe_run); the syllables changed: nothing there
    m3 = CompletionModel()
    learn_chinese(m3, lex, [(0, ["ㄧㄚ"]), (3, ["ㄊㄜ"]), (6, ["ㄌㄢ"]), (9, ["ㄉㄚ"])], [(0, yt, ytld)])
    learn_chinese(m3, lex, [(0, ["ㄧㄚ"]), (3, ["ㄉㄜ"])], [(0, yt, ytld)])
    assert m3.counts["zh:" + yt] == {ytld: 1.0} and m3.useful["zh"].counts[1] == 1


def test_collocations_are_learned_as_what_was_typed_on():
    """林鄭 + 月娥 typed together: at 林鄭 the outcome is 林鄭月娥 (observe_run), suggested once it has come often enough, with
    the characters typed (text_of). Something else after it once in a while does not stop it; STOP only where nothing followed."""
    from monkime.completion import MAX_RUN, learn_chinese

    lz, ye = ["ㄌㄧㄣ", "ㄓㄥ"], ["ㄩㄝ", "ㄜ"]
    lex = Lexicon("zh", [(reading(lz), 50), (reading(ye), 50), (reading(["ㄕㄨㄛ"]), 500)])
    m = CompletionModel()
    whole = reading(lz + ye)
    assert m.suggest_zh(lex, reading(lz)) is None
    for _ in range(5):
        learn_chinese(m, lex, [(0, lz, "林鄭"), (6, ye, "月娥"), (12, None, "，")])
    learn_chinese(m, lex, [(0, lz, "林鄭"), (6, ["ㄕㄨㄛ"], "說")])
    g = m.suggest_zh(lex, reading(lz))
    assert g is not None and g.word == whole and m.text_of(whole) == "林鄭月娥"
    assert m.counts["zh:" + whole] == {STOP: 5.0} and STOP not in m.counts["zh:" + reading(lz)]
    # longer than MAX_RUN: only whole segments that fit
    m2 = CompletionModel()
    learn_chinese(m2, lex, [(0, lz, "林鄭"), (6, ye, "月娥"), (12, ["ㄕㄨㄛ"], "說")])
    assert MAX_RUN == 4 and m2.counts["zh:" + reading(lz)] == {whole: 1.0} and "zh:" + whole not in m2.counts


def test_threshold_is_learned_from_how_hints_turn_out():
    """When a hint is shown (CompletionModel.worth): P(right) calibrated per kind, length and bin of p (the pretrained share,
    then the user's own hints), P(Tab | right) from how often the user took right ones (one taken to start with), against what
    a wrong one costs (hint_cost, the setting)."""
    m = CompletionModel()
    assert m.useful["zh"].take() == 1.0  # a hint is there to be taken until the user shows otherwise
    m.shown("x", False, "x")  # (not a hint the model gave: no calibration)
    g = m.suggest_zh(ZH, reading(["ㄆㄛ", "ㄅㄨ"]))
    assert g is not None and g.word == PBJD
    row = m.kind_of("zh", PBJD)
    before = m.calibrated(row, g.p)
    undo = m.shown(PBJD, False, PBDY)  # wrong
    assert m.calibrated(row, g.p) < before
    undo()
    assert m.calibrated(row, g.p) == before and not any(v[0] for v in m.calib.values())
    for _ in range(3):
        m.suggest_zh(ZH, reading(["ㄆㄛ", "ㄅㄨ"]))
        m.shown(PBJD, False, PBJD)  # right, typed by hand
    assert m.useful["zh"].take() == 0.25 and m.calibrated(row, g.p) > before
    lo, hi = CompletionModel(), CompletionModel()
    hi.hint_cost = 8.0
    assert hi.worth("zh", PBJD, 0.5, 6) < lo.worth("zh", PBJD, 0.5, 6)
