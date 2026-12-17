"""Words grown from counts (UserModel._grow): pairs the user types together beyond what general text expects become words; the
counts move to them and back."""

from __future__ import annotations

import pytest

from monkime import Dictionary, Engine, EnglishLexicon
from monkime.engine import Constraint, Segment
from monkime.learning import MAX_GROWN, MAX_PHRASE, UserModel
from monkime.session import Session
from monkime.store import UserStore

KEYS_GAIWAN = "e93j06"  # ㄍㄞˇㄨㄢˊ: the dictionary has no 改完


@pytest.fixture(scope="module")
def engine() -> Engine:
    # without the candidates grown from everyday text (corpus_words.tsv): these tests learn words the dictionary lacks (改完, 副本攻略)
    # from the user's typing alone
    e = Engine(Dictionary.load(corpus_words=None), EnglishLexicon.load())
    e._candidates = {}
    return e


def user(engine) -> UserModel:
    u = UserModel()
    Session(engine, u)  # attaches the engine's priors
    return u


def gai(text: str = "完") -> list[Segment]:
    return [Segment(0, 3, "改", "zh", ("ㄍㄞˇ",)), Segment(3, 6, text, "zh", ("ㄨㄢˊ",))]


def counts(u: UserModel) -> dict:
    """Every count now, undecayed to a common clock (undo does not turn the clock back)."""
    return {(name, k): u._total(getattr(u, name), k) * u.decay ** -u.clock for name in ("uni", "bi") for k in getattr(u, name).data}


def test_a_pick_of_a_pair_general_text_does_not_have_grows_at_once(engine):
    u = user(engine)
    u.observe_commit(gai(), manual={0, 1})
    assert "改完" in u.grown and u.grown["改完"][0] == ("改", "完")
    # the counts moved: the pair's times are the word's, no longer of 改, of 完 or of 改 -> 完
    assert u._total(u.uni, "改完") == pytest.approx(3.0) and not u.bi.data.get(("改", "完"))
    assert u._total(u.uni, "改") == pytest.approx(0.0, abs=1e-6)
    entry = next(e for e in u.words[("ㄍㄞ", "ㄨㄢ")] if e.word == "改完")
    assert entry.tones == (3, 2)  # as typed: 改完 does not take other tones of these sounds
    s = Session(engine, u)
    for k in KEYS_GAIWAN:
        s.type(k)
    assert s.text == "改完"


def test_an_accepted_result_alone_does_not_grow(engine):
    u = user(engine)
    u.observe_commit(gai())  # accepted as it came, once: weak evidence
    assert not u.grown


def test_growing_is_undone_exactly(engine):
    u = user(engine)
    u.observe_commit(gai("玩"), manual={1})
    before = counts(u)
    u.observe_commit(gai(), manual={0, 1})
    assert "改完" in u.grown
    assert u.undo_last_commit()
    assert not u.grown and not u.has_word("改完") and counts(u) == pytest.approx(before)


def test_a_word_that_exists_gets_the_pair_picked_apart(engine):
    """金 + 天 picked one by one: the dictionary's 金天 gets this commit's count (not a word grown)."""
    u = user(engine)
    s = Session(engine, u)
    for k in "rup wu0 ":
        s.type(k)
    assert s.text == "今天"
    s.constraints = [Constraint(0, 4, "金"), Constraint(4, 8, "天")]
    s.manual = {(0, 4), (4, 8)}
    s._changed()
    s.commit()
    assert not u.grown and u._total(u.uni, "金天") == pytest.approx(3.0)
    s = Session(engine, u)
    for k in "rup wu0 ":
        s.type(k)
    assert s.text == "金天"


def test_unused_word_goes_back_to_its_units_with_its_counts(engine):
    u = user(engine)
    u.observe_commit(gai(), manual={0, 1})
    u.observe_commit([*gai(), Segment(6, 9, "了", "zh", ("ㄌㄜ˙",))])  # 改完 + 了: after it, as a unit
    total = u._total(u.uni, "改完")
    u.clock += u.config.half_life * 14  # not used for a long time: the evidence no longer holds
    u.prune()
    assert "改完" not in u.grown and not u.has_word("改完")
    assert not u.uni.data.get("改完") and not u.bi.data.get(("改完", "了"))


def test_dissolving_moves_every_count_back(engine):
    u = user(engine)
    u.observe_commit(gai(), manual={0, 1})
    u.observe_commit([*gai(), Segment(6, 9, "了", "zh", ("ㄌㄜ˙",))])
    u.observe_commit([Segment(0, 6, "改完", "zh", ("ㄍㄞˇ", "ㄨㄢˊ")), Segment(6, 9, "了", "zh", ("ㄌㄜ˙",))])  # as one word
    word, after = u._total(u.uni, "改完"), u._total(u.bi, ("改完", "了"))
    follows = u._total(u.bi, ("完", "了"))
    assert after > 0
    gai_before, pair_before = u._total(u.uni, "改"), u._total(u.bi, ("改", "完"))
    u.remove_user_word("改完")  # deleted in the settings: back to its units, it grows again if typed on
    assert "改完" not in u.grown and not u.has_word("改完")
    assert u._total(u.uni, "改") == pytest.approx(gai_before + word)
    assert u._total(u.bi, ("改", "完")) == pytest.approx(pair_before + word)
    assert u._total(u.bi, ("完", "了")) == pytest.approx(follows + after)


