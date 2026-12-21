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
from monkime.pime.service import MonkimeService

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


def test_programs_typing_at_once_keep_their_own_identity(backend, monkeypatch):
    """Which program is typed in is one value for the whole backend: it must stay the client's own until its request is done (shared.lock)."""
    monkeypatch.setattr(winctx, "_told", ("", 0))
    server, path = backend
    seen: list[tuple[str, str]] = []
    handle = MonkimeService.handle

    def slow(self, msg):
        before = winctx.foreground_app()
        time.sleep(0.002)  # lets the other connections in, if anything does
        reply = handle(self, msg)
        seen.extend([(msg["app"], before), (msg["app"], winctx.foreground_app())])
        return reply

    monkeypatch.setattr(MonkimeService, "handle", slow)

    def client(n: int) -> None:
        with connect(path) as s:
            ask(s, "init", app=f"app{n}", pid=n)
            for _ in range(20):
                ask(s, "onActivate", app=f"app{n}", pid=n)

    threads = [threading.Thread(target=client, args=(n,)) for n in range(1, 5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert len(seen) == 4 * 20 * 2 and all(app == got for app, got in seen)


def test_a_client_that_waited_for_the_engine_gets_its_own_mode(engine, monkeypatch):
    """The activation made up for it (adopt) is for its own program, not for the one that asked last."""
    monkeypatch.setattr(winctx, "_told", ("", 0))
    server = Server(Shared(engine, UserModel(), None))
    server.modes.set("com.apple.terminal", True)
    loaded = threading.Event()
    monkeypatch.setattr(Starter, "HOLD", 0.0)
    starter = Starter(lambda: (loaded.wait(10), server)[1])
    notes, terminal = {"app": "com.apple.Notes", "pid": 1}, {"app": "com.apple.Terminal", "pid": 2}
    for name, program in (("notes", notes), ("terminal", terminal)):
        starter.handle_msg(name, {"method": "init", **program})
    loaded.set()
    assert starter._ready.wait(10)
    starter.handle_msg("terminal", {"method": "onKeyUp", "keyCode": 0, **terminal})
    starter.handle_msg("notes", {"method": "onKeyUp", "keyCode": 0, **notes})
    assert server.clients["terminal"].english and not server.clients["notes"].english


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
