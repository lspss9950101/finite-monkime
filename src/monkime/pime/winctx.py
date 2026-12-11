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
