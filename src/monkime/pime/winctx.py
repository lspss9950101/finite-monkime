"""前景程式名稱：使用者學習的「程式」層（learning.UserModel.set_scope）。

PIME 不會告訴後端目前在哪個程式打字；開始組字時查前景視窗所屬的執行檔即可（打字當下前景視窗就是目標程式）。
只取執行檔名稱（例如 discord.exe），不存視窗標題：標題可能含信件主旨、對話對象等私人內容，而使用者模型會存檔。

例外：終端機（foreground_context）。同一個 Windows Terminal 裡有 agent（Claude Code 等）分頁也有 shell 分頁，
中英模式與用詞差很多。Windows Terminal 不公開哪個分頁在前景，所以兩種證據一起看：
行程樹（終端機底下各分頁有沒有 claude.exe 等在跑）＋標題（Claude Code 會把開頭換成 ✳、◐ 等狀態符號）。
結果只是「:agent」這個標籤，標題與行程都不存。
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


AGENT_EXES = {"claude.exe", "codex.exe", "gemini.exe", "aider.exe", "opencode.exe", "cursor-agent.exe", "amp.exe",
              "copilot.exe"}
# 「可能」：看不到裡面在跑什麼，交給標題判斷。npm／pip 裝的 agent 跑在 node 等裡面（也可能只是開發伺服器）；
# ssh／WSL／容器裡的 agent 本機行程樹看不到，但 Claude Code 改標題的控制碼會一路傳回 Windows Terminal
MAYBE_AGENT = {"node.exe", "bun.exe", "python.exe", "ssh.exe", "plink.exe", "mosh.exe", "mosh-client.exe",
               "wsl.exe", "wslhost.exe", "docker.exe", "podman.exe", "kubectl.exe"}
SHELLS = {"powershell.exe", "pwsh.exe", "cmd.exe", "bash.exe", "wsl.exe", "nu.exe", "fish.exe", "zsh.exe"}
HOSTS = {"openconsole.exe", "conhost.exe"}
_procs: tuple[float, list[tuple[int, int, str]]] = (0.0, [])
_refreshing = False


def _snapshot() -> list[tuple[int, int, str]]:
    """(pid, 父 pid, 執行檔名稱小寫)：系統快照（Toolhelp32），約 10 ms。"""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.windll.kernel32
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return []
    out = []
    try:
        e = _PE32()
        e.dwSize = ctypes.sizeof(e)
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            out.append((e.th32ProcessID, e.th32ParentProcessID, e.szExeFile.lower()))
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    return out


if sys.platform == "win32":
    import ctypes as _ct
    from ctypes import wintypes as _wt

    class _PE32(_ct.Structure):
        _fields_ = [("dwSize", _wt.DWORD), ("cntUsage", _wt.DWORD), ("th32ProcessID", _wt.DWORD),
                    ("th32DefaultHeapID", _ct.c_size_t), ("th32ModuleID", _wt.DWORD),
                    ("cntThreads", _wt.DWORD), ("th32ParentProcessID", _wt.DWORD),
                    ("pcPriClassBase", _ct.c_long), ("dwFlags", _wt.DWORD), ("szExeFile", _ct.c_wchar * 260)]


def _processes() -> list[tuple[int, int, str]]:
    """行程清單（最多舊 2 秒）：過期時在背景執行緒更新，按鍵不用等；只有第一次同步讀。"""
    global _procs, _refreshing
    import threading
    import time

    now = time.monotonic()
    stamp, procs = _procs
    if not stamp:
        _procs = (now, _snapshot())
        return _procs[1]
    if now - stamp > 2.0 and not _refreshing:
        _refreshing = True

        def run() -> None:
            global _procs, _refreshing
            try:
                _procs = (time.monotonic(), _snapshot())
            finally:
                _refreshing = False

        threading.Thread(target=run, daemon=True).start()
    return procs


def agent_tabs(procs: list[tuple[int, int, str]], root: int) -> tuple[int, int, int]:
    """root（終端機）底下的分頁數、確定有 agent 的分頁數、可能有 agent（node 等）的分頁數。
    分頁 = root 的子行程（不含 OpenConsole）。"""
    children: dict[int, list[tuple[int, str]]] = {}
    for pid, ppid, name in procs:
        if pid != ppid:
            children.setdefault(ppid, []).append((pid, name))
    tabs = [(pid, name) for pid, name in children.get(root, []) if name not in HOSTS]
    n_agent = n_maybe = 0
    for pid, name in tabs:
        stack, seen, found, maybe = [(pid, name, 0)], set(), False, False
        while stack and not found:
            p, n, depth = stack.pop()
            if n in AGENT_EXES:
                found = True
            else:
                maybe = maybe or n in MAYBE_AGENT
                if depth < 6 and p not in seen:
                    seen.add(p)
                    stack += [(c, cn, depth + 1) for c, cn in children.get(p, [])]
        n_agent += found
        n_maybe += maybe and not found
    return len(tabs), n_agent, n_maybe


def context_of(app: str, title: str, tabs: int | None = None, agents: int | None = None, maybe: int = 0) -> str:
    """終端機裡的 agent 分頁 → "程式:agent"；其他照執行檔名稱。

    tabs／agents／maybe：分頁數、確定有 agent 行程（claude.exe 等）的分頁數、可能有（node 等）的分頁數；
    None 表示不知道，只看標題。
    - 確定和可能都沒有 → 不是（標題再像也不算）
    - 每個分頁都確定有 agent → 是（不看標題：agent 關掉改標題也認得）
    - 其他 → 看標題
    """
    if app not in TERMINALS and app not in SHELLS:
        return app
    if agents is not None:
        if agents + maybe == 0:
            return app
        if agents == tabs:
            return app + ":agent"
    if is_agent_title(title):
        return app + ":agent"
    return app


def foreground_context() -> str:
    """前景程式；終端機（含傳統主控台裡的 shell）再分 agent 分頁（見模組說明）。標題只在這裡讀，不回傳、不存。"""
    app = foreground_app()
    if app not in TERMINALS and app not in SHELLS:
        return app
    hwnd = foreground_window()
    try:
        import ctypes
        from ctypes import wintypes

        pid = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        procs = _processes()
        if app in SHELLS:  # 傳統主控台：視窗就是這個 shell，看它底下有沒有 agent
            tabs, agents, maybe = agent_tabs([(pid.value, -1, app), *procs], -1)
        else:
            tabs, agents, maybe = agent_tabs(procs, pid.value)
    except Exception:
        tabs = agents = None
        maybe = 0
    return context_of(app, window_title(hwnd), tabs, agents, maybe)
