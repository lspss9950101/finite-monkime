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


# ---- 專案用詞與 MCP 橋接 ----

def test_terms_add_sync_remove(api):
    u = api.shared.user
    u.add_word("猴子", ("ㄏㄡˊ", "ㄗ˙"))  # 使用者本來就有的詞
    r = ok(api, "terms.add", project="P", terms=[{"word": "組字區"}, "猴子", {"word": "PR審查"}, {"word": "好"}])
    assert r["added"] == ["組字區"] and r["exists"] == ["猴子"] and len(r["errors"]) == 2
    assert u.has_word("組字區")
    assert ok(api, "terms.projects") == {"P": ["猴子", "組字區"]}
    # sync：檔案拿掉「組字區」→ 移除（因專案才加的）；「猴子」是使用者本來的詞，拿掉來源但詞留著
    r = ok(api, "terms.sync", project="P", terms=[{"word": "候選視窗"}])
    assert r["removed"] == ["猴子", "組字區"] and r["added"] == ["候選視窗"]
    assert not u.has_word("組字區") and u.has_word("猴子")
    # 兩個專案都有的詞：拿掉一個專案時保留
    ok(api, "terms.add", project="Q", terms=["候選視窗"])
    ok(api, "terms.remove_project", project="P")
    assert u.has_word("候選視窗")
    ok(api, "terms.remove_project", project="Q")
    assert not u.has_word("候選視窗")


def test_terms_saved(api, tmp_path):
    ok(api, "terms.add", project="P", terms=["組字區"])
    api.shared.maybe_save(force=True)
    m = UserStore(tmp_path / "user_model.sqlite").load()
    assert m.term_sources == {"組字區": {"P"}} and m.term_owned == {"組字區"}


def bridge_for(api, project):
    from monkime.mcp import Bridge

    def via_api(method, **params):
        resp = api.dispatch({"method": method, "params": params, "origin": "mcp"})
        if not resp["ok"]:
            raise RuntimeError(resp["error"])
        return resp["result"]

    return Bridge(project, call=via_api)


def rpc(bridge, method, mid=1, **params):
    return bridge.handle({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})


