"""使用者模型的 SQLite 儲存：只寫有變動的項目（不像整份 JSON 每次重寫，檔案變大也不會拖慢打字）。

解碼時查的是記憶體裡的 UserModel（照舊）；這裡只負責載入與存檔。
- cells：所有 Decayed 計數表的格子 (表, 鍵, 程式, 情境) -> (值, 上次更新時鐘)。鍵是 JSON（tuple 存成 list）
- meta：時鐘、學習參數、使用者新詞、候選新詞等小資料（JSON，每次存檔整筆覆寫）
- 存檔用交易：當機不會寫壞；WAL 模式讓設定視窗等其他行程可以同時讀
- 第一次用時，舊的 user_model.json 自動轉移（原檔改名留著）

UserModel.to_json／from_json 仍保留，給匯出、匯入用。
"""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import time
from dataclasses import asdict
from datetime import date
from pathlib import Path

from .learning import TABLE_NAMES, Decayed, Entry, LearnConfig, UserModel, _dec, _enc

log = logging.getLogger("monkime.store")

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cells (
    tbl TEXT NOT NULL, key TEXT NOT NULL, app TEXT NOT NULL, ctx TEXT NOT NULL,
    v REAL NOT NULL, t REAL NOT NULL,
    PRIMARY KEY (tbl, key, app, ctx)
);
"""


def _key(k: object) -> str:
    return json.dumps(_enc(k), ensure_ascii=False)


class UserStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.db: sqlite3.Connection | None = None

    # ---- 連線 ----

    def _open(self) -> sqlite3.Connection:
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
        meta = {name: json.loads(value) for name, value in db.execute("SELECT name, value FROM meta")}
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
            }
            db.executemany(
                "INSERT OR REPLACE INTO meta VALUES (?, ?)",
                [(k, json.dumps(v, ensure_ascii=False)) for k, v in meta.items()],
            )
        return written

    def backup(self, dest: str | Path) -> None:
        """一致的快照（sqlite backup API；寫入中也安全）。"""
        dest = Path(dest)
        tmp = dest.with_suffix(".tmp")
        target = sqlite3.connect(tmp)
        try:
            self._open().backup(target)
        finally:
            target.close()
        tmp.replace(dest)

    def daily_backup(self) -> None:
        bak = self.path.with_name(self.path.stem + ".bak.sqlite")
        if not bak.exists() or date.fromtimestamp(bak.stat().st_mtime) != date.today():
            self.backup(bak)


def open_user_model(path: str | Path, legacy_json: str | Path | None = None) -> tuple[UserStore, UserModel]:
    """開資料庫並讀出使用者模型。

    - 資料庫還沒有資料、但有舊的 user_model.json：轉移後把舊檔改名成 .migrated.json
    - 資料庫壞掉：留一份 .broken-<時間>.sqlite 給使用者檢查，改用每日備份（沒有備份就從空白開始）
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
        bak = path.with_name(path.stem + ".bak.sqlite")
        model = None
        if bak.exists():
            try:
                shutil.copy2(bak, path)
                model = store.load()
                log.warning("已從每日備份還原")
            except sqlite3.DatabaseError:
                store.close()
                path.unlink(missing_ok=True)
                log.exception("備份也讀不了，從空白開始")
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
