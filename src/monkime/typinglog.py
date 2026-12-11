"""打字紀錄：統計（只有次數）與值得分析的問題（只存出問題的那一小段）。

存在 %APPDATA%\\finite-monkime\\typing_log.sqlite，和學習資料分開：可以單獨關閉、清除。

- daily：每天 × 版本的次數（句數、首選直接送出、選字、改分段、刪字重打…），不存任何文字
- problems：同樣的問題合併計數（kind + sig），只留最近一次的例子（出問題那段的按鍵與前後的字）

哪些算「問題」由 session.py 決定（見 Session.report）：
- retype_unknown：刪掉重打、看得出是打錯，但打錯校正表沒有這種錯法
- retype_known：校正表有這種錯法，首選卻沒轉對（已經學成習慣的不記）
- reverted_correction：打錯校正的結果被你換掉
- resegment：要改分段長度才對
- pick_far：要翻到第二頁以後才找到
- abandon：改過還是放棄（Esc 清掉）

ratings：自動提問的回答（很卡／還好／沒回答），見 pime/askrate.py；kv：提問的狀態（頻率、各類問題的把握）。
"""

from __future__ import annotations

import datetime as _dt
import json
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path

COUNTERS = ("sentences", "first_ok", "chars", "keys", "picks", "far_picks", "resizes", "retypes",
            "mid_deletes", "toggles", "cancels", "undos")
MAX_PROBLEMS = 2000
KIND_NAMES = {
    "retype_unknown": "沒見過的打錯",
    "retype_known": "打錯沒校正對",
    "reverted_correction": "校正被改掉",
    "resegment": "分段不對",
    "pick_far": "候選排太後面",
    "abandon": "改了還是放棄",
    "many_edits": "改了很多次",
}
ANSWERS = ("bad", "ok", "mute", "ignored")


@dataclass
class Report:
    """一次組字（送出或放棄）的結果。"""

    committed: bool = True
    chars: int = 0
    keys: int = 0
    picks: int = 0
    far_picks: int = 0
    resizes: int = 0
    retypes: int = 0
    mid_deletes: int = 0
    toggles: int = 0
    undo: bool = False
    problems: list[dict] = field(default_factory=list)  # {"kind", "sig", "sample": {...}}

    @property
    def first_ok(self) -> bool:
        return not (self.picks or self.resizes or self.retypes or self.mid_deletes or self.toggles)


def _today() -> str:
    return _dt.date.today().isoformat()