def test_words_grown_on_a_dissolved_word_are_made_of_its_units(engine):
    u = user(engine)
    u.grown = {"改完": (("改", "完"), ("ㄍㄞ", "ㄨㄢ")), "改完了": (("改完", "了"), ("ㄍㄞ", "ㄨㄢ", "ㄌㄜ"))}
    u._dissolve("改完")
    assert u.grown == {"改完了": (("改", "完", "了"), ("ㄍㄞ", "ㄨㄢ", "ㄌㄜ"))}


def test_phrases_grow_longer_on_grown_words(engine):
    u = user(engine)
    assert u._max_len("我", "們") == MAX_GROWN
    u.grown["改完"] = (("改", "完"), ("ㄍㄞ", "ㄨㄢ"))
    assert u._max_len("改完", "的東西") == MAX_PHRASE


def test_grown_words_are_saved(engine, tmp_path):
    u = user(engine)
    u.observe_commit(gai(), manual={0, 1})
    assert UserModel.from_json(u.to_json()).grown == u.grown
    store = UserStore(tmp_path / "u.sqlite")
    store.save(u)
    got = UserStore(tmp_path / "u.sqlite").load()
    assert got.grown == u.grown and got.has_word("改完")


def test_what_general_text_expects_is_no_evidence(engine):
    """就 + 可以 is what the language model expects: picking it does not make a word; 改 + 完 it does not expect."""
    from monkime.lm import BigramLM

    lm = BigramLM.load()
    if lm is None:
        pytest.skip("data/chinese/bigram.tsv not built")
    e = Engine(engine.dict, engine.english)
    e.lm = lm
    e._candidates = {}  # (就可以 is a candidate from everyday text: test_candidate_grows_when_typed)
    u = UserModel()
    Session(e, u)
    jiu = [Segment(0, 3, "就", "zh", ("ㄐㄧㄡˋ",)), Segment(3, 7, "可以", "zh", ("ㄎㄜˇ", "ㄧˇ"))]
    u.observe_commit(jiu, manual={0, 1})
    assert not u.grown


def test_candidate_below_the_line_grows_when_typed(engine):
    """With the candidates out of the dictionary (CORPUS_WORD_SCALE 0) and their prior just below the line: not a word until the
    user types it, then the first time grows it, by the same rule as any pair (here even an accepted result). It goes the same
    way, and then the link keeps the candidate's prior (floors)."""
    e = Engine(engine.dict, engine.english)
    e._candidates = {("改完", ("ㄍㄞ", "ㄨㄢ")): (8.0, "改")}  # -log P as a dictionary word: far likelier than 改 then 完
    u = user(e)
    u.config.candidate_prior = -1e-6

    def typed() -> str:
        s = Session(e, u)
        for k in KEYS_GAIWAN:
            s.type(k)
        return s.text

    assert typed() != "改完"  # not a word yet
    u.observe_commit(gai())  # accepted as it was, nothing picked
    assert "改完" in u.grown
    u.clock += u.config.half_life * 14  # not typed for a long time
    u.prune()  # what was typed of it fades out ...
    u.prune()  # ... and with no evidence left its odds are the prior's, just below 0
    assert "改完" not in u.grown
    assert u.floors.get(("改", "完"), 0) > 1  # 完 after 改 stays at least as likely as the candidate says
    assert typed() == "改完"  # (the floor alone is enough here)


@pytest.fixture(scope="module")
def with_candidate(tmp_path_factory):
    """The dictionary with one candidate from everyday text, 改完 (corpus_words.tsv's columns), at the default prior just above the line."""
    from monkime.dictionary import load_candidates

    path = tmp_path_factory.mktemp("cand") / "corpus_words.tsv"
    path.write_text("# test\n改完\tㄍㄞˇ ㄨㄢˊ\t3000\t20\t9.0\t改\n", encoding="utf-8")
    e = Engine(Dictionary.load(corpus_words=path, corpus_scale=1.0), EnglishLexicon.load())
    e._candidates = {k: (e.dict.cost(f), first) for k, (f, _, first) in load_candidates(path).items()}
    return e


def test_candidate_in_the_dictionary_goes_and_comes_back(with_candidate):
    """A candidate in the dictionary is a word from the start; the user typing its first unit without the rest is evidence against
    (prior just above the line): it goes at the next prune, out of the lattice, its link kept at its prior; picked again as
    改 + 完 it grows back by the same rule (and the commit's undo takes that back)."""
    e = with_candidate
    u = user(e)

    def typed() -> str:
        s = Session(e, u)
        for k in KEYS_GAIWAN:
            s.type(k)
        return s.text

    assert u.config.candidate_prior > 0 and typed() == "改完"  # a word from the start
    for _ in range(3):
        u.observe_commit([Segment(0, 3, "改", "zh", ("ㄍㄞˇ",))])  # 改 alone
    u.prune()
    assert "改完" in u.dissolved
    assert u.adjust(None, Segment(0, 6, "改完", "zh", ("ㄍㄞˇ", "ㄨㄢˊ"))) >= 1000  # out of the lattice
    assert u.floors.get(("改", "完"), 0) > 1
    got = UserModel.from_json(u.to_json())
    assert got.dissolved == {"改完"} and got.floors == u.floors
    u.observe_commit(gai(), manual={0, 1})  # picked as 改 + 完
    assert "改完" not in u.dissolved and "改完" not in u.grown  # a word of the dictionary again, not a grown one
    assert u._total(u.uni, "改完") > 0
    u.undo_last_commit()
    assert "改完" in u.dissolved
