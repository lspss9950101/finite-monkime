"""A word sent in two parts (有, then 事) is learned as one word, as when it is sent at once (UserModel._grow, before)."""

from __future__ import annotations

from monkime.engine import Constraint
from monkime.learning import UserModel
from monkime.session import Session
from test_fixed_text import after, engine, keys_after  # noqa: F401


def send(s: Session, text: str, before: str = "") -> None:
    for k in keys_after(s.engine, before, text):
        s.type(k)
    if s.text != text:
        s.constraints = [Constraint(0, len(s.keys), text)]
        s._changed()
    assert s.text == text
    s.commit()


def in_parts(s: Session, a: str, b: str, times: int = 1, moved: bool = False) -> None:
    for _ in range(times):
        s.left_position()
        s.prev_context = None
        send(s, a)
        if moved:
            s.left_position()
        send(s, b, a)


def test_a_dictionary_word_in_two_parts_counts_as_the_word(engine):  # noqa: F811
    user = UserModel()
    s = Session(engine, user)
    in_parts(s, "有", "事")
    assert "有事" in user.uni.data and ("有", "事") not in user.bi.data
    assert s.prev_context == "有事"


def test_a_new_word_grows_from_two_commits(engine):  # noqa: F811
    user = UserModel()
    in_parts(Session(engine, user), "阿", "軟", 10)
    assert "阿軟" in user.grown


def test_not_when_the_caret_moved(engine):  # noqa: F811
    user = UserModel()
    in_parts(Session(engine, user), "阿", "軟", 10, moved=True)
    assert "阿軟" not in user.grown
    in_parts(Session(engine, user), "有", "事", moved=True)
    assert "有事" not in user.uni.data


def test_undo_gives_the_parts_back(engine):  # noqa: F811
    user = UserModel()
    s = Session(engine, user)
    in_parts(s, "有", "事")
    assert s.undo_commit() == "事"
    assert "有事" not in user.uni.data or user._total(user.uni, "有事") < 1e-9
    assert user._total(user.uni, "有") > 0
    assert user._total(user.uni, "事") < 1e-9


def test_a_dissolved_word_is_not_joined(engine):  # noqa: F811
    """A candidate that went for the user came in at cost 1000, and counting it divided by zero."""
    user = UserModel()
    s = Session(engine, user)
    s.set_surroundings("導", "")
    keys = keys_after(engine, "導", "致")
    assert (len(keys), "致") in engine.joined(keys, "導", user, None)
    user.dissolved.add("導致")
    user.version += 1
    assert (len(keys), "致") not in engine.joined(keys, "導", user, None)


def test_deleting_the_second_part_takes_the_word_back(engine):  # noqa: F811
    """有 + 事 sent, 事 deleted, 是 typed instead: 有事 was not meant."""
    user = UserModel()
    s = Session(engine, user)
    in_parts(s, "有", "事")
    s.recent.backspace()
    s.deleted_before()
    assert s.prev_context == "有"
    send(s, "是", "有")
    assert user._total(user.uni, "有事") < 1e-6 and user._total(user.uni, "事") < 1e-6
    assert user._total(user.uni, "有") > 0


def test_undo_in_the_history_finds_the_moved_counts(engine):  # noqa: F811
    user = UserModel()
    user.history_on = True
    s = Session(engine, user)
    in_parts(s, "有", "事")
    before = user._total(user.uni, "有事")
    assert before > 0
    items = [["uni", "事", *user.scope, before, user.clock], ["bi", ["有", "事"], *user.scope, before, user.clock]]
    user.undo_items(items)
    assert user._total(user.uni, "有事") < 1e-6 and user._total(user.uni, "事") < 1e-6
    assert user._total(user.uni, "有") > 0
