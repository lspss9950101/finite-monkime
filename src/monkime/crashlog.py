"""Errors and crashes of every process, written to %LOCALAPPDATA%\\finite-monkime (pime.log, settings.log, mcp.log).

setup() covers what an ordinary try/except does not:
- exceptions that end the process, a thread, or come from a destructor (the three hooks)
- crashes in native code (the Rust core, onnxruntime): faulthandler writes where each thread was to a crash-*.txt of its own, because
  nothing else can run any more; the next process that starts moves it into its log
Not covered: the DLL inside other programs (Windows' event log has those), and a process that is killed.

The text of an exception can hold what the user typed ("not in the dictionary: ..."), so only its type and the places in the code are
written; the text is kept for the kinds where it only names things in the code or the system (MESSAGE_OK).
"""

from __future__ import annotations

import atexit
import faulthandler
import logging
import logging.handlers
import os
import re
import sqlite3
import sys
import threading
import time
import traceback
from pathlib import Path

log = logging.getLogger("monkime.crash")
FORMAT = "%(asctime)s %(levelname)s %(message)s"
MAX_BYTES = 1_000_000
MAX_DUMP = 20_000
MESSAGE_OK = (NameError, AttributeError, ImportError, TypeError, MemoryError, RecursionError, sqlite3.Error)
LOGS = ("pime.log*", "settings.log*", "mcp.log*")
_ERROR_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ (?:ERROR|CRITICAL) ", re.M)


def describe(exc: BaseException) -> str:
    name = type(exc).__name__
    if isinstance(exc, OSError):  # without the file name: it can be the user's own file
        return f"{name}: errno {exc.errno}, winerror {getattr(exc, 'winerror', None)}, {exc.strerror}"
    return f"{name}: {exc}" if isinstance(exc, MESSAGE_OK) else f"{name} (text left out)"


def format_exception(exc: BaseException | None) -> str:
    """Like traceback.format_exception, without the texts that can hold what was typed."""
    parts: list[str] = []
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        frames = "".join(traceback.format_list(traceback.extract_tb(exc.__traceback__)[-30:]))
        parts.append(f"Traceback (most recent call last):\n{frames}{describe(exc)}")
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    return "\n\nwhich came after:\n\n".join(parts)


class Formatter(logging.Formatter):
    def __init__(self) -> None:
        super().__init__(FORMAT)

    def formatException(self, ei) -> str:  # noqa: N802
        return format_exception(ei[1])


class SharedFile(logging.Handler):
    """Opens the file for each record: several processes (one MCP bridge per agent) write to it, and Windows cannot rename a file that is open."""

    def __init__(self, path: Path):
        super().__init__()
        self.path = path

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if self.path.exists() and self.path.stat().st_size > MAX_BYTES:
                os.replace(self.path, self.path.with_name(self.path.name + ".1"))
        except OSError:
            pass  # another process is writing: next time
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(self.format(record) + "\n")
        except Exception:
            pass  # a log that cannot be written must not become an error of its own


def collect_dumps(folder: Path) -> int:
    """Move what crashed processes left behind into this log; returns how many."""
    n = 0
    for p in sorted(folder.glob("crash-*.txt")):
        try:
            text, when = p.read_text(encoding="utf-8", errors="replace")[:MAX_DUMP], p.stat().st_mtime
            p.unlink()  # fails while its process is running
        except OSError:
            continue
        if text.strip():
            n += 1
            log.error("Native error in an earlier process (%s, %s):\n%s", p.stem.removeprefix("crash-"),
                      time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(when)), text.strip())
    return n


def _hooks() -> None:
    def on_exit(kind, exc, tb) -> None:
        if not issubclass(kind, KeyboardInterrupt):
            log.critical("The process ended with an error", exc_info=(kind, exc, tb))
        if sys.stderr is not None:
            sys.__excepthook__(kind, exc, tb)

    def on_thread(args) -> None:
        if args.exc_type is not SystemExit:
            log.error("Thread %s ended with an error", args.thread.name if args.thread else "?",
                      exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    def on_unraisable(args) -> None:
        log.error("Error that could not be raised", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook, threading.excepthook, sys.unraisablehook = on_exit, on_thread, on_unraisable


def _watch_native(folder: Path, name: str) -> None:
    path = folder / f"crash-{name}-{os.getpid()}.txt"
    f = open(path, "w", encoding="utf-8")  # noqa: SIM115  faulthandler needs it open until the end
    faulthandler.enable(f)

    def done() -> None:
        faulthandler.disable()
        f.close()
        try:
            if path.stat().st_size == 0:
                path.unlink()
        except OSError:
            pass

    atexit.register(done)


def setup(folder: Path, name: str, level: int = logging.WARNING, shared: bool = False) -> None:
    """Call first in main(). name: the log is <name>.log. shared: several processes write to it. Never raises."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{name}.log"
        handler: logging.Handler = SharedFile(path) if shared else logging.handlers.RotatingFileHandler(
            path, maxBytes=MAX_BYTES, backupCount=2, encoding="utf-8")
        handler.setFormatter(Formatter())
        logging.basicConfig(level=level, handlers=[handler])
        _hooks()
        collect_dumps(folder)
        _watch_native(folder, name)
    except Exception:
        log.exception("Crash logging is incomplete")


def recent_errors(folder: Path, days: int = 7) -> dict:
    """{"count": errors in the last days, "last": time of the last one or None} over all logs (for the settings window)."""
    since = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - days * 86400))
    times: list[str] = []
    for pattern in LOGS:
        for p in folder.glob(pattern):
            try:
                times += [t for t in _ERROR_LINE.findall(p.read_text(encoding="utf-8", errors="replace")) if t >= since]
            except OSError:
                continue
    return {"count": len(times), "last": max(times, default=None)}
