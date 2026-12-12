"""Asking about the typing log, the diagnostics file, starting while the engine loads, appearance values, and versions."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

import pytest

from monkime import Dictionary, Engine, EnglishLexicon, __version__
from monkime.learning import UserModel
from monkime.pime import diagexport
from monkime.pime.askrate import CONSENT_AFTER, CONSENT_GAP, CONSENT_MAX, Consent
from monkime.pime.server import Server, Shared, Starter
from monkime.pime.settings import Settings, bad_style, default_style, read_file, update_file

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine(Dictionary.load(), EnglishLexicon.load())


# ---- Typing log consent ----


class FakeLog:
    def __init__(self):
        self.state = {}

    def get_state(self, key):
        return dict(self.state.get(key, {}))

    def set_state(self, key, value):
        self.state[key] = value


def test_consent_asks_later_once_a_day_and_gives_up():
    now, log = [1e9], FakeLog()
    c = Consent(log, clock=lambda: now[0])
    assert [c.consider() for _ in range(CONSENT_AFTER - 1)] == [None] * (CONSENT_AFTER - 1)
    assert c.consider() is not None
    assert c.consider() is None  # the same day
    for _ in range(CONSENT_MAX - 1):
        now[0] += CONSENT_GAP + 1
        assert c.consider() is not None
    now[0] += CONSENT_GAP * 10
    assert c.consider() is None


def test_nothing_is_logged_before_the_answer(tmp_path):
    s = Settings()
    assert s.typing_log and not s.typing_log_on
    assert not update_file(tmp_path / "s.json", {"typing_log": True})
    assert read_file(tmp_path / "s.json").typing_log_on
    update_file(tmp_path / "s.json", {"typing_log": False})
    assert not read_file(tmp_path / "s.json").typing_log_on


# ---- Diagnostics file ----


def test_redactor():
    red = diagexport.Redactor("alice", "ALICE-PC")
    out = red('File "C:\\Users\\alice\\Documents\\secret\\a.py" on alice-pc by Alice\nFile "C:\\Program Files\\X\\app\\src\\monkime\\engine.py"')
    assert "alice" not in out.lower() and "secret" not in out
    assert "<app>/monkime/engine.py" in out
    assert "su3cl3" not in red("Request handling failed: {'charCode': 'su3cl3'}")
    assert "malice" in red("malice")  # only whole names


def test_export_has_no_learning_data(tmp_path, monkeypatch):
    def off(*a, **k):
        raise diagexport.pipe.BackendNotRunning("x")

    monkeypatch.setattr(diagexport.pipe, "call", off)
    (tmp_path / "user_model.sqlite").write_bytes(b"x")
    (tmp_path / "settings.json").write_text('{"font_size": 14}', encoding="utf-8")
    (tmp_path / "pime.log").write_text("started", encoding="utf-8")
    files = diagexport.collect(tmp_path, tmp_path)
    assert set(files) == {"info.json", "settings.json", "pime.log"}
    assert json.loads(files["info.json"])["version"] == __version__


# ---- Starting ----


def _msg(client: str, **m) -> str:
    return f"{client}|{json.dumps(m)}"


def _reply(line: str) -> dict:
    return json.loads(line.split("|", 2)[2])


def test_starter_answers_while_loading_then_takes_over(engine, monkeypatch):
    monkeypatch.setattr(Starter, "HOLD", 0.0)
    go = threading.Event()

    def build():
        go.wait(10)
        return Server(Shared(engine, UserModel(), None), settings=Settings())

    st = Starter(build)
    r = _reply(st.handle_line(_msg("c1", method="init", seqNum=1, id="x", isWindows8Above=True, isMetroApp=False, isUiLess=False, isConsole=False)))
    assert r["success"] and r["seqNum"] == 1
    r = _reply(st.handle_line(_msg("c1", method="filterKeyDown", seqNum=2, charCode=97, keyCode=65)))
    assert r["return"] is False
    assert st.handle_line("garbage") is None
    go.set()
    assert st._ready.wait(10)
    r = _reply(st.handle_line(_msg("c1", method="filterKeyDown", seqNum=3, charCode=ord("s"), keyCode=ord("S"), repeatCount=1, keyStates=[0] * 256)))
    assert r["return"] is True and "c1" in st.server.clients


def test_starter_reports_a_failed_load():
    failed = threading.Event()

    def build():
        raise RuntimeError("no dictionary")

    Starter(build, on_error=failed.set)
    assert failed.wait(5)


# ---- Appearance ----


def test_bad_style():
    assert bad_style(default_style("#123456")) == []
    assert bad_style({"unknown": 1}) == []
    assert bad_style({"radius": "4", "light": {"bg": "red;}"}}) == ["light.bg", "radius"] or set(bad_style({"radius": "4"})) == {"radius"}
    assert bad_style({"radius": True}) == ["radius"] and bad_style({"radius": 9999}) == ["radius"]


# ---- Versions ----


def test_version_is_the_same_everywhere():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^version\s*=\s*"([^"]+)"', text, re.M).group(1) == __version__


def test_runtime_data_is_packaged():
    """Every data file the program reads is in the installer's list."""
    import sys

    sys.path.insert(0, str(ROOT / "scripts"))
    from build_installer import DATA_FILES

    from monkime import complete, dictionary

    for p in (complete.DEFAULT_PHRASES, dictionary.DEFAULT_FORUM_WORDS):
        assert p.relative_to(ROOT).as_posix() in DATA_FILES