def test_mcp_bridge(api, tmp_path):
    from monkime.mcp import TERMS_FILE, read_terms

    proj = tmp_path / "proj"
    proj.mkdir()
    b = bridge_for(api, proj)
    init = rpc(b, "initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "t"})
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert b.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert {t["name"] for t in rpc(b, "tools/list")["result"]["tools"]} == {"add_terms", "list_terms", "sync_terms"}

    # MCP 還沒開：寫進檔案，但告訴 agent 要請使用者打開
    r = rpc(b, "tools/call", name="add_terms", arguments={"terms": [{"word": "組字區"}]})["result"]
    assert r["isError"] and "Agent" in r["content"][0]["text"]
    assert [t["word"] for t in read_terms(proj / TERMS_FILE)] == ["組字區"]

    ok(api, "settings.set", values={"mcp_enabled": True})
    r = rpc(b, "tools/call", name="sync_terms", arguments={})["result"]
    assert not r["isError"] and api.shared.user.has_word("組字區")
    r = rpc(b, "tools/call", name="add_terms", arguments={"terms": [{"word": "猴子", "reading": "ㄏㄡˊ ㄗ˙"}, {"word": "中a"}]})["result"]
    assert "猴子" in r["content"][0]["text"] and "中a" in r["content"][0]["text"]
    assert [t["word"] for t in read_terms(proj / TERMS_FILE)] == ["組字區", "猴子"]  # 不合的詞不寫進檔案
    assert "猴子（ㄏㄡˊ ㄗ˙）" in rpc(b, "tools/call", name="list_terms", arguments={})["result"]["content"][0]["text"]
    assert rpc(b, "nope")["error"]["code"] == -32601


def test_mcp_stdio_roundtrip(api, tmp_path):
    import io

    from monkime.mcp import serve

    b = bridge_for(api, tmp_path)
    out = io.StringIO()
    serve(b, io.StringIO('{"jsonrpc":"2.0","id":1,"method":"ping"}\nnot json\n'), out)
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert lines[0] == {"jsonrpc": "2.0", "id": 1, "result": {}} and lines[1]["error"]["code"] == -32700


def test_settings_typo_off_reaches_engine(api):
    ok(api, "settings.set", values={"typo_off": ["swap"], "fuzzy_off": ["ㄓㄗ"], "default_mode": "en"})
    cfg = api.shared.engine.typos.config
    assert cfg.off == frozenset({"swap"}) and cfg.fuzzy_off == frozenset({"ㄓㄗ"})
    assert not call(api, "settings.set", values={"typo_off": ["nope"]})["ok"] or api.server.settings.typo_off == ["swap"]
    ok(api, "settings.set", values={"typo_off": None, "fuzzy_off": None})
    assert api.shared.engine.typos.config.off == frozenset()


def test_english_words_are_user_and_project_terms(api):
    e = api.shared.engine
    ok(api, "words.add", word="pime")
    assert "pime" in e.project_words and api.shared.user.has_word("pime")
    assert any(w["word"] == "pime" for w in ok(api, "words.list", query="pi")["user_words"])
    ok(api, "words.forget", word="pime")
    assert "pime" not in e.project_words
    # 專案用詞：中英一份清單，同步拿掉就移除
    r = ok(api, "terms.sync", project="p", terms=["組字區", "monkime", {"word": "dll"}])
    assert set(r["added"]) >= {"monkime", "dll"} and not {"monkime", "dll"} & e.project_words  # 不在專案 p 裡
    api.shared.user.set_projects({"p"})
    api.shared.sync_words()
    assert {"monkime", "dll"} <= e.project_words
    r = ok(api, "terms.sync", project="p", terms=["組字區"])
    assert set(r["removed"]) == {"monkime", "dll"} and "monkime" not in e.project_words
    assert not call(api, "words.add", word="中a")["ok"]


def test_project_terms_only_in_their_project(api):
    """因專案才加的詞只在那個專案的 agent 視窗裡有效；自己加過的到處有效。"""
    u, e = api.shared.user, api.shared.engine
    ok(api, "terms.sync", project="A", terms=["monkime", "組字區"])
    ok(api, "terms.sync", project="B", terms=["typinglog"])
    assert not u.visible("monkime") and not u.visible("組字區") and u.visible("我們")
    u.set_projects({"A"})
    assert u.visible("monkime") and u.visible("組字區") and not u.visible("typinglog")
    assert "monkime" in u.active_en_words() and "typinglog" not in u.active_en_words()
    u.set_projects({"A", "B"})  # 同一個視窗裡有兩個專案：都算
    assert {"monkime", "typinglog"} <= u.active_en_words()
    u.set_projects(set())
    ok(api, "words.add", word="typinglog")  # 自己加：不再只屬於專案 B
    assert u.visible("typinglog")
    ok(api, "terms.remove_project", project="B")
    assert u.has_word("typinglog")


def test_project_chinese_term_hidden_outside_project(api, engine):
    from monkime.session import Session

    u = api.shared.user
    ok(api, "terms.sync", project="A", terms=[{"word": "猴子輸入", "reading": "ㄏㄡˊ ㄗ˙ ㄕㄨ ㄖㄨˋ"}])
    def first(projects):
        u.set_projects(projects)
        s = Session(engine, u)
        for k in "c.6y7gj bj4":
            s.type(k)
        return [x.text for x in s.segments()]
    assert first({"A"}) == ["猴子輸入"]  # 專案的詞：一個分段
    assert "猴子輸入" not in first(set())  # 專案外沒有這個詞（拆成一般的詞）


def test_agent_attach_and_lookup(api):
    alive = {100: True, 200: True}
    api.server.agents.alive = lambda pid, name: alive.get(pid, False)
    chain = [[100, "python.exe"], [90, "claude.exe"], [80, "powershell.exe"], [7, "windowsterminal.exe"]]
    assert ok(api, "agent.attach", project="A", pid=100, chain=chain)["new"]
    assert not ok(api, "agent.attach", project="A", pid=100, chain=chain)["new"]  # 重報不算新的
    ok(api, "agent.attach", project="B", pid=200, chain=[[200, "python.exe"], [9, "code.exe"]])
    reg = api.server.agents
    assert reg.projects_for(7) == {"A"} and reg.projects_for(9) == {"B"} and reg.projects_for(5) == frozenset()
    assert reg.projects_for(100) == frozenset()  # 橋接程式自己不是視窗
    alive[100] = False
    reg.prune(force=True)
    assert reg.projects_for(7) == frozenset()
    assert not call(api, "agent.attach", project="", pid=1, chain=[])["ok"]


def test_agent_registry_persists(tmp_path):
    from monkime.pime.agents import AgentRegistry

    path = tmp_path / "agents.json"
    reg = AgentRegistry(path, alive=lambda pid, name: True)
    reg.attach("A", 100, [(100, "python.exe"), (7, "windowsterminal.exe")])
    assert AgentRegistry(path, alive=lambda pid, name: True).projects_for(7) == {"A"}
    assert AgentRegistry(path, alive=lambda pid, name: False).projects_for(7) == frozenset()  # 重開時已經不在


def test_bridge_attaches_on_sync(api, tmp_path):
    ok(api, "settings.set", values={"mcp_enabled": True})
    api.server.agents.alive = lambda pid, name: True
    b = bridge_for(api, tmp_path)
    b._chain = [(4242, "python.exe"), (41, "claude.exe"), (7, "windowsterminal.exe")]
    b.sync()
    assert api.server.agents.projects_for(7) == {str(tmp_path)}


def test_composition_preview_only_for_foreground_process(api, monkeypatch):
    from monkime.pime import winctx

    svc = api.server._new_service()
    for ch in "ji3ap":
        svc.s.type(ch)
    svc._update(True)
    api.server.focus = svc
    monkeypatch.setattr(winctx, "foreground_pid", lambda: 4242)
    r = ok(api, "composition.preview", pid=4242)
    assert r == {"text": "我們", "highlight": [0, 2]}
    assert ok(api, "composition.preview", pid=1) is None  # 別的行程問：不給
    svc.s.reset()
    svc._update(True)
    assert ok(api, "composition.preview", pid=4242) is None  # 沒在組字
