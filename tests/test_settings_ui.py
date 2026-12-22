"""Settings window: reads and writes the file directly when the backend is not running; the data JsApi gives the page and tutorial progress; the page can be assembled."""

from __future__ import annotations

import json

import pytest

from monkime.pime import settings_ui as ui
from monkime.pime.settings import Settings, default_style


@pytest.fixture
def offline(tmp_path, monkeypatch):
    def not_running(*a, **kw):
        raise ui.pipe.BackendNotRunning("輸入法還沒啟動")

    monkeypatch.setattr(ui.pipe, "call", not_running)
    return ui.Backend(tmp_path / "settings.json", tmp_path / "app_modes.json")


@pytest.fixture
def js(offline, tmp_path):
    return ui.JsApi(offline, tmp_path / "tutorial.json")


def test_offline_backend_reads_and_writes_files(offline, tmp_path):
    assert not offline.online
    values, defaults = offline.get_settings()
    assert values == defaults
    offline.set_settings({"font_size": 16, "style": {"radius": 8}})
    data = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert data == {"font_size": 16, "style": {"radius": 8}}
    assert offline.get_settings()[0]["font_size"] == 16
    with pytest.raises(RuntimeError):
        offline.set_settings({"font_size": 999})
    offline.set_mode("code.exe", "en")
    assert offline.get_modes() == {"code.exe": "en"}
    offline.set_mode("code.exe", None)
    assert offline.get_modes() == {}
    with pytest.raises(RuntimeError, match="還沒啟動"):
        offline.call("data.backups")


def test_state_and_preview_style(js):
    st = js.state()
    assert not st["online"] and st["values"]["accent_color"] == Settings().accent_color
    style = js.preview_style({**st["values"], "accent_color": "#123456", "style": {"radius": 9}})
    assert style["radius"] == 9
    assert style["light"]["hilite"] != default_style(Settings().accent_color)["light"]["hilite"]
    assert js.preview_style({"accent_color": "bad"})["light"]["accent"] == Settings().accent_color


def test_set_settings_errors_are_returned(js):
    assert js.set_settings({"font_size": 14}) == {"ok": True, "online": False}
    assert "error" in js.set_settings({"font_size": 999})


def test_call_is_limited_and_reports_offline(js):
    assert "不允許" in js.call("settings.set", {"values": {}})["error"]
    assert "還沒啟動" in js.call("data.backups")["error"]


def test_every_method_the_page_calls_is_allowed(js):
    import re
    from pathlib import Path

    ui_dir = Path(ui.__file__).parent / "ui"
    methods = {m for f in ui_dir.glob("*.js") for m in re.findall(r'api\.call\("([\w.]+)"', f.read_text(encoding="utf-8"))}
    assert "update.status" in methods
    assert [m for m in sorted(methods) if "不允許" in js.call(m).get("error", "")] == []


def test_tutorial_progress(js, tmp_path):
    path = tmp_path / "tutorial.json"
    path.write_text('{"first": {"stars": 2, "time": 12.3, "at": "2026-01-01 00:00"}}', encoding="utf-8")  # an earlier version's
    assert js.progress() == {"first": True}
    assert js.save_progress("tone") == {"first": True, "tone": True} == json.loads(path.read_text(encoding="utf-8"))
    assert js.reset_progress() == {} and js.progress() == {}


def test_html_inlines_assets():
    html = ui.build_html("教學")
    assert '<link rel="stylesheet"' not in html and 'src="settings.js"' not in html
    assert "window.START_PAGE" in html and "LESSONS" in html and "--accent" in html


def test_keymap_info_and_check(js):
    info = js.keymap_info()
    assert {a["id"] for a in info["actions"]} >= {"commit", "toggle_raw", "pick_hold", "toggle_english"}
    assert "Shift" in info["taps"]
    assert js.check_keys({}) == []
    assert js.check_keys({"toggle_raw": ["Enter"]})  # conflicts with commit
    assert js.set_settings({"keys": {"toggle_raw": ["Ctrl+R"]}}) == {"ok": True, "online": False}


def test_waits_for_the_input_method_to_start(monkeypatch):
    from monkime.pime import settings_ui

    calls = []

    def call(method, **params):
        calls.append(method)
        if len(calls) < 3:
            raise settings_ui.pipe.BackendNotRunning("loading")
        return {}

    monkeypatch.setattr(settings_ui.pipe, "call", call)
    monkeypatch.setattr(settings_ui.time, "sleep", lambda s: None)
    assert settings_ui.wait_for_backend(5) and calls == ["ping"] * 3
    calls.clear()
    assert not settings_ui.wait_for_backend(0)


def test_mcp_commands(js):
    cmds = dict(js.mcp_commands())
    assert list(cmds) == ["Claude Code", "Codex", "Gemini CLI"]
    for cmd in cmds.values():
        assert cmd.endswith("-m monkime.mcp") and '"--"' in cmd  # a bare -- is lost in npm's .ps1 files
    assert cmds["Codex"].index('"--"') < cmds["Codex"].index("python")  # everything after -- is the program
    assert cmds["Gemini CLI"].index("python") < cmds["Gemini CLI"].index('"--"')  # the program is a positional argument, -- only its arguments


def test_window_reopens_itself_after_the_input_method_restarts(tmp_path, monkeypatch):
    """The backend no longer trusts a window opened before it restarted: the window closes and asks for a new one at the same page."""
    def call(method, **params):
        if method == "ping":
            return {"version": "0.2.3-alpha", "pid": 1}
        raise RuntimeError(f"只有從輸入法開啟的設定視窗能用 {method}（設定視窗請關掉再開一次）")

    monkeypatch.setattr(ui.pipe, "call", call)
    closed = []

    class Window:
        def destroy(self):
            closed.append(True)

    api = ui.JsApi(ui.Backend(tmp_path / "settings.json", tmp_path / "app_modes.json"), tmp_path / "tutorial.json")
    api._window = Window()
    api.page("about")
    assert api.alive() is False
    assert api.reopen_page == "about"
    assert "正在重新開啟" in api.call("update.status")["error"]
    for _ in range(50):
        if closed:
            break
        import time
        time.sleep(0.01)
    assert closed == [True]  # closed once, however many calls noticed it


def test_debug_window_does_not_reopen(tmp_path, monkeypatch):
    monkeypatch.setattr(ui.pipe, "call", lambda method, **p: {"version": "x", "pid": 1} if method == "ping" else (_ for _ in ()).throw(RuntimeError(ui.RESTARTED)))
    api = ui.JsApi(ui.Backend(tmp_path / "settings.json", tmp_path / "app_modes.json"), tmp_path / "tutorial.json", reopen=False)
    api._window = object()
    assert api.alive() is True and api.reopen_page is None


def test_the_process_ends_although_the_closed_page_never_answers(tmp_path):
    """pywebview leaves a thread waiting for a page that is gone; one that still saves something is waited for."""
    import subprocess
    import sys

    saved = tmp_path / "saved"
    code = f"""
import threading, time
from pathlib import Path
from monkime.pime.settings_ui import leave
threading.Thread(target=threading.Event().wait).start()
threading.Thread(target=lambda: (time.sleep(0.3), Path({str(saved)!r}).write_text("x"))).start()
leave(1.0)
"""
    r = subprocess.run([sys.executable, "-c", code], timeout=30, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert saved.exists()
