"""Quick phrases (#9): a trigger, the hint, Tab; and that the texts go nowhere else."""

from __future__ import annotations

import json
import sys

import pytest

sys.path.insert(0, __file__.rsplit("tests", 1)[0] + "tests")
from test_pime import char_ev, engine, ev, press, type_keys  # noqa: E402,F401

from monkime.learning import UserModel  # noqa: E402
from monkime.pime.diagexport import collect  # noqa: E402
from monkime.pime.keys import VK_BACK, VK_CAPITAL, VK_CONTROL, VK_LEFT, VK_RETURN, VK_SHIFT, VK_TAB  # noqa: E402
from monkime.pime.service import MonkimeService  # noqa: E402
from monkime.pime.settings import Settings, apply, update_file  # noqa: E402
from monkime.session import Session  # noqa: E402

MAIL = "someone.secret@example.com"
PHRASES = [{"trigger": "email1", "text": MAIL}, {"trigger": "我們", "text": "測試股份有限公司"}, {"trigger": ";addr", "text": "某市某路一號"}]


@pytest.fixture
def svc(engine):  # noqa: F811
    st = Settings()
    assert not apply(st, {"phrases": PHRASES})
    return MonkimeService(Session(engine, UserModel()), settings=st, app_lookup=lambda: "t.exe")


def tab(svc):
    return press(svc, ev(VK_TAB))


def english(svc):
    press(svc, ev(VK_SHIFT, down=(VK_SHIFT,)))
    press(svc, ev(VK_SHIFT), up=True)
    assert svc.english


def to_program(svc, text):
    for ch in text:
        eaten, r = press(svc, char_ev(ch))
        assert not eaten, ch
    return r


def test_trigger_alone_while_composing(svc):
    r = type_keys(svc, "email")
    assert "secret" not in r.get("spellHint", "")
    r = type_keys(svc, "1")
    assert r["spellHint"] == "email1 → someone.secret@example.c…　Tab"
    eaten, r = tab(svc)
    assert eaten and r["commitString"] == MAIL and r["compositionString"] == "" and r["spellHint"] == ""
    assert not svc.composing and not tab(svc)[0]


def test_words_before_the_trigger_are_committed_as_shown(svc):
    before = type_keys(svc, "ji3ap")["compositionString"]  # ends on a trigger itself (我們)
    assert svc._phrase[1] == "我們"
    type_keys(svc, " email1")
    shown = svc.s.text
    assert shown.startswith(before)
    r = tab(svc)[1]
    assert r["commitString"].startswith(before) and r["commitString"].endswith(MAIL) and "email1" not in r["commitString"]


def test_chinese_and_symbol_triggers(svc):
    r = type_keys(svc, "ji3ap")
    assert r["spellHint"] == "我們 → 測試股份有限公司　Tab"
    assert tab(svc)[1]["commitString"] == "測試股份有限公司"
    type_keys(svc, "ji3")
    type_keys(svc, ";addr")
    assert tab(svc)[1]["commitString"] == "我某市某路一號"


def test_not_taken(svc):
    type_keys(svc, "email1")
    shown = svc.s.text
    assert press(svc, ev(VK_RETURN))[1]["commitString"] == shown and "secret" not in shown  # without Tab: converted as always
    type_keys(svc, "xemail1")  # the end of a longer word
    assert svc._phrase is None


def test_caret_must_be_at_the_end(svc):
    type_keys(svc, "ji3 email1")
    press(svc, ev(VK_LEFT))
    assert svc._phrase is None


def test_english_mode(svc):
    english(svc)
    r = to_program(svc, "to email1")
    assert r["spellHint"] == "email1 → someone.secret@example.c…　Tab"
    eaten, r = tab(svc)
    assert eaten and r["replaceBeforeCaret"] == {"expect": "email1", "text": MAIL} and r["spellHint"] == ""
    assert not tab(svc)[0]
    to_program(svc, " Email1")
    assert tab(svc)[1]["replaceBeforeCaret"]["expect"] == "Email1"


