"""Local API: the settings window, the command-line tools and the MCP bridge call the backend through a named pipe (monkime.pipe).

Request {"method": "...", "params": {...}, "origin": "local" | "mcp"}; response {"ok": true, "result": ...}
or {"ok": false, "error": "description"}. Every request takes Shared.lock (the same lock as key handling), so it cannot interfere with typing.

Who is calling is decided by the process at the other end of the pipe (Windows tells its id, "client_pid"), not by what it says:
only settings windows the backend started itself (Server.trusts) may use everything. All others are treated like MCP, apart from the harmless methods in OPEN.
Development: start the backend with MONKIME_DEV_API=1 to use every method from the command line (ignored in an installed version).

Requests from MCP (agents) are also checked against the settings: with mcp_enabled off, everything is refused; with it on, only the low-risk methods in MCP_WRITE can be used,
and reading learning data (MCP_READ) also needs mcp_read. This gate limits what can be done through the connection;
it is not a defense against malicious programs under the same account (those could already change the files in the folder directly).

| Method | Params | Description |
|---|---|---|
| ping | | version, process |
| settings.open | page | open the settings window (the start menu shortcut) |
| data.flush | | write pending learning data now (the installer) |
| update.status | | current version, newer release found (latest, page), whether it can be installed (available), what is going on (phase: "check", "download", "verify" or ""), bytes downloaded (done) of size, version whose installer was started (started), skipped version, last check, error |
| update.check | | look for a new release now (in the background: poll update.status until phase is ""; downloads nothing) |
| update.install | | download the new version, verify it and start its installer (in the background: poll update.status; the installer stops the backend, installs and starts the new version) |
| update.skip | version | do not offer this version (null: offer it again) |
| diag.brief | | versions and which models are loaded; nothing about the user |
| settings.get | | current settings values, defaults, full appearance |
| settings.set | values | change settings (a null value returns to the default), written back to settings.json |
| modes.list | | Chinese/English modes remembered per program |
| modes.set | app, mode | mode: "en", "zh", or null to forget |
| words.list | query?, limit? | user words (source: "mine" added by the user, "auto" learned automatically, "en" English, "project" only from a project's terms) and common words |
| words.add | word, reading? | add a word; reading is an array of Bopomofo syllables; if omitted, it is looked up in the dictionary |
| words.forget | word | forget a word (counts, collocations, user word) |
| terms.add | project, terms | project terms (MCP): terms is [{"word", "reading"?, "categories"?, "alias_of"?}]; reading is an array of Bopomofo syllables or a space-separated string. "similar" in the result: terms of the project that sound the same |
| terms.sync | project, terms | make this project's terms exactly equal terms (add missing ones, remove extra ones; only words added because of the project are removed) |
| terms.projects | | terms of each project |
| terms.remove_project | project | remove all terms of a project |
| agent.attach | project, pid, chain | MCP bridge registration: chain is the parent processes [[pid, executable], ...] (pime/agents.py) |
| agent.list | | agents currently remembered (project, and which program they are in) |
| composition.preview | pid | current composition text and segments (the settings window's test box draws its own background); only returned when the foreground window is process pid |
| practice | pid, on | the tutorial box of the settings window (process pid) has the focus: what is typed there is not learned |
| history.list | limit? | learning history (setting learn_history; newest first): per entry, the time, program, what was learned, and whether it was undone |
| history.undo | id | undo one learning entry |
| history.clear | | clear all learning history (what was learned is kept) |
| data.export | path | export to JSON |
| data.import | path | import from an exported JSON or a backup file (keeps a backup first) |
| data.backups | | list of backups |
| data.restore | name | restore from a backup (keeps a backup first) |
| data.learn | result, skip | add an analysis of the user's own text (textlearn.py; made in the settings window, the text itself is not sent); keeps a backup first |
| data.reset | confirm="reset" | clear learning data (keeps a backup first) |
| diag | lines? | version, folders, DLL, recent log |
| stats.summary | days? | typing statistics: per version, per day, the last 7 days and all time (first-candidate commit rate, corrections per sentence, ...) |
| stats.problems | limit?, kind? | problems worth analyzing (identical problems merged and counted; highest counts first) |
| stats.clear | confirm="clear" | clear typing records |
| stats.export | path, samples?, drop? | write the typing log to a JSON file: numbers only, or with samples=true every problem with its example except those in drop ([[kind, sig], ...]) |
"""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from .. import __version__
from ..bopomofo import parse_syllable
from ..termfiles import MAX_TERMS, valid_category
from ..learning import UserModel, is_english_word
from ..store import load_file
from .dll import dll_kinds
from .settings import USER_KEYS, Settings, update_file

