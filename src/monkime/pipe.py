"""Transport layer for the local API: a named pipe on Windows, a Unix domain socket elsewhere (no TCP port is opened either way).

- Windows: \\\\.\\pipe\\finite-monkime-<user SID> (one per user). The DACL allows only the current user (the OS blocks other
  accounts); remote clients are rejected. The first instance uses FILE_FLAG_FIRST_PIPE_INSTANCE; if another process already
  took the name, we do not open it (and log it). After a client connects, it checks that the pipe's owner is itself, to avoid
  connecting to a server impersonated by another account
- Unix (macOS, Linux): a socket file under a 0700 directory in the user's own home (so other accounts cannot even traverse
  into it); the client also checks the socket file's owner after connecting, for the same reason as above
- Messages: a 4-byte length (little endian) + UTF-8 JSON; one response per request, and one connection can send several requests
- One thread per connection; each handler does its own locking (see pime/api.py)

`PipeServer` and `Client` are the public names; which implementation they point to depends on the platform. Both sides fill in
`client_pid` on each request from the OS (Windows: GetNamedPipeClientProcessId; Unix: LOCAL_PEERPID/SO_PEERCRED).
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import socket
import struct
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path

log = logging.getLogger("monkime.pipe")

MAX_MESSAGE = 16 * 1024 * 1024


class BackendNotRunning(ConnectionError):
    """The backend (PIME, which starts only the first time the input method is used) is not running."""


# ---- Win32 ----

_IS_WIN = sys.platform == "win32"

PIPE_ACCESS_DUPLEX = 0x3
FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
PIPE_TYPE_BYTE = 0x0
PIPE_WAIT = 0x0
PIPE_REJECT_REMOTE_CLIENTS = 0x8
PIPE_UNLIMITED_INSTANCES = 255
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
TOKEN_QUERY = 0x8
TOKEN_USER_CLASS = 1
SE_KERNEL_OBJECT = 6
OWNER_SECURITY_INFORMATION = 0x1
ERROR_FILE_NOT_FOUND = 2
ERROR_BROKEN_PIPE = 109
ERROR_PIPE_BUSY = 231
ERROR_PIPE_CONNECTED = 535
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", wintypes.LPVOID), ("bInheritHandle", wintypes.BOOL)]


if _IS_WIN:
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _adv = ctypes.WinDLL("advapi32", use_last_error=True)

    def _fn(lib, name, res, *args):
        f = getattr(lib, name)
        f.restype, f.argtypes = res, list(args)
        return f

    _GetCurrentProcess = _fn(_k32, "GetCurrentProcess", wintypes.HANDLE)
    _CloseHandle = _fn(_k32, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
    _LocalFree = _fn(_k32, "LocalFree", wintypes.HLOCAL, wintypes.HLOCAL)
    _CreateNamedPipeW = _fn(
        _k32, "CreateNamedPipeW", wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_SecurityAttributes),
    )
    _ConnectNamedPipe = _fn(_k32, "ConnectNamedPipe", wintypes.BOOL, wintypes.HANDLE, wintypes.LPVOID)
    _CreateFileW = _fn(
        _k32, "CreateFileW", wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    _WaitNamedPipeW = _fn(_k32, "WaitNamedPipeW", wintypes.BOOL, wintypes.LPCWSTR, wintypes.DWORD)
    _ReadFile = _fn(
        _k32, "ReadFile", wintypes.BOOL, wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
    )
    _WriteFile = _fn(
        _k32, "WriteFile", wintypes.BOOL, wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
    )
    _GetNamedPipeClientProcessId = _fn(
        _k32, "GetNamedPipeClientProcessId", wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)
    )
    _FlushFileBuffers = _fn(_k32, "FlushFileBuffers", wintypes.BOOL, wintypes.HANDLE)
    _OpenProcessToken = _fn(
        _adv, "OpenProcessToken", wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
    )
    _GetTokenInformation = _fn(
        _adv, "GetTokenInformation", wintypes.BOOL, wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    )
    _ConvertSidToStringSidW = _fn(
        _adv, "ConvertSidToStringSidW", wintypes.BOOL, wintypes.LPVOID, ctypes.POINTER(wintypes.LPWSTR)
    )
    _ConvertSddl = _fn(
        _adv, "ConvertStringSecurityDescriptorToSecurityDescriptorW", wintypes.BOOL, wintypes.LPCWSTR,
        wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID), wintypes.LPVOID,
    )
    _GetSecurityInfo = _fn(
        _adv, "GetSecurityInfo", wintypes.DWORD, wintypes.HANDLE, ctypes.c_int, wintypes.DWORD,
        ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.LPVOID), wintypes.LPVOID, wintypes.LPVOID,
        ctypes.POINTER(wintypes.LPVOID),
    )


def _err(what: str) -> OSError:
    code = ctypes.get_last_error()
    return OSError(code, f"{what} 失敗：{ctypes.FormatError(code).strip()}")


def _sid_string(psid: int) -> str:
    s = wintypes.LPWSTR()
    if not _ConvertSidToStringSidW(psid, ctypes.byref(s)):
        raise _err("ConvertSidToStringSid")
    try:
        return s.value or ""
    finally:
        _LocalFree(ctypes.cast(s, wintypes.HLOCAL))


_sid_cache: str | None = None


def current_user_sid() -> str:
    global _sid_cache
    if _sid_cache is None:
        if not _IS_WIN:
            raise OSError("named pipe 只支援 Windows")
        token = wintypes.HANDLE()
        if not _OpenProcessToken(_GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
            raise _err("OpenProcessToken")
        try:
            size = wintypes.DWORD()
            _GetTokenInformation(token, TOKEN_USER_CLASS, None, 0, ctypes.byref(size))
            buf = ctypes.create_string_buffer(size.value)
            if not _GetTokenInformation(token, TOKEN_USER_CLASS, buf, size, ctypes.byref(size)):
                raise _err("GetTokenInformation")
            psid = ctypes.cast(buf, ctypes.POINTER(wintypes.LPVOID))[0]  # TOKEN_USER.User.Sid
            _sid_cache = _sid_string(psid)
        finally:
            _CloseHandle(token)
    return _sid_cache


def _socket_dir() -> Path:
    """Directory for the Unix domain socket: 0700, so other accounts cannot even see what is inside it."""
    base = Path.home() / "Library" / "Application Support" if sys.platform == "darwin" else Path(os.environ.get("XDG_RUNTIME_DIR") or Path.home())
    d = base / "finite-monkime"
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def pipe_name() -> str:
    """Windows: the named pipe's path. Elsewhere: the Unix domain socket's path."""
    if _IS_WIN:
        return rf"\\.\pipe\finite-monkime-{current_user_sid()}"
    return str(_socket_dir() / "api.sock")


# ---- Read / write (4-byte length + JSON) ----


def _read_exact(h: int, n: int) -> bytes | None:
    out = bytearray()
    buf = ctypes.create_string_buffer(min(n, 65536) or 1)
    while len(out) < n:
        got = wintypes.DWORD()
        want = min(n - len(out), len(buf))
        if not _ReadFile(h, buf, want, ctypes.byref(got), None):
            if ctypes.get_last_error() == ERROR_BROKEN_PIPE:
                return None
            raise _err("ReadFile")
        if got.value == 0:
            return None
        out += buf.raw[: got.value]
    return bytes(out)


def _write_all(h: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        done = wintypes.DWORD()
        chunk = bytes(view[:65536])
        if not _WriteFile(h, chunk, len(chunk), ctypes.byref(done), None):
            raise _err("WriteFile")
        view = view[done.value:]


def read_message(h: int) -> dict | None:
    head = _read_exact(h, 4)
    if head is None:
        return None
    (n,) = struct.unpack("<I", head)
    if n > MAX_MESSAGE:
        raise OSError(f"訊息太大：{n} 位元組")
    body = _read_exact(h, n)
    if body is None:
        return None
    msg = json.loads(body.decode("utf-8"))
    if not isinstance(msg, dict):
        raise ValueError("訊息要是 JSON 物件")
    return msg


def write_message(h: int, msg: dict) -> None:
    body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    _write_all(h, struct.pack("<I", len(body)) + body)


# ---- server ----


class _WinPipeServer:
    """Accepts connections on a background thread; one thread per connection, calling handler(request) -> response for each request."""

    def __init__(self, handler: Callable[[dict], dict], name: str | None = None):
        self.handler = handler
        self.name = name or pipe_name()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        sid = current_user_sid()
        sddl = f"O:{sid}D:P(A;;GA;;;{sid})"  # owner and the only allowed SID are both the current user (P: do not inherit other permissions)
        self._psd = wintypes.LPVOID()
        if not _ConvertSddl(sddl, 1, ctypes.byref(self._psd), None):
            raise _err("ConvertStringSecurityDescriptorToSecurityDescriptor")
        self._sa = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), self._psd, False)

    def _create(self, first: bool) -> int:
        mode = PIPE_ACCESS_DUPLEX | (FILE_FLAG_FIRST_PIPE_INSTANCE if first else 0)
        h = _CreateNamedPipeW(
            self.name, mode, PIPE_TYPE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
            PIPE_UNLIMITED_INSTANCES, 65536, 65536, 0, ctypes.byref(self._sa),
        )
        if h == INVALID_HANDLE_VALUE or h is None:
            raise _err(f"CreateNamedPipe {self.name}")
        return h

    def start(self) -> None:
        """Create the first instance (raises directly on failure, e.g. if the name was taken), then accept connections in the background."""
        first = self._create(first=True)
        self._thread = threading.Thread(target=self._accept_loop, args=(first,), name="monkime-pipe", daemon=True)
        self._thread.start()
        log.info("Local API: %s", self.name)

    def _accept_loop(self, h: int) -> None:
        while not self._stop.is_set():
            ok = _ConnectNamedPipe(h, None) or ctypes.get_last_error() == ERROR_PIPE_CONNECTED
            try:
                nxt = self._create(first=False)  # open the next instance before handling this one, so the name is never left free for another process to take
            except OSError:
                log.exception("Failed to create the next pipe instance; the local API is stopping")
                _CloseHandle(h)
                return
            if ok and not self._stop.is_set():
                threading.Thread(target=self._serve, args=(h,), name="monkime-pipe-conn", daemon=True).start()
            else:
                _CloseHandle(h)
            h = nxt
        _CloseHandle(h)

    def _serve(self, h: int) -> None:
        pid = wintypes.DWORD()
        if not _GetNamedPipeClientProcessId(h, ctypes.byref(pid)):
            pid.value = 0
        try:
            while True:
                try:
                    req = read_message(h)
                except (ValueError, UnicodeDecodeError) as e:
                    write_message(h, {"ok": False, "error": f"請求格式錯誤：{e}"})
                    return
                if req is None:
                    return
                req["client_pid"] = pid.value  # from Windows; overwrites whatever the request says
                try:
                    resp = self.handler(req)
                except Exception as e:  # a handler should not raise; to be safe
                    log.exception("Local API handler failed")
                    resp = {"ok": False, "error": f"內部錯誤：{e}"}
                write_message(h, resp)
                _FlushFileBuffers(h)
        except OSError as e:
            log.debug("Local API connection ended: %s", e)
        finally:
            _CloseHandle(h)

    def stop(self) -> None:
        self._stop.set()
        try:  # wake the thread that is blocked in ConnectNamedPipe
            _WinClient(self.name, timeout=0.5).close()
        except OSError:
            pass
        if self._thread is not None:
            self._thread.join(timeout=2)


# ---- client (Windows) ----


def _owner_sid(h: int) -> str:
    owner = wintypes.LPVOID()
    psd = wintypes.LPVOID()
    rc = _GetSecurityInfo(h, SE_KERNEL_OBJECT, OWNER_SECURITY_INFORMATION, ctypes.byref(owner), None, None, None,
                          ctypes.byref(psd))
    if rc != 0:
        raise OSError(rc, f"GetSecurityInfo 失敗：{ctypes.FormatError(rc).strip()}")
    try:
        return _sid_string(owner.value)
    finally:
        _LocalFree(psd.value)


class _WinClient:
    """Connects to the backend. call(method, **params) returns the result; it raises RuntimeError on failure (the message is the backend's error description)."""

    def __init__(self, name: str | None = None, timeout: float = 2.0, origin: str = "local"):
        if not _IS_WIN:
            raise OSError("named pipe 只支援 Windows")
        self.name = name or pipe_name()
        self.origin = origin
        while True:
            h = _CreateFileW(self.name, GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, 0, None)
            if h != INVALID_HANDLE_VALUE and h is not None:
                break
            code = ctypes.get_last_error()
            if code == ERROR_FILE_NOT_FOUND:
                raise BackendNotRunning("輸入法還沒啟動（後端在第一次用輸入法時才會啟動）")
            if code != ERROR_PIPE_BUSY or not _WaitNamedPipeW(self.name, int(timeout * 1000)):
                raise _err(f"連線到 {self.name}")
        self.h = h
        try:
            if _owner_sid(h) != current_user_sid():
                raise PermissionError("本機 API 的擁有者不是目前的使用者，不連線")
        except Exception:
            self.close()
            raise

    def call(self, method: str, **params) -> object:
        write_message(self.h, {"method": method, "params": params, "origin": self.origin})
        resp = read_message(self.h)
        if resp is None:
            raise ConnectionError("後端關閉了連線")
        if not resp.get("ok"):
            raise RuntimeError(resp.get("error") or "未知的錯誤")
        return resp.get("result")

    def close(self) -> None:
        if getattr(self, "h", None) is not None:
            _CloseHandle(self.h)
            self.h = None

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


# ---- Unix domain socket (macOS, Linux) ----


def _recv_exact(sock: socket.socket, n: int) -> bytes | None:
    out = bytearray()
    while len(out) < n:
        chunk = sock.recv(n - len(out))
        if not chunk:
            return None
        out += chunk
    return bytes(out)


def read_message_sock(sock: socket.socket) -> dict | None:
    head = _recv_exact(sock, 4)
    if head is None:
        return None
    (n,) = struct.unpack("<I", head)
    if n > MAX_MESSAGE:
        raise OSError(f"訊息太大：{n} 位元組")
    body = _recv_exact(sock, n)
    if body is None:
        return None
    msg = json.loads(body.decode("utf-8"))
    if not isinstance(msg, dict):
        raise ValueError("訊息要是 JSON 物件")
    return msg


def write_message_sock(sock: socket.socket, msg: dict) -> None:
    body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    sock.sendall(struct.pack("<I", len(body)) + body)


def _peer_pid(sock: socket.socket) -> int:
    """The connecting process's pid, straight from the kernel (not from anything the client says about itself)."""
    if sys.platform == "darwin":
        SOL_LOCAL, LOCAL_PEERPID = 0, 0x002
        raw = sock.getsockopt(SOL_LOCAL, LOCAL_PEERPID, 4)
        return struct.unpack("<i", raw)[0]
    raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)  # Linux: struct ucred { pid, uid, gid }
    return struct.unpack("<iII", raw)[0]


