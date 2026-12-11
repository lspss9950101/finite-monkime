"""前景程式名稱：使用者學習的「程式」層（learning.UserModel.set_scope）。

PIME 不會告訴後端目前在哪個程式打字；開始組字時查前景視窗所屬的執行檔即可（打字當下前景視窗就是目標程式）。
只取執行檔名稱（例如 discord.exe），不存視窗標題：標題可能含信件主旨、對話對象等私人內容，而使用者模型會存檔。

例外：終端機（foreground_context）。同一個 Windows Terminal 裡有 agent（Claude Code 等）分頁也有 shell 分頁，
中英模式與用詞差很多；讀標題判斷是不是 agent（只看開頭的狀態符號與程式名稱），結果只是「:agent」這個標籤，標題不存。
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


TERMINALS = {"windowsterminal.exe", "conhost.exe", "openconsole.exe", "wezterm-gui.exe", "alacritty.exe",
             "mintty.exe", "tabby.exe", "hyper.exe", "warp.exe", "kitty.exe"}
AGENT_NAMES = ("claude", "codex", "gemini", "aider", "copilot", "opencode", "cursor-agent", "amp")
# Claude Code 把標題開頭換成狀態符號：工作中 ◐◓◑◒（或點字 spinner）、待命 ✳ 等
AGENT_MARKS = set("✳✻✽✶✢✦◐◓◑◒◴◵◶◷")


def is_agent_title(title: str) -> bool:
    t = title.strip()
    if not t:
        return False
    if t[0] in AGENT_MARKS or "\u2800" <= t[0] <= "\u28ff":
        return True
    low = t.lower()
    return any(name in low for name in AGENT_NAMES)


def window_title(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    import ctypes

    buf = ctypes.create_unicode_buffer(512)
    ctypes.windll.user32.GetWindowTextW(hwnd, buf, len(buf))
    return buf.value


def context_of(app: str, title: str) -> str:
    """終端機裡的 agent 分頁 → "程式:agent"；其他照執行檔名稱。"""
    if app in TERMINALS and is_agent_title(title):
        return app + ":agent"
    return app


def foreground_context() -> str:
    """前景程式；終端機再分 agent 分頁（見模組說明）。標題只在這裡讀，不回傳、不存。"""
    app = foreground_app()
    if app in TERMINALS:
        return context_of(app, window_title(foreground_window()))
    return app