if TYPE_CHECKING:
    from .server import Server

log = logging.getLogger("monkime.api")

VERSION = __version__
MCP_WRITE = {"ping", "words.add", "terms.add", "terms.sync", "agent.attach"}
MCP_READ = {"words.list"}
OPEN = {"ping", "settings.open", "diag.brief", "data.flush"}  # any process of this user: nothing private, nothing that changes data
PAGES = ("快速設定", "教學", "外觀", "輸入", "快捷鍵", "快捷輸入", "中英模式", "Agent", "打字狀況", "我的資料", "我的詞", "學習紀錄", "資料", "更新與診斷", "更新", "診斷",
         # the page's own ids (settings.js PAGE_NAMES): what the installer and a settings window reopening itself pass
         "setup", "tutorial", "look", "input", "keys", "phrases", "modes", "agent", "stats", "mydata", "words", "history", "data", "about", "update", "diag")


class ApiError(Exception):
    """Error shown to the caller (the message is returned as is)."""


class Api:
    def __init__(self, server: Server, data_dir: Path, log_path: Path | None = None):
        self.server = server
        self.data_dir = data_dir
        self.log_path = log_path
        self.methods: dict[str, Callable[..., object]] = {
            "ping": self.ping,
            "settings.get": self.settings_get,
            "settings.set": self.settings_set,
            "modes.list": self.modes_list,
            "modes.set": self.modes_set,
            "words.list": self.words_list,
            "words.add": self.words_add,
            "words.forget": self.words_forget,
            "terms.add": self.terms_add,
            "terms.sync": self.terms_sync,
            "terms.projects": self.terms_projects,
            "terms.remove_project": self.terms_remove_project,
            "agent.attach": self.agent_attach,
            "agent.list": self.agent_list,
            "composition.preview": self.composition_preview,
            "practice": self.practice,
            "history.list": self.history_list,
            "history.undo": self.history_undo,
            "history.clear": self.history_clear,
            "data.export": self.data_export,
            "data.import": self.data_import,
            "data.backups": self.data_backups,
            "data.restore": self.data_restore,
            "data.learn": self.data_learn,
            "data.reset": self.data_reset,
            "diag": self.diag,
            "diag.brief": self.diag_brief,
            "data.flush": self.data_flush,
            "settings.open": self.settings_open,
            "update.status": self.update_status,
            "update.check": self.update_check,
            "update.install": self.update_install,
            "update.skip": self.update_skip,
            "stats.summary": self.stats_summary,
            "stats.problems": self.stats_problems,
            "stats.clear": self.stats_clear,
            "stats.export": self.stats_export,
        }

    @property
    def shared(self):
        return self.server.shared

    @property
    def settings(self) -> Settings:
        return self.server.settings

    # ---- Dispatch ----

    def dispatch(self, req: dict) -> dict:
        method = req.get("method")
        params = req.get("params") or {}
        origin = req.get("origin", "local")
        if "client_pid" in req and not self.server.trusts(req["client_pid"]):  # over the pipe: what it calls itself does not count
            if method in OPEN and origin != "mcp":
                origin = "local"
            elif origin != "mcp":
                origin = "unknown"
        fn = self.methods.get(method) if isinstance(method, str) else None
        if fn is None:
            return {"ok": False, "error": f"沒有這個方法：{method}"}
        if not isinstance(params, dict):
            return {"ok": False, "error": "params 要是物件"}
        with self.shared.lock:
            if origin != "local":
                denied = self._check_mcp(method, origin)
                if denied:
                    log.info("rejected %s's %s: %s", origin, method, denied)
                    return {"ok": False, "error": denied}
            try:
                return {"ok": True, "result": fn(**params)}
            except ApiError as e:
                return {"ok": False, "error": str(e)}
            except TypeError as e:  # wrong arguments
                return {"ok": False, "error": f"參數錯誤：{e}"}
            except Exception as e:
                log.exception("Local API %s failed", method)
                return {"ok": False, "error": f"內部錯誤：{e}"}

    def _check_mcp(self, method: str, origin: str = "mcp") -> str | None:
        if origin == "unknown" and method not in MCP_WRITE | MCP_READ:
            return f"只有從輸入法開啟的設定視窗能用 {method}（設定視窗請關掉再開一次）"
        if self.server.settings_file is not None:
            self.server.settings_file.refresh()
        if not self.settings.mcp_enabled:
            return "MCP 沒有開啟（設定裡的 mcp_enabled）"
        if method in MCP_WRITE:
            return None
        if method in MCP_READ:
            return None if self.settings.mcp_read else "讀取學習資料要另外開啟（設定裡的 mcp_read）"
        return f"agent 不能用 {method}"

    # ---- General ----

    def ping(self) -> dict:
        return {"version": VERSION, "pid": os.getpid()}

    def settings_open(self, page: str = "") -> dict:
        """The start menu shortcut: the window has to be started by the backend to be trusted (Server.trusts)."""
        if page and page not in PAGES:
            raise ApiError("沒有這一頁")
        self.server.open_settings(page)
        return {}

    def data_flush(self) -> dict:
        """Write what is pending now (the installer, before it stops the backend)."""
        self._save()
        return {}

    # ---- Updates (updater.py) ----

    def _updater(self):
        if self.server.updater is None:
            raise ApiError("沒有更新功能")
        return self.server.updater

    def update_status(self) -> dict:
        return self._updater().status()

    def update_check(self) -> dict:
        """Not under the lock that typing needs: GitHub can take a while to answer."""
        self._updater().check_in_background()
        return {}

    def update_install(self) -> dict:
        err = self.server.install_update()
        if err:
            raise ApiError(err)
        return {}

    def update_skip(self, version: str | None = None) -> dict:
        self._updater().skip(version)
        return self._updater().status()

    def diag_brief(self) -> dict:
        """For the diagnostics file: no user data."""
        r = self.diag(lines=1)
        return {k: r.get(k) for k in ("version", "python", "clients", "lm", "rerank")}

    # ---- Settings ----

    def settings_get(self) -> dict:
        d = Settings()
        return {
            "values": {k: getattr(self.settings, k) for k in USER_KEYS},
            "defaults": {k: getattr(d, k) for k in USER_KEYS},
            "style": self.settings.full_style(),
            "mcp_pending": self.server.mcp_pending,
        }

    def settings_set(self, values: dict) -> dict:
        sf = self.server.settings_file
        if sf is None:
            raise ApiError("沒有設定檔")
        if not isinstance(values, dict):
            raise ApiError("values 要是物件")
        bad = update_file(sf.path, values)
        if bad:
            raise ApiError(f"這些設定不認得或值不對：{', '.join(bad)}")
        self.server.approve_mcp(values)
        sf.refresh(force=True)
        self.server.sync_engine()
        return self.settings_get()

    # ---- Chinese/English modes ----

    def modes_list(self) -> dict:
        return dict(sorted(self.server.modes.modes.items()))

    def modes_set(self, app: str, mode: str | None) -> dict:
        if not isinstance(app, str) or not app:
            raise ApiError("app 要是程式的執行檔名稱")
        if mode is None:
            self.server.modes.remove(app)
        elif mode in ("en", "zh"):
            self.server.modes.set(app, mode == "en")
        else:
            raise ApiError('mode 要是 "en"、"zh" 或 null')
        return self.modes_list()

    # ---- Words ----

    def words_list(self, query: str = "", limit: int = 200) -> dict:
        u = self.shared.user
        limit = max(1, min(int(limit), 5000))

        def source(w: str) -> str:
            return "project" if w in u.term_owned else "auto" if w in u.grown else "en" if w.isascii() else "mine"

        user_words = [
            {"word": e.word, "reading": list(bases), "auto": e.word in u.grown, "freq": e.freq, "source": source(e.word)}
            for bases, entries in u.words.items() for e in entries if query in e.word and e.word not in u.triggers
        ]
        owned = {w.lower() for w in u.term_owned if w.isascii()}
        user_words += [{"word": w, "reading": [], "auto": False, "freq": None, "source": "project" if w in owned else "en"}
                       for w in sorted(u.en_words) if query in w]
        user_words.sort(key=lambda w: (w["auto"], w["word"]))
        counts = []
        for w in u.uni.data:
            if isinstance(w, str) and query in w:
                apps, _ = u.uni.by_app(w, u.clock, u.decay)
                total = sum(apps.values())
                if total > 0.01:
                    counts.append({"word": w, "count": round(total, 2), "apps": {a: round(v, 2) for a, v in apps.items()}})
        counts.sort(key=lambda c: -c["count"])
        return {"user_words": user_words[:limit], "frequent": counts[:limit]}

    def _reading(self, word: object, reading: object) -> list[str]:
        """Check the word and decide its reading (if not given, look it up in the dictionary); raise ApiError if it does not fit. English words need no reading (returns empty)."""
        if isinstance(word, str) and is_english_word(word):
            return []
        if not isinstance(word, str) or not 2 <= len(word) <= 12:
            raise ApiError("詞要是 2 到 12 個字（中文），或 2 到 24 個英數字（英文，字母開頭）")
        if any(c.isascii() for c in word):
            raise ApiError(f"「{word}」中英混在一起：中文詞和英文詞分開加")
        if isinstance(reading, str):
            reading = reading.split()
        if reading is None:
            from ..reverse import ReverseLookupError, sentence_to_syllables

            try:
                reading = [base for base, _ in sentence_to_syllables(word, self.shared.engine.dict)]
            except ReverseLookupError:
                raise ApiError(f"「{word}」查不到讀音，請自己給讀音（reading）") from None
        if not isinstance(reading, list) or len(reading) != len(word) or not all(isinstance(r, str) for r in reading):
            raise ApiError(f"「{word}」的讀音要是注音音節，數量和字數一樣")
        return reading

    def words_add(self, word: str, reading: list[str] | None = None) -> dict:
        reading = self._reading(word, reading)
        u = self.shared.user
        before = u.version
        if is_english_word(word):
            u.add_en_word(word)
        else:
            u.add_own_word(word, tuple(reading))
        u.claim(word)  # a project word the user added themselves: valid everywhere
        if not u.has_word(word):
            raise ApiError("讀音無法解析")
        self.shared.sync_words()
        self.shared.mark_dirty()
        return {"word": word, "reading": reading, "added": u.version != before}

    def _terms(self, project: object, terms: object) -> list[tuple[str, list[str] | None, str | None, dict]]:
        """[(word, reading, error, {"categories", "alias_of"})]"""
        if not isinstance(project, str) or not project.strip():
            raise ApiError("project 要是專案名稱或路徑")
        if not isinstance(terms, list) or len(terms) > MAX_TERMS:
            raise ApiError(f"terms 要是陣列（最多 {MAX_TERMS} 個）")
        out = []
        for t in terms:
            if isinstance(t, str):
                t = {"word": t}
            word = t.get("word") if isinstance(t, dict) else None
            try:
                cats = t.get("categories") or [""]
                if not isinstance(cats, list) or len(cats) > 20 or not all(c == "" or valid_category(c) for c in cats):
                    raise ApiError(f"「{word}」的分類名稱不對")
                alias_of = t.get("alias_of")
                if alias_of is not None and not isinstance(alias_of, str):
                    raise ApiError(f"「{word}」的 alias_of 要是詞")
                out.append((word, self._reading(word, t.get("reading")), None, {"categories": cats, "alias_of": alias_of}))
            except ApiError as e:
                out.append((str(word), None, str(e), {}))
        return out

    def terms_add(self, project: str, terms: list) -> dict:
        u = self.shared.user
        result: dict[str, list] = {"added": [], "exists": [], "errors": [], "rejected": [], "similar": []}
        for word, reading, err, extra in self._terms(project, terms):
            if err:
                result["errors"].append(err)
                result["rejected"].append(word)
                continue
            result["similar"] += [[word, w] for w in self._same_sound(project, word, reading)]
            status = u.add_term(project, word, tuple(reading), general=self._general_cost(word), **extra)
            if status == "bad":
                result["errors"].append(f"「{word}」的讀音無法解析")
                result["rejected"].append(word)
            else:
                result[status].append(word)
        self.shared.sync_words()
        self.shared.mark_dirty()
        return result

    def _general_cost(self, word: str) -> float | None:
        """-log P of the word in general text; None if the word lists do not have it."""
        e = self.shared.engine
        if word.isascii():
            return e.english.cost(word)
        freq = e.dict.word_freq.get(word)
        return None if freq is None else e.dict.cost(freq)

    def _same_sound(self, project: str, word: str, reading) -> list[str]:
        """Other terms of the project that sound the same: one of them may be a wrong homophone. Only reported; the agent decides."""
        u = self.shared.user
        if word.isascii() or project in u.topics.terms.get(word, {}):
            return []
        bases = tuple(s[0] for r in reading if (s := parse_syllable(r)) is not None)
        return [e.word for e in u.words.get(bases, ()) if e.word != word and project in u.term_sources.get(e.word, ())]

    def terms_sync(self, project: str, terms: list) -> dict:
        result = self.terms_add(project, terms)
        keep = set(result["added"]) | set(result["exists"])
        u = self.shared.user
        removed = [w for w in u.project_terms().get(project, []) if w not in keep]
        for w in removed:
            u.drop_term(project, w)
        result["removed"] = removed
        self.shared.sync_words()
        self.shared.mark_dirty()
        return result

    def agent_attach(self, project: str, pid: int, chain: list) -> dict:
        if not isinstance(project, str) or not project.strip():
            raise ApiError("project 要是專案名稱或路徑")
        if not isinstance(pid, int) or not isinstance(chain, list) or len(chain) > 64:
            raise ApiError("pid 要是整數、chain 要是 [[pid, 執行檔], …]")
        try:
            rows = [(int(p), str(n)) for p, n in chain]
        except (TypeError, ValueError):
            raise ApiError("chain 要是 [[pid, 執行檔], …]") from None
        return {"new": self.server.agents.attach(project, pid, rows)}

    def agent_list(self) -> dict:
        return {"agents": self.server.agents.describe(), "current": sorted(self.server.current_projects())}

    def practice(self, pid: int, on: bool) -> None:
        """The tutorial box of the settings window got or lost the focus."""
        if on:
            self.server.practice_pid = int(pid)
        elif self.server.practice_pid == pid:
            self.server.practice_pid = 0

    def composition_preview(self, pid: int) -> dict | None:
        """Trial typing box (WebView does not draw the composition background): returns {text, highlight}. Only for the process in the foreground, so text typed in other programs does not leak out."""
        from . import winctx

        svc = self.server.focus
        if svc is None or svc.preview is None or winctx.foreground_pid() != pid:
            return None
        text, hl = svc.preview
        return {"text": text, "highlight": hl}

    def terms_projects(self) -> dict:
        return self.shared.user.project_terms()

    def terms_remove_project(self, project: str) -> dict:
        u = self.shared.user
        words = u.project_terms().get(project, [])
        for w in words:
            u.drop_term(project, w)
        self.shared.sync_words()
        self.shared.mark_dirty()
        return {"removed": words}

    def words_forget(self, word: str) -> dict:
        u = self.shared.user
        existed = u.knows(word) or any(e.word == word for es in u.words.values() for e in es)
        u.forget(word)
        self.shared.sync_words()
        self.shared.mark_dirty()
        return {"word": word, "existed": existed}

    # ---- Learning history (history.py) ----

    def history_list(self, limit: int = 300) -> list[dict]:
        from ..history import describe

        self._flush_history()
        out = []
        pending = self.shared.user.history_undone  # taken back with Ctrl+Backspace, but not written yet
        for e in self._store().history(limit):
            lines = describe(e)
            if lines:
                out.append({"id": e["id"], "app": e["app"], "undone": e["undone"] or e["id"] in self.shared.undone or e["time"] in pending, "learned": lines,
                            "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(e["time"]))})
        return out

    def history_undo(self, id: int) -> dict:
        store = self._store()
        self._flush_history()
        e = store.history_entry(id)
        if e is None:
            raise ApiError("找不到這筆紀錄（可能已經超過保留期限）")
        if e["undone"] or id in self.shared.undone or e["time"] in self.shared.user.history_undone:
            self._save()  # if an earlier attempt could not be written
            return {"id": id, "undone": True}
        user = self.shared.user
        last = user._last_entry
        if last is not None and last["time"] == e["time"]:  # what Ctrl+Backspace would undo: undo it the same way, so it cannot be taken back twice
            user.undo_last_commit()
        else:
            user.undo_items(e["items"], e["words"])
        self.shared.undone.add(id)
        self.shared.sync_words()
        self.shared.dirty = True
        self._save()
        return {"id": id, "undone": True}

    def _save(self) -> None:
        if not self.shared.maybe_save(force=True):
            raise ApiError("已經套用，但還沒能寫進檔案（磁碟滿了或檔案被鎖住？）。輸入法會自動再試")

    def _snapshot(self, reason: str) -> Path:
        """The backup before the learning data is replaced: with everything learned so far, also what is still only in memory."""
        store = self._store()
        self.shared.dirty = True
        if not self.shared.maybe_save(force=True):
            raise ApiError("最近學到的還沒能寫進檔案（磁碟滿了或檔案被鎖住？），所以先不動學習資料")
        return store.snapshot(reason)

    def _flush_history(self) -> None:
        """Write records still in memory to the database first."""
        if self.shared.user.history_new:
            self.shared.dirty = True
        if not self.shared.maybe_save(force=True) and self.shared.rewrite:
            raise ApiError("學習資料剛換過，還沒能寫進檔案，所以先不能看或撤銷學習紀錄")  # the file still has those of the old data

    def _replace_user(self, new: UserModel) -> None:
        for svc in self.server.clients.values():  # what they could undo belongs to the old data
            if svc is not None:
                svc.s.last_commit, svc.s.recent = None, type(svc.s.recent)()
        self.shared.replace_user(new)

    def history_clear(self) -> dict:
        if self.shared.rewrite:
            self._flush_history()  # the file still has the history of the old data; fails if it cannot be written
        self.shared.user.history_new = []
        self._store().history_clear()
        return {}

    # ---- Data ----

    def _store(self):
        if self.shared.store is None:
            raise ApiError("這次啟動時讀不到學習資料（檔案被鎖住或磁碟滿了？），檔案沒有被改動。重新登入 Windows 再試一次")
        return self.shared.store

    def data_export(self, path: str) -> dict:
        p = Path(path)
        if not p.is_absolute():
            raise ApiError("path 要是絕對路徑")
        self.shared.user.save(p)
        return {"path": str(p)}

    def data_import(self, path: str) -> dict:
        p = Path(path)
        if not p.is_absolute() or not p.exists():
            raise ApiError("path 要是存在的絕對路徑")
        try:
            new = load_file(p)
        except Exception as e:
            raise ApiError(f"讀不了 {p.name}：{e}") from None
        if not all(isinstance(w, str) for w in (*new.en_words, *new.term_owned)):
            raise ApiError(f"{p.name} 的內容不對，沒有匯入")  # before anything is replaced
        snap = self._snapshot("import")
        self._replace_user(new)
        self._save()
        return {"backup": snap.name}

    def data_backups(self) -> list[dict]:
        return [
            {"name": p.name, "size": p.stat().st_size,
             "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(p.stat().st_mtime))}
            for p in self._store().backups()
        ]

    def data_restore(self, name: str) -> dict:
        store = self._store()
        if not isinstance(name, str) or Path(name).name != name:
            raise ApiError("name 要是備份列表裡的檔名")
        p = store.backup_dir / name
        if not p.exists():
            raise ApiError(f"沒有這個備份：{name}")
        try:
            new = load_file(p)
        except Exception as e:
            raise ApiError(f"備份讀不了：{e}") from None
        snap = self._snapshot("restore")
        self._replace_user(new)
        self._save()
        return {"backup": snap.name}

    def data_learn(self, result: dict, skip: list | None = None) -> dict:
        from .. import textlearn

        try:
            rows = textlearn.check(result)
        except (TypeError, ValueError, KeyError) as e:
            raise ApiError(f"分析結果的格式不對：{e}") from None
        snap = self._snapshot("learn")
        out = textlearn.apply(self.shared.user, rows, self.server.word_ask.worth, frozenset(skip or ()))
        self.shared.sync_words()
        self.shared.dirty = True
        self.shared.maybe_save(force=True)  # if it fails it is tried again; an error here would make the user learn the same text twice
        return {"backup": snap.name, **out}

    def data_reset(self, confirm: str = "") -> dict:
        if confirm != "reset":
            raise ApiError('要清空學習資料，請帶 confirm="reset"')
        snap = self._snapshot("reset")
        self._replace_user(UserModel(self.shared.user.config))
        self._save()
        return {"backup": snap.name}

    # ---- Typing log ----

    def stats_summary(self, days: int = 30) -> dict:
        out = self.shared.typing_log.summary(days=max(1, min(int(days), 365)))
        out["enabled"] = self.settings.typing_log_on
        rate = getattr(self.shared.engine, "typo_rate", None)
        out["typo"] = {"scale": self.shared.engine.typo_scale, "rate": rate.rate if rate is not None else None}
        return out

    def stats_problems(self, limit: int = 50, kind: str | None = None) -> list[dict]:
        return self.shared.typing_log.problems(limit=max(1, min(int(limit), 500)), kind=kind)

    def stats_export(self, path: str, samples: bool = False, drop: list | None = None) -> dict:
        import json

        data = self.shared.typing_log.export(samples=bool(samples), drop=drop)
        Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return {"path": path, "problems": len(data.get("problems", []))}

    def stats_clear(self, confirm: str = "") -> dict:
        if confirm != "clear":
            raise ApiError('要清除打字紀錄，請帶 confirm="clear"')
        self.shared.typing_log.clear()
        return {"cleared": True}

    # ---- Diagnostics ----

    def diag(self, lines: int = 50) -> dict:
        dlls = dll_kinds()
        tail: list[str] = []
        if self.log_path is not None and self.log_path.exists():
            with open(self.log_path, encoding="utf-8", errors="replace") as f:
                tail = f.read().splitlines()[-max(1, min(int(lines), 1000)):]
        u = self.shared.user
        return {
            "version": VERSION,
            "lm": self.shared.engine.lm is not None,
            "rerank": self.shared.engine.reranker is not None,
            "pid": os.getpid(),
            "python": sys.version.split()[0],
            "data_dir": str(self.data_dir),
            "clients": len(self.server.clients),
            "user_model": {
                "clock": u.clock,
                "keys": sum(len(getattr(u, n).data) for n in ("uni", "bi", "typo_word")),
                "user_words": sum(len(es) for es in u.words.values()),
            },
            "dll": dlls,
            "log": tail,
        }