class _UnixPipeServer:
    """Same role as _WinPipeServer, over AF_UNIX instead of a named pipe."""

    def __init__(self, handler: Callable[[dict], dict], name: str | None = None):
        self.handler = handler
        self.path = Path(name or pipe_name())
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sock: socket.socket | None = None

    def start(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass
        self._claim_path()
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(self.path))
        os.chmod(self.path, 0o600)
        sock.listen(16)
        self._sock = sock
        self._thread = threading.Thread(target=self._accept_loop, name="monkime-pipe", daemon=True)
        self._thread.start()
        log.info("Local API: %s", self.path)

    def _claim_path(self) -> None:
        """Raise if another process is still listening on this path; otherwise remove a stale socket file, if any."""
        if not self.path.exists():
            return
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            probe.settimeout(0.5)
            probe.connect(str(self.path))
        except OSError:
            pass
        else:
            probe.close()
            raise OSError(f"本機 API 已經在用：{self.path}")
        probe.close()
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()  # type: ignore[union-attr]
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), name="monkime-pipe-conn", daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        try:
            try:
                pid = _peer_pid(conn)
            except OSError:
                pid = 0
            while True:
                try:
                    req = read_message_sock(conn)
                except (ValueError, UnicodeDecodeError) as e:
                    write_message_sock(conn, {"ok": False, "error": f"請求格式錯誤：{e}"})
                    return
                if req is None:
                    return
                req["client_pid"] = pid  # from the kernel; overwrites whatever the request says
                try:
                    resp = self.handler(req)
                except Exception as e:  # a handler should not raise; to be safe
                    log.exception("Local API handler failed")
                    resp = {"ok": False, "error": f"內部錯誤：{e}"}
                write_message_sock(conn, resp)
        except OSError as e:
            log.debug("Local API connection ended: %s", e)
        finally:
            conn.close()

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()  # unblocks the accept() in the background thread
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2)
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


