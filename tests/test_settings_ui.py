"""設定視窗：後端沒在跑時直接讀寫檔案；改設定會延遲合併後存；預覽畫得出來。"""

from __future__ import annotations

import json

import pytest

from monkime.pime import settings_ui as ui
from monkime.pime.settings import Settings, default_style

tk = pytest.importorskip("tkinter")


@pytest.fixture
def offline(tmp_path, monkeypatch):
    def not_running(*a, **kw):
        raise ui.pipe.BackendNotRunning("輸入法還沒啟動")

    monkeypatch.setattr(ui.pipe, "call", not_running)
    return ui.Backend(tmp_path / "settings.json", tmp_path / "app_modes.json")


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


@pytest.fixture
def app(offline):
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("沒有顯示環境")
    root.withdraw()
    a = ui.SettingsApp(root, offline)
    yield a
    root.destroy()


def test_app_saves_changes(app, tmp_path):
    app.set_value("accent_color", "#123456")
    app.set_style(("light", "compBg"), None)
    app.set_style(("radius",), 9)
    assert app.style()["light"]["hilite"] != default_style(Settings().accent_color)["light"]["hilite"]
    app.flush()
    data = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert data["accent_color"] == "#123456"
    assert data["style"] == {"light": {"compBg": None}, "radius": 9}
    app.set_value("style", None)  # 恢復預設：拿掉整個 style
    app.flush()
    assert "style" not in json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))


def test_all_pages_build(app):
    for name in app.pages:
        app.goto(name)
        app.root.update_idletasks()
    assert app.previews and all(cv.find_all() for cv, _ in app.previews)
