"""Online learning (online.py): the light features equal what features.explain says; a commit takes one step, applies it to the
engine, is saved with the user model and taken back by undo; detaching puts the engine's own values back."""

import math

import pytest

from monkime import Dictionary, Engine, EnglishLexicon
from monkime import features as F
from monkime import online as O
from monkime.engine import Constraint
from monkime.evaluate import DEFAULT_CORPORA, load_cases
from monkime.learning import UserModel
from monkime.lm import BigramLM
from monkime.session import Session
from monkime.store import UserStore


@pytest.fixture(scope="module")
def d() -> Dictionary:
    return Dictionary.load()


@pytest.fixture
def engine(d) -> Engine:
    return Engine(d, EnglishLexicon.load(), lm=BigramLM.load())


def _cases(d, tones, noise):
    out = []
    for path in DEFAULT_CORPORA:
        cases, _ = load_cases(path, d, tones, noise=noise, seed=1)
        out += cases
    return out


@pytest.mark.parametrize("tones,noise", [(True, 0.15), (False, 0.15), (False, 0.0)])
def test_light_features_equal_explain(engine, d, tones, noise):
    w = F.weights(engine)
    checked = {k: 0 for k in O.PARAMS}
    for case in _cases(d, tones, noise):
        for c in engine.convert(case.keys, n=8):
            f = F.explain(engine, case.keys, c)
            g = O.gradients(engine, case.keys, c, None)
            want = {
                "toneless": w["toneless"] * f.get("toneless", 0),
                "space_after_toneless": w["space_after_toneless"] * f.get("space_after_toneless", 0),
                "lm_bigram": w["lm_bigram"] * f.get("lm_bigram", 0),
                "typo": sum(w[k] * v for k, v in f.items() if k.startswith("typo_") and k != "typo_untoned_drop"),
                "rerank": 0.0,
            }
            for k in O.PARAMS:
                assert g[k] == pytest.approx(want[k], abs=1e-6), (case.keys, c.text, k)
                checked[k] += bool(want[k])
    assert checked["lm_bigram"] and checked["typo" if noise else "lm_bigram"]
    if not tones:
        assert checked["toneless"]


def _typed(engine, user, keys):
    s = Session(engine, user)
    for k in keys:
        s.type(k)
    return s


def test_commit_takes_a_step_and_undo_takes_it_back(engine):
    user = UserModel()
    before = O._base(engine)
    user.online.attach(engine)
    assert engine.typo_rate is None
    s = _typed(engine, user, "5k4ru8 2u042k7")  # 這家店的 with the LM
    assert s.text == "這家店的"
    s.constraints = [Constraint(7, 11, "電")]  # ㄉㄧㄢˋ picked as 電: the answer is the second candidate
    s._changed()
    assert s.text == "這家電的"
    text = s.commit()
    assert user.online.steps == 1 and any(user.online.theta.values())
    assert O._base(engine) == pytest.approx(user.online.values())
    assert user.undo_last_commit(user.clock)
    assert user.online.steps == 0 and not any(user.online.theta.values())
    assert O._base(engine) == pytest.approx(before)
    user.online.detach()
    assert O._base(engine) == pytest.approx(before) and text


def test_answer_outside_the_nbest_or_tutorial_learns_nothing(engine):
    user = UserModel()
    user.online.attach(engine)
    s = _typed(engine, user, "5k4ru8 2u042k7")
    s.learning = False
    s.commit()
    assert user.online.steps == 0
    assert not user.online.observe("5k4ru8 2u042k7", "完全不同的字", None, True)
    user.online.detach()


def test_offsets_are_saved_and_applied_to_the_engines_own_values(engine, tmp_path):
    user = UserModel()
    user.online.theta["toneless"] = math.log(0.5)
    user.online.theta["typo"] = math.log(2)
    user.online.steps = 7
    store = UserStore(tmp_path / "u.sqlite")
    store.save(user)
    got = UserStore(tmp_path / "u.sqlite").load()
    assert got.online.dump() == user.online.dump()
    own = O._base(engine)
    got.online.attach(engine)
    assert engine.config.toneless_penalty == pytest.approx(own["toneless"] * 0.5)
    assert engine.config.typo_scale == pytest.approx(own["typo"] * 2)
    other = UserModel()  # another model on the same engine starts from the engine's own values, not the first one's
    other.online.attach(engine)
    assert engine.config.toneless_penalty == pytest.approx(own["toneless"])
    other.online.detach()
    assert O._base(engine) == pytest.approx(own)
