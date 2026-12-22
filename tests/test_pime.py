"""PIME backend: runs the service and server protocol with fake key events (no PIME installation needed)."""

import json
import time
from pathlib import Path

import pytest

from monkime import Dictionary, Engine, EnglishLexicon
from monkime.learning import UserModel
from monkime.store import UserStore
from monkime.pime.keys import (
    VK_NEXT,
    VK_PRIOR,
    VK_BACK,
    VK_CONTROL,
    VK_DOWN,
    VK_END,
    VK_HOME,
    VK_ESCAPE,
    VK_LEFT,
    VK_MENU,
    VK_RETURN,
    VK_RIGHT,
    VK_SHIFT,
    VK_SPACE,
    key_states,
)
from monkime.pime.server import Server, Shared
from monkime.pime.service import MonkimeService
from monkime.session import Session

VK_OEM_COMMA = 0xBC


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine(Dictionary.load(), EnglishLexicon.load())


@pytest.fixture
def svc(engine) -> MonkimeService:
    return MonkimeService(Session(engine, UserModel()), app_lookup=lambda: "test.exe")


def ev(key_code, char="", down=(), toggled=()):
    return {
        "charCode": ord(char) if char else 0,
        "keyCode": key_code,
        "repeatCount": 1,
        "scanCode": 0,
        "isExtended": False,
        "keyStates": key_states(*down, toggled=toggled),
    }


def char_ev(ch: str):
    code = ord(ch.upper()) if ch.isalnum() else (VK_SPACE if ch == " " else VK_OEM_COMMA)
    return ev(code, ch, down=(VK_SHIFT,) if ch.isupper() else ())


def press(svc, e, up=False):
    """In PIME's order: on is called only when filter is true; returns (whether it was eaten, reply)."""
    kind = "KeyUp" if up else "KeyDown"
    r = svc.handle({"method": "filter" + kind, **e})
    if not r.get("return"):
        return False, r
    return True, svc.handle({"method": "on" + kind, **e})


def type_keys(svc, keys):
    last = None
    for ch in keys:
        eaten, last = press(svc, char_ev(ch))
        assert eaten, ch
    return last


def test_type_and_commit(svc):
    r = type_keys(svc, "ji3ap")
    assert r["compositionString"] == "我們"
    assert r["compositionCursor"] == 2
    eaten, r = press(svc, ev(VK_RETURN))
    assert eaten and r["commitString"] == "我們" and r["compositionString"] == ""
    assert svc.s.user.scope[0] == "test.exe"


def test_pass_through_when_idle(svc):
    for e in (ev(VK_RETURN), ev(VK_SPACE, " "), ev(VK_BACK), ev(0x41, "a", down=(VK_CONTROL,))):
        assert press(svc, e)[0] is False


def test_candidates_select(svc):
    type_keys(svc, "ji3ap")
    eaten, r = press(svc, ev(VK_DOWN))
    assert r["showCandidates"] and len(r["candidateList"]) >= 2
    second = r["candidateList"][1].split("（")[0]  # corrected candidate, with its reading attached
    _, r = press(svc, char_ev("2"))
    assert svc._window == "reading"
    assert r["compositionString"] == second


def test_typing_closes_candidates(svc):
    type_keys(svc, "ji3")
    press(svc, ev(VK_DOWN))
    _, r = press(svc, char_ev("a"))
    assert svc.s.candidates is None and svc._window == "reading" and svc.s.keys == "ji3a"


def test_esc_clears(svc):
    type_keys(svc, "ji3")
    _, r = press(svc, ev(VK_ESCAPE))
    assert r["compositionString"] == "" and not svc.s.keys


def test_shift_tap_toggles_english(svc):
    assert press(svc, ev(VK_SHIFT, down=(VK_SHIFT,)))[0] is False
    eaten, r = press(svc, ev(VK_SHIFT), up=True)
    assert eaten and r["showMessage"]["message"] == "英數"
    assert press(svc, char_ev("a"))[0] is False  # English mode: handed to the program
    press(svc, ev(VK_SHIFT, down=(VK_SHIFT,)))
    press(svc, ev(VK_SHIFT), up=True)
    assert press(svc, char_ev("a"))[0] is True


def test_shift_with_letter_is_not_tap(svc):
    press(svc, ev(VK_SHIFT, down=(VK_SHIFT,)))
    press(svc, char_ev("Y"))
    assert press(svc, ev(VK_SHIFT), up=True)[0] is False
    assert not svc.english


def test_shift_click_is_not_tap(svc):
    """Shift+click selects text: the DLL says the mouse was clicked while Shift was held, so it does not toggle."""
    press(svc, ev(VK_SHIFT, down=(VK_SHIFT,)))
    r = svc.handle({"method": "filterKeyUp", "mouseClicked": True, **ev(VK_SHIFT)})
    assert not r.get("return") and "showMessage" not in r
    assert not svc.english


