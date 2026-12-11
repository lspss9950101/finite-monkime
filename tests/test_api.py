"""本機 API：設定、中英模式、詞、資料（匯出入、備份還原、重設）、MCP 權限、透過 named pipe 的來回。"""

from __future__ import annotations

import json
import sys

import pytest

from monkime import Dictionary, Engine, EnglishLexicon
from monkime.learning import UserModel
from monkime.pime.api import Api
from monkime.pime.modes import ModeMemory
from monkime.pime.server import Server, Shared
from monkime.pime.settings import Settings, SettingsFile
from monkime.store import UserStore


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine(Dictionary.load(), EnglishLexicon.load())


@pytest.fixture
def api(engine, tmp_path) -> Api:
    user = UserModel()
    user.set_scope("code.exe", "")
    user._add(user.uni, "我們", 3.0)
    shared = Shared(engine, user, UserStore(tmp_path / "user_model.sqlite"))
    shared.store.save(user)
    settings = Settings()
    server = Server(shared, settings=settings)
    server.settings_file = SettingsFile(tmp_path / "settings.json", settings)
    server.settings_file.refresh(force=True)
    server.modes = ModeMemory(tmp_path / "app_modes.json")
    return Api(server, tmp_path)


def call(api: Api, method: str, origin: str = "local", **params):
    return api.dispatch({"method": method, "params": params, "origin": origin})


def ok(api: Api, method: str, **params):
    resp = call(api, method, **params)
    assert resp["ok"], resp
    return resp["result"]


def test_unknown_method_and_bad_params(api):
    assert not call(api, "nope")["ok"]
    assert "參數錯誤" in call(api, "ping", x=1)["error"]


def test_settings_set_writes_file_and_applies(api, tmp_path):
    res = ok(api, "settings.set", values={"font_size": 14, "accent_color": "#123456"})
    assert res["values"]["font_size"] == 14
    assert api.settings.font_size == 14 and api.settings.accent_color == "#123456"
    data = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert data["font_size"] == 14
    ok(api, "settings.set", values={"font_size": None})  # null：回到預設
    assert api.settings.font_size == Settings().font_size
    assert not call(api, "settings.set", values={"font_size": 999})["ok"]
    assert not call(api, "settings.set", values={"nope": 1})["ok"]


def test_modes(api):
    assert ok(api, "modes.set", app="WindowsTerminal.exe", mode="en") == {"WindowsTerminal.exe": "en"}
    assert api.server.modes.get("WindowsTerminal.exe") is True
    assert ok(api, "modes.set", app="WindowsTerminal.exe", mode=None) == {}
    assert not call(api, "modes.set", app="x.exe", mode="fr")["ok"]


def test_words_add_list_forget(api):
    res = ok(api, "words.add", word="猴子輸入")  # 讀音從詞庫反查
    assert res["added"] and len(res["reading"]) == 4
    listed = ok(api, "words.list")
    assert any(w["word"] == "猴子輸入" and not w["auto"] for w in listed["user_words"])
    assert listed["frequent"][0]["word"] == "我們"
    assert api.shared.dirty
    assert ok(api, "words.forget", word="猴子輸入")["existed"]
    assert not ok(api, "words.list", query="猴子")["user_words"]
    assert not call(api, "words.add", word="猴子", reading=["ㄏㄡˊ"])["ok"]  # 長度不合


def test_export_import_restore_reset(api, tmp_path):
    user = api.shared.user
    out = tmp_path / "export.json"
    ok(api, "data.export", path=str(out))
    v0 = user.version

    assert ok(api, "data.reset", confirm="reset")["backup"].startswith("pre-reset-")
    assert not user.uni.data and user.version > v0  # 同一個物件、內容清空
    assert not call(api, "data.reset")["ok"]  # 沒帶 confirm

    ok(api, "data.import", path=str(out))
    assert user.uni.data["我們"]
    assert UserStore(tmp_path / "user_model.sqlite").load().uni.data["我們"]  # 也寫進資料庫

    backups = ok(api, "data.backups")
    reset_backup = next(b["name"] for b in backups if b["name"].startswith("pre-reset-"))
    ok(api, "data.restore", name=reset_backup)  # 重設前的那份
    assert user.uni.data["我們"]
    assert not call(api, "data.restore", name="../user_model.sqlite")["ok"]


def test_mcp_permissions(api):
    assert "沒有開啟" in call(api, "ping", origin="mcp")["error"]
    ok(api, "settings.set", values={"mcp_enabled": True})
    assert call(api, "ping", origin="mcp")["ok"]
    assert call(api, "words.add", origin="mcp", word="猴子輸入")["ok"]
    assert "mcp_read" in call(api, "words.list", origin="mcp")["error"]
    assert not call(api, "data.reset", origin="mcp", confirm="reset")["ok"]
    assert not call(api, "settings.set", origin="mcp", values={"mcp_read": True})["ok"]
    ok(api, "settings.set", values={"mcp_read": True})
    assert call(api, "words.list", origin="mcp")["ok"]


def test_diag(api):
    res = ok(api, "diag")
    assert res["version"] and res["user_model"]["keys"] >= 1


@pytest.mark.skipif(sys.platform != "win32", reason="named pipe 只在 Windows")
def test_over_named_pipe(api):
    from monkime import pipe

    name = pipe.pipe_name() + "-pytest"
    srv = pipe.PipeServer(api.dispatch, name)
    srv.start()
    try:
        with pipe.Client(name) as c:
            assert c.call("ping")["version"]
            assert c.call("words.add", word="猴子輸入")["added"]
            with pytest.raises(RuntimeError, match="沒有這個方法"):
                c.call("nope")
        with pipe.Client(name, origin="mcp") as c:
            with pytest.raises(RuntimeError, match="沒有開啟"):
                c.call("ping")
    finally:
        srv.stop()
