"""Deleted while composing and typed again with the same sounds: not the same first choice (Session.erased, UserModel.retype_cost)."""

from __future__ import annotations

import pytest

from monkime import features as F
from monkime.learning import UserModel
from monkime.session import Session
from test_fixed_text import engine  # noqa: F401


def type_(s: Session, keys: str) -> str:
    for k in keys:
        s.type(k)
    return s.text


def test_another_choice_after_deleting(engine):  # noqa: F811
    s = Session(engine, UserModel())
    first = type_(s, "su3cl3g4")
    s.backspace()
    again = type_(s, "g4")
    assert first[:2] == again[:2] == "你好" and first != again


def test_a_toneless_syllable_deleted_key_by_key(engine):  # noqa: F811
    s = Session(engine, UserModel())
    first = type_(s, "w8")
    s.backspace()
    s.backspace()
    assert type_(s, "w8") != first
    assert s.erased[0].text == first


def test_other_sounds_are_not_touched(engine):  # noqa: F811
    s = Session(engine, UserModel())
    type_(s, "su3cl3a87")
    s.backspace()
    plain = Session(engine, UserModel())
    assert type_(s, "87") == type_(plain, "su3cl387")
    assert s._avoid() == ()


def test_each_user_learns_whether_it_was_wrong(engine):  # noqa: F811
    user = UserModel()
    s = Session(engine, user)
    start = user.retype_cost()
    assert start == pytest.approx(3.0, abs=0.1)
    for _ in range(12):  # this user types the same thing again
        text = type_(s, "w8 ")
        s.backspace()
        type_(s, "w8 ")
        if s.text != text:
            s.open_candidates()
            s.select(next(i for i, c in enumerate(s.candidates) if c.text == text))
        s.commit()
        s.left_position()
    assert user.retyped == [12.0, 0.0]
    assert user.retype_cost() < 1
    s.undo_commit()
    assert user.retyped == [11.0, 0.0]
    assert UserModel.from_json(user.to_json()).retyped == [11.0, 0.0]


def test_explain_with_a_share(engine):  # noqa: F811
    keys, user = "su3cl3g4", UserModel()
    plain = engine.convert(keys, n=1, scorer=user)[0].text
    avoid = ((6, plain[2:], 0.5), (0, plain[:2], 0.25))
    for c in engine.convert(keys, n=8, scorer=user, avoid=avoid):
        assert F.total(F.weights(engine, user), F.explain(engine, keys, c, user, avoid=avoid)) == pytest.approx(c.cost)


def test_what_was_wrong_is_learned_like_after_a_commit(engine):  # noqa: F811
    def neg(after_commit):
        user = UserModel()
        s = Session(engine, user)
        first = type_(s, "g4")
        if after_commit:
            s.commit()
            s.recent.backspace()
        else:
            s.backspace()
        again = type_(s, "g4")
        s.commit()
        assert first != again
        return {w: user._effective(user.neg_uni, w) for w in (first, again)}, user, s

    now, user, s = neg(False)
    assert now == neg(True)[0] and list(now.values())[0] > 0 and list(now.values())[1] == 0
    s.undo_commit()
    assert not any(user._effective(user.neg_uni, w) for w in now)


def test_nothing_is_learned_when_it_was_right_after_all(engine):  # noqa: F811
    user = UserModel()
    s = Session(engine, user)
    s.avoid_erased = False  # the same comes out again
    first = type_(s, "g4")
    s.backspace()
    assert type_(s, "g4") == first
    s.commit()
    assert not user.neg_uni.data
    type_(s, "g4")
    s.backspace()
    type_(s, "w8 ")  # something else: a change of mind
    s.commit()
    assert not user.neg_uni.data