def test_answer_key_repeat_and_release_are_eaten(svc):
    """F1 answers the question: its auto-repeat and its release must not reach the program either (issue #14)."""
    import time

    from monkime.pime.askrate import Question

    answers = []
    svc.on_answer = lambda q, a: answers.append(a)
    svc.ask(Question("lag", "", "很卡嗎？", time.time()))
    F1 = 0x70
    assert press(svc, ev(F1, down=(F1,)))[0] is True
    assert answers == ["bad"]
    assert press(svc, ev(F1, down=(F1,)))[0] is True  # auto-repeat: no question any more, still eaten
    assert answers == ["bad"]
    assert press(svc, ev(F1), up=True)[0] is True
    assert press(svc, ev(F1, down=(F1,)))[0] is False  # released: the next F1 is the program's
    assert press(svc, ev(F1), up=True)[0] is False


@pytest.mark.parametrize("mac", [False, True])
def test_esc_closes_only_the_question(svc, monkeypatch, mac):
    """Esc closes the question as not answered: it neither reaches the program nor clears the composition, also while it is held down."""
    import time

    from monkime.pime import service
    from monkime.pime.askrate import TIMEOUT, Question

    monkeypatch.setattr(service, "ON_MAC", mac)
    answers = []
    svc.on_answer = lambda q, a: answers.append(a)
    held = ev(0x1B, down=(0x1B,))
    esc = {**held, "fresh": mac}  # the macOS shell marks a new press; it sends no release of ordinary keys

    def release():
        if not mac:
            press(svc, ev(0x1B), up=True)

    svc.ask(Question("lag", "", "很卡嗎？", time.time()))
    eaten, r = press(svc, esc)
    assert eaten and r["hideMessage"] is True and "showMessage" not in r and answers == ["ignored"]
    assert press(svc, held)[0] is True  # auto-repeat
    release()
    assert press(svc, esc)[0] is False  # the next one is the program's
    release()

    type_keys(svc, "ji3ap")
    svc.ask(Question("lag", "", "很卡嗎？", time.time()))
    eaten, r = press(svc, esc)
    assert eaten and r["hideMessage"] is True and svc.s.text == "我們"
    release()
    _, r = press(svc, esc)
    assert r["compositionString"] == "" and not svc.composing
    release()

    svc.ask(Question("lag", "", "很卡嗎？", time.time() - TIMEOUT - 2))  # its window is gone already
    assert press(svc, esc)[0] is False


@pytest.mark.parametrize("english", [False, True])
def test_a_key_for_the_program_closes_the_question(svc, english):
    """Enter that sends the message in a chat: the input method handles no key after it, so its own reply must close the question."""
    import time

    from monkime.pime.askrate import Question

    answers = []
    svc.on_answer = lambda q, a: answers.append(a)
    svc.english = english
    enter = {"method": "filterKeyDown", **ev(VK_RETURN)}
    svc.ask(Question("lag", "", "很卡嗎？", time.time()))
    svc.handle({"method": "onKeyUp", **ev(VK_RETURN)})  # (the reply that shows it)
    r = svc.handle(enter)
    assert not r["return"] and r["hideMessage"] is True and answers == ["ignored"]
    assert "hideMessage" not in svc.handle(enter)  # once

    svc.custom_dll = False  # the official DLL ignores this reply: the next one that it applies closes it, as before
    svc.ask(Question("lag", "", "很卡嗎？", time.time()))
    svc.handle({"method": "onKeyUp", **ev(VK_RETURN)})
    assert "hideMessage" not in svc.handle(enter)
    assert svc.handle({"method": "onKeyUp", **ev(VK_RETURN)})["hideMessage"] is True


def test_answer_with_option_on_a_mac(svc, monkeypatch):
    """F1-F3 are brightness and Mission Control there: Option+1/2/3. The shell sends no release of ordinary keys, but says which press is new."""
    import time

    from monkime.pime import service
    from monkime.pime.askrate import Question

    answers = []
    svc.on_answer = lambda q, a: answers.append(a)
    option, one = ev(VK_MENU, down=(VK_MENU,)), ev(0x31, "1", down=(VK_MENU,))
    monkeypatch.setattr(service, "ON_MAC", True)
    svc.ask(Question("lag", "", "很卡嗎？", time.time()))
    assert press(svc, option)[0] is False and svc._ask is not None  # Option alone keeps the question
    assert press(svc, {**one, "fresh": True})[0] is True
    assert press(svc, one)[0] is True  # auto-repeat
    assert answers == ["bad"]
    assert press(svc, ev(VK_MENU), up=True)[0] is False
    eaten, r = press(svc, {**ev(0x31, "1"), "fresh": True})
    assert eaten and r["compositionString"]  # the next 1 is typed (ㄅ), not taken for the held key

    svc.handle({"method": "onCompositionTerminated"})
    monkeypatch.setattr(service, "ON_MAC", False)
    svc.ask(Question("lag", "", "很卡嗎？", time.time()))
    press(svc, one)
    assert answers == ["bad", "ignored"]


def test_caps_lock_passes_through(svc):
    assert press(svc, ev(0x41, "A", toggled=(0x14,)))[0] is False


def test_punctuation_goes_into_composition(svc):
    type_keys(svc, "ji3")
    _, r = press(svc, ev(0xDB, "["))
    assert r["compositionString"].endswith("「")


