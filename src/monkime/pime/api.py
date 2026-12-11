"""本機 API：設定視窗、命令列工具、MCP 橋接透過 named pipe（monkime.pipe）呼叫後端。

請求 {"method": "...", "params": {...}, "origin": "local" | "mcp"}，回應 {"ok": true, "result": ...}
或 {"ok": false, "error": "說明"}。每個請求都拿 Shared.lock（和按鍵處理同一把），不會和打字互相干擾。

MCP（agent）來的請求另外檢查設定：mcp_enabled 關著全部拒絕；開著也只能用 MCP_WRITE 裡低風險的方法，
讀學習資料（MCP_READ）還要 mcp_read。origin 是呼叫端自己報的：這道關卡是限制「agent 透過 MCP 工具能做什麼」，
不是防同一個帳號下的惡意程式（那種程式本來就能直接改資料夾裡的檔案）。

| 方法 | 參數 | 說明 |
|---|---|---|
| ping | | 版本、行程 |
| settings.get | | 目前的設定值、預設值、完整外觀 |
| settings.set | values | 改設定（值為 null 表示回到預設），寫回 settings.json |
| modes.list | | 各程式記住的中英模式 |
| modes.set | app, mode | mode："en"、"zh"，或 null 忘記 |
| words.list | query?, limit? | 使用者詞（明確加入／自動學到）與常用詞 |
| words.add | word, reading? | 加詞；reading 是注音音節的陣列，省略時從詞庫反查 |
| words.forget | word | 忘記一個詞（計數、搭配、使用者詞） |
| terms.add | project, terms | 專案用詞（MCP）：terms 是 [{"word", "reading"?}]，reading 是注音音節陣列或用空白分開的字串 |
| terms.sync | project, terms | 讓這個專案的用詞剛好等於 terms（多的加、少的移除；只移除因專案才加的詞） |
| terms.projects | | 各專案的用詞 |
| terms.remove_project | project | 拿掉一個專案的所有用詞 |
| agent.attach | project, pid, chain | MCP 橋接程式報到：chain 是往上的行程 [[pid, 執行檔], …]（pime/agents.py） |
| agent.list | | 目前記得的 agent（專案、在哪個程式裡） |
| composition.preview | pid | 目前的組字文字與目前分段（設定視窗的試打區自己畫底色）；只有前景視窗是 pid 這個行程時才回傳 |
| history.list | limit? | 學習紀錄（設定 learn_history；新的在前）：每筆的時間、程式、學到什麼、撤銷了沒 |
| history.undo | id | 撤銷一筆學習紀錄 |
| history.clear | | 清掉所有學習紀錄（學到的東西不變） |
| data.export | path | 匯出成 JSON |
| data.import | path | 從匯出的 JSON 或備份檔匯入（先留一份備份） |
| data.backups | | 備份列表 |
| data.restore | name | 從備份還原（先留一份備份） |
| data.reset | confirm="reset" | 清空學習資料（先留一份備份） |
| diag | lines? | 版本、資料夾、DLL、最近的記錄 |
| stats.summary | days? | 打字統計：各版本、每天、最近 7 天與全部（首選直接送出率、每句修正…） |
| stats.problems | limit?, kind? | 值得分析的問題（同樣的合併計數，次數多的在前） |
| stats.clear | confirm="clear" | 清除打字紀錄 |
"""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from ..learning import UserModel, is_english_word
from ..store import load_file
from .dll import dll_kinds
from .settings import USER_KEYS, Settings, update_file

if TYPE_CHECKING:
    from .server import Server

log = logging.getLogger("monkime.api")

VERSION = "0.1.0"
MCP_WRITE = {"ping", "words.add", "terms.add", "terms.sync", "agent.attach"}
MCP_READ = {"words.list"}