def test_english_mode_follows_the_text(svc):
    english(svc)
    to_program(svc, "email12")
    assert svc._phrase_en is None and svc.spell.shown == ""
    press(svc, ev(VK_BACK))
    assert svc._phrase_en is not None
    press(svc, ev(VK_LEFT))  # the caret moved: not before it any more
    assert svc._phrase_en is None and not tab(svc)[0]
    to_program(svc, "email1")
    press(svc, ev(0x43, "c", down=(VK_CONTROL,)))
    assert svc._phrase_en is None
    to_program(svc, "myemail1")
    assert svc._phrase_en is None
    to_program(svc, " email1")
    svc.handle({"method": "filterKeyDown", "caretMoved": True, **ev(VK_SHIFT, down=(VK_SHIFT,))})
    assert svc._phrase_en is None


def test_works_with_spelling_and_completion_off(svc):
    svc.cfg.spell_tab = svc.cfg.complete_en = svc.cfg.complete_zh = False
    type_keys(svc, "email1")
    assert tab(svc)[1]["commitString"] == MAIL
    english(svc)
    to_program(svc, "email1")
    assert tab(svc)[1]["replaceBeforeCaret"]["text"] == MAIL


def test_caps_lock_and_back_to_chinese(svc):
    for ch in "email1":
        assert not press(svc, {**char_ev(ch), "keyStates": ev(0, toggled=(VK_CAPITAL,))["keyStates"]})[0]
    assert svc._phrase_en is not None
    type_keys(svc, "j")  # Caps Lock off: composing
    assert svc._phrase_en is None


def test_the_official_dll_gets_no_hint(svc):
    svc.custom_dll = False
    type_keys(svc, "email1")
    assert svc._phrase is None
    svc.s.reset()
    english(svc)
    to_program(svc, "email1")
    assert not tab(svc)[0]


def test_the_text_is_not_learned_or_logged(svc):
    reports = []
    svc.s.report_sink = reports.append
    for _ in range(4):
        type_keys(svc, "ji3 email1")
        tab(svc)
    english(svc)
    for _ in range(4):
        to_program(svc, "email1")
        tab(svc)
    assert reports
    seen = repr(svc.s.user.to_dict() if hasattr(svc.s.user, "to_dict") else vars(svc.s.user)) + repr(reports)
    seen += repr({k: v for k, v in vars(svc.s).items() if k not in ("engine", "user")}) + repr(vars(svc.s.recent))
    assert "secret" not in seen and "example" not in seen


def test_bad_lists_are_refused(tmp_path):
    ok = {"trigger": "ab", "text": "x"}
    for bad in ("x", [1], [{"trigger": "ab"}], [{**ok, "more": "x"}], [{**ok, "trigger": "a"}], [{**ok, "trigger": "a b"}],
                [{**ok, "text": " "}], [{**ok, "text": "a\nb"}], [ok, {**ok, "trigger": "AB"}], [{**ok, "text": "x" * 501}]):
        assert update_file(tmp_path / "settings.json", {"phrases": bad}) == ["phrases"], bad
    assert update_file(tmp_path / "settings.json", {"phrases": [ok]}) == []


def test_not_in_the_diagnostics_file(tmp_path):
    path = tmp_path / "settings.json"
    assert not update_file(path, {"phrases": PHRASES, "font_size": 14})
    files = collect(tmp_path, tmp_path)
    assert "secret" not in "".join(files.values()) and "email1" not in "".join(files.values())
    assert json.loads(files["settings.json"])["font_size"] == 14 and "3 left out" in files["settings.json"]
    path.write_text(path.read_text(encoding="utf-8")[:-4], encoding="utf-8")  # a broken file
    assert "secret" not in "".join(collect(tmp_path, tmp_path).values())
