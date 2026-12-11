"""前景程式名稱：使用者學習的「程式」層（learning.UserModel.set_scope）。

PIME 不會告訴後端目前在哪個程式打字；開始組字時查前景視窗所屬的執行檔即可（打字當下前景視窗就是目標程式）。
只取執行檔名稱（例如 discord.exe），不取視窗標題：標題可能含信件主旨、對話對象等私人內容，而使用者模型會存檔。
"""

from __future__ import annotations

import os
import sys

_cache: dict[int, str] = {}


def foreground_window() -> int:
    if sys.platform != "win32":
        return 0
    import ctypes

    return ctypes.windll.user32.GetForegroundWindow() or 0


def foreground_app() -> str:
    """前景程式的執行檔名稱（小寫）；取不到時回傳空字串。"""
    if sys.platform != "win32":
        return ""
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
    """前景視窗所屬的行程；取不到時 0。"""
    if sys.platform != "win32":
        return 0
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


def process_chain(pid: int, limit: int = 16) -> list[tuple[int, str]]:
    """pid 自己和往上的父行程 [(pid, 執行檔名稱小寫)]（MCP 橋接程式報到用：找出 agent 跑在哪個終端機／編輯器裡）。"""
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
    """行程還在（給了 name 就還要是同一個執行檔：行程編號會被重複使用）。"""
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
