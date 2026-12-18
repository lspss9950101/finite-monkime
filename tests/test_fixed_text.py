"""Words typed in two parts: what is already in the document is decoded with the keys, as fixed text (Engine.joined)."""

from __future__ import annotations

import pytest

from monkime import Dictionary, Engine, EnglishLexicon
from monkime import features as F
from monkime.engine import Constraint
from monkime.learning import UserModel
from monkime.lm import BigramLM
from monkime.reverse import sentence_to_units
from monkime.session import Session


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine(Dictionary.load(), EnglishLexicon.load(), lm=BigramLM.load())


def keys_after(engine, before: str, text: str) -> str:
    """The keys of text as read after before (樂 is ㄩㄝˋ in 音樂)."""
    return "".join(k for _, k in sentence_to_units(before + text, engine.dict)[len(before):])


def typed(s: Session, text: str, before: str = "") -> str:
    for k in keys_after(s.engine, before, text):
        s.type(k)
    return s.text


def after(engine, before: str, text: str, user=None) -> str:
    s = Session(engine, user or UserModel())
    s.set_surroundings(before, "")
    return typed(s, text, before)


@pytest.mark.parametrize("before, text", [
    ("導", "致"), ("會導", "致"), ("音", "樂"), ("記", "憶"), # 樂, 憶: rarer than the homophones the lattice keeps
    ("迫不", "及待"), ("他迫不", "及待"), ("莫名", "其妙"),  # 及待 is no word of its own
    ("他", "是"), ("我", "是"),  # no word: as before
])
def test_the_rest_of_a_word(engine, before, text):
    assert after(engine, before, text) == text


def test_the_same_choice_as_typed_at_once(engine):
    """The user's counts of the whole word count too: 有事 learned typed at once also decides 有 + 事."""
    user = UserModel()
    s = Session(engine, user)
    for _ in range(3):
        typed(s, "有事")
        s.constraints = [Constraint(0, len(s.keys), "有事")]
        s._changed()
        assert s.text == "有事"
        s.commit()
        s.left_position()
    assert typed(s, "有事") == "有事"
    s.reset()
    assert after(engine, "有", "事", user) == "事"


def test_typed_and_sent_here(engine):
    s = Session(engine, UserModel())
    assert typed(s, "音") == "音" or s.open_candidates() or s.select([c.text for c in s.candidates].index("音")) is None
    s.commit()
    assert typed(s, "樂", "音") == "樂"
    s.reset()
    s.left_position()  # somewhere else: nothing to go on from
    assert typed(s, "樂", "音") != "樂"


def test_first_in_the_candidate_list(engine):
    s = Session(engine, UserModel())
    s.set_surroundings("隔", "")
    typed(s, "壁", "隔")
    s.open_candidates()
    assert "壁" in [c.text for c in s.candidates[:2]]


def test_picked_rest_stays(engine):
    s = Session(engine, UserModel())
    s.set_surroundings("迫不", "")
    assert typed(s, "及待", "迫不") == "及待"
    s.open_candidates()
    s.select(0)
    assert typed(s, "的")[:2] == "及待"
    assert s.commit().startswith("及待")


@pytest.mark.parametrize("before, text", [("迫不", "及待的"), ("有", "事"), ("音", "樂會")])
def test_features_add_up(engine, before, text):
    user, keys = UserModel(), keys_after(engine, before, text)
    w = F.weights(engine, user)
    cands = engine.convert(keys, 8, scorer=user, prev=before[-1], before=before)
    for c in cands:
        assert F.total(w, F.explain(engine, keys, c, user, before[-1], before)) == pytest.approx(c.cost)
    assert any("begun" in F.explain(engine, keys, c, user, before[-1], before) for c in cands)
