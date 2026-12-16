"""Hold Alt to pick a candidate: TSF does not pass Alt (a system key) to the input method, so the backend process installs a low-level keyboard hook (WH_KEYBOARD_LL).

- Only while the foreground program is composing does the hook intercept Alt down/up, and it sends F24 instead (a key no program uses); TSF passes F24 to the input method,
  where service treats F24 as the pick key (Settings.pick_key)
- After Alt is intercepted, the system does not consider Alt held down, so number keys and arrow keys pressed while holding it are ordinary keys and reach the input method (used to move the highlight)
- At other times Alt behaves exactly as usual (not composing, the foreground window changed, or the input method is disabled)
- Pressing Tab while holding Alt during composition: release the interception and send the real Alt, so Alt+Tab works as usual

The hook runs in the message loop of a background thread; should_intercept must be fast (it only reads shared state).
"""

from __future__ import annotations

import ctypes
import logging
import threading
import time
from collections.abc import Callable
from ctypes import wintypes

log = logging.getLogger("monkime.pime")

VK_F24 = 0x87
VK_TAB = 0x09
VK_MENU = 0x12
ALT_KEYS = (0x12, 0xA4, 0xA5)  # VK_MENU、VK_LMENU、VK_RMENU
WH_KEYBOARD_LL = 13
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
LLKHF_INJECTED = 0x10
KEYEVENTF_KEYUP = 0x2
# Keys we send ourselves carry this marker (dwExtraInfo). LLKHF_INJECTED cannot be used for this:
# keys sent by remote desktop, AutoHotkey etc. also have INJECTED, which would skip the real Alt the user pressed too
OWN_MARK = 0x4D4B4D45  # "MKME"
INPUT_KEYBOARD = 1

LRESULT = ctypes.c_ssize_t
HOOKPROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(  # CFUNCTYPE only so tests can import this off Windows
    LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("_pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def send_key(vk: int, up: bool = False) -> None:
    inp = INPUT(INPUT_KEYBOARD, _INPUTUNION(ki=KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP if up else 0, 0, OWN_MARK)))
    ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


class AltHook:
    def __init__(self, should_intercept: Callable[[], bool], describe: Callable[[], str] | None = None):
        self.should_intercept = should_intercept
        self.describe = describe  # for diagnosis: the basis of the interception decision (written to the log)
        self.holding = False
        self._seen_any = False
        self.last_event = 0.0  # time (time.monotonic) when the interception last received a key
        self._started = 0.0
        self._thread_id = 0
        self.restarts = 0
        self._proc = HOOKPROC(self._callback)  # keep a reference, or it would be garbage collected
        self._thread: threading.Thread | None = None
        user32 = ctypes.windll.user32
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        self._hook = None

    def start(self) -> None:
        self._started = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="alt-hook", daemon=True)
        self._thread.start()

    def check_alive(self) -> None:
        """Called when the input method first receives a keystroke. The low-level hook always sees the key before the program does, so if the hook has received no events for a while,
        it has been removed by Windows (callbacks that time out are silently removed, e.g. when Python is busy converting), and it is installed again."""
        now = time.monotonic()
        # A program running as administrator never has its keys seen by the hook anyway: reinstall at most every 30 seconds, not constantly
        if now - max(self.last_event, self._started) < 2.0 or now - self._started < 30.0 and self.restarts:
            return
        self.restarts += 1
        log.warning("The keyboard hook seems to have been removed by Windows (no keys for %.1f s); reinstalling (attempt %d)",
                    now - max(self.last_event, self._started), self.restarts)
        user32 = ctypes.windll.user32
        if self._hook:
            user32.UnhookWindowsHookEx(self._hook)
            self._hook = None
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)  # WM_QUIT
        self.holding = False
        self.start()

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        self._hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._proc, None, 0)
        if not self._hook:
            log.error("Could not install the keyboard hook (%d); holding Alt to pick will not work", ctypes.GetLastError())
            return
        log.info("Hold Alt to pick: keyboard hook enabled")
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _callback(self, code: int, wparam: int, lparam: int) -> int:
        try:
            if code == 0:
                self.last_event = time.monotonic()
                kb = KBDLLHOOKSTRUCT.from_address(lparam)
                if not self._seen_any:
                    self._seen_any = True
                    log.info("Keyboard hook: received the first key event")
                vk = kb.vkCode
                # The callback must be fast: only Alt and Tab during picking need a decision; everything else passes straight through
                if (vk in ALT_KEYS or (self.holding and vk == VK_TAB)) and kb.dwExtraInfo != OWN_MARK:
                    if vk in ALT_KEYS and wparam in (WM_KEYDOWN, WM_SYSKEYDOWN) and not self.holding:
                        log.debug("hook saw Alt (flags %#x)", kb.flags)
                    if self._handle(vk, wparam):
                        return 1  # swallow
        except Exception:
            log.exception("Keyboard hook error")
        return ctypes.windll.user32.CallNextHookEx(None, code, wparam, lparam)

    def _handle(self, vk: int, wparam: int) -> bool:
        down = wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
        if vk in ALT_KEYS:
            if down:
                if self.holding:
                    return True  # auto-repeat
                intercept = self.should_intercept()
                log.debug("Alt down: %s (%s)", "intercepted, sending F24" if intercept else "passed through",
                         self.describe() if self.describe else "")
                if intercept:
                    self.holding = True
                    send_key(VK_F24)
                    return True
                return False
            if self.holding:
                self.holding = False
                send_key(VK_F24, up=True)
                log.debug("Alt up: sending F24 release")
                return True
            return False
        if self.holding and vk == VK_TAB and down:
            # Alt+Tab wanted: end the pick (F24 release = confirm or cancel), send the real Alt, so this Tab works as usual
            self.holding = False
            send_key(VK_F24, up=True)
            send_key(VK_MENU)
            return False
        return False