def test_shift_symbols_are_ascii_like_uppercase(svc):
    type_keys(svc, "ji3")
    _, r = press(svc, ev(0xDE, '"', down=(VK_SHIFT,)))  # Shift+' is a quote mark, not a semicolon
    assert r["compositionString"].endswith('"')
    _, r = press(svc, ev(VK_OEM_COMMA, "<", down=(VK_SHIFT,)))
    assert r["compositionString"].endswith("<")
    press(svc, ev(VK_ESCAPE))
    assert press(svc, ev(0x31, "!", down=(VK_SHIFT,)))[0] is False  # not composing: handed to the program


def test_alt_hold_pick(svc):
    type_keys(svc, "ji3ap")
    before = svc.s.text
    eaten, r = press(svc, ev(VK_MENU, down=(VK_MENU,)))
    assert eaten and r["showCandidates"]
    second = r["candidateList"][1].split("（")[0]  # corrected candidate, with its reading attached
    _, r = press(svc, ev(VK_DOWN, down=(VK_MENU,)))
    assert r["candidateCursor"] == 1
    eaten, r = press(svc, ev(VK_MENU), up=True)  # released: confirm
    assert eaten and svc._window == "reading"
    assert r["compositionString"] == second != before


def test_alt_tap_without_move_cancels(svc):
    type_keys(svc, "ji3ap")
    press(svc, ev(VK_MENU, down=(VK_MENU,)))
    eaten, r = press(svc, ev(VK_MENU), up=True)
    assert eaten and r["compositionString"] == "我們" and svc._window == "reading"


def test_alt_lost_release_cancels_pick(svc):
    type_keys(svc, "ji3ap")
    press(svc, ev(VK_MENU, down=(VK_MENU,)))
    _, r = press(svc, char_ev("u"))  # Alt release was not received; Alt is no longer held either
    assert not svc.s.picking and svc.s.keys.endswith("u")


def test_ctrl_backspace_undo_after_commit(svc):
    type_keys(svc, "ji3ap")
    press(svc, ev(VK_RETURN))
    eaten, r = press(svc, ev(VK_BACK, down=(VK_CONTROL,)))
    assert eaten and "撤銷" in r["showMessage"]["message"]
    assert press(svc, ev(VK_BACK, down=(VK_CONTROL,)))[0] is False  # can only undo once


def test_composition_terminated_resets(svc):
    type_keys(svc, "ji3")
    svc.handle({"method": "onCompositionTerminated", "forced": True})
    assert not svc.s.keys


def test_server_protocol(engine, tmp_path):
    shared = Shared(engine, UserModel(), UserStore(tmp_path / "user_model.sqlite"))
    server = Server(shared)
    cid = "c1"
    out = server.handle_line(cid + "|" + json.dumps({"method": "init", "id": "{guid}", "seqNum": 1}))
    tag, rid, body = out.split("|", 2)
    assert tag == "PIME_MSG" and rid == cid and json.loads(body) == {"success": True, "seqNum": 1}
    for i, ch in enumerate("ji3ap"):
        server.handle_line(cid + "|" + json.dumps({"method": "filterKeyDown", "seqNum": 10 + i, **char_ev(ch)}))
        server.handle_line(cid + "|" + json.dumps({"method": "onKeyDown", "seqNum": 10 + i, **char_ev(ch)}))
    out = server.handle_line(cid + "|" + json.dumps({"method": "onKeyDown", "seqNum": 99, **ev(VK_RETURN)}))
    body = json.loads(out.split("|", 2)[2])
    assert body["commitString"] == "我們" and body["seqNum"] == 99
    # save after commit; force a save on close
    out = server.handle_line(cid + "|" + json.dumps({"method": "menuShown", "seqNum": 100, "note": "picked=0"}))
    assert json.loads(out.split("|", 2)[2]) == {"success": True, "seqNum": 100}
    server.handle_line(cid + "|" + json.dumps({"method": "close", "seqNum": 101}))
    assert UserStore(tmp_path / "user_model.sqlite").load().uni.data


def test_server_survives_bad_request(engine, tmp_path):
    server = Server(Shared(engine, UserModel(), None))
    server.handle_line("c1|" + json.dumps({"method": "init", "id": "x"}))
    out = server.handle_line("c1|" + json.dumps({"method": "onKeyDown", "seqNum": 5, "keyCode": 65, "charCode": "oops"}))
    body = json.loads(out.split("|", 2)[2])
    assert body["success"] is False and body["return"] is False and body["seqNum"] == 5
    assert server.handle_line("garbage") is None


def test_reading_shows_typed_bopomofo_and_english(svc):
    _, r = press(svc, char_ev("j"))
    assert r["candidateList"] == ["ㄨ"] and r["showCandidates"] is True
    assert r["setSelKeys"] == " " and r["customizeUI"]["candUseCursor"] is False
    r = type_keys(svc, "i3ap")
    assert r["candidateList"] == ["ㄨㄛˇ ㄇㄣ"] and "setSelKeys" not in r
    press(svc, ev(VK_ESCAPE))
    r = type_keys(svc, "2k7meeting")
    assert r["candidateList"] == ["meeting"]  # shows only the current segment; it does not keep growing as you type
    _, r = press(svc, ev(VK_LEFT))
    assert r["candidateList"] == ["ㄉㄜ˙"]


