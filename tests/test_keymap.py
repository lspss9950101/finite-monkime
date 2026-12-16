"""Shortcut keys: parsing, validation (conflicts), and behavior after customization."""

from __future__ import annotations

import sys

import pytest

sys.path.insert(0, __file__.rsplit("tests", 1)[0] + "tests")
from test_pime import char_ev, engine, ev, press, type_keys  # noqa: E402,F401

from monkime.learning import UserModel  # noqa: E402
from monkime.pime.keymap import ACTIONS, Keymap, normalize, parse, validate  # noqa: E402
from monkime.pime.keys import VK_CONTROL, VK_DOWN, VK_LSHIFT, VK_RETURN, VK_RSHIFT, VK_SHIFT, VK_TAB  # noqa: E402
from monkime.pime.service import MonkimeService  # noqa: E402
from monkime.pime.settings import Settings, apply  # noqa: E402
from monkime.session import Session  # noqa: E402


def make(engine, keys: dict) -> MonkimeService:
    st = Settings()
    assert not apply(st, {"keys": keys})
    return MonkimeService(Session(engine, UserModel()), settings=st, app_lookup=lambda: "t.exe")


def test_parse_and_normalize():
    assert parse("Ctrl+Shift+Left") == (frozenset({"Ctrl", "Shift"}), 0x25)
    assert parse("ctrl+x") is None and parse("Hyper+X") is None and parse("Ctrl+Ctrl+X") is None
    assert normalize("Shift+Ctrl+r") == "Ctrl+Shift+R"


def test_defaults_have_no_conflicts():
    assert validate({}) == []
    assert all(a.default for a in ACTIONS)


def test_validate_reports_problems():
    assert validate({"nope": ["A"]})
    assert validate({"commit": ["Ctrl+Nope"]})
    assert validate({"pick_hold": ["Ctrl"]})
    errs = validate({"toggle_raw": ["Enter"]})  # conflicts with "commit"
    assert errs and "送出" in errs[0]
    assert validate({"toggle_english": ["RShift"], "pick_hold": []}) == []


def test_bad_keys_setting_is_rejected():
    st = Settings()
    assert "keys" in apply(st, {"keys": {"toggle_raw": ["Enter"]}})
    assert st.keys == {}


def test_custom_raw_key(engine):
    svc = make(engine, {"toggle_raw": ["Ctrl+R"]})
    type_keys(svc, "5j/")
    eaten, r = press(svc, ev(0x52, down=(VK_CONTROL,)))
    assert eaten and r["compositionString"] == "5j/"
    # Tab no longer has an action: still swallowed while composing, and does nothing
    svc2 = make(engine, {"toggle_raw": ["Ctrl+R"]})
    type_keys(svc2, "5j/")
    eaten, r = press(svc2, ev(VK_TAB))
    assert eaten and r["compositionString"] == "中"


def test_unbound_ctrl_combo_passes_through_while_composing(engine):
    svc = make(engine, {})
    type_keys(svc, "ji3")
    assert not svc.handle({"method": "filterKeyDown", **ev(0x43, down=(VK_CONTROL,))})["return"]  # Ctrl+C


def test_custom_commit_and_candidates(engine):
    svc = make(engine, {"commit": ["Ctrl+J"], "open_candidates": ["Ctrl+Down"]})
    type_keys(svc, "g4")
    eaten, r = press(svc, ev(VK_DOWN))
    assert not r.get("showCandidates")
    eaten, r = press(svc, ev(VK_DOWN, down=(VK_CONTROL,)))
    assert r.get("showCandidates")
    press(svc, ev(VK_RETURN))  # candidate list open: Enter is still "pick the highlighted candidate"
    eaten, r = press(svc, ev(0x4A, down=(VK_CONTROL,)))
    assert r["commitString"] == "是"


def tap(svc, vk, side):
    e = ev(vk, down=(vk, side))
    press(svc, e)
    return press(svc, ev(vk), up=True)


def test_english_toggle_right_shift_only(engine):
    svc = make(engine, {"toggle_english": ["RShift"]})
    tap(svc, VK_SHIFT, VK_LSHIFT)
    assert not svc.english
    tap(svc, VK_SHIFT, VK_RSHIFT)
    assert svc.english


def test_english_toggle_combo(engine):
    svc = make(engine, {"toggle_english": ["Ctrl+Space"]})
    tap(svc, VK_SHIFT, VK_LSHIFT)
    assert not svc.english
    eaten, _ = press(svc, ev(0x20, " ", down=(VK_CONTROL,)))
    assert eaten and svc.english


def test_pick_hold_can_be_disabled(engine):
    svc = make(engine, {"pick_hold": []})
    type_keys(svc, "g4")
    assert not svc.handle({"method": "filterKeyDown", **ev(svc.cfg.pick_key)})["return"]
    assert not Keymap({"pick_hold": []}).pick_enabled


def test_ctrl_arrow_moves_a_word_and_old_char_actions_are_ignored():
    """Ctrl+arrow used to stop inside words (one character at a time); it now moves a word like the arrow keys. Settings that still
    name the removed actions are not rejected as a whole."""
    km = Keymap()
    assert "Ctrl+Left" in km.bindings["caret_left"] and "Ctrl+Right" in km.bindings["caret_right"]
    assert validate({"caret_char_left": ["Alt+Left"], "commit": ["Enter"]}) == []
    assert Keymap({"caret_char_left": ["Alt+Left"], "commit": ["Ctrl+J"]}).bindings["commit"] == ("Ctrl+J",)
