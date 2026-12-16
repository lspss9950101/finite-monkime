"""features.explain takes a candidate's cost apart into Σ weight × feature: it must give back the engine's cost exactly."""

import pytest

from monkime import Dictionary, Engine, EnglishLexicon
from monkime import features as F
from monkime.engine import Segment
from monkime.evaluate import DEFAULT_CORPORA, load_cases
from monkime.learning import UserModel
from monkime.lm import BigramLM


@pytest.fixture(scope="module")
def d() -> Dictionary:
    return Dictionary.load()


@pytest.fixture(scope="module")
def engine(d) -> Engine:
    return Engine(d, EnglishLexicon.load(), lm=BigramLM.load())


def _cases(d, tones, noise):
    out = []
    for path in DEFAULT_CORPORA:
        cases, _ = load_cases(path, d, tones, noise=noise, seed=1)
        out += cases
    return out


def _check(engine, keys, cands, scorer=None, **kw):
    w = F.weights(engine, scorer)
    for c in cands:
        f = F.explain(engine, keys, c, scorer, **kw)
        assert "forced" not in f, (keys, c.text, f)
        assert F.total(w, f) == pytest.approx(c.cost, abs=1e-9), (keys, c.text, f)


@pytest.mark.parametrize("tones,noise", [(True, 0.0), (False, 0.0), (True, 0.15), (False, 0.15)])
def test_explain_gives_back_the_cost(engine, d, tones, noise):
    for case in _cases(d, tones, noise):
        _check(engine, case.keys, engine.convert(case.keys, n=8))


def test_explain_with_user_model_neighbours_and_avoid(engine, d):
    user = UserModel()
    user.general = engine.general_cost
    cases = _cases(d, False, 0.1)
    for i, case in enumerate(cases[:30]):  # learn some: words, bigrams, rejected ones, typo habits
        cands = engine.convert(case.keys, n=3, scorer=user)
        user.observe_commit(cands[i % len(cands)].segments, manual={0} if i % 3 == 0 else set())
    seen = 0
    for case in cases:
        k = case.keys
        cands = engine.convert(k, n=8, scorer=user, prev="我", before="今天", after="了")
        _check(engine, k, cands, user, prev="我", before="今天", after="了")
        first = cands[0].segments[0]
        avoid = ((first.start, first.text),)
        _check(engine, k, engine.convert(k, n=8, scorer=user, avoid=avoid), user, avoid=avoid)
        seen += any(F.explain(engine, k, c, user).get("user_gain") for c in cands)
    assert seen > 10


def test_weights_are_linear(engine, d):
    """Raising one weight by δ raises a candidate's cost by δ × its feature (when the best path for that text stays the same)."""
    case = _cases(d, False, 0.15)[3]
    keys = case.keys
    base = engine.convert(keys, n=8)
    feats = {c.text: F.explain(engine, keys, c) for c in base}
    w0 = F.weights(engine)
    try:
        for name in ("toneless", "lm_bigram", "typo_neighbor", "en", "space"):
            F.set_weights(engine, {name: w0[name] + 0.25})
            again = {c.text: c for c in engine.convert(keys, n=8)}
            for c in base:
                if c.text in again and [s.text for s in again[c.text].segments] == [s.text for s in c.segments]:
                    assert again[c.text].cost == pytest.approx(c.cost + 0.25 * feats[c.text].get(name, 0.0), abs=1e-9)
            F.set_weights(engine, {name: w0[name]})
    finally:
        F.set_weights(engine, {k: w0[k] for k in F.WEIGHTS if F.WEIGHTS[k].owner in ("engine", "typo", "lm")})
    assert [(c.text, c.cost) for c in engine.convert(keys, n=8)] == [(c.text, c.cost) for c in base]


def test_every_weight_lives_somewhere(engine):
    user = UserModel()
    for name, w in F.WEIGHTS.items():
        obj = F._owner(engine, user, w.owner)
        if obj is not None:
            assert isinstance(getattr(obj, w.attr), (int, float)), name


def test_user_parts_add_up_to_adjust(engine):
    """UserModel.adjust_parts weighted == adjust, for words, rejected words, typo habits and punctuation habits."""
    user = UserModel()
    user.general = {"好": 6.0, "嗎": 7.0, "猴子": 13.0}.get
    zh = [Segment(0, 3, "好", "zh", ("ㄏㄠˇ",), 6.0), Segment(3, 6, "嗎", "zh", ("ㄇㄚ˙",), 7.0)]
    typo = Segment(6, 10, "猴子", "zh", ("ㄏㄡˊ", "ㄗ˙"), 17.0, (("sub", "ㄡ", "ㄛ"),), 4.0)
    full, half = Segment(10, 11, "，", "raw", (), 25.0), Segment(10, 11, ",", "raw", (), 25.0)
    bang = Segment(11, 12, "！", "raw", (), 1.0)
    for i in range(6):
        user.observe_commit([*zh, typo, full if i % 3 else half, *zh, bang], manual={2, 3} if i % 2 else set())
    user.observe_commit([Segment(0, 3, "號", "zh", ("ㄏㄠˋ",), 9.0)], manual=set())
    w = F.weights(engine, user)
    segs = [*zh, typo, full, half, bang, Segment(0, 3, "號", "zh", ("ㄏㄠˋ",), 9.0), Segment(0, 5, "hello", "en", (), 9.0)]
    kinds = set()
    for prev in (None, "好", "嗎", "猴子", "hello"):
        for seg in segs:
            parts = user.adjust_parts(prev, seg)
            kinds |= {k for k, v in parts.items() if v}
            assert F.total(w, parts) == pytest.approx(user.adjust(prev, seg), abs=1e-12), (prev, seg.text, parts)
    assert {"user_gain", "user_typo_habit", "user_punct_form", "user_punct_bi"} <= kinds


def test_explain_english_letters_joined_with_the_document(engine):
    """#12: an English segment that forms a word with the letters around the composition (appl + e)."""
    for keys, before, after in [("e", "I like appl", ""), ("l", "he", "lo"), ("b", "githu", ""), ("e", "hello", "")]:
        cands = engine.convert(keys, n=8, before=before, after=after)
        _check(engine, keys, cands, None, before=before, after=after)
    cands = engine.convert("e", n=8, before="appl")
    assert any(F.explain(engine, "e", c, None, before="appl").get("en_join") for c in cands)
