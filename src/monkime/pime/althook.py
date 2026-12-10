"""按住 Alt 選字：TSF 不會把 Alt（系統鍵）送給輸入法，所以在後端行程裝低階鍵盤攔截（WH_KEYBOARD_LL）。

- 只在「前景程式正在組字」時攔下 Alt 按下／放開，改送 F24（沒有程式在用的鍵），TSF 會把 F24 交給輸入法；
  service 把 F24 當成選字鍵（Settings.pick_key）
- Alt 被攔下後，系統不認為 Alt 按著，所以按住時的數字鍵、方向鍵是一般按鍵，照常送到輸入法（用來移動反白）
- 其他時候 Alt 完全照常（不在組字、前景視窗換了、輸入法被停用）
- 組字中按住 Alt 再按 Tab：放開攔截並補送真的 Alt，讓 Alt+Tab 照常運作

攔截在背景執行緒的訊息迴圈裡執行；should_intercept 必須很快（只讀共用狀態）。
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
# 自己送出的按鍵帶這個標記（dwExtraInfo）。不能用 LLKHF_INJECTED 判斷：
# 遠端桌面、AutoHotkey 等送來的按鍵也有 INJECTED，會把使用者真的按的 Alt 一起跳過
OWN_MARK = 0x4D4B4D45  # "MKME"
INPUT_KEYBOARD = 1

LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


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
        self.describe = describe  # 診斷用：攔截判斷的依據（寫進記錄）
        self.holding = False
        self._seen_any = False
        self.last_event = 0.0  # 攔截最後一次收到按鍵的時間（time.monotonic）
        self._started = 0.0
        self._thread_id = 0
        self.restarts = 0
        self._proc = HOOKPROC(self._callback)  # 要留著參照，不然會被回收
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
        """輸入法剛收到一個按鍵時呼叫：低階攔截一定比程式先看到按鍵，所以攔截如果好一陣子沒收到事件，
        就是被 Windows 拿掉了（回呼逾時會被靜默移除，例如 Python 正忙著轉換），重新裝一次。"""
        now = time.monotonic()
        # 系統管理員身分的程式，攔截本來就收不到它的按鍵：最多每 30 秒重裝一次，不要一直重裝
        if now - max(self.last_event, self._started) < 2.0 or now - self._started < 30.0 and self.restarts:
            return
        self.restarts += 1
        log.warning("鍵盤攔截好像被 Windows 移除了（%.1f 秒沒收到按鍵），重新安裝（第 %d 次）",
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
            log.error("裝不上鍵盤攔截（%d），按住 Alt 選字不能用", ctypes.GetLastError())
            return
        log.info("按住 Alt 選字：鍵盤攔截已啟用")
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
                    log.info("鍵盤攔截：收到第一個按鍵事件")
                vk = kb.vkCode
                # 回呼要很快：只有 Alt 與選字中的 Tab 需要判斷，其他直接放行
                if (vk in ALT_KEYS or (self.holding and vk == VK_TAB)) and kb.dwExtraInfo != OWN_MARK:
                    if vk in ALT_KEYS and wparam in (WM_KEYDOWN, WM_SYSKEYDOWN) and not self.holding:
                        log.debug("攔截看到 Alt（旗標 %#x）", kb.flags)
                    if self._handle(vk, wparam):
                        return 1  # 吃掉
        except Exception:
            log.exception("鍵盤攔截出錯")
        return ctypes.windll.user32.CallNextHookEx(None, code, wparam, lparam)

    def _handle(self, vk: int, wparam: int) -> bool:
        down = wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
        if vk in ALT_KEYS:
            if down:
                if self.holding:
                    return True  # 自動重複
                intercept = self.should_intercept()
                log.debug("Alt 按下：%s（%s）", "攔截、送 F24" if intercept else "放行",
                         self.describe() if self.describe else "")
                if intercept:
                    self.holding = True
                    send_key(VK_F24)
                    return True
                return False
            if self.holding:
                self.holding = False
                send_key(VK_F24, up=True)
                log.debug("Alt 放開：送 F24 放開")
                return True
            return False
        if self.holding and vk == VK_TAB and down:
            # 想要 Alt+Tab：結束選字（F24 放開 = 確定或取消），補送真的 Alt，讓這個 Tab 照常
            self.holding = False
            send_key(VK_F24, up=True)
            send_key(VK_MENU)
            return False
        return False
