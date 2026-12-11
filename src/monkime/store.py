"""使用者模型的 SQLite 儲存：只寫有變動的項目（不像整份 JSON 每次重寫，檔案變大也不會拖慢打字）。

解碼時查的是記憶體裡的 UserModel（照舊）；這裡只負責載入與存檔。
- cells：所有 Decayed 計數表的格子 (表, 鍵, 程式, 情境) -> (值, 上次更新時鐘)。鍵是 JSON（tuple 存成 list）
- meta：時鐘、學習參數、使用者新詞、候選新詞等小資料（JSON，每次存檔整筆覆寫）
- history：學習紀錄（設定 learn_history 開著時才有；history.py），保留 30 天
- 存檔用交易：當機不會寫壞；WAL 模式讓設定視窗等其他行程可以同時讀
- 備份在 backups/：每天第一次存檔前一份（保留最近 7 天，再往前每週留一份、保留 4 週）；
  匯入、還原、重設之前另留一份（pre-*，保留最近 5 份）
- 第一次用時，舊的 user_model.json 自動轉移（原檔改名留著）

UserModel.to_json／from_json 仍保留，給匯出、匯入用。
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
        self.read_only = read_only  # 讀備份用：不改檔案（連 WAL 標記都不寫）
        self.db: sqlite3.Connection | None = None

    # ---- 連線 ----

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
                db.close()  # 壞檔：不要留著連線（Windows 上會鎖住檔案，搬不走）
                raise
            self.db = db
        return self.db

    def close(self) -> None:
        if self.db is not None:
            self.db.close()
            self.db = None

    # ---- 載入 ----

    def load(self) -> UserModel | None:
        """讀出使用者模型；資料庫還沒有資料時回傳 None。"""
        db = self._open()
        try:
            rows = list(db.execute("SELECT name, value FROM meta"))
        except sqlite3.OperationalError:  # 唯讀開的檔案沒有表（不是我們的備份）
            return None
        meta = {name: json.loads(value) for name, value in rows}
        if "clock" not in meta:
            return None
        m = UserModel(LearnConfig(**meta["config"]))
        m.clock = meta["clock"]
        for tbl, key, app, ctx, v, t in db.execute("SELECT tbl, key, app, ctx, v, t FROM cells"):
            table: Decayed | None = getattr(m, tbl, None)
            if isinstance(table, Decayed):
                table.data[_dec(json.loads(key))][(app, ctx)] = [v, t]
        for bases, word, tones, freq in meta.get("words", []):
            m.words[tuple(bases)].append(Entry(word, tuple(tones), freq))
            for i in range(1, len(bases) + 1):
                m.prefixes.add(tuple(bases[:i]))
        for w, r, c in meta.get("candidate_words", []):
            m._candidate_words[(w, tuple(r))] = c
        m.auto_words = set(meta.get("auto_words", []))
        m.term_sources = {w: set(p) for w, p in meta.get("term_sources", {}).items()}
        m.term_owned = set(meta.get("term_owned", []))
        m.en_words = set(meta.get("en_words", []))
        m.symbol_picks = dict(meta.get("symbol_picks", {}))
        m.symbol_stats = {k: list(v) for k, v in meta.get("symbol_stats", {}).items()}
        m.spell_ignored = dict(meta.get("spell_ignored", {}))
        m.word_ask = dict(meta.get("word_ask", {}))
        for name in TABLE_NAMES:
            getattr(m, name).dirty.clear()
        return m

    # ---- 存檔 ----

    def save(self, m: UserModel, full: bool = False) -> int:
        """寫入變動的格子（full=True 全部重寫，用於轉移與匯入）；回傳寫了幾個鍵。"""
        db = self._open()
        written = 0
        with db:  # 交易
            if full:
                db.execute("DELETE FROM cells")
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
                table.dirty.clear()
            meta = {
                "schema": SCHEMA_VERSION,
                "clock": m.clock,
                "config": asdict(m.config),
                "words": [[list(b), e.word, list(e.tones), e.freq] for b, es in m.words.items() for e in es],
                "candidate_words": [[w, list(r), c] for (w, r), c in m._candidate_words.items()],
                "auto_words": sorted(m.auto_words),
                "term_sources": {w: sorted(p) for w, p in m.term_sources.items()},
                "term_owned": sorted(m.term_owned),
                "en_words": sorted(m.en_words),
                "symbol_picks": m.symbol_picks,
                "symbol_stats": m.symbol_stats,
                "spell_ignored": m.spell_ignored,
                "word_ask": m.word_ask,
            }
            db.executemany(
                "INSERT OR REPLACE INTO meta VALUES (?, ?)",
                [(k, json.dumps(v, ensure_ascii=False)) for k, v in meta.items()],
            )
            if m.history_new:
                db.executemany(
                    "INSERT INTO history (time, app, items, words) VALUES (?, ?, ?, ?)",
                    [(e["time"], e["app"], json.dumps(e["items"], ensure_ascii=False),
                      json.dumps(e["words"], ensure_ascii=False)) for e in m.history_new],
                )
                m.history_new = []
            from .history import KEEP_DAYS

            db.execute("DELETE FROM history WHERE time < ?", (time.time() - KEEP_DAYS * 86400,))
        return written

    # ---- 學習紀錄（history.py）----

    def history(self, limit: int = 300) -> list[dict]:
        """最近的學習紀錄（新的在前）。"""
        try:
            rows = self._open().execute(
                "SELECT id, time, app, items, words, undone FROM history ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        except sqlite3.OperationalError:  # 唯讀開的舊檔沒有這個表
            return []
        return [{"id": i, "time": t, "app": a, "items": json.loads(it), "words": json.loads(w), "undone": bool(u)}
                for i, t, a, it, w, u in rows]

    def history_entry(self, entry_id: int) -> dict | None:
        return next((e for e in self.history(limit=1_000_000) if e["id"] == entry_id), None)

    def history_mark_undone(self, entry_id: int) -> None:
        with self._open() as db:
            db.execute("UPDATE history SET undone = 1 WHERE id = ?", (entry_id,))

    def history_clear(self) -> None:
        with self._open() as db:
            db.execute("DELETE FROM history")

    def backup(self, dest: str | Path) -> None:
        """一致的快照（sqlite backup API；寫入中也安全）。"""
        dest = Path(dest)
        tmp = dest.with_suffix(".tmp")
        target = sqlite3.connect(tmp)
        try:
            self._open().backup(target)
            target.execute("PRAGMA journal_mode=DELETE")  # 備份是單一檔案（可以直接複製、唯讀開啟）
        finally:
            target.close()
        tmp.replace(dest)

    # ---- 備份（輪替）----

    @property
    def backup_dir(self) -> Path:
        return self.path.parent / "backups"

    def backups(self) -> list[Path]:
        """所有備份，新的在前。"""
        if not self.backup_dir.exists():
            return []
        return sorted(self.backup_dir.glob("*.sqlite"), key=lambda p: p.stat().st_mtime, reverse=True)

    def daily_backup(self, today: date | None = None) -> Path | None:
        """今天還沒備份就備份一份，然後輪替；回傳新備份（今天已經有就 None）。"""
        today = today or date.today()
        dest = self.backup_dir / f"daily-{today.isoformat()}.sqlite"
        if dest.exists():
            return None
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.backup(dest)
        self.rotate()
        return dest

    def snapshot(self, reason: str) -> Path:
        """匯入、還原、重設之前留一份（不算在每日備份裡）。"""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
        dest = self.backup_dir / f"pre-{reason}-{stamp}.sqlite"
        self.backup(dest)
        self.rotate()
        return dest

    def rotate(self) -> list[Path]:
        """每日備份：最近 KEEP_DAILY 份全留，更早的每個 ISO 週留最新一份、最多 KEEP_WEEKLY 週；pre-* 留最近 KEEP_PRE 份。"""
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
        pre = sorted(self.backup_dir.glob("pre-*.sqlite"), key=lambda p: p.name, reverse=True)
        keep.update(pre[:KEEP_PRE])
        for p in [p for _, p in daily] + pre:
            if p not in keep:
                p.unlink(missing_ok=True)
                removed.append(p)
        return removed


def open_user_model(path: str | Path, legacy_json: str | Path | None = None) -> tuple[UserStore, UserModel]:
    """開資料庫並讀出使用者模型。

    - 資料庫還沒有資料、但有舊的 user_model.json：轉移後把舊檔改名成 .migrated.json
    - 資料庫壞掉：留一份 .broken-<時間>.sqlite 給使用者檢查，改用最新的可用備份（都沒有就從空白開始）
    """
    path = Path(path)
    store = UserStore(path)
    try:
        model = store.load()
    except sqlite3.DatabaseError:
        store.close()
        for side in ("-wal", "-shm"):
            Path(str(path) + side).unlink(missing_ok=True)
        bad = path.with_name(f"{path.stem}.broken-{int(time.time())}.sqlite")
        shutil.move(path, bad)
        log.exception("使用者資料庫讀取失敗，已移到 %s", bad)
        model = None
        for bak in store.backups():
            try:
                shutil.copy2(bak, path)
                model = store.load()
                log.warning("已從備份 %s 還原", bak.name)
                break
            except sqlite3.DatabaseError:
                store.close()
                path.unlink(missing_ok=True)
                log.exception("備份 %s 也讀不了", bak.name)
        if model is None:
            log.error("沒有可用的備份，從空白開始")
    if model is None and legacy_json is not None and Path(legacy_json).exists():
        legacy = Path(legacy_json)
        try:
            model = UserModel.load(legacy)
            store.save(model, full=True)
            legacy.replace(legacy.with_name(legacy.stem + ".migrated.json"))
            log.info("已把 %s 轉移到 %s", legacy, path)
        except Exception:
            log.exception("舊的使用者模型讀取失敗，從空白開始（原檔保留）")
            model = None
    if model is None:
        model = UserModel()
    return store, model


def load_file(path: str | Path) -> UserModel:
    """讀一個備份檔或匯出的 JSON（不修改它）。"""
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