class TypingLog:
    def __init__(self, path: Path | str | None, version: str = ""):
        self.path = Path(path) if path is not None else None
        self.version = version
        self.enabled = True
        self._daily: dict[tuple[str, str], dict[str, int]] = {}  # 還沒寫進檔案的
        self._problems: list[tuple[str, str, str, str]] = []  # (kind, sig, sample_json, time)
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(self.path, check_same_thread=False)
            cols = ", ".join(f"{c} INTEGER NOT NULL DEFAULT 0" for c in COUNTERS)
            self._db.execute(f"CREATE TABLE IF NOT EXISTS daily (day TEXT, version TEXT, {cols}, PRIMARY KEY (day, version))")
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS problems (kind TEXT, sig TEXT, count INTEGER, first_seen TEXT, "
                "last_seen TEXT, version TEXT, sample TEXT, PRIMARY KEY (kind, sig))"
            )
            self._db.execute("CREATE TABLE IF NOT EXISTS ratings (time TEXT, version TEXT, kind TEXT, sig TEXT, answer TEXT)")
            self._db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
            self._db.commit()
        self._kv: dict[str, str] = {}  # 沒有檔案時（測試）用記憶體

    # ---- 自動提問：回答與狀態（少量，直接寫檔）----

    def add_rating(self, kind: str, sig: str, answer: str) -> None:
        if answer not in ANSWERS or self._db is None:
            return
        now = _dt.datetime.now().isoformat(timespec="seconds")
        with self._lock:
            self._db.execute("INSERT INTO ratings VALUES (?, ?, ?, ?, ?)", (now, self.version, kind, sig, answer))
            self._db.commit()

    def ratings_summary(self) -> dict[str, dict[str, int]]:
        if self._db is None:
            return {}
        out: dict[str, dict[str, int]] = {}
        for kind, answer, n in self._db.execute("SELECT kind, answer, COUNT(*) FROM ratings GROUP BY kind, answer"):
            out.setdefault(kind, dict.fromkeys(ANSWERS, 0))[answer] = n
        return out

    def get_state(self, key: str) -> dict:
        if self._db is None:
            raw = self._kv.get(key)
        else:
            row = self._db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
            raw = row[0] if row else None
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            return {}

    def set_state(self, key: str, value: dict) -> None:
        raw = json.dumps(value, ensure_ascii=False)
        if self._db is None:
            self._kv[key] = raw
            return
        with self._lock:
            self._db.execute("INSERT INTO kv VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, raw))
            self._db.commit()

    # ---- 寫入（打字時：只放進記憶體，flush 才寫檔）----

    def add(self, report: Report) -> None:
        if not self.enabled:
            return
        with self._lock:
            row = self._daily.setdefault((_today(), self.version), dict.fromkeys(COUNTERS, 0))
            if report.undo:
                row["undos"] += 1
                return
            if report.committed:
                row["sentences"] += 1
                row["first_ok"] += report.first_ok
                row["chars"] += report.chars
                row["keys"] += report.keys
            else:
                row["cancels"] += 1
            for k in ("picks", "far_picks", "resizes", "retypes", "mid_deletes", "toggles"):
                row[k] += getattr(report, k)
            now = _dt.datetime.now().isoformat(timespec="seconds")
            for p in report.problems:
                self._problems.append((p["kind"], p["sig"], json.dumps(p.get("sample", {}), ensure_ascii=False), now))

    def flush(self) -> None:
        if self._db is None:
            return
        with self._lock:
            daily, self._daily = self._daily, {}
            problems, self._problems = self._problems, []
        if not daily and not problems:
            return
        db = self._db
        for (day, version), row in daily.items():
            db.execute("INSERT OR IGNORE INTO daily (day, version) VALUES (?, ?)", (day, version))
            db.execute(
                f"UPDATE daily SET {', '.join(f'{c} = {c} + ?' for c in COUNTERS)} WHERE day = ? AND version = ?",
                (*[row[c] for c in COUNTERS], day, version),
            )
        for kind, sig, sample, now in problems:
            db.execute(
                "INSERT INTO problems VALUES (?, ?, 1, ?, ?, ?, ?) ON CONFLICT (kind, sig) DO UPDATE SET "
                "count = count + 1, last_seen = excluded.last_seen, version = excluded.version, sample = excluded.sample",
                (kind, sig, now, now, self.version, sample),
            )
        n = db.execute("SELECT COUNT(*) FROM problems").fetchone()[0]
        if n > MAX_PROBLEMS:  # 太多時丟掉次數少又舊的
            db.execute(
                "DELETE FROM problems WHERE rowid IN (SELECT rowid FROM problems ORDER BY count, last_seen LIMIT ?)",
                (n - MAX_PROBLEMS,),
            )
        db.commit()

    # ---- 讀取（設定視窗、分析腳本）----

    def summary(self, days: int = 30) -> dict:
        self.flush()
        if self._db is None:
            return {"enabled": self.enabled, "version": self.version, "versions": [], "days": [], "totals": {}, "ratings": {}}
        db = self._db
        cols = ", ".join(f"SUM({c})" for c in COUNTERS)

        def rows(sql: str, args=()) -> list[dict]:
            out = []
            for r in db.execute(sql, args):
                d = dict(zip(("key", "first_day", "last_day", *COUNTERS), r))
                out.append(_derive(d))
            return out

        since = (_dt.date.today() - _dt.timedelta(days=days - 1)).isoformat()
        versions = rows(f"SELECT version, MIN(day), MAX(day), {cols} FROM daily GROUP BY version ORDER BY MIN(day)")
        per_day = rows(f"SELECT day, day, day, {cols} FROM daily WHERE day >= ? GROUP BY day ORDER BY day", (since,))
        week = (_dt.date.today() - _dt.timedelta(days=6)).isoformat()
        totals = {
            "week": (rows(f"SELECT 'week', MIN(day), MAX(day), {cols} FROM daily WHERE day >= ?", (week,)) or [{}])[0],
            "all": (rows(f"SELECT 'all', MIN(day), MAX(day), {cols} FROM daily") or [{}])[0],
        }
        return {"enabled": self.enabled, "version": self.version, "versions": versions, "days": per_day, "totals": totals,
                "ratings": self.ratings_summary()}

    def problems(self, limit: int = 50, kind: str | None = None) -> list[dict]:
        self.flush()
        if self._db is None:
            return []
        sql = "SELECT kind, sig, count, first_seen, last_seen, version, sample FROM problems"
        args: tuple = ()
        if kind:
            sql += " WHERE kind = ?"
            args = (kind,)
        sql += " ORDER BY count DESC, last_seen DESC LIMIT ?"
        out = []
        for kind_, sig, count, first, last, version, sample in self._db.execute(sql, (*args, limit)):
            out.append({"kind": kind_, "name": KIND_NAMES.get(kind_, kind_), "sig": sig, "count": count,
                        "first_seen": first, "last_seen": last, "version": version, "sample": json.loads(sample or "{}")})
        return out

    def clear(self) -> None:
        with self._lock:
            self._daily.clear()
            self._problems.clear()
            self._kv.clear()
        if self._db is not None:
            for table in ("daily", "problems", "ratings", "kv"):
                self._db.execute(f"DELETE FROM {table}")
            self._db.commit()

    def close(self) -> None:
        self.flush()
        if self._db is not None:
            self._db.close()
            self._db = None


def _derive(d: dict) -> dict:
    """比例：首選直接送出、每句修正、每字按鍵。"""
    for c in COUNTERS:
        d[c] = d.get(c) or 0
    n = d["sentences"]
    edits = d["picks"] + d["resizes"] + d["retypes"] + d["mid_deletes"] + d["toggles"]
    d["edits"] = edits
    d["first_ok_rate"] = d["first_ok"] / n if n else None
    d["edits_per_sentence"] = edits / n if n else None
    d["keys_per_char"] = d["keys"] / d["chars"] if d["chars"] else None
    return d


def version_tag(root: Path | None = None, lm: bool = False, rerank: bool = False) -> str:
    """版本標記：git commit（讀 .git，不跑 git）＋有沒有通用語言模型、重排。"""
    root = root or Path(__file__).resolve().parents[2]
    commit = ""
    try:
        head = (root / ".git" / "HEAD").read_text(encoding="utf-8").strip()
        if head.startswith("ref:"):
            ref = head.split(maxsplit=1)[1]
            p = root / ".git" / ref
            if p.exists():
                commit = p.read_text(encoding="utf-8").strip()
            else:  # packed-refs
                for line in (root / ".git" / "packed-refs").read_text(encoding="utf-8").splitlines():
                    if line.endswith(" " + ref):
                        commit = line.split()[0]
        else:
            commit = head
    except OSError:
        pass
    tag = commit[:7] or "dev"
    return tag + ("+lm" if lm else "") + ("+rr" if rerank else "")
