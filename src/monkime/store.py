"""SQLite storage for the user model: only the items that changed are written (unlike rewriting the whole JSON each time, a growing file does not slow down typing).

Decoding reads the in-memory UserModel (unchanged); this module only handles loading and saving.
- cells: every cell of every Decayed count table (table, key, app, context) -> (value, last-update clock). The key is JSON (tuples are stored as lists)
- meta: the clock, learning parameters, the user's new words, candidate new words, and other small data (JSON; the whole record is overwritten on each save)
- history: learning history (present only when the learn_history setting is on; history.py), kept for 30 days
- saving uses transactions, so a crash does not corrupt anything; WAL mode lets other processes such as the settings window read at the same time
- backups in backups/: one before the first save of each day (the last 7 days are kept; before that, one per week for 4 weeks);
  one more before an import, restore, or reset (pre-*, the last 5 are kept)
- on first use, the old user_model.json is migrated automatically (the original file is renamed and kept)

UserModel.to_json / from_json are kept for export and import.
"""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import re
import time
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path

from .completion import CompletionModel
from .online import OnlineWeights
from .learning import TABLE_NAMES, Decayed, Entry, LearnConfig, UserModel, _dec, _enc

log = logging.getLogger("monkime.store")

SCHEMA_VERSION = 1
KEEP_DAILY = 7
KEEP_WEEKLY = 4
KEEP_PRE = 5
_DAILY = re.compile(r"^daily-(\d{4}-\d{2}-\d{2})\.sqlite$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cells (
    tbl TEXT NOT NULL, key TEXT NOT NULL, app TEXT NOT NULL, ctx TEXT NOT NULL,
    v REAL NOT NULL, t REAL NOT NULL,
    PRIMARY KEY (tbl, key, app, ctx)
);
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, time REAL NOT NULL, app TEXT NOT NULL,
    items TEXT NOT NULL, words TEXT NOT NULL, undone INTEGER NOT NULL DEFAULT 0
);
"""


def _key(k: object) -> str:
    return json.dumps(_enc(k), ensure_ascii=False)


class UserStore:
    def __init__(self, path: str | Path, read_only: bool = False):
        self.path = Path(path)
        self.read_only = read_only  # for reading a backup: never modifies the file (not even the WAL marker)
        self.db: sqlite3.Connection | None = None

    # ---- Connection ----

    def _open(self) -> sqlite3.Connection:
        if self.db is None and self.read_only:
            self.db = sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False)
        if self.db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.path, check_same_thread=False)
            try:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA synchronous=NORMAL")
                db.executescript(_SCHEMA)
            except sqlite3.DatabaseError:
                db.close()  # do not keep the connection open (on Windows it locks the file, so it cannot be moved)
                raise
            self.db = db
        return self.db

    def close(self) -> None:
        if self.db is not None:
            self.db.close()
            self.db = None

    # ---- Loading ----

    def load(self) -> UserModel | None:
        """Read the user model; returns None if the database has no data yet."""
        db = self._open()
        try:
            rows = list(db.execute("SELECT name, value FROM meta"))
        except sqlite3.OperationalError:
            if not self.read_only:
                raise  # "no data yet" here would replace what the file holds
            return None  # the file opened read-only has no tables (it is not one of our backups)
        meta = {name: json.loads(value) for name, value in rows}
        if "clock" not in meta:
            return None
        m = UserModel(LearnConfig.from_saved(meta["config"]))
        m.clock = meta["clock"]
        for tbl, key, app, ctx, v, t in db.execute("SELECT tbl, key, app, ctx, v, t FROM cells"):
            table: Decayed | None = getattr(m, tbl, None)
            if isinstance(table, Decayed):
                table.data[_dec(json.loads(key))][(app, ctx)] = [v, t]
        for bases, word, tones, freq in meta.get("words", []):
            m.words[tuple(bases)].append(Entry(word, tuple(tones), freq))
            for i in range(1, len(bases) + 1):
                m.prefixes.add(tuple(bases[:i]))
        m.term_sources = {w: set(p) for w, p in meta.get("term_sources", {}).items()}
        m.term_owned = set(meta.get("term_owned", []))
        m.grown = {w: (tuple(ps), tuple(bs)) for w, ps, bs in meta.get("grown", [])}
        m.floors = {(a, b): r for a, b, r in meta.get("floors", [])}
        m.dissolved = set(meta.get("dissolved", []))
        ll = meta.get("session_ll")
        if ll and len(ll) == len(m.session_ll):
            m.session_ll = list(ll)
        m.retyped = list(meta.get("retyped", m.retyped))
        m.drop_learned_words(meta.get("auto_words", ()))
        m.topics.load(meta.get("topics", {}))
        m.en_words = set(meta.get("en_words", []))
        m.symbol_picks = dict(meta.get("symbol_picks", {}))
        m.symbol_stats = {k: list(v) for k, v in meta.get("symbol_stats", {}).items()}
        m.spell_ignored = dict(meta.get("spell_ignored", {}))
        m.word_ask = dict(meta.get("word_ask", {}))
        m.online = OnlineWeights.from_dump(meta.get("online"))
        m.completion = CompletionModel.from_dump(meta.get("completion"))
        m.completion.session_of = m._session_key
        for name in TABLE_NAMES:
            getattr(m, name).dirty.clear()
        return m

    # ---- Saving ----

    def save(self, m: UserModel, full: bool = False, undone=()) -> int:
        """Write the changed cells (full=True rewrites all of them, used for migration and import); returns the number of keys written.
        undone: ids of history entries that were taken back, marked together with the counts. Everything is one transaction; what is pending in
        memory is only forgotten after it succeeded, so a failed save (disk full, locked) can be repeated."""
        db = self._open()
        written = 0
        history, taken_back = list(m.history_new), list(m.history_undone)
        with db:  # transaction
            if full:
                db.execute("DELETE FROM cells")
                db.execute("DELETE FROM history")  # of the model that was replaced: undoing it would take away from the new one
            for name in TABLE_NAMES:
                table: Decayed = getattr(m, name)
                keys = list(table.data) if full else list(table.dirty)
                for k in keys:
                    sk = _key(k)
                    if not full:
                        db.execute("DELETE FROM cells WHERE tbl = ? AND key = ?", (name, sk))
                    rows = [(name, sk, s[0], s[1], c[0], c[1]) for s, c in table.data.get(k, {}).items()]
                    db.executemany("INSERT INTO cells VALUES (?, ?, ?, ?, ?, ?)", rows)
                written += len(keys)
            meta = {
                "schema": SCHEMA_VERSION,
                "clock": m.clock,
                "config": asdict(m.config),
                "words": [[list(b), e.word, list(e.tones), e.freq] for b, es in m.words.items() for e in es
                          if e.word not in m.triggers],
                "term_sources": {w: sorted(p) for w, p in m.term_sources.items()},
                "term_owned": sorted(m.term_owned),
                "grown": [[w, list(ps), list(bs)] for w, (ps, bs) in m.grown.items()],
                "floors": [[a, b, r] for (a, b), r in m.floors.items()],
                "dissolved": sorted(m.dissolved),
                "session_ll": list(m.session_ll),
                "retyped": list(m.retyped),
                "topics": m.topics.dump(),
                "en_words": sorted(m.en_words),
                "symbol_picks": m.symbol_picks,
                "symbol_stats": m.symbol_stats,
                "spell_ignored": m.spell_ignored,
                "word_ask": m.word_ask,
                "online": m.online.dump(),
                "completion": m.completion.dump(),
            }
            db.executemany(
                "INSERT OR REPLACE INTO meta VALUES (?, ?)",
                [(k, json.dumps(v, ensure_ascii=False)) for k, v in meta.items()],
            )
            if history:
                db.executemany(
                    "INSERT INTO history (time, app, items, words) VALUES (?, ?, ?, ?)",
                    [(e["time"], e["app"], json.dumps(e["items"], ensure_ascii=False),
                      json.dumps(e["words"], ensure_ascii=False)) for e in history],
                )
            db.executemany("UPDATE history SET undone = 1 WHERE id = ?", [(i,) for i in undone])
            db.executemany("UPDATE history SET undone = 1 WHERE time = ?", [(t,) for t in taken_back])
            from .history import KEEP_DAYS

            db.execute("DELETE FROM history WHERE time < ?", (time.time() - KEEP_DAYS * 86400,))
        for name in TABLE_NAMES:
            getattr(m, name).dirty.clear()
        del m.history_new[: len(history)]
        del m.history_undone[: len(taken_back)]
        return written

    # ---- Small values kept next to the learning data (not part of the user model) ----

    def get_note(self, name: str):
        try:
            row = self._open().execute("SELECT value FROM meta WHERE name = ?", ("note:" + name,)).fetchone()
        except sqlite3.OperationalError:
            return None
        return json.loads(row[0]) if row else None

    def set_note(self, name: str, value) -> None:
        with self._open() as db:
            db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", ("note:" + name, json.dumps(value)))

    # ---- Learning history (history.py) ----

    def history(self, limit: int = 300) -> list[dict]:
        """Recent learning history (newest first)."""
        try:
            rows = self._open().execute(
                "SELECT id, time, app, items, words, undone FROM history ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        except sqlite3.OperationalError:  # an old read-only file without this table
            return []
        return [{"id": i, "time": t, "app": a, "items": json.loads(it), "words": json.loads(w), "undone": bool(u)}
                for i, t, a, it, w, u in rows]

    def history_entry(self, entry_id: int) -> dict | None:
        return next((e for e in self.history(limit=1_000_000) if e["id"] == entry_id), None)

    def history_clear(self) -> None:
        with self._open() as db:
            db.execute("DELETE FROM history")

    def backup(self, dest: str | Path) -> None:
        """A consistent snapshot (sqlite backup API; safe even while writing)."""
        dest = Path(dest)
        tmp = dest.with_suffix(".tmp")
        target = sqlite3.connect(tmp)
        try:
            self._open().backup(target)
            target.execute("PRAGMA journal_mode=DELETE")  # the backup is a single file (can be copied directly and opened read-only)
        finally:
            target.close()
        tmp.replace(dest)

    # ---- Backups (rotation) ----

    @property
    def backup_dir(self) -> Path:
        return self.path.parent / "backups"

    def backups(self) -> list[Path]:
        """All backups, newest first."""
        if not self.backup_dir.exists():
            return []
        return sorted(self.backup_dir.glob("*.sqlite"), key=lambda p: p.stat().st_mtime, reverse=True)

    def daily_backup(self, today: date | None = None) -> Path | None:
        """Back up today if there is no backup yet, then rotate; returns the new backup (None if today already has one)."""
        today = today or date.today()
        dest = self.backup_dir / f"daily-{today.isoformat()}.sqlite"
        if dest.exists():
            return None
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.backup(dest)
        self.rotate()
        return dest

    def snapshot(self, reason: str) -> Path:
        """Keep a copy before an import, restore, or reset (not counted in the daily backups)."""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
        dest, n = self.backup_dir / f"pre-{reason}-{stamp}.sqlite", 1
        while dest.exists():  # two in one second
            n += 1
            dest = self.backup_dir / f"pre-{reason}-{stamp}-{n}.sqlite"
        self.backup(dest)
        self.rotate(protect=dest)
        return dest

    def rotate(self, protect: Path | None = None) -> list[Path]:
        """Daily backups: keep all of the last KEEP_DAILY; for older ones keep the newest per ISO week, up to KEEP_WEEKLY weeks; keep the last KEEP_PRE pre-* backups."""
        removed = []
        daily = []
        for p in self.backup_dir.glob("daily-*.sqlite"):
            m = _DAILY.match(p.name)
            if m:
                daily.append((date.fromisoformat(m.group(1)), p))
        daily.sort(reverse=True)
        keep = {p for _, p in daily[:KEEP_DAILY]}
        weeks: set[tuple[int, int]] = set()
        for d, p in daily[KEEP_DAILY:]:
            week = d.isocalendar()[:2]
            if week not in weeks and len(weeks) < KEEP_WEEKLY:
                weeks.add(week)
                keep.add(p)
        pre = sorted(self.backup_dir.glob("pre-*.sqlite"), key=lambda p: (p == protect, p.stat().st_mtime, p.name), reverse=True)  # by age, whatever the reason
        keep.update(pre[:KEEP_PRE])
        for p in [p for _, p in daily] + pre:
            if p not in keep:
                p.unlink(missing_ok=True)
                removed.append(p)
        return removed


# SQLite result codes that say nothing about the file itself: access, busy, locked, no memory, read-only, I/O error, disk full, cannot open
_PASSING = {3, 5, 6, 7, 8, 10, 13, 14, 23}
LOAD_TRIES, LOAD_WAIT = 3, 0.5


def is_passing(e: sqlite3.Error) -> bool:
    """The database cannot be used right now, but it is not broken."""
    return (getattr(e, "sqlite_errorcode", None) or 0) & 0xFF in _PASSING


def _load_patiently(store: UserStore) -> UserModel | None:
    for left in range(LOAD_TRIES - 1, -1, -1):
        try:
            return store.load()
        except sqlite3.DatabaseError as e:
            store.close()
            if not is_passing(e) or not left:
                raise
            log.warning("The user database cannot be read yet (SQLite code %s)", getattr(e, "sqlite_errorcode", None))
            time.sleep(LOAD_WAIT)
    raise AssertionError


def open_user_model(path: str | Path, legacy_json: str | Path | None = None) -> tuple[UserStore | None, UserModel]:
    """Open the database and read the user model.

    - The database has no data yet but an old user_model.json exists: migrate it, then rename the old file to .migrated.json
    - The database cannot be read right now (locked, disk full, I/O error): leave it alone and type without it until the next start (the store is None)
    - The database is corrupt: keep a .broken-<time>.sqlite copy for the user to inspect, and use the newest usable backup instead (if there is none, start from empty)
    """
    path = Path(path)
    store = UserStore(path)
    try:
        model = _load_patiently(store)
    except sqlite3.DatabaseError as e:
        store.close()
        if is_passing(e):
            log.exception("The user database cannot be read; it is left as it is, and nothing is learned until the next start")
            return None, UserModel()
        bad = path.with_name(f"{path.stem}.broken-{int(time.time())}.sqlite")
        shutil.move(path, bad)
        for side in ("-wal", "-shm"):  # belongs to the broken file: kept with it
            if Path(str(path) + side).exists():
                shutil.move(str(path) + side, str(bad) + side)
        log.exception("User database failed to load; moved it to %s", bad)
        model = None
        for bak in store.backups():
            try:
                shutil.copy2(bak, path)
                model = store.load()
                log.warning("Restored from backup %s", bak.name)
                break
            except sqlite3.DatabaseError:
                store.close()
                path.unlink(missing_ok=True)
                log.exception("Backup %s also cannot be read", bak.name)
        if model is None:
            log.error("No usable backup; starting from empty")
    if model is None and legacy_json is not None and Path(legacy_json).exists():
        legacy = Path(legacy_json)
        try:
            model = UserModel.load(legacy)
        except Exception:
            log.exception("Failed to read the old user model; starting from empty (original file kept)")
        if model is not None:
            try:
                store.save(model, full=True)
                legacy.replace(legacy.with_name(legacy.stem + ".migrated.json"))
                log.info("Migrated %s to %s", legacy, path)
            except Exception:
                log.exception("Could not write the migrated user model; it is written with the next save (original file kept)")
                for name in TABLE_NAMES:
                    table = getattr(model, name)
                    table.dirty = set(table.data)
    if model is None:
        model = UserModel()
    return store, model


def load_file(path: str | Path) -> UserModel:
    """Read a backup file or an exported JSON (does not modify it)."""
    path = Path(path)
    if path.suffix.lower() == ".json":
        return UserModel.load(path)
    store = UserStore(path, read_only=True)
    try:
        model = store.load()
    finally:
        store.close()
    if model is None:
        raise ValueError(f"{path.name} 不是使用者模型")
    return model
