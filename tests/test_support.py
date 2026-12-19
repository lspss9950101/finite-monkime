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
    # the ghost's colors can be null like the composition's (one null made the whole style be skipped)
    assert bad_style({"dark": {"ghostText": None, "ghostBg": None, "ghostLine": "#a0a0a0"}, "ghostLineStyle": 2}) == []


# ---- Versions ----


def test_version_is_the_same_everywhere():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^version\s*=\s*"([^"]+)"', text, re.M).group(1) == __version__


def test_runtime_data_is_packaged():
    """Every data file the program reads is in the installer's list."""
    import sys

    sys.path.insert(0, str(ROOT / "scripts"))
    from build_installer import DATA_FILES

    from monkime import completion, dictionary

    for p in (completion.DEFAULT_COUNTS, completion.DEFAULT_PAIRS, dictionary.DEFAULT_FORUM_WORDS, dictionary.DEFAULT_OFFICIAL_WORDS):
        assert p.relative_to(ROOT).as_posix() in DATA_FILES


def test_installer_checks_the_generated_data(tmp_path, monkeypatch):
    """Missing or other versions of the files that are not in git stop the build, and every such file the program reads is listed."""
    import hashlib
    import sys

    sys.path.insert(0, str(ROOT / "scripts"))
    import build_installer as B

    from monkime import completion, dictionary, english

    read = (completion.DEFAULT_COUNTS, completion.DEFAULT_PAIRS, dictionary.DEFAULT_CHAR_FREQ, english.DEFAULT_FILES[0])
    assert {p.relative_to(ROOT).as_posix() for p in read} == set(B.generated())
    for rel in [*B.DATA_FILES, *B.generated()]:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8") if p.suffix else p.mkdir(exist_ok=True)
    good = hashlib.sha256(b"x").hexdigest()
    (tmp_path / "h").write_text("".join(f"{good}  {rel}\n" for rel in B.generated()), encoding="utf-8")
    monkeypatch.setattr(B, "HASHES", tmp_path / "h")
    assert B.data_problems(tmp_path) == []
    (tmp_path / "data/english/words.tsv").unlink()
    (tmp_path / "data/chinese/bigram.tsv").write_text("old", encoding="utf-8")
    problems = B.data_problems(tmp_path)
    assert len(problems) == 2 and "another version: data/chinese/bigram.tsv" in problems[0] + problems[1]
    assert any(p.startswith("missing: data/english/words.tsv") for p in problems)


def test_project_terms_stay_inside_the_project(tmp_path):
    import subprocess

    import pytest

    from monkime.termfiles import Term, TermFiles

    project, outside = tmp_path / "project", tmp_path / "outside"
    (project / ".monkime").mkdir(parents=True)
    outside.mkdir()
    (outside / "a.txt").write_text("外面的詞\n", encoding="utf-8")
    link = project / ".monkime" / "terms"
    try:
        made = not subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True).returncode
    except FileNotFoundError:  # no cmd: not Windows
        made = False
    if not made:
        pytest.skip("no junctions here")
    files = TermFiles(project)
    for action in (files.index, files.request, lambda: files.read("a"), lambda: files.add("a", [Term("猴子")])):
        with pytest.raises(PermissionError):
            action()
    assert (outside / "a.txt").read_text(encoding="utf-8") == "外面的詞\n"
    link.rmdir()
    assert files.add("a", [Term("猴子")]) == 1 and [t.word for t in files.read("a")] == ["猴子"]


def test_terms_in_the_files_come_before_scanned_words(tmp_path, monkeypatch):
    from monkime import projectscan
    from monkime.mcp import Bridge
    from monkime.termfiles import MAX_TERMS, Term

    monkeypatch.setattr(projectscan, "scan_words", lambda project: [f"word{i}" for i in range(MAX_TERMS)])
    b = Bridge(tmp_path)
    b.files.add("", [Term("猴子")])
    sent = []
    monkeypatch.setattr(b, "call", lambda method, **kw: sent.append(kw) or {"added": [], "exists": [], "errors": []})
    b.sync()
    terms = [t["word"] for t in next(x["terms"] for x in sent if "terms" in x)]
    assert len(terms) == MAX_TERMS and terms[:2] == ["猴子", "word0"]


def test_every_global_name_exists():
    """A name that was never imported only fails when that line runs, and then the server drops what is being typed."""
    import builtins
    import dis
    import importlib
    import pkgutil
    import types

    import monkime

    def names(code: types.CodeType):
        yield from ((i.argval, code.co_name) for i in dis.get_instructions(code) if i.opname in ("LOAD_GLOBAL", "LOAD_NAME"))
        for c in code.co_consts:
            if isinstance(c, types.CodeType):
                yield from names(c)

    missing, seen = [], 0
    for info in pkgutil.walk_packages(monkime.__path__, "monkime."):
        if info.name.endswith("__main__"):
            continue
        module = importlib.import_module(info.name)
        source = getattr(module, "__file__", None) or ""
        if not source.endswith(".py"):
            continue
        seen += 1
        with open(source, encoding="utf-8") as f:
            code = compile(f.read(), source, "exec")
        # names the module assigns at the top level, also inside a branch not taken on this platform (pipe.py: if _IS_WIN)
        assigned = {i.argval for i in dis.get_instructions(code) if i.opname in ("STORE_NAME", "STORE_GLOBAL")}
        for const in code.co_consts:
            if isinstance(const, types.CodeType):
                known = set(vars(module)) | assigned | set(vars(builtins)) | {"__class__", "__qualname__", "__module__", "__name__"}
                local = {n for c in [const] for n in (*c.co_names, *c.co_varnames)} if const.co_flags & 0x2 == 0 else set()  # a class body
                missing += [f"{info.name}.{where}: {n}" for n, where in names(const) if n not in known and n not in local]
    assert seen > 30 and not missing, missing