def test_reading_and_candidates_share_window(svc):
    type_keys(svc, "ji3ap")
    _, r = press(svc, ev(VK_DOWN))  # switch to picking: change the pick key, highlight
    assert r["setSelKeys"] == "123456789" and r["customizeUI"]["candUseCursor"] is True
    assert len(r["candidateList"]) >= 2
    _, r = press(svc, ev(VK_ESCAPE))  # back to raw input
    assert r["candidateList"] == ["ㄨㄛˇ ㄇㄣ"] and r["setSelKeys"] == " "
    _, r = press(svc, ev(VK_LEFT))  # content unchanged: not resent
    assert "candidateList" not in r
    _, r = press(svc, ev(VK_RETURN))
    assert r["commitString"] and r["showCandidates"] is False


def test_hook_swaps_alt_for_f24(monkeypatch):
    from monkime.pime import althook

    sent = []
    monkeypatch.setattr(althook, "send_key", lambda vk, up=False: sent.append((vk, up)))
    composing = [True]
    h = althook.AltHook.__new__(althook.AltHook)
    h.should_intercept, h.describe, h.holding = (lambda: composing[0]), None, False
    D, U = althook.WM_SYSKEYDOWN, althook.WM_KEYUP
    assert h._handle(0xA4, D) and h._handle(0xA4, D)  # press and auto-repeat are both swallowed
    assert not h._handle(0x31, althook.WM_KEYDOWN)  # digits while held are sent as usual
    assert h._handle(0xA4, U)
    assert sent == [(althook.VK_F24, False), (althook.VK_F24, True)]
    composing[0] = False
    assert not h._handle(0xA4, D) and not h._handle(0xA4, U)  # not composing: Alt as usual
    composing[0] = True
    sent.clear()
    h._handle(0xA4, D)
    assert not h._handle(althook.VK_TAB, althook.WM_KEYDOWN)  # Alt+Tab: stop intercepting on release and send Alt afterward
    assert sent == [(althook.VK_F24, False), (althook.VK_F24, True), (althook.VK_MENU, False)]
    assert not h._handle(0xA4, U)


def test_ctrl_punctuation(svc):
    comma = ev(0xBC, down=(VK_CONTROL,))
    eaten, r = press(svc, comma)  # received even when not composing: starts composing
    assert eaten and r["compositionString"] == "，"
    type_keys(svc, "ji3")
    eaten, r = press(svc, ev(0xDB, down=(VK_CONTROL, VK_SHIFT)))
    assert eaten and r["compositionString"].endswith("『")
    eaten, r = press(svc, ev(0x31, down=(VK_CONTROL, VK_SHIFT)))
    assert r["compositionString"].endswith("！")
    assert press(svc, ev(0x43, down=(VK_CONTROL,)))[0] is False  # Ctrl+C is passed to the program as usual


def test_ctrl_punctuation_off_in_english_and_setting(svc):
    svc.english = True
    assert press(svc, ev(0xBC, down=(VK_CONTROL,)))[0] is False
    svc.english = False
    svc.cfg.ctrl_punct = False
    try:
        assert press(svc, ev(0xBC, down=(VK_CONTROL,)))[0] is False
    finally:
        svc.cfg.ctrl_punct = True


def test_composition_highlight_marks_selecting_segment(svc):
    r = type_keys(svc, "ji3ap")
    assert r["compositionHighlight"] == [0, 2]  # ordinary typing also highlights the current segment
    _, r = press(svc, ev(VK_DOWN))
    assert r["compositionHighlight"] == [0, 2]  # "我們" all selected in the candidate list
    press(svc, ev(VK_ESCAPE))
    r = type_keys(svc, "ru8")  # 我們家
    _, r = press(svc, ev(VK_LEFT))  # move to the previous segment
    start, end = r["compositionHighlight"]
    assert 0 <= start < end <= len(r["compositionString"]) and end < len(r["compositionString"])


def test_settings_file_applies_and_validates(tmp_path):
    import json as _json

    from monkime.pime.settings import Settings, SettingsFile

    st = Settings()
    f = SettingsFile(tmp_path / "settings.json", st)
    assert f.refresh(force=True)  # no file: write the defaults and apply them
    assert _json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["accent_color"] == "#279165"
    (tmp_path / "settings.json").write_text(
        _json.dumps({"font_size": 14, "accent_color": "#123abc", "theme": "dark", "sel_keys": "asdf", "bad": 1,
                     "show_reading": "yes"}), encoding="utf-8")
    import os

    os.utime(tmp_path / "settings.json", (1, 1))  # make the mtime certainly different
    assert f.refresh(force=True)
    assert (st.font_size, st.accent_color, st.theme, st.sel_keys) == (14, "#123abc", "dark", "asdf")
    assert st.show_reading is True  # bad format: use the defaults
    sty = st.ui()["candStyle"]
    assert sty["light"]["accent"] == "#123abc" and sty["theme"] == "dark"


