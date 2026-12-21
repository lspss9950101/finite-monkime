"""Local API: settings, Chinese/English mode, words, data (export/import, backup and restore, reset), MCP permissions, and round trips over the named pipe."""

from __future__ import annotations

import json
import os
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
    settings = Settings(phrases=[])  # (the example's trigger, monkime, is a word in these tests)
    (tmp_path / "settings.json").write_text('{"phrases": []}', encoding="utf-8")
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
    ok(api, "settings.set", values={"font_size": None})  # null: back to default
    assert api.settings.font_size == Settings().font_size
    assert not call(api, "settings.set", values={"font_size": 999})["ok"]
    assert not call(api, "settings.set", values={"nope": 1})["ok"]


def test_modes(api):
    assert ok(api, "modes.set", app="WindowsTerminal.exe", mode="en") == {"WindowsTerminal.exe": "en"}
    assert api.server.modes.get("WindowsTerminal.exe") is True
    assert ok(api, "modes.set", app="WindowsTerminal.exe", mode=None) == {}
    assert not call(api, "modes.set", app="x.exe", mode="fr")["ok"]


def test_words_add_list_forget(api):
    res = ok(api, "words.add", word="猴子輸入")  # reading looked up from the dictionary
    assert res["added"] and len(res["reading"]) == 4
    listed = ok(api, "words.list")
    assert any(w["word"] == "猴子輸入" and not w["auto"] for w in listed["user_words"])
    assert listed["frequent"][0]["word"] == "我們"
    assert api.shared.dirty
    assert ok(api, "words.forget", word="猴子輸入")["existed"]
    assert not ok(api, "words.list", query="猴子")["user_words"]
    assert not call(api, "words.add", word="猴子", reading=["ㄏㄡˊ"])["ok"]  # length does not fit


def test_export_import_restore_reset(api, tmp_path):
    user = api.shared.user
    out = tmp_path / "export.json"
    ok(api, "data.export", path=str(out))
    v0 = user.version

    assert ok(api, "data.reset", confirm="reset")["backup"].startswith("pre-reset-")
    assert not user.uni.data and user.version > v0  # same object, content cleared
    assert not call(api, "data.reset")["ok"]  # confirm not given

    ok(api, "data.import", path=str(out))
    assert user.uni.data["我們"]
    assert UserStore(tmp_path / "user_model.sqlite").load().uni.data["我們"]  # also written to the database

    backups = ok(api, "data.backups")
    reset_backup = next(b["name"] for b in backups if b["name"].startswith("pre-reset-"))
    ok(api, "data.restore", name=reset_backup)  # the one from before the reset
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


def test_over_named_pipe(api):
    from monkime import pipe

    name = pipe.pipe_name() + "-pytest"
    srv = pipe.PipeServer(api.dispatch, name)
    srv.start()
    try:
        with pipe.Client(name) as c:  # a process the backend did not start, whatever it says about itself
            assert c.call("ping")["version"] and "user_model" not in c.call("diag.brief")
            for method in ("data.reset", "settings.set", "history.list", "stats.problems", "words.forget"):
                with pytest.raises(RuntimeError, match="設定視窗"):
                    c.call(method)
            with pytest.raises(RuntimeError, match="沒有開啟"):
                c.call("words.list")
            write = {"method": "data.reset", "params": {"confirm": "reset"}, "client_pid": 1, "origin": "local"}
            if sys.platform == "win32":
                pipe.write_message(c.h, write)
                assert not pipe.read_message(c.h)["ok"]
            else:
                pipe.write_message_sock(c.sock, write)
                assert not pipe.read_message_sock(c.sock)["ok"]
        api.server.trusts = lambda pid: pid == os.getpid()  # a settings window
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


# ---- Project words and the MCP bridge ----

