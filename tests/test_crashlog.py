"""Errors and crashes in the log: every way a process can fail, and nothing the user typed."""

from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from monkime import crashlog
from monkime.pime.settings_ui import describe_js

SETUP = "import sys, logging; from pathlib import Path; from monkime import crashlog; crashlog.setup(Path(sys.argv[1]), 'pime'{extra})\n"


def run(tmp_path, code: str, extra: str = "") -> int:
    return subprocess.run([sys.executable, "-c", SETUP.replace("{extra}", extra) + code, str(tmp_path)], capture_output=True, timeout=60).returncode


def read(tmp_path) -> str:
    return (tmp_path / "pime.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("extra", ["", ", shared=True"])
def test_errors_that_end_the_process_or_a_thread(tmp_path, extra):
    assert run(tmp_path, "import threading\nt = threading.Thread(target=lambda: undefined_name, name='saver')\nt.start(); t.join()\nsecret = chr(31192) + chr(23494)\nraise ValueError(secret)", extra)
    text = read(tmp_path)
    assert "Thread saver ended with an error" in text and "name 'undefined_name' is not defined" in text
    assert "The process ended with an error" in text and "ValueError (text left out)" in text
    assert "秘密" not in text
    assert crashlog.recent_errors(tmp_path)["count"] == 2
    assert not list(tmp_path.glob("crash-*"))


def test_native_crash_is_in_the_log_of_the_next_process(tmp_path):
    assert run(tmp_path, "import faulthandler\ndef in_the_core(): faulthandler._sigsegv()\nin_the_core()")
    assert list(tmp_path.glob("crash-pime-*.txt"))
    assert run(tmp_path, "") == 0
    text = read(tmp_path)
    assert "Native error in an earlier process (pime-" in text and "in_the_core" in text
    assert not list(tmp_path.glob("crash-*"))


def test_text_of_an_error_is_left_out():
    typed, path = "打過的字", "C:/我的檔案.txt"
    try:
        try:
            {}[typed]
        except KeyError as e:
            raise FileNotFoundError(2, "No such file", path) from e
    except OSError as e:
        text = crashlog.format_exception(e)
    assert "KeyError (text left out)" in text and "FileNotFoundError: errno 2" in text
    assert "test_crashlog.py" in text and typed not in text and path not in text


def test_old_errors_do_not_count(tmp_path):
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    (tmp_path / "pime.log").write_text(f"2020-01-01 00:00:00,000 ERROR a\n{now},000 ERROR b\n{now},000 INFO c\n", encoding="utf-8")
    assert crashlog.recent_errors(tmp_path) == {"count": 1, "last": now}


def test_errors_in_the_page():
    stack = "TypeError: x is null\n    at loadDiag (data:text/html,打過的字:12:5)\n    at async go (about:blank:30:1)"
    assert describe_js("TypeError", "x is null", stack) == "TypeError: x is null\n  at loadDiag:12:5\n  at go:30:1"
    assert "打過的字" not in describe_js("Error", "打過的字", stack)
