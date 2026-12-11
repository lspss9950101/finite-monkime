"""PIME 後端：用假的按鍵事件走 service 與 server 協定（不需要安裝 PIME）。"""

import json

import pytest

from monkime import Dictionary, Engine, EnglishLexicon
from monkime.learning import UserModel
from monkime.store import UserStore
from monkime.pime.keys import (
    VK_BACK,
    VK_CONTROL,
    VK_DOWN,
    VK_END,
    VK_ESCAPE,
    VK_LEFT,
    VK_MENU,
    VK_RETURN,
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
    """照 PIME 的順序：filter 為真才呼叫 on；回傳 (是否吃掉, 回覆)。"""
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
    second = r["candidateList"][1].split("（")[0]  # 校正過的候選附讀音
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
    assert press(svc, char_ev("a"))[0] is False  # 英數模式：交給程式
    press(svc, ev(VK_SHIFT, down=(VK_SHIFT,)))
    press(svc, ev(VK_SHIFT), up=True)
    assert press(svc, char_ev("a"))[0] is True


def test_shift_with_letter_is_not_tap(svc):
    press(svc, ev(VK_SHIFT, down=(VK_SHIFT,)))
    press(svc, char_ev("Y"))
    assert press(svc, ev(VK_SHIFT), up=True)[0] is False
    assert not svc.english


def test_caps_lock_passes_through(svc):
    assert press(svc, ev(0x41, "A", toggled=(0x14,)))[0] is False


def test_punctuation_goes_into_composition(svc):
    type_keys(svc, "ji3")
    _, r = press(svc, ev(0xDB, "["))
    assert r["compositionString"].endswith("「")


def test_shift_symbols_are_ascii_like_uppercase(svc):
    type_keys(svc, "ji3")
    _, r = press(svc, ev(0xDE, '"', down=(VK_SHIFT,)))  # Shift+' 是引號，不是分號
    assert r["compositionString"].endswith('"')
    _, r = press(svc, ev(VK_OEM_COMMA, "<", down=(VK_SHIFT,)))
    assert r["compositionString"].endswith("<")
    press(svc, ev(VK_ESCAPE))
    assert press(svc, ev(0x31, "!", down=(VK_SHIFT,)))[0] is False  # 沒在組字：交給程式


def test_alt_hold_pick(svc):
    type_keys(svc, "ji3ap")
    before = svc.s.text
    eaten, r = press(svc, ev(VK_MENU, down=(VK_MENU,)))
    assert eaten and r["showCandidates"]
    second = r["candidateList"][1].split("（")[0]  # 校正過的候選附讀音
    _, r = press(svc, ev(VK_DOWN, down=(VK_MENU,)))
    assert r["candidateCursor"] == 1
    eaten, r = press(svc, ev(VK_MENU), up=True)  # 放開：確定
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
    _, r = press(svc, char_ev("u"))  # 沒收到 Alt 放開，Alt 也已經沒按著
    assert not svc.s.picking and svc.s.keys.endswith("u")


def test_ctrl_backspace_undo_after_commit(svc):
    type_keys(svc, "ji3ap")
    press(svc, ev(VK_RETURN))
    eaten, r = press(svc, ev(VK_BACK, down=(VK_CONTROL,)))
    assert eaten and "撤銷" in r["showMessage"]["message"]
    assert press(svc, ev(VK_BACK, down=(VK_CONTROL,)))[0] is False  # 只能撤銷一次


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
    # 送出後要存檔；close 時強制存
    server.handle_line(cid + "|" + json.dumps({"method": "close", "seqNum": 100}))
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
    assert r["candidateList"] == ["meeting"]  # 只顯示目前分段，不會越打越長
    _, r = press(svc, ev(VK_LEFT))
    assert r["candidateList"] == ["ㄉㄜ˙"]


def test_reading_and_candidates_share_window(svc):
    type_keys(svc, "ji3ap")
    _, r = press(svc, ev(VK_DOWN))  # 改成選字：換選字鍵、反白
    assert r["setSelKeys"] == "123456789" and r["customizeUI"]["candUseCursor"] is True
    assert len(r["candidateList"]) >= 2
    _, r = press(svc, ev(VK_ESCAPE))  # 回到原始輸入
    assert r["candidateList"] == ["ㄨㄛˇ ㄇㄣ"] and r["setSelKeys"] == " "
    _, r = press(svc, ev(VK_LEFT))  # 內容沒變：不重送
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
    assert h._handle(0xA4, D) and h._handle(0xA4, D)  # 按下、自動重複都吃掉
    assert not h._handle(0x31, althook.WM_KEYDOWN)  # 按住時的數字照常送出
    assert h._handle(0xA4, U)
    assert sent == [(althook.VK_F24, False), (althook.VK_F24, True)]
    composing[0] = False
    assert not h._handle(0xA4, D) and not h._handle(0xA4, U)  # 沒在組字：Alt 照常
    composing[0] = True
    sent.clear()
    h._handle(0xA4, D)
    assert not h._handle(althook.VK_TAB, althook.WM_KEYDOWN)  # Alt+Tab：放開攔截並補送 Alt
    assert sent == [(althook.VK_F24, False), (althook.VK_F24, True), (althook.VK_MENU, False)]
    assert not h._handle(0xA4, U)


def test_ctrl_punctuation(svc):
    comma = ev(0xBC, down=(VK_CONTROL,))
    eaten, r = press(svc, comma)  # 沒在組字也收：開始組字
    assert eaten and r["compositionString"] == "，"
    type_keys(svc, "ji3")
    eaten, r = press(svc, ev(0xDB, down=(VK_CONTROL, VK_SHIFT)))
    assert eaten and r["compositionString"].endswith("『")
    eaten, r = press(svc, ev(0x31, down=(VK_CONTROL, VK_SHIFT)))
    assert r["compositionString"].endswith("！")
    assert press(svc, ev(0x43, down=(VK_CONTROL,)))[0] is False  # Ctrl+C 照常交給程式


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
    assert r["compositionHighlight"] == [0, 2]  # 一般打字也標目前分段
    _, r = press(svc, ev(VK_DOWN))
    assert r["compositionHighlight"] == [0, 2]  # 「我們」整段在選字
    press(svc, ev(VK_ESCAPE))
    r = type_keys(svc, "ru8")  # 我們家
    _, r = press(svc, ev(VK_LEFT))  # 移到前一段
    start, end = r["compositionHighlight"]
    assert 0 <= start < end <= len(r["compositionString"]) and end < len(r["compositionString"])


def test_settings_file_applies_and_validates(tmp_path):
    import json as _json

    from monkime.pime.settings import Settings, SettingsFile

    st = Settings()
    f = SettingsFile(tmp_path / "settings.json", st)
    assert f.refresh(force=True)  # 沒有檔案：寫入預設值並套用
    assert _json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["accent_color"] == "#279165"
    (tmp_path / "settings.json").write_text(
        _json.dumps({"font_size": 14, "accent_color": "#123abc", "theme": "dark", "sel_keys": "asdf", "bad": 1,
                     "show_reading": "yes"}), encoding="utf-8")
    import os

    os.utime(tmp_path / "settings.json", (1, 1))  # 讓 mtime 一定不同
    assert f.refresh(force=True)
    assert (st.font_size, st.accent_color, st.theme, st.sel_keys) == (14, "#123abc", "dark", "asdf")
    assert st.show_reading is True  # 格式不對：用預設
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
    # 點語言列按鈕時 PIME 沒有編輯工作階段：不能有 showMessage / commitString（官方 DLL 會當掉）
    r = svc.handle({"method": "onCommand", "id": 1, "type": 0})
    assert "showMessage" not in r and "commitString" not in r and svc.english
    assert press(svc, char_ev("x"))[0] is False  # 英數模式不組字
    svc.handle({"method": "onCommand", "id": 1, "type": 0})
    type_keys(svc, "ji3")
    r = svc.handle({"method": "onCommand", "id": 1, "type": 0})
    assert "commitString" not in r and not svc.english and svc.composing  # 組字中不切換


def test_highlight_always_marks_current_segment_and_caret_follows(svc):
    r = type_keys(svc, "ji3")
    assert r["compositionHighlight"] == [0, 1]  # 剛打的字也標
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
    svc.handle({"method": "onCommand", "id": 1, "type": 0})  # 在終端機切到英數
    assert svc.english
    assert ModeMemory(tmp_path / "app_modes.json").get("windowsterminal.exe") is True  # 有存檔
    assert new().english  # 下次在終端機從英數開始
    app[0] = "discord.exe"
    assert not new().english  # 別的程式不受影響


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
    assert sty["light"]["targetBg"] == "#279165" and sty["padX"] == 10  # 其他維持預設
    ref = _json.loads((tmp_path / "settings.reference.json").read_text(encoding="utf-8"))
    assert ref["style"]["radius"] == 8


def test_agent_tab_has_its_own_mode(engine, tmp_path):
    from monkime.pime import winctx
    from monkime.pime.modes import ModeMemory

    assert winctx.context_of("windowsterminal.exe", "◐ DESIGN.md 閱讀") == "windowsterminal.exe:agent"
    assert winctx.context_of("windowsterminal.exe", "✳ Claude Code") == "windowsterminal.exe:agent"
    assert winctx.context_of("windowsterminal.exe", "PowerShell") == "windowsterminal.exe"
    assert winctx.context_of("discord.exe", "✳ claude") == "discord.exe"  # 不是終端機：不看標題
    ctx = ["windowsterminal.exe"]
    svc = MonkimeService(Session(engine, UserModel()), app_lookup=lambda: ctx[0], modes=ModeMemory(tmp_path / "m.json"))
    svc.handle({"method": "onActivate"})
    press(svc, ev(VK_SHIFT, down=(VK_SHIFT,)))
    press(svc, ev(VK_SHIFT), up=True)  # shell 分頁切到英數
    assert svc.english
    ctx[0] = "windowsterminal.exe:agent"  # 同一個視窗切到 agent 分頁：沒有 onActivate
    eaten, _ = press(svc, char_ev("j"))
    assert not svc.english and eaten  # agent 分頁沒記過：預設中文，這個鍵就打注音
    press(svc, ev(VK_ESCAPE))
    ctx[0] = "windowsterminal.exe"
    press(svc, char_ev("j"))
    assert svc.english  # 回到 shell 分頁：英數


def test_agent_tab_uses_process_tree():
    from monkime.pime import winctx as w

    wt = (1, 0, "windowsterminal.exe")
    two = [wt, (2, 1, "openconsole.exe"), (3, 1, "powershell.exe"), (4, 3, "claude.exe"), (5, 1, "pwsh.exe")]
    assert w.agent_tabs(two, 1) == (2, 1, 0)
    # 兩個分頁、只有一個有 agent：看標題
    assert w.context_of("windowsterminal.exe", "◐ 修 bug", *w.agent_tabs(two, 1)) == "windowsterminal.exe:agent"
    assert w.context_of("windowsterminal.exe", "PowerShell", *w.agent_tabs(two, 1)) == "windowsterminal.exe"
    # 沒有 agent 行程：標題再像也不算（資料夾叫 claude-notes）
    none = [wt, (3, 1, "powershell.exe")]
    assert w.context_of("windowsterminal.exe", "claude-notes", *w.agent_tabs(none, 1)) == "windowsterminal.exe"
    # 只有一個分頁而且在跑 agent：不看標題（agent 關掉改標題也認得）
    one = [wt, (3, 1, "powershell.exe"), (4, 3, "claude.exe")]
    assert w.context_of("windowsterminal.exe", "PowerShell", *w.agent_tabs(one, 1)) == "windowsterminal.exe:agent"
    # node 只是「可能」：單一分頁跑開發伺服器不算，標題像才算
    dev = [wt, (3, 1, "powershell.exe"), (6, 3, "node.exe")]
    assert w.context_of("windowsterminal.exe", "npm run dev", *w.agent_tabs(dev, 1)) == "windowsterminal.exe"
    assert w.context_of("windowsterminal.exe", "✳ Claude Code", *w.agent_tabs(dev, 1)) == "windowsterminal.exe:agent"


def test_agent_over_ssh_or_wsl_uses_title():
    from monkime.pime import winctx as w

    for remote in ("ssh.exe", "wsl.exe"):
        procs = [(1, 0, "windowsterminal.exe"), (3, 1, "powershell.exe"), (4, 3, remote), (5, 1, "pwsh.exe")]
        assert w.context_of("windowsterminal.exe", "✳ Claude Code", *w.agent_tabs(procs, 1)) == "windowsterminal.exe:agent"
        assert w.context_of("windowsterminal.exe", "user@host: ~", *w.agent_tabs(procs, 1)) == "windowsterminal.exe"