class ApiError(Exception):
    """給呼叫端看的錯誤（訊息原樣回傳）。"""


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
            "history.list": self.history_list,
            "history.undo": self.history_undo,
            "history.clear": self.history_clear,
            "data.export": self.data_export,
            "data.import": self.data_import,
            "data.backups": self.data_backups,
            "data.restore": self.data_restore,
            "data.reset": self.data_reset,
            "diag": self.diag,
            "stats.summary": self.stats_summary,
            "stats.problems": self.stats_problems,
            "stats.clear": self.stats_clear,
        }

    @property
    def shared(self):
        return self.server.shared

    @property
    def settings(self) -> Settings:
        return self.server.settings

    # ---- 分派 ----

    def dispatch(self, req: dict) -> dict:
        method = req.get("method")
        params = req.get("params") or {}
        origin = req.get("origin", "local")
        fn = self.methods.get(method) if isinstance(method, str) else None
        if fn is None:
            return {"ok": False, "error": f"沒有這個方法：{method}"}
        if not isinstance(params, dict):
            return {"ok": False, "error": "params 要是物件"}
        with self.shared.lock:
            if origin != "local":
                denied = self._check_mcp(method)
                if denied:
                    log.info("拒絕 %s 的 %s：%s", origin, method, denied)
                    return {"ok": False, "error": denied}
            try:
                return {"ok": True, "result": fn(**params)}
            except ApiError as e:
                return {"ok": False, "error": str(e)}
            except TypeError as e:  # 參數不對
                return {"ok": False, "error": f"參數錯誤：{e}"}
            except Exception as e:
                log.exception("本機 API %s 失敗", method)
                return {"ok": False, "error": f"內部錯誤：{e}"}

    def _check_mcp(self, method: str) -> str | None:
        if self.server.settings_file is not None:
            self.server.settings_file.refresh()
        if not self.settings.mcp_enabled:
            return "MCP 沒有開啟（設定裡的 mcp_enabled）"
        if method in MCP_WRITE:
            return None
        if method in MCP_READ:
            return None if self.settings.mcp_read else "讀取學習資料要另外開啟（設定裡的 mcp_read）"
        return f"agent 不能用 {method}"

    # ---- 一般 ----

    def ping(self) -> dict:
        return {"version": VERSION, "pid": os.getpid()}

    # ---- 設定 ----

    def settings_get(self) -> dict:
        d = Settings()
        return {
            "values": {k: getattr(self.settings, k) for k in USER_KEYS},
            "defaults": {k: getattr(d, k) for k in USER_KEYS},
            "style": self.settings.full_style(),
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
        sf.refresh(force=True)
        self.server.sync_engine()
        return self.settings_get()

    # ---- 中英模式 ----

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

    # ---- 詞 ----

    def words_list(self, query: str = "", limit: int = 200) -> dict:
        u = self.shared.user
        limit = max(1, min(int(limit), 5000))
        user_words = [
            {"word": e.word, "reading": list(bases), "auto": e.word in u.auto_words, "freq": e.freq}
            for bases, entries in u.words.items() for e in entries if query in e.word
        ]
        user_words += [{"word": w, "reading": [], "auto": False, "freq": None} for w in sorted(u.en_words) if query in w]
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
        """檢查詞並決定讀音（沒給就從詞庫反查）；不合就丟 ApiError。英文詞不需要讀音（回傳空的）。"""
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
            except ReverseLookupError as e:
                raise ApiError(f"「{word}」查不到讀音，請給 reading：{e}") from None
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
            u.add_word(word, tuple(reading), explicit=True)
        u.claim(word)  # 自己加的專案用詞：到處都有效
        if not u.has_word(word):
            raise ApiError("讀音無法解析")
        self.shared.sync_words()
        self.shared.mark_dirty()
        return {"word": word, "reading": reading, "added": u.version != before}

    def _terms(self, project: object, terms: object) -> list[tuple[str, list[str] | None, str | None]]:
        """[(詞, 讀音, 錯誤)]"""
        if not isinstance(project, str) or not project.strip():
            raise ApiError("project 要是專案名稱或路徑")
        if not isinstance(terms, list) or len(terms) > 2000:
            raise ApiError("terms 要是陣列（最多 2000 個）")
        out = []
        for t in terms:
            if isinstance(t, str):
                t = {"word": t}
            word = t.get("word") if isinstance(t, dict) else None
            try:
                out.append((word, self._reading(word, t.get("reading")), None))
            except ApiError as e:
                out.append((str(word), None, str(e)))
        return out

    def terms_add(self, project: str, terms: list) -> dict:
        u = self.shared.user
        result: dict[str, list] = {"added": [], "exists": [], "errors": []}
        for word, reading, err in self._terms(project, terms):
            if err:
                result["errors"].append(err)
                continue
            status = u.add_term(project, word, tuple(reading))
            if status == "bad":
                result["errors"].append(f"「{word}」的讀音無法解析")
            else:
                result[status].append(word)
        self.shared.sync_words()
        self.shared.mark_dirty()
        return result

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

    def composition_preview(self, pid: int) -> dict | None:
        """試打區（WebView 不畫組字的底色）：回傳 {text, highlight}。只給正在前景的那個行程，別的程式打的字不外流。"""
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

    # ---- 學習紀錄（history.py）----

    def history_list(self, limit: int = 300) -> list[dict]:
        from ..history import describe

        self._flush_history()
        out = []
        for e in self._store().history(limit):
            lines = describe(e)
            if lines:
                out.append({"id": e["id"], "app": e["app"], "undone": e["undone"], "learned": lines,
                            "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(e["time"]))})
        return out

    def history_undo(self, id: int) -> dict:
        store = self._store()
        self._flush_history()
        e = store.history_entry(id)
        if e is None:
            raise ApiError("找不到這筆紀錄（可能已經超過保留期限）")
        if e["undone"]:
            return {"id": id, "undone": True}
        self.shared.user.undo_items(e["items"], e["words"])
        store.history_mark_undone(id)
        self.shared.sync_words()
        self.shared.mark_dirty()
        return {"id": id, "undone": True}

    def _flush_history(self) -> None:
        """還在記憶體的紀錄先寫進資料庫。"""
        if self.shared.user.history_new:
            self.shared.dirty = True
        self.shared.maybe_save(force=True)

    def history_clear(self) -> dict:
        self.shared.user.history_new = []
        self._store().history_clear()
        return {}

    # ---- 資料 ----

    def _store(self):
        if self.shared.store is None:
            raise ApiError("這個後端沒有存檔（測試模式）")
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
        snap = self._store().snapshot("import")
        self.shared.replace_user(new)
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
        snap = store.snapshot("restore")
        self.shared.replace_user(new)
        return {"backup": snap.name}

    def data_reset(self, confirm: str = "") -> dict:
        if confirm != "reset":
            raise ApiError('要清空學習資料，請帶 confirm="reset"')
        snap = self._store().snapshot("reset")
        self.shared.replace_user(UserModel(self.shared.user.config))
        return {"backup": snap.name}

    # ---- 打字紀錄 ----

    def stats_summary(self, days: int = 30) -> dict:
        out = self.shared.typing_log.summary(days=max(1, min(int(days), 365)))
        out["enabled"] = self.settings.typing_log
        rate = getattr(self.shared.engine, "typo_rate", None)
        out["typo"] = {"scale": self.shared.engine.typo_scale, "rate": rate.rate if rate is not None else None}
        return out

    def stats_problems(self, limit: int = 50, kind: str | None = None) -> list[dict]:
        return self.shared.typing_log.problems(limit=max(1, min(int(limit), 500)), kind=kind)

    def stats_clear(self, confirm: str = "") -> dict:
        if confirm != "clear":
            raise ApiError('要清除打字紀錄，請帶 confirm="clear"')
        self.shared.typing_log.clear()
        return {"cleared": True}

    # ---- 診斷 ----

    def diag(self, lines: int = 50) -> dict:
        dlls = dll_kinds()
        tail: list[str] = []
        if self.log_path is not None and self.log_path.exists():
            with open(self.log_path, encoding="utf-8", errors="replace") as f:
                tail = f.read().splitlines()[-max(1, min(int(lines), 1000)):]
        u = self.shared.user
        return {
            "version": VERSION,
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
