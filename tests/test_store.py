"""SQLite storage: what is saved reads back the same, only changed keys are written, deletes are synced, old JSON is migrated, and a broken file falls back to the backup."""

from __future__ import annotations

import pytest

from monkime.learning import Entry, UserModel
from datetime import date, timedelta

from monkime.store import UserStore, load_file, open_user_model


def sample() -> UserModel:
    m = UserModel()
    m.set_scope("code.exe", "")
    m._add(m.uni, "我們", 3.0)
    m._add(m.bi, ("我們", "的"), 1.5)
    m._add(m.typo_word, ("我們", (("over", "ㄛ", "ㄜ"),)), 1.0)
    m.set_scope("chrome.exe", "")
    m._add(m.uni, "我們", 1.0)
    m.clock = 42.0
    m.words[("ㄋㄧˇ", "ㄏㄠˇ")].append(Entry("妳好", (3, 3), 50))
    m.prefixes.update({("ㄋㄧˇ",), ("ㄋㄧˇ", "ㄏㄠˇ")})
    m.auto_words.add("妳好")
    return m


def test_roundtrip(tmp_path):
    m = sample()
    store = UserStore(tmp_path / "u.sqlite")
    store.save(m)
    got = UserStore(tmp_path / "u.sqlite").load()
    assert got.to_json() == m.to_json()
    assert got.prefixes == m.prefixes


def test_only_dirty_keys_written(tmp_path):
    m = sample()
    store = UserStore(tmp_path / "u.sqlite")
    assert store.save(m) == 3  # one key each for uni 我們, bi, typo_word (spacing etc. did not change)
    assert store.save(m) == 0
    m._add(m.uni, "你好", 1.0)
    assert store.save(m) == 1
    assert UserStore(tmp_path / "u.sqlite").load().uni.data["你好"]


def test_forget_removes_rows(tmp_path):
    m = sample()
    store = UserStore(tmp_path / "u.sqlite")
    store.save(m)
    m.uni.remove(lambda k: k == "我們")
    store.save(m)
    assert "我們" not in UserStore(tmp_path / "u.sqlite").load().uni.data


def test_migrate_legacy_json(tmp_path):
    m = sample()
    legacy = tmp_path / "user_model.json"
    m.save(legacy)
    store, got = open_user_model(tmp_path / "u.sqlite", legacy)
    assert got.to_json() == m.to_json()
    assert not legacy.exists() and (tmp_path / "user_model.migrated.json").exists()
    store.close()
    # second time: read straight from the database
    _, again = open_user_model(tmp_path / "u.sqlite", legacy)
    assert again.to_json() == m.to_json()


def test_broken_db_uses_backup(tmp_path):
    path = tmp_path / "u.sqlite"
    store = UserStore(path)
    store.save(sample())
    store.daily_backup()
    store.close()
    path.write_bytes(b"not a database" * 100)
    _, got = open_user_model(path)
    assert got.uni.data["我們"]
    assert list(tmp_path.glob("u.broken-*.sqlite"))


def test_backup_rotation(tmp_path):
    store = UserStore(tmp_path / "u.sqlite")
    store.save(sample())
    start = date(2026, 1, 1)
    for i in range(60):  # 60 days in a row
        assert store.daily_backup(start + timedelta(days=i)) is not None
    assert store.daily_backup(start + timedelta(days=59)) is None  # same day: not repeated
    names = sorted(p.name for p in store.backups())
    days = [date.fromisoformat(n[6:16]) for n in names]
    last = start + timedelta(days=59)
    recent = [d for d in days if (last - d).days < 7]
    older = [d for d in days if (last - d).days >= 7]
    assert len(recent) == 7
    assert len(older) == 4 and len({d.isocalendar()[:2] for d in older}) == 4
    for _ in range(8):
        store.snapshot("reset")
    assert len(list(store.backup_dir.glob("pre-*.sqlite"))) <= 5


def test_load_backup_read_only(tmp_path):
    store = UserStore(tmp_path / "u.sqlite")
    store.save(sample())
    bak = store.daily_backup()
    before = bak.read_bytes()
    assert load_file(bak).uni.data["我們"]
    assert bak.read_bytes() == before
    assert not list(store.backup_dir.glob("*-wal"))


def test_migration_that_cannot_be_written_is_not_lost(tmp_path, monkeypatch):
    from monkime.learning import UserModel
    from monkime.store import UserStore, open_user_model

    old = UserModel()
    old._add(old.uni, "我們", 3.0)
    old.save(tmp_path / "user_model.json")
    with monkeypatch.context() as m:
        m.setattr(UserStore, "save", lambda *a, **kw: 1 / 0)
        store, user = open_user_model(tmp_path / "u.sqlite", tmp_path / "user_model.json")
    assert user.uni.data.get("我們") and (tmp_path / "user_model.json").exists()
    store.save(user)  # an ordinary save, after some typing
    assert store.load().uni.data.get("我們")
    store.close()


def _locked():
    import sqlite3

    e = sqlite3.OperationalError("database is locked")
    e.sqlite_errorcode = 5
    return e


@pytest.mark.parametrize("times", [1, 99])
def test_database_that_is_locked_is_left_alone(tmp_path, monkeypatch, times):
    from monkime import store as st

    path = tmp_path / "u.sqlite"
    store = UserStore(path)
    store.save(sample())
    store.close()
    real, n = UserStore.load, [0]

    def load(self):
        n[0] += 1
        if n[0] <= times:
            raise _locked()
        return real(self)

    monkeypatch.setattr(st, "LOAD_WAIT", 0)
    with monkeypatch.context() as m:
        m.setattr(UserStore, "load", load)
        store, got = open_user_model(path)
    if times == 1:  # soon over
        assert got.uni.data["我們"]
        store.close()
    else:  # no store: nothing can be written over it
        assert store is None and not got.uni.data
    assert not list(tmp_path.glob("u.broken-*"))
    assert open_user_model(path)[1].uni.data["我們"]


def test_a_failed_read_is_not_an_empty_database(tmp_path):
    import sqlite3

    store = UserStore(tmp_path / "u.sqlite")
    store.save(sample())

    class Busy:
        def execute(self, *a):
            raise _locked()

    real, store.db = store.db, Busy()
    with pytest.raises(sqlite3.OperationalError):
        store.load()
    real.close()


def test_statistics_stay_when_they_cannot_be_written(tmp_path, monkeypatch):
    from monkime.typinglog import Report, TypingLog

    t = TypingLog(tmp_path / "t.sqlite", "v")
    t.enabled = True
    t.add(Report(committed=True, chars=3))
    with monkeypatch.context() as m:
        m.setattr(t, "_write", lambda *a: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            t.flush()
    t.add(Report(committed=True, chars=4))
    assert t.summary()["totals"]["all"]["chars"] == 7