def test_settings_change_resends_ui(engine):
    from monkime.pime.settings import Settings

    st = Settings()
    svc = MonkimeService(Session(engine, UserModel()), settings=st)
    svc.handle({"method": "onActivate", "isKeyboardOpen": True})
    r = type_keys(svc, "ji3")
    assert "candStyle" not in r.get("customizeUI", {})
    st.accent_color, st.version = "#000000", st.version + 1
    _, r = press(svc, char_ev("a"))
    assert r["customizeUI"]["candStyle"]["light"]["accent"] == "#000000" and r["setSelKeys"] == " "


def test_mode_button_sends_no_session_dependent_reply(svc):
    # when the language-bar button is clicked, PIME has no edit session: no showMessage / commitString allowed (the official DLL crashes)
    r = svc.handle({"method": "onCommand", "id": 1, "type": 0})
    assert "showMessage" not in r and "commitString" not in r and svc.english
    assert press(svc, char_ev("x"))[0] is False  # English mode does not compose
    svc.handle({"method": "onCommand", "id": 1, "type": 0})
    type_keys(svc, "ji3")
    r = svc.handle({"method": "onCommand", "id": 1, "type": 0})
    assert "commitString" not in r and not svc.english and svc.composing  # no switching while composing


def test_highlight_always_marks_current_segment_and_caret_follows(svc):
    r = type_keys(svc, "ji3")
    assert r["compositionHighlight"] == [0, 1]  # the character just typed is highlighted too
    r = type_keys(svc, "ru0 ")
    _, r = press(svc, ev(VK_LEFT))
    assert r["compositionCursor"] < len(r["compositionString"])
    _, r = press(svc, ev(VK_END))
    assert r["compositionCursor"] == len(r["compositionString"])


def test_mode_remembered_per_app(engine, tmp_path):
    from monkime.pime.modes import ModeMemory

    modes = ModeMemory(tmp_path / "app_modes.json")
    app = ["windowsterminal.exe"]

    def new():
        svc = MonkimeService(Session(engine, UserModel()), app_lookup=lambda: app[0], modes=modes)
        svc.handle({"method": "onActivate", "isKeyboardOpen": True})
        return svc

    svc = new()
    assert not svc.english
    svc.handle({"method": "onCommand", "id": 1, "type": 0})  # switch to English in the terminal
    assert svc.english
    assert ModeMemory(tmp_path / "app_modes.json").get("windowsterminal.exe") is True  # saved
    assert new().english  # next time in the terminal, start in English
    app[0] = "discord.exe"
    assert not new().english  # other programs are unaffected


def test_style_overrides_merge_into_defaults(tmp_path):
    import json as _json

    from monkime.pime.settings import Settings, SettingsFile

    st = Settings()
    f = SettingsFile(tmp_path / "settings.json", st)
    (tmp_path / "settings.json").write_text(
        _json.dumps({"style": {"radius": 8, "light": {"compBg": None}}}), encoding="utf-8")
    assert f.refresh(force=True)
    sty = st.ui()["candStyle"]
    assert sty["radius"] == 8 and sty["light"]["compBg"] is None
    assert sty["light"]["targetBg"] == "#279165" and sty["padX"] == 10  # others stay at defaults
    ref = _json.loads((tmp_path / "settings.reference.json").read_text(encoding="utf-8"))
    assert ref["style"]["radius"] == 8


def test_shift_arrows_select_range_from_anchor(svc):
    """Shift+←／→: the character before the insertion point is one end; the first press shrinks to that character, then extends left; the highlight covers the whole range (it can span several segments)."""
    type_keys(svc, "5k4ru8 2u042k7")  # 這家電的
    press(svc, ev(VK_LEFT))  # the insertion point is after "家電"
    _, r = press(svc, ev(VK_LEFT, down=(VK_SHIFT,)))
    assert r["compositionHighlight"] == [2, 3]  # only "電" is left
    for _ in range(2):
        _, r = press(svc, ev(VK_LEFT, down=(VK_SHIFT,)))
    assert r["compositionHighlight"] == [0, 3]  # 這家電 (not one word)
    assert r["compositionString"].endswith("的")
    _, r = press(svc, ev(VK_DOWN))
    assert r["showCandidates"] and "這家店" in r["candidateList"]


def test_mode_icon_follows_taskbar(engine, monkeypatch, tmp_path):
    import monkime.pime.service as service

    s = MonkimeService(Session(engine, UserModel()), icon_dir=str(tmp_path))
    assert s._mode_icon().endswith("chi.ico")
    s.english = True
    monkeypatch.setattr(service, "taskbar_is_light", lambda: True)
    assert s._mode_icon().endswith("eng-light.ico")
    monkeypatch.setattr(service, "taskbar_is_light", lambda: False)
    assert s._mode_icon().endswith("eng-dark.ico")