def test_terms_add_sync_remove(api):
    u = api.shared.user
    u.add_word("猴子", ("ㄏㄡˊ", "ㄗ˙"))  # a word the user already had
    r = ok(api, "terms.add", project="P", terms=[{"word": "組字區"}, "猴子", {"word": "PR審查"}, {"word": "好"}])
    assert r["added"] == ["組字區"] and r["exists"] == ["猴子"] and len(r["errors"]) == 2
    assert u.has_word("組字區")
    assert ok(api, "terms.projects") == {"P": ["猴子", "組字區"]}
    # sync: the file drops "組字區" -> removed (it was added only because of the project); "猴子" is a word the user already had, so its source is dropped but the word stays
    r = ok(api, "terms.sync", project="P", terms=[{"word": "候選視窗"}])
    assert r["removed"] == ["猴子", "組字區"] and r["added"] == ["候選視窗"]
    assert not u.has_word("組字區") and u.has_word("猴子")
    # a word in both projects: kept when one project is removed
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
    from monkime.termfiles import TermFiles

    proj = tmp_path / "proj"
    proj.mkdir()
    b = bridge_for(api, proj)
    init = rpc(b, "initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "t"})
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert b.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert {t["name"] for t in rpc(b, "tools/list")["result"]["tools"]} == {"add_terms", "remove_terms", "list_terms", "sync_terms"}

    # MCP not on yet: written to the file, but the agent is told to ask the user to turn it on
    r = rpc(b, "tools/call", name="add_terms", arguments={"terms": [{"word": "組字區"}]})["result"]
    assert r["isError"] and "Agent" in r["content"][0]["text"]
    files = TermFiles(proj)
    assert [t.word for t in files.read("")] == ["組字區"]

    ok(api, "settings.set", values={"mcp_enabled": True})
    r = rpc(b, "tools/call", name="sync_terms", arguments={})["result"]
    assert not r["isError"] and api.shared.user.has_word("組字區")
    r = rpc(b, "tools/call", name="add_terms", arguments={"terms": [{"word": "猴子", "reading": "ㄏㄡˊ ㄗ˙"}, {"word": "中a"}]})["result"]
    assert "猴子" in r["content"][0]["text"] and "中a" in r["content"][0]["text"]
    assert [t.word for t in files.read("")] == ["組字區", "猴子"]  # words that do not fit are not written to the file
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
    # project words: one list for Chinese and English; removed on sync
    r = ok(api, "terms.sync", project="p", terms=["組字區", "monkime", {"word": "dll"}])
    assert set(r["added"]) >= {"monkime", "dll"} and not {"monkime", "dll"} & e.project_words  # not in project p
    api.shared.user.set_projects({"p"})
    api.shared.sync_words()
    assert {"monkime", "dll"} <= e.project_words
    r = ok(api, "terms.sync", project="p", terms=["組字區"])
    assert set(r["removed"]) == {"monkime", "dll"} and "monkime" not in e.project_words
    assert not call(api, "words.add", word="中a")["ok"]


def test_project_terms_only_in_their_project(api):
    """Words added only because of a project are valid only for that project's agent window; words the user added themselves are valid everywhere."""
    u, e = api.shared.user, api.shared.engine
    ok(api, "terms.sync", project="A", terms=["monkime", "組字區"])
    ok(api, "terms.sync", project="B", terms=["typinglog"])
    assert not u.visible("monkime") and not u.visible("組字區") and u.visible("我們")
    u.set_projects({"A"})
    assert u.visible("monkime") and u.visible("組字區") and not u.visible("typinglog")
    assert "monkime" in u.active_en_words() and "typinglog" not in u.active_en_words()
    u.set_projects({"A", "B"})  # two projects in one window: both count
    assert {"monkime", "typinglog"} <= u.active_en_words()
    u.set_projects(set())
    ok(api, "words.add", word="typinglog")  # added by the user: no longer belongs only to project B
    assert u.visible("typinglog")
    ok(api, "terms.remove_project", project="B")
    assert u.has_word("typinglog")


def test_project_chinese_term_is_cheaper_in_its_project(api, engine):
    from monkime.engine import Segment
    from monkime.session import Session

    u = api.shared.user
    ok(api, "terms.sync", project="A", terms=[{"word": "猴子輸入", "reading": "ㄏㄡˊ ㄗ˙ ㄕㄨ ㄖㄨˋ"}])
    def first(projects):
        u.set_projects(projects)
        s = Session(engine, u)
        for k in "c.6y7gj bj4":
            s.type(k)
        return [x.text for x in s.segments()]
    assert first({"A"}) == ["猴子輸入"]  # project word: one segment
    assert first(set()) == ["猴子輸入"]  # elsewhere it can still be typed (that is how the project is noticed), but gets no bonus
    seg = Segment(0, 1, "猴子輸入", "zh", (), 0.0)
    outside = u.adjust(None, seg)
    u.set_projects({"A"})
    assert u.adjust(None, seg) < outside == 0


def test_agent_attach_and_lookup(api):
    alive = {100: True, 200: True}
    api.server.agents.alive = lambda pid, name: alive.get(pid, False)
    chain = [[100, "python.exe"], [90, "claude.exe"], [80, "powershell.exe"], [7, "windowsterminal.exe"]]
    assert ok(api, "agent.attach", project="A", pid=100, chain=chain)["new"]
    assert not ok(api, "agent.attach", project="A", pid=100, chain=chain)["new"]  # re-reporting is not new
    ok(api, "agent.attach", project="B", pid=200, chain=[[200, "python.exe"], [9, "code.exe"]])
    reg = api.server.agents
    assert reg.projects_for(7) == {"A"} and reg.projects_for(9) == {"B"} and reg.projects_for(5) == frozenset()
    assert reg.projects_for(100) == frozenset()  # the bridge program itself is not a window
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
    assert AgentRegistry(path, alive=lambda pid, name: False).projects_for(7) == frozenset()  # already gone when reopened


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
    assert ok(api, "composition.preview", pid=1) is None  # asked by another process: not given
    svc.s.reset()
    svc._update(True)
    assert ok(api, "composition.preview", pid=4242) is None  # not composing


# ---- Who may call, and MCP permissions ----


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_trusts_only_windows_it_started(api):
    import subprocess

    p = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        assert not api.server.trusts(p.pid) and not api.server.trusts(0)
        api.server._windows.append(p)
        assert api.server.trusts(p.pid) and not api.server.trusts(os.getpid())
    finally:
        p.communicate(b"\n")
    assert not api.server.trusts(p.pid)  # closed


def test_settings_open_only_takes_known_pages(api):
    opened = []
    api.server.open_settings = opened.append
    ok(api, "settings.open", page="資料")
    assert opened == ["資料"] and not call(api, "settings.open", page="--debug")["ok"]


def test_mcp_permission_changed_in_the_file_waits_for_confirmation(api):
    sf, s = api.server.settings_file, api.server.settings
    sf.guard = api.server.guard_mcp
    sf.refresh(force=True)
    sf._mtime = None
    sf.refresh(force=True)  # first start: the current state is accepted
    data = json.loads(sf.path.read_text(encoding="utf-8"))
    sf.path.write_text(json.dumps({**data, "mcp_enabled": True, "mcp_read": True}), encoding="utf-8")
    sf._mtime = None
    sf.refresh(force=True)
    assert not s.mcp_enabled and not s.mcp_read
    assert ok(api, "settings.get")["mcp_pending"] == ["mcp_enabled", "mcp_read"]
    ok(api, "settings.set", values={"font_size": 15})
    assert not s.mcp_enabled  # changing something else is not a confirmation
    ok(api, "settings.set", values={"mcp_enabled": True, "mcp_read": False})
    assert s.mcp_enabled and not s.mcp_read and not api.server.mcp_pending
    ok(api, "settings.set", values={"mcp_enabled": False})
    sf.path.write_text(json.dumps({**data, "mcp_enabled": True}), encoding="utf-8")
    sf._mtime = None
    sf.refresh(force=True)
    assert not s.mcp_enabled and api.server.mcp_pending == ["mcp_enabled"]


# ---- Saving fails ----


def _broken(store, monkeypatch):
    """Fails at the very end of the transaction, after everything has been written."""
    import monkime.store as st

    def boom(*a):
        raise OSError("disk full")

    monkeypatch.setattr(st.time, "time", boom)


def test_failed_save_keeps_everything_for_the_next_one(api, monkeypatch):
    sh = api.shared
    sh.user.history_on = True
    sh.user._add(sh.user.uni, "猴子", 3.0)
    sh.user.history_new.append({"time": 1e12, "app": "x", "items": [["uni", "猴子", "x", "", 3.0, 0]], "words": []})
    sh.dirty = True
    with monkeypatch.context() as m:
        _broken(sh.store, m)
        assert sh.maybe_save(force=True) is False
    assert sh.dirty and sh.user.uni.dirty and sh.user.history_new
    assert "猴子" not in sh.store.load().uni.data
    assert sh.maybe_save(force=True) and not sh.dirty and not sh.user.history_new
    assert "猴子" in sh.store.load().uni.data and len(sh.store.history()) == 1


def test_undo_is_saved_together_with_its_mark(api, monkeypatch):
    sh = api.shared
    sh.user._add(sh.user.uni, "猴子", 3.0)
    sh.user.history_new.append({"time": 1e12, "app": "code.exe", "items": [["uni", "猴子", "code.exe", "", 3.0, sh.user.clock]], "words": []})
    sh.dirty = True
    sh.maybe_save(force=True)
    (e,) = sh.store.history()
    real, calls = sh.store.save, []

    def save(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("locked")
        return real(*a, **k)

    monkeypatch.setattr(sh.store, "save", save)
    assert "還沒能寫進" in call(api, "history.undo", id=e["id"])["error"]
    assert not sh.store.history()[0]["undone"] and "猴子" in sh.store.load().uni.data  # the file is still consistent
    ok(api, "history.undo", id=e["id"])  # trying again only writes, it does not take back twice
    assert sh.store.history()[0]["undone"] and not sh.store.load().uni.data.get("猴子")


def test_text_is_committed_even_if_saving_or_learning_fails(api, monkeypatch):
    from test_pime import ev, press, type_keys

    from monkime.pime.keys import VK_RETURN

    svc = api.server._new_service()
    monkeypatch.setattr(api.shared.store, "save", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    api.shared.last_save = -1e9
    type_keys(svc, "su3cl3")
    assert press(svc, ev(VK_RETURN))[1]["commitString"] == "你好"
    monkeypatch.setattr(api.shared.user, "observe_commit", lambda *a, **k: 1 / 0)
    type_keys(svc, "su3cl3")
    assert press(svc, ev(VK_RETURN))[1]["commitString"] == "你好"
    type_keys(svc, "su3cl3")
    assert svc.s.text == "你好"


# ---- Learning that is not written yet ----

def test_saved_without_further_typing(api, monkeypatch):
    from monkime.pime import server as sv

    monkeypatch.setattr(sv, "SAVE_INTERVAL", 0.2)
    shared = api.shared
    shared.last_save = __import__("time").monotonic()  # saved just now: the next change waits
    shared.user._add(shared.user.uni, "猴子", 3.0)
    shared.mark_dirty()
    assert shared.dirty
    shared._timer.join(5)
    assert not shared.dirty and shared.store.load().uni.data.get("猴子")


def test_backup_before_a_reset_has_the_latest_learning(api):
    ok(api, "words.add", word="測試詞彙")
    api.shared.last_save = __import__("time").monotonic()
    api.shared.user._add(api.shared.user.uni, "猴子", 3.0)
    api.shared.mark_dirty()
    name = ok(api, "data.reset", confirm="reset")["backup"]
    assert not api.shared.user.has_word("測試詞彙")
    ok(api, "data.restore", name=name)
    assert api.shared.user.has_word("測試詞彙") and api.shared.user.uni.data.get("猴子")


def test_no_reset_when_the_latest_learning_cannot_be_saved(api, monkeypatch):
    monkeypatch.setattr(api.shared.store, "save", lambda *a, **kw: 1 / 0)
    assert not call(api, "data.reset", confirm="reset")["ok"]
    assert api.shared.user.uni.data.get("我們")


def test_history_ends_with_the_model_it_belongs_to(api):
    u = api.shared.user
    u.history_new.append({"time": __import__("time").time(), "app": "x", "items": [["phrase", "測試詞彙", "", "", 1, 0]], "words": []})
    old = ok(api, "history.list")[0]["id"]
    ok(api, "data.reset", confirm="reset")
    assert ok(api, "history.list") == []
    ok(api, "words.add", word="測試詞彙")
    assert not call(api, "history.undo", id=old)["ok"]
    assert api.shared.user.has_word("測試詞彙")


def test_new_backup_is_never_rotated_away(api):
    names = {ok(api, "data.reset", confirm="reset")["backup"] for _ in range(6)}
    assert len(names) == 6  # also within one second
    name = api._snapshot("import").name  # sorts before pre-reset-*
    assert name in {b["name"] for b in ok(api, "data.backups")}


def test_undo_in_settings_and_hotkey_count_once(api):
    from monkime.reverse import sentence_to_keys
    from monkime.session import Session

    u, engine = api.shared.user, api.shared.engine
    u.history_on = True
    s = Session(engine, u)
    for _ in range(2):
        s.left_position()  # two places: not 事事
        s.prev_context = None
        s.type(sentence_to_keys("是", engine.dict))
        s.cursor = 0
        s.open_candidates()
        s.select(next(i for i, c in enumerate(s.candidates) if c.text == "事"))
        s.commit()
    both = u._effective(u.uni, "事")
    ok(api, "history.undo", id=ok(api, "history.list")[0]["id"])
    left = u._effective(u.uni, "事")
    assert 0 < left < both
    s.undo_commit()
    assert u._effective(u.uni, "事") == pytest.approx(left)
    assert [e["undone"] for e in ok(api, "history.list")] == [True, False]


def test_old_history_is_closed_until_the_new_data_is_saved(api, monkeypatch):
    real = api.shared.store.save
    monkeypatch.setattr(api.shared.store, "save", lambda m, full=False, **kw: 1 / 0 if full else real(m, full=full, **kw))
    assert not call(api, "data.reset", confirm="reset")["ok"]
    assert api.shared._timer is not None  # tried again without any typing
    assert not call(api, "history.list")["ok"] and not call(api, "history.undo", id=1)["ok"]
    monkeypatch.setattr(api.shared.store, "save", real)
    assert ok(api, "history.list") == []


def test_undo_with_the_hotkey_before_it_is_saved(api, monkeypatch):
    u = api.shared.user
    u.history_on = True
    from monkime.history import entry_from_journal

    for _ in range(2):
        u._journal = []
        u._add(u.uni, "四", u.config.manual_weight)
        u._last_entry = entry_from_journal(u, u._journal, [])
        u._last_journal, u._journal = u._journal, None
        u.history_new.append(u._last_entry)
    row = ok(api, "history.list")[0]
    u.undo_last_commit()
    left = u._effective(u.uni, "四")
    monkeypatch.setattr(api.shared.store, "save", lambda *a, **kw: 1 / 0)
    assert ok(api, "history.list")[0]["undone"]
    call(api, "history.undo", id=row["id"])
    assert u._effective(u.uni, "四") == pytest.approx(left) and left > 0


def test_retries_slow_down_while_saving_fails(api, monkeypatch):
    monkeypatch.setattr(api.shared.store, "save", lambda *a, **kw: 1 / 0)
    waits = []
    for _ in range(9):
        api.shared.dirty = True
        assert not api.shared.maybe_save(force=True)
        waits.append(api.shared._timer.interval)
        api.shared._timer.cancel()
        api.shared._timer = None
    assert waits == sorted(waits) and waits[0] == 20 and waits[-1] == 600


def test_import_with_wrong_contents_changes_nothing(api, tmp_path):
    f = tmp_path / "x.json"
    d = UserModel().to_json()
    d["en_words"] = [5]
    f.write_text(json.dumps(d), encoding="utf-8")
    assert not call(api, "data.import", path=str(f))["ok"]
    assert api.shared.user.uni.data.get("我們")


def test_mcp_is_off_when_its_confirmation_cannot_be_read(api):
    api.shared.store, api.shared.unreadable = None, True
    s = Settings()
    s.mcp_enabled = s.mcp_read = True
    api.server.guard_mcp(s)
    assert not s.mcp_enabled and not s.mcp_read


def test_words_page_sources_and_removal(api, tmp_path):
    from monkime.pime.settings_ui import Backend, JsApi

    u = api.shared.user
    ok(api, "words.add", word="猴子輸入")
    ok(api, "words.add", word="kubectl")
    u.add_word("金天", ("ㄐㄧㄣ", "ㄊㄧㄢ"))  # (a word learned from text)
    ok(api, "terms.add", project="P", terms=["組字區", "monkepipe"])

    def sources():
        return {w["word"]: w["source"] for w in ok(api, "words.list", limit=5000)["user_words"]}

    assert sources() == {"猴子輸入": "mine", "kubectl": "en", "金天": "mine", "組字區": "project", "monkepipe": "project"}
    ok(api, "words.add", word="組字區")  # now the user's own
    for w in ("金天", "kubectl"):
        ok(api, "words.forget", word=w)
    assert sources() == {"猴子輸入": "mine", "組字區": "mine", "monkepipe": "project"}
    err = call(api, "words.add", word="𠮷野家")["error"]
    assert "讀音" in err
    assert ok(api, "words.add", word="𠮷野家", reading=["ㄐㄧˊ", "ㄧㄝˇ", "ㄐㄧㄚ"])["added"]

    js = JsApi(Backend(tmp_path / "s.json", tmp_path / "m.json"), tmp_path / "t.json")
    js._backend.call = lambda method, **kw: ok(api, method, **kw)
    assert js.call("words.list", {"limit": 10})["result"]["user_words"]
