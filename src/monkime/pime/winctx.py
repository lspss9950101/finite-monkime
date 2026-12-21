"""Foreground program name: the "program" layer of user learning (learning.UserModel.set_scope).

PIME does not tell the backend which program is being typed in, so when composition starts we look up the executable that owns the foreground window (at typing time, the foreground window is the target program).
On macOS the shell knows it and sends it with its requests (told): the bundle identifier in lowercase (com.apple.textedit), and the process.
Only the executable name is taken (e.g. discord.exe), not the window title: titles can contain private content such as email subjects or the person you are talking to, and the user model is saved to disk.
"""

from __future__ import annotations

import os
import sys

_cache: dict[int, str] = {}
_told: tuple[str, int] = ("", 0)


def told(app: str, pid: int) -> None:
    """The program being typed in, as the macOS shell says."""
    global _told
    _told = (app.lower(), pid)


def foreground_window() -> int:
    if sys.platform != "win32":
        return _told[1]
    import ctypes

    return ctypes.windll.user32.GetForegroundWindow() or 0


def foreground_app() -> str:
    """Executable name (lowercase) of the foreground program; empty string if it cannot be read."""
    if sys.platform != "win32":
        return _told[0]
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in _cache:
            return _cache[pid.value]
        handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return ""
            name = os.path.basename(buf.value).lower()
        finally:
            kernel32.CloseHandle(handle)
        if len(_cache) > 256:
            _cache.clear()
        _cache[pid.value] = name
        return name
    except Exception:
        return ""


def foreground_pid() -> int:
    """Process that owns the foreground window; 0 if unavailable."""
    if sys.platform != "win32":
        return _told[1]
    try:
        import ctypes
        from ctypes import wintypes

        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if not hwnd:
            return 0
        pid = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value
    except Exception:
        return 0


def _mac_process(pid: int) -> tuple[int, str] | None:
    """(parent, executable name in lowercase), or None when there is no such process."""
    import ctypes
    import struct

    libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
    info = ctypes.create_string_buffer(64)  # struct proc_bsdshortinfo: pid, ppid, pgid, status, comm[16], ...
    if libproc.proc_pidinfo(pid, 13, ctypes.c_uint64(0), info, 64) != 64:  # PROC_PIDT_SHORTBSDINFO
        return None
    parent, comm = struct.unpack_from("<4xI8x16s", info.raw)
    path = ctypes.create_string_buffer(4096)
    n = libproc.proc_pidpath(pid, path, len(path))
    name = os.path.basename(path.raw[:n]) if n > 0 else comm.split(b"\0")[0]
    return parent, name.decode("utf-8", "replace").lower()


def process_chain(pid: int, limit: int = 16) -> list[tuple[int, str]]:
    """pid itself and its parent processes upward: [(pid, executable name in lowercase)]. Used when the MCP bridge registers, to find which terminal/editor the agent runs in."""
    if sys.platform == "darwin":
        chain: list[tuple[int, str]] = []
        while pid > 0 and len(chain) < limit and (p := _mac_process(pid)) is not None:
            chain.append((pid, p[1]))
            pid = p[0]
        return chain
    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260),
            ]

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == wintypes.HANDLE(-1).value:
            return []
        procs: dict[int, tuple[int, str]] = {}
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                procs[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile.lower())
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snap)
        out: list[tuple[int, str]] = []
        seen = set()
        while pid in procs and pid not in seen and len(out) < limit:
            seen.add(pid)
            parent, name = procs[pid]
            out.append((pid, name))
            pid = parent
        return out
    except Exception:
        return []


def process_alive(pid: int, name: str = "") -> bool:
    """The process is still running. If name is given, it must also be the same executable (process IDs get reused)."""
    if sys.platform == "darwin":
        p = _mac_process(pid)
        return p is not None and (not name or p[1] == name.lower())
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:  # STILL_ACTIVE
                return False
            if not name:
                return True
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return False
            return os.path.basename(buf.value).lower() == name.lower()
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False