def test_mode_icon_shows_dot_when_update_ready(engine, monkeypatch, tmp_path):
    """A downloaded new version puts a dot on the 中/英 icon with the next reply (looked at once a second at most), says so in chi.txt
    for the other programs, and goes away when it is installed or skipped."""
    import monkime.pime.service as service

    monkeypatch.setattr(service, "taskbar_is_light", lambda: False)
    monkeypatch.setattr(service.sys, "platform", "win32")
    published = []
    monkeypatch.setattr(service.icons, "publish", lambda shipped, accent: published.append(Path(shipped).name))
    s = MonkimeService(Session(engine, UserModel()), icon_dir=str(tmp_path))
    ready = [""]
    s.update_ready = lambda: ready[0]

    def reply(method="onKeyUp"):
        r = s.handle({"method": method, "keyCode": 65})
        s._badge_checked = float("-inf")
        return r

    assert "changeButton" not in reply()
    ready[0] = "0.2.0"
    s._badge_checked = time.monotonic()
    assert s.handle({"method": "filterKeyUp", "keyCode": 65}).get("changeButton") is None  # not a second after the last look
    s._badge_checked = float("-inf")
    assert reply("filterKeyUp")["changeButton"][0]["icon"].endswith("chi-new.ico")
    assert published == ["chi-new.ico"]
    assert "changeButton" not in reply()  # only when it changes
    s.english = True
    assert s._mode_icon().endswith("eng-dark-new.ico")
    assert s.handle({"method": "onActivate", "isKeyboardOpen": True})["addButton"][0]["icon"].endswith("eng-dark-new.ico")
    ready[0] = ""
    s._badge_checked = float("-inf")
    assert reply()["changeButton"][0]["icon"].endswith("eng-dark.ico")
    assert published == ["chi-new.ico", "chi.ico"]


def test_mac_tells_once_that_a_new_version_is_ready(engine, monkeypatch):
    """Mac has no 中/英 icon for the dot: a note near the caret instead, once for all programs, after a key that commits
    (not in the middle of composing), looked at once a second at most."""
    import monkime.pime.server as server_mod

    server = Server(Shared(engine, UserModel(), None))
    ready = [""]
    monkeypatch.setattr(server, "update_ready", lambda: ready[0])
    with monkeypatch.context() as m:  # only while wiring: sys is the same module everywhere
        m.setattr(server_mod.sys, "platform", "darwin")
        a, b = server._new_service(), server._new_service()

    def commit(svc):
        type_keys(svc, "su3")
        svc._announce_checked = float("-inf")
        _, r = press(svc, ev(VK_RETURN))
        note = r.get("showMessage", {}).get("message", "")
        return note if "新版本" in note else None  # other messages (questions) may come too

    assert commit(a) is None
    ready[0] = "0.2.5"
    a._announce_checked = float("-inf")
    _, r = press(a, char_ev("s"))
    assert "showMessage" not in r  # composing: not now
    a._announce_checked = time.monotonic()
    _, r = press(a, ev(VK_ESCAPE))
    assert "showMessage" not in r  # not a second after the last look
    assert "0.2.5" in commit(a)
    assert commit(a) is None and commit(b) is None  # once, also for the other program
    ready[0] = "0.2.6"
    assert "0.2.6" in commit(b)


def test_windows_does_not_tell_with_a_note(engine, monkeypatch):
    import monkime.pime.server as server_mod

    server = Server(Shared(engine, UserModel(), None))
    monkeypatch.setattr(server, "update_ready", lambda: "0.2.5")
    with monkeypatch.context() as m:
        m.setattr(server_mod.sys, "platform", "win32")
        svc = server._new_service()
    type_keys(svc, "su3")
    _, r = press(svc, ev(VK_RETURN))
    assert "showMessage" not in r


def test_new_theme_color_reaches_the_icon_with_the_first_reply(engine, monkeypatch, tmp_path):
    """Also when the key goes to the program (English mode): not only once something is composed or Shift is pressed."""
    import monkime.pime.service as service

    monkeypatch.setattr(service.icons, "mode_icon", lambda shipped, accent: f"chi-{accent}.ico")
    s = MonkimeService(Session(engine, UserModel()), icon_dir=str(tmp_path))
    assert "changeButton" not in s.handle({"method": "onCompartmentChanged"})
    s.cfg.accent_color = "#db1f70"
    s.cfg.version += 1
    r = s.handle({"method": "filterKeyUp", "keyCode": VK_LEFT})
    assert not r["return"] and r["changeButton"] == [{"id": "windows-mode-icon", "icon": "chi-#db1f70.ico", "iconFollows": ""}]
    assert "changeButton" not in s.handle({"method": "filterKeyUp", "keyCode": VK_LEFT})  # once
    s.cfg.version += 1
    r = s.handle({"method": "onActivate"})
    assert "addButton" in r and "changeButton" not in r


def test_two_windows_composing_at_the_same_time(engine):
    """A composes, B types in another program, A goes on: what A commits counts for A's program."""
    user, front = UserModel(), ["a.exe"]
    a, b = (MonkimeService(Session(engine, user), app_lookup=lambda: front[0]) for _ in range(2))
    type_keys(a, "su3")
    front[0] = "b.exe"
    type_keys(b, "ji3")
    assert user.scope[0] == "b.exe"
    front[0] = "a.exe"
    type_keys(a, "cl3")
    assert user.scope[0] == "a.exe" and a.s.text == "你好"
    front[0] = "b.exe"
    type_keys(b, "a")
    front[0] = "a.exe"
    press(a, ev(VK_RETURN))
    assert [app for app, _ in user.uni.data["你好"]] == ["a.exe"]


# ---- An error never takes away what is being typed ----

