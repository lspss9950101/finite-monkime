"""ASCII combinations (combos.py): -> offers → with Tab, in English mode and while composing; and Tab on a selected range."""

from __future__ import annotations

import sys

import pytest

sys.path.insert(0, __file__.rsplit("tests", 1)[0] + "tests")
from test_pime import char_ev, engine, ev, press, type_keys  # noqa: E402,F401

from monkime.combos import at_end  # noqa: E402
from monkime.learning import UserModel  # noqa: E402
from monkime.pime.keys import VK_SHIFT, VK_TAB  # noqa: E402
from monkime.pime.service import MonkimeService  # noqa: E402
from monkime.pime.settings import Settings, apply  # noqa: E402
from monkime.session import Session  # noqa: E402


@pytest.fixture
def svc(engine):  # noqa: F811
    return MonkimeService(Session(engine, UserModel()), settings=Settings(), app_lookup=lambda: "t.exe")


def typed(engine, keys):  # noqa: F811
    s = Session(engine, None)
    for k in keys:
        s.type(k)
    return s


def tab(svc):
    return press(svc, ev(VK_TAB))


def test_longest_combination_wins():
    assert at_end("a->") == ("->", "→")
    assert at_end("<->") == ("<->", "↔")
    assert at_end("x-->") == ("-->", "⟶")
    assert at_end("<==") == ("<==", "⟸")
    assert at_end("<=") == ("<=", "≤")
    assert at_end("(TM)") == ("(TM)", "™")
    assert at_end("a-b") is None


def test_while_composing_the_composition_goes_on(engine):  # noqa: F811
    s = typed(engine, "5k4->")
    assert s.symbol_fix() == ("->", "→", 3, 5)
    s.apply_symbol("→", 3, 5)
    assert s.best.text == "這→" and s.symbol_fix() is None
    for k in "2u04":
        s.type(k)
    assert s.best.text == "這→店"


def test_greater_than_needs_shift(engine):  # noqa: F811
    assert typed(engine, "-.").symbol_fix() is None  # ㄦㄡ, not ->


def test_never_ignored(engine):  # noqa: F811
    assert typed(engine, "5k4!=").symbol_fix(lambda now: True) == ("!=", "≠", 3, 5)


def test_category_off(engine):  # noqa: F811
    s = typed(engine, "5k4->")
    s.symbol_off = frozenset({"ascii"})
    assert s.symbol_fix() is None


def test_composing_tab(svc):
    type_keys(svc, "5k4->")
    assert svc.spell.shown == "→　Tab"
    eaten, r = tab(svc)
    assert eaten and r["compositionString"] == "這→"


def test_english_mode(svc):
    press(svc, ev(VK_SHIFT, down=(VK_SHIFT,)))
    press(svc, ev(VK_SHIFT), up=True)
    assert svc.english
    for ch in "a->":
        assert not press(svc, char_ev(ch))[0]
    assert svc.spell.shown == "-> → →　Tab"
    eaten, r = tab(svc)
    assert eaten and r["replaceBeforeCaret"] == {"expect": "->", "text": "→"}
    assert not apply(svc.cfg, {"symbol_off": ["ascii"]})
    for ch in " !=":
        press(svc, char_ev(ch))
    assert not tab(svc)[0]


def test_tab_on_a_selected_range_changes_all_of_it(engine):  # noqa: F811
    s = typed(engine, "-.")
    s.shrink()
    assert s.selection == (0, 2)
    seen = []
    for _ in range(3):
        s.toggle_raw()
        seen.append(s.best.text)
        assert s.selection == (0, 2)
    assert seen == ["-.", "ㄦㄡ", "而偶"]
