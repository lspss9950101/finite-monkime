"""The engine protocol over a Unix domain socket (server.SocketServer), as the macOS shell uses it."""

import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest
from test_pime import char_ev, engine, ev  # noqa: F401

from monkime import pipe
from monkime.learning import UserModel
from monkime.pime import winctx
from monkime.pime.keys import VK_RETURN
from monkime.pime.server import Server, Shared, SocketServer, Starter

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Unix domain sockets")


def wait_for(condition):
    end = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


@pytest.fixture
def backend(engine):  # noqa: F811
    folder = Path(tempfile.mkdtemp(dir="/tmp"))  # tmp_path is too long for a socket address (104 bytes on macOS)
    server = Server(Shared(engine, UserModel(), None))
    sockets = SocketServer(Starter(lambda: server), folder / "engine.sock")
    threading.Thread(target=sockets.serve_forever, daemon=True).start()
    wait_for(lambda: can_connect(sockets.path))
    wait_for(lambda: not server.clients)
    yield server, sockets.path
    shutil.rmtree(folder)


def can_connect(path):
    try:
        connect(path).close()
    except OSError:
        return False
    return True


def connect(path):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(10)
    try:
        s.connect(str(path))
    except OSError:
        s.close()
        raise
    return s


def ask(s, method, **msg):
    pipe.write_message_sock(s, {"method": method, **msg})
    return pipe.read_message_sock(s)


def press(s, e):
    assert ask(s, "filterKeyDown", **e)["return"]
    return ask(s, "onKeyDown", **e)


def test_type_and_commit(backend):
    _, path = backend
    with connect(path) as s:
        assert ask(s, "init", seqNum=7) == {"success": True, "seqNum": 7}
        for ch in "ji3ap":
            r = press(s, char_ev(ch))
        assert r["compositionString"] == "我們"
        assert press(s, ev(VK_RETURN))["commitString"] == "我們"


def test_each_connection_is_a_client_of_its_own(backend):
    server, path = backend
    with connect(path) as a, connect(path) as b:
        for s in (a, b):
            assert ask(s, "init")["success"]
        press(a, char_ev("j"))
        assert press(b, char_ev("a"))["compositionString"] != press(a, char_ev("i"))["compositionString"]
        assert len(server.clients) == 2
    wait_for(lambda: not server.clients)  # gone without a "close"


def test_a_malformed_request_ends_only_its_connection(backend):
    _, path = backend
    with connect(path) as bad, connect(path) as good:
        assert ask(good, "init")["success"]
        bad.sendall(b"\x03\x00\x00\x00{{{")
        assert bad.recv(1) == b""
        assert press(good, char_ev("j"))["compositionString"]


def test_the_shell_says_which_program_is_typed_in(backend, monkeypatch):
    monkeypatch.setattr(winctx, "_told", ("", 0))
    server, path = backend
    with connect(path) as s:
        ask(s, "init", app="com.apple.TextEdit", pid=42)
        ask(s, "onActivate", app="com.apple.TextEdit", pid=42)
        assert (winctx.foreground_app(), winctx.foreground_pid()) == ("com.apple.textedit", 42)
        svc = next(iter(server.clients.values()))
        svc._toggle_english()
        ask(s, "onActivate", app="com.apple.Notes", pid=43)
        assert not svc.english  # each program has its own mode
        ask(s, "onActivate", app="com.apple.TextEdit", pid=42)
        assert svc.english


def test_a_second_backend_does_not_take_the_socket(backend):
    server, path = backend
    with pytest.raises(OSError):
        SocketServer(Starter(lambda: server), path).serve_forever()
    connect(path).close()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS")
def test_processes_on_macos():
    chain = winctx.process_chain(os.getpid())
    assert chain[0][0] == os.getpid() and chain[1][0] == os.getppid() and chain[-1] == (1, "launchd")
    assert winctx.process_alive(*chain[0]) and not winctx.process_alive(os.getpid(), "other") and not winctx.process_alive(99999999)