def _press(svc, ch, vk=None):
    return svc.handle({"method": "onKeyDown", "charCode": ord(ch), "keyCode": vk or ord(ch.upper()), "repeatCount": 1, "scanCode": 0,
                       "isExtended": False, "keyStates": [0] * 256, "seqNum": 1})


def test_composition_survives_an_error(svc, monkeypatch):
    type_keys(svc, "su3")
    with monkeypatch.context() as m:
        m.setattr(svc.s, "type", lambda k: (setattr(svc.s, "keys", ""), 1 / 0))  # fails halfway
        r = _press(svc, "c")
    assert r["return"] and r["compositionString"] == "你" and svc.s.keys == "su3"
    type_keys(svc, "cl3")
    assert svc.s.text == "你好"


def test_keys_go_into_the_document_when_nothing_can_be_shown(svc, monkeypatch):
    type_keys(svc, "su3")
    with monkeypatch.context() as m:
        m.setattr(svc, "_update", lambda ret: 1 / 0)
        r = _press(svc, "c")
    assert r["commitString"] == "su3" and r["compositionString"] == "" and not svc.s.keys


def test_a_failing_reranker_is_turned_off():
    class Broken:
        top_k, margin = 5, None

        def rerank(self, context, results):
            raise RuntimeError

    e = Engine(Dictionary.load(), EnglishLexicon.load(), reranker=Broken())
    assert e.convert("su3cl3", context="")[0].text == "你好" and e.reranker is None


def test_no_completion_without_a_reading(engine):
    s = Session(engine, UserModel())
    assert s._keys_of("好") and s._keys_of("𠮷") is None


def test_an_error_while_filtering_keeps_the_composition(svc, monkeypatch):
    type_keys(svc, "su3")
    msg = {"method": "filterKeyDown", "charCode": ord("c"), "keyCode": ord("C"), "repeatCount": 1, "scanCode": 0,
           "isExtended": False, "keyStates": [0] * 256, "seqNum": 1}
    with monkeypatch.context() as m:
        m.setattr(svc, "filter_key_down", lambda ev: 1 / 0)
        assert svc.handle(msg)["return"]
    assert svc.s.keys == "su3"
    r = _press(svc, "c")
    assert r["compositionString"].startswith("你") and svc.s.keys == "su3c"


def test_text_committed_before_an_error_is_sent_once(svc, monkeypatch):
    type_keys(svc, "su3cl3")
    with monkeypatch.context() as m:
        m.setattr(svc, "_update", lambda ret: 1 / 0)
        r = _press(svc, "\r", VK_RETURN)
    assert r["commitString"] == "你好" and r["compositionString"] == "" and not svc.s.keys


def test_down_after_picking_moves_to_the_next_word(svc):
    """#10: Down, pick, Down again opens the next word's candidates (like other input methods)."""
    type_keys(svc, "5k4ru8 2u042k7")  # 這家電的
    press(svc, ev(VK_HOME))
    press(svc, ev(VK_RIGHT))  # after 這
    _, r = press(svc, ev(VK_DOWN))
    assert r["showCandidates"]
    press(svc, char_ev("1"))
    _, r = press(svc, ev(VK_DOWN))
    assert r["showCandidates"] and r["candidateList"][0].split("（")[0] == "家電"



def _column(r, c):
    """Column c of the table shown in reply r (cells are row by row)."""
    cols = r["customizeUI"]["candPerRow"]
    return [x for x in r["candidateList"][c::cols] if x]


def test_right_expands_the_candidate_list_into_columns(svc):
    """#4: → in the candidate list shows columns of 9 side by side: page n of the list is column n. The selection keys label (and
    pick in) the highlighted column; ↑↓ move in it, ←→ between columns, ← in the first column goes back to one column."""
    type_keys(svc, "g4")  # ㄕˋ: many candidates
    _, r = press(svc, ev(VK_DOWN))
    first = r["candidateList"]
    assert len(first) == 9 and r["customizeUI"]["candPerRow"] == 1
    press(svc, ev(VK_NEXT))
    press(svc, ev(VK_PRIOR))  # PageDown / PageUp page through
    _, r = press(svc, ev(VK_RIGHT))
    cols = r["customizeUI"]["candPerRow"]
    assert cols > 1 and len(r["candidateList"]) == 9 * cols  # every cell is shown (PIME shows as many as there are labels)
    assert _column(r, 0) == first and r["candidateCursor"] == 0
    assert r["setSelKeys"][::cols] == "123456789" and r["setSelKeys"].count(" ") == 9 * cols - 9
    press(svc, ev(VK_DOWN))
    _, r = press(svc, ev(VK_RIGHT))  # second column, second row
    assert r["candidateCursor"] == cols + 1 and r["setSelKeys"][1::cols] == "123456789"
    want = _column(r, 1)[2]
    _, r = press(svc, char_ev("3"))  # the third one of this column
    assert r["compositionString"] == want.split("（")[0]


def test_left_in_the_first_column_goes_back_to_one_column(svc):
    type_keys(svc, "g4")
    press(svc, ev(VK_DOWN))
    press(svc, ev(VK_RIGHT))
    press(svc, ev(VK_RIGHT))  # second column = the second page
    _, r = press(svc, ev(VK_LEFT))
    assert r["candidateCursor"] == 0 and r["customizeUI"]["candPerRow"] > 1
    _, r = press(svc, ev(VK_LEFT))
    assert r["customizeUI"]["candPerRow"] == 1 and len(r["candidateList"]) == 9 and r["setSelKeys"] == "123456789"


