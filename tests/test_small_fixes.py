"""Spaces next to numbers, and deleting a selected range."""

from __future__ import annotations

from monkime.learning import UserModel
from monkime.reverse import sentence_to_units
from monkime.session import Session
from test_fixed_text import engine  # noqa: F401


def start(engine, mode="always", before=""):  # noqa: F811
    user = UserModel()
    user.spacing_mode = mode
    s = Session(engine, user)
    if before:
        s.set_surroundings(before, "")
    return s


def type_(s: Session, keys: str) -> str:
    for k in keys:
        s.type(k)
    return s.text


def test_no_space_is_added_next_to_a_number(engine):  # noqa: F811
    assert type_(start(engine), "2/3ji310zp 5j/") == "等我10分鐘"
    assert type_(start(engine), "2/3ji3 10 zp 5j/") == "等我 10 分鐘"  # typed: stays
    assert type_(start(engine), "2k7meeting") == "的 meeting"
    assert type_(start(engine), "2k7python3 ").startswith("的 python3")  # a name with a digit is English


def test_a_number_in_the_document(engine):  # noqa: F811
    assert type_(start(engine, before="等我10"), "cl3") == "好"
    assert type_(start(engine, before="用python3"), "cl3") == " 好"


def test_numbers_teach_no_spacing_habit(engine):  # noqa: F811
    s = start(engine, "auto")
    type_(s, "2/3ji310zp 5j/")
    s.commit()
    assert not s.user.spacing.data
    type_(s, "2k7meeting")
    s.commit()
    assert s.user.spacing.data


def keys(engine, text):  # noqa: F811
    return "".join(k for _, k in sentence_to_units(text, engine.dict))


def test_backspace_and_delete_take_the_selected_range(engine):  # noqa: F811
    for act in ("backspace", "delete_forward"):
        s = start(engine)
        assert type_(s, keys(engine, "今天天氣")) == "今天天氣"
        s.shrink()
        s.shrink()
        assert s.selection is not None
        getattr(s, act)()
        assert s.text == "今天" and s.selection is None
        assert type_(s, "cl3") == "今天好"


def test_a_range_in_the_middle_is_typed_again_in_place(engine):  # noqa: F811
    s = start(engine)
    type_(s, keys(engine, "我們今天見面"))
    s.caret_left()
    s.shrink()
    s.shrink()
    s.backspace()
    assert s.text == "我們見面"
    assert type_(s, keys(engine, "明天")) == "我們明天見面"
