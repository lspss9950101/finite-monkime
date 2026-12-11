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
| data.export | path | 匯出成 JSON |
| data.import | path | 從匯出的 JSON 或備份檔匯入（先留一份備份） |
| data.backups | | 備份列表 |
| data.restore | name | 從備份還原（先留一份備份） |
| data.reset | confirm="reset" | 清空學習資料（先留一份備份） |
| diag | lines? | 版本、資料夾、DLL、最近的記錄 |
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from ..learning import UserModel
from ..store import load_file
from .settings import USER_KEYS, Settings, _valid

if TYPE_CHECKING:
    from .server import Server

log = logging.getLogger("monkime.api")

VERSION = "0.1.0"
MCP_WRITE = {"ping", "words.add"}
MCP_READ = {"words.list"}
PIME_DIR = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "PIME"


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
            "data.export": self.data_export,
            "data.import": self.data_import,
            "data.backups": self.data_backups,
            "data.restore": self.data_restore,
            "data.reset": self.data_reset,
            "diag": self.diag,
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
        bad = [k for k, v in values.items() if k not in USER_KEYS or (v is not None and not _valid(k, v))]
        if bad:
            raise ApiError(f"這些設定不認得或值不對：{', '.join(bad)}")
        try:
            data = json.loads(sf.path.read_text(encoding="utf-8")) if sf.path.exists() else {}
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}  # 檔案壞了：用這次的值重寫
        for k, v in values.items():
            if v is None:
                data.pop(k, None)
            else:
                data[k] = v
        sf.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = sf.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, sf.path)
        sf.refresh(force=True)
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

    def words_add(self, word: str, reading: list[str] | None = None) -> dict:
        if not isinstance(word, str) or not 2 <= len(word) <= 12:
            raise ApiError("word 要是 2 到 12 個字")
        if reading is None:
            from ..reverse import ReverseLookupError, sentence_to_syllables

            try:
                reading = [base for base, _ in sentence_to_syllables(word, self.shared.engine.dict)]
            except ReverseLookupError as e:
                raise ApiError(f"查不到讀音，請給 reading：{e}") from None
        if not isinstance(reading, list) or len(reading) != len(word) or not all(isinstance(r, str) for r in reading):
            raise ApiError("reading 要是注音音節的陣列，長度和字數一樣")
        u = self.shared.user
        before = u.version
        u.add_word(word, tuple(reading), explicit=True)
        known = any(e.word == word for entries in u.words.values() for e in entries)
        if not known:
            raise ApiError("讀音無法解析")
        self.shared.mark_dirty()
        return {"word": word, "reading": reading, "added": u.version != before}

    def words_forget(self, word: str) -> dict:
        u = self.shared.user
        existed = u.knows(word) or any(e.word == word for es in u.words.values() for e in es)
        u.forget(word)
        self.shared.mark_dirty()
        return {"word": word, "existed": existed}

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

    # ---- 診斷 ----

    def diag(self, lines: int = 50) -> dict:
        dlls = {}
        for arch in ("x64", "x86"):
            dll = PIME_DIR / arch / "PIMETextService.dll"
            if dll.exists():
                orig = dll.with_name("PIMETextService.dll.orig")
                # install_pime.py --dll 換 DLL 時會把官方的留成 .orig
                ours = orig.exists() and orig.read_bytes() != dll.read_bytes()
                dlls[arch] = {
                    "path": str(dll),
                    "kind": "finite-monkime" if ours else "official",
                    "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(dll.stat().st_mtime)),
                }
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
