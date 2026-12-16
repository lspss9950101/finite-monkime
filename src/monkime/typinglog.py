"""Typing log: counts (numbers only) and problems worth analyzing (only the short stretch where the problem happened is saved).

Stored in %APPDATA%\\finite-monkime\\typing_log.sqlite, separate from the learning data: it can be turned off or cleared on its own.

- daily: counts per day x version (sentences, first candidate committed directly, picks, resizes, deletes and retypes, ...). No text is stored.
- problems: identical problems are merged and counted (kind + sig); only the latest example is kept (the keys of the stretch where it went wrong, and the characters around it)

session.py decides which cases count as problems (see Session.report):
- retype_unknown: deleted and retyped, clearly a typo, but the typo-correction table has no such typo pattern
- retype_known: the correction table has this typo pattern, but the first candidate was not converted correctly (not recorded once it has become a learned habit)
- reverted_correction: a typo correction was replaced by you
- resegment: the segment length should have been changed
- pick_far: you had to go past the second page to find it
- abandon: edited and still gave up (cleared with Esc)
- after_commit: sent, then deleted in the document and typed again with other characters (aftercommit.py)
- not_found: looked up in the candidate list and then deleted: what was wanted was not there

ratings: answers to the automatic questions (too laggy / fine / no answer), see pime/askrate.py; kv: the state of the questions (frequency, confidence for each problem kind).
"""

from __future__ import annotations

import datetime as _dt
import json
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path

COUNTERS = ("sentences", "first_ok", "chars", "keys", "picks", "far_picks", "resizes", "retypes",
            "mid_deletes", "toggles", "cancels", "undos", "after_fixes")
MAX_PROBLEMS = 2000
KIND_NAMES = {
    "retype_unknown": "沒見過的打錯",
    "retype_known": "打錯沒校正對",
    "reverted_correction": "校正被改掉",
    "resegment": "分段不對",
    "pick_far": "候選排太後面",
    "abandon": "改了還是放棄",
    "many_edits": "改了很多次",
    "after_commit": "送出後才改",
    "not_found": "候選裡沒有要的字",
}
ANSWERS = ("bad", "ok", "mute", "ignored")


@dataclass
class Report:
    """Result of one composition (committed or abandoned)."""

    committed: bool = True
    chars: int = 0
    keys: int = 0
    picks: int = 0
    far_picks: int = 0
    resizes: int = 0
    retypes: int = 0
    mid_deletes: int = 0
    toggles: int = 0
    after_fixes: int = 0  # this commit corrects a word of an earlier one
    not_ok: int = 0  # earlier sentences counted in first_ok that turned out to be wrong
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
        self._daily: dict[tuple[str, str], dict[str, int]] = {}  # not yet written to the file
        self._problems: list[tuple[str, str, str, str]] = []  # (kind, sig, sample_json, time)
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(self.path, check_same_thread=False)
            cols = ", ".join(f"{c} INTEGER NOT NULL DEFAULT 0" for c in COUNTERS)
            self._db.execute(f"CREATE TABLE IF NOT EXISTS daily (day TEXT, version TEXT, {cols}, PRIMARY KEY (day, version))")
            have = {r[1] for r in self._db.execute("PRAGMA table_info(daily)")}
            for c in COUNTERS:
                if c not in have:  # a file from before this counter existed
                    self._db.execute(f"ALTER TABLE daily ADD COLUMN {c} INTEGER NOT NULL DEFAULT 0")
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS problems (kind TEXT, sig TEXT, count INTEGER, first_seen TEXT, "
                "last_seen TEXT, version TEXT, sample TEXT, PRIMARY KEY (kind, sig))"
            )
            self._db.execute("CREATE TABLE IF NOT EXISTS ratings (time TEXT, version TEXT, kind TEXT, sig TEXT, answer TEXT)")
            self._db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
            self._db.commit()
        self._kv: dict[str, str] = {}  # in-memory storage when there is no file (tests)

    # ---- Auto-question answers and state (small amounts, written directly to the file) ----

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

    # ---- Writes (while typing: kept in memory only; written to the file on flush) ----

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
                row["first_ok"] += report.first_ok - report.not_ok
                row["chars"] += report.chars
                row["keys"] += report.keys
            else:
                row["cancels"] += 1
            for k in ("picks", "far_picks", "resizes", "retypes", "mid_deletes", "toggles", "after_fixes"):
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
        try:
            self._write(daily, problems)
        except Exception:  # keep them for the next time
            self._db.rollback()
            with self._lock:
                for key, row in daily.items():
                    now = self._daily.setdefault(key, dict.fromkeys(COUNTERS, 0))
                    for c in COUNTERS:
                        now[c] += row[c]
                self._problems = (problems + self._problems)[-MAX_PROBLEMS:]
            raise

    def _write(self, daily: dict, problems: list) -> None:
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
        if n > MAX_PROBLEMS:  # when there are too many, drop the ones with low counts that are also old
            db.execute(
                "DELETE FROM problems WHERE rowid IN (SELECT rowid FROM problems ORDER BY count, last_seen LIMIT ?)",
                (n - MAX_PROBLEMS,),
            )
        db.commit()

    # ---- Reads (settings window, analysis scripts) ----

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

    def export(self, samples: bool = False, drop: list | None = None) -> dict:
        """For the settings window's export (and scripts/analyze_typing_log.py --json).
        Without samples: numbers only (per day x version, per problem kind, answers); nothing that was typed, not even the signatures.
        With samples: also every problem with its example, except the (kind, sig) pairs in drop (removed by the user in the preview)."""
        self.flush()
        out = {"format": "finite-monkime-typing-log", "format_version": 1, "version": self.version,
               "exported": _dt.datetime.now().isoformat(timespec="seconds"), "summary": self.summary(days=365), "problem_kinds": {}}
        if self._db is not None:
            for kind, kinds, total in self._db.execute("SELECT kind, COUNT(*), SUM(count) FROM problems GROUP BY kind"):
                out["problem_kinds"][kind] = {"name": KIND_NAMES.get(kind, kind), "kinds": kinds, "total": total}
        if samples:
            gone = {(k, s) for k, s in (drop or [])}
            out["problems"] = [p for p in self.problems(limit=MAX_PROBLEMS) if (p["kind"], p["sig"]) not in gone]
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
    """Ratios: first candidate committed directly, corrections per sentence, keystrokes per character."""
    for c in COUNTERS:
        d[c] = d.get(c) or 0
    n = d["sentences"]
    edits = d["picks"] + d["resizes"] + d["retypes"] + d["mid_deletes"] + d["toggles"] + d["after_fixes"]
    d["edits"] = edits
    d["first_ok_rate"] = d["first_ok"] / n if n else None
    d["edits_per_sentence"] = edits / n if n else None
    d["keys_per_char"] = d["keys"] / d["chars"] if d["chars"] else None
    return d


def version_tag(root: Path | None = None, lm: bool = False, rerank: bool = False) -> str:
    """Version tag: git commit (reads .git, does not run git) + whether the general language model and reranking are enabled."""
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
    if not commit:  # installed builds have no .git
        from . import __version__

        commit = "v" + __version__
        return commit + ("+lm" if lm else "") + ("+rr" if rerank else "")
    tag = commit[:7]
    return tag + ("+lm" if lm else "") + ("+rr" if rerank else "")