def test_the_table_keeps_the_highlight_of_the_page(svc):
    type_keys(svc, "g4")
    press(svc, ev(VK_DOWN))
    press(svc, ev(VK_NEXT))  # page 2
    _, r = press(svc, ev(VK_DOWN))  # its second item
    want = r["candidateList"][r["candidateCursor"]]
    _, r = press(svc, ev(VK_RIGHT))
    assert r["candidateList"][r["candidateCursor"]] == want


def test_corrected_candidates_are_shaded(svc):
    """typo_mark "shade" (default): corrected candidates are sent as shaded (the DLL draws them on a faint background) and keep
    their plain text, so the list stays narrow; in the expanded table the flags follow the cells."""
    type_keys(svc, "5k4ru8")  # 這家: many corrections
    _, r = press(svc, ev(VK_DOWN))
    items, shade = r["candidateList"], r["candidateShaded"]
    assert len(shade) == len(items) and any(shade) and not all(shade)
    assert not any("（" in x for x in items)
    _, r = press(svc, ev(VK_RIGHT))
    cols = r["customizeUI"]["candPerRow"]
    assert len(r["candidateShaded"]) == len(r["candidateList"]) and r["candidateShaded"][::cols][: len(shade)] == shade


def test_typo_mark_plus(svc):
    svc.cfg.typo_mark = "plus"
    type_keys(svc, "5k4ru8")
    _, r = press(svc, ev(VK_DOWN))
    assert r["candidateShaded"] == [] and any(x.endswith("⁺") for x in r["candidateList"])


def test_alt_hold_pick_expands_like_the_list(svc):
    """#4: while Alt is held, → expands the list into columns and moves between them, as in the candidate list; release picks."""
    type_keys(svc, "g4")
    press(svc, ev(VK_MENU, down=(VK_MENU,)))
    _, r = press(svc, ev(VK_RIGHT, down=(VK_MENU,)))
    cols = r["customizeUI"]["candPerRow"]
    assert cols > 1 and r["candidateCursor"] == 0
    _, r = press(svc, ev(VK_RIGHT, down=(VK_MENU,)))  # the second column
    assert r["candidateCursor"] == 1 and r["setSelKeys"][1::cols] == "123456789"
    _, r = press(svc, ev(VK_DOWN, down=(VK_MENU,)))
    want = r["candidateList"][r["candidateCursor"]]
    _, r = press(svc, ev(VK_MENU), up=True)  # released: picked
    assert r["compositionString"] == want.split("⁺")[0] and r.get("customizeUI", {}).get("candPerRow", 1) == 1


def test_alt_hold_pick_left_collapses(svc):
    type_keys(svc, "g4")
    press(svc, ev(VK_MENU, down=(VK_MENU,)))
    press(svc, ev(VK_RIGHT, down=(VK_MENU,)))
    _, r = press(svc, ev(VK_LEFT, down=(VK_MENU,)))  # in the first column: back to one column
    assert r["customizeUI"]["candPerRow"] == 1 and len(r["candidateList"]) == 9


def _type_english(svc, text, before):
    """English mode: each key goes to the program unless taken; returns what the document holds after it (before + output)."""
    doc = before
    for ch in text:
        e = {**char_ev(ch), "textBefore": doc, "textAfter": ""}
        eaten, r = press(svc, e)
        doc += r.get("commitString", "") if eaten else ch
    return doc


@pytest.mark.parametrize("mode, before, typed, want", [
    ("always", "我們", "meeting", "我們 meeting"),  # the first letter after Chinese gets the space, the rest pass through
    ("keep", "我們", "meeting", "我們meeting"),  # spaces only as typed
    ("never", "我們", "meeting", "我們meeting"),
    ("always", "我們 ", "meeting", "我們 meeting"),  # already spaced
    ("always", "等", "10", "等10"),  # numbers get none (10分鐘)
    ("always", "hello ", "world", "hello world"),  # not after Chinese
])
def test_english_mode_space_after_chinese(svc, mode, before, typed, want):
    """Chinese-English spacing looks at the text before the caret in English mode too, like the Chinese mode's lead space."""
    svc.english = True
    svc.s.user.spacing_mode = mode
    assert _type_english(svc, typed, before) == want


def test_english_mode_space_follows_the_learned_habit(svc):
    """auto: a space only once the habit of spacing Chinese and English is clear."""
    svc.english = True
    svc.s.user.spacing_mode = "auto"
    assert _type_english(svc, "ok", "好") == "好ok"
    svc.s.user._add(svc.s.user.spacing, "spaced", 20.0)
    assert _type_english(svc, "ok", "好") == "好 ok"


def test_a_malformed_line_gets_an_error_reply(engine):
    server = Server(Shared(engine, UserModel(), None))
    for text in ("[]", "{", "1"):
        client, reply = server.handle_line("c|" + text).split("|", 2)[1:]
        assert client == "c" and json.loads(reply)["success"] is False