class _UnixClient:
    """Same role as _WinClient, over AF_UNIX instead of a named pipe."""

    def __init__(self, name: str | None = None, timeout: float = 2.0, origin: str = "local"):
        self.path = Path(name or pipe_name())
        self.origin = origin
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(str(self.path))
        except (FileNotFoundError, ConnectionRefusedError):
            raise BackendNotRunning("輸入法還沒啟動（後端在第一次用輸入法時才會啟動）")
        try:
            if self.path.stat().st_uid != os.getuid():
                raise PermissionError("本機 API 的擁有者不是目前的使用者，不連線")
        except Exception:
            sock.close()
            raise
        sock.settimeout(None)
        self.sock = sock

    def call(self, method: str, **params) -> object:
        write_message_sock(self.sock, {"method": method, "params": params, "origin": self.origin})
        resp = read_message_sock(self.sock)
        if resp is None:
            raise ConnectionError("後端關閉了連線")
        if not resp.get("ok"):
            raise RuntimeError(resp.get("error") or "未知的錯誤")
        return resp.get("result")

    def close(self) -> None:
        sock = getattr(self, "sock", None)
        if sock is not None:
            sock.close()
            self.sock = None

    def __enter__(self) -> _UnixClient:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


PipeServer = _WinPipeServer if _IS_WIN else _UnixPipeServer
Client = _WinClient if _IS_WIN else _UnixClient


def call(method: str, **params) -> object:
    """Connect once, call once."""
    with Client() as c:
        return c.call(method, **params)


def main(argv: list[str] | None = None) -> int:
    """命令列：uv run python -m monkime.pipe <方法> ['{"參數": ...}']，例：words.add '{"word": "猴子輸入"}'"""
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print(main.__doc__)
        return 2
    # a backend that hangs must not hang the caller (the installer waits for this command)
    watchdog = threading.Timer(10, os._exit, (4,))
    watchdog.daemon = True
    watchdog.start()
    try:
        params = json.loads(args[1]) if len(args) > 1 else {}
        result = call(args[0], **params)
    except BackendNotRunning as e:
        print(e, file=sys.stderr)
        return 3
    except (RuntimeError, OSError, ValueError) as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return 1
    finally:
        watchdog.cancel()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
