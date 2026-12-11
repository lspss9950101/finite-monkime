"""設定視窗：uv run python -m monkime.pime.settings_ui [--page 教學]（之後從語言列選單的「設定…」開）。

pywebview（系統的 WebView2 畫 HTML/CSS；選用依賴：uv sync --extra ui）。頁面在 ui/settings.html，
用 html= 直接載入（不開本機 HTTP 伺服器、不開任何 TCP 埠）。
獨立行程，透過本機 API（named pipe，見 api.py）和後端溝通；後端沒在跑時只能改設定與中英模式（直接寫檔）。
JS 透過 window.pywebview.api 呼叫下面 JsApi 的方法。
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import json
import logging
import os
import sys
import time
from pathlib import Path

from .. import pipe
from .modes import ModeMemory
from ..symbols import CATEGORIES
from ..typo import FUZZY_PAIRS, TYPO_KINDS

log = logging.getLogger("monkime.settings_ui")
from .settings import USER_KEYS, Settings, _valid, default_style, merge, read_file, update_file

TITLE = "有限猴子輸入法 設定"
UI_DIR = Path(__file__).with_name("ui")


def data_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "finite-monkime"


def system_is_dark() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


# ---- 和後端溝通（後端沒在跑時直接讀寫檔案）----


class Backend:
    def __init__(self, settings_path: Path, modes_path: Path):
        self.settings_path = settings_path
        self.modes_path = modes_path
        self.online = False
        self.info = ""
        self.check()

    def check(self) -> bool:
        try:
            r = pipe.call("ping")
            self.online, self.info = True, f"已連線到輸入法（版本 {r['version']}，行程 {r['pid']}）"
        except pipe.BackendNotRunning:
            self.online, self.info = False, "輸入法沒在跑：可以改設定與中英模式（存進檔案，下次啟動套用），其他功能要先用一下輸入法"
        except Exception as e:
            self.online, self.info = False, f"連不上輸入法：{e}"
        return self.online

    def call(self, method: str, **params):
        """要後端才能做的事；連不上丟 RuntimeError（訊息給使用者看）。"""
        try:
            return pipe.call(method, **params)
        except pipe.BackendNotRunning as e:
            self.online = False
            raise RuntimeError(str(e)) from None

    def get_settings(self) -> tuple[dict, dict]:
        if self.online:
            try:
                r = self.call("settings.get")
                return r["values"], r["defaults"]
            except Exception:
                self.online = False
        cur, d = read_file(self.settings_path), Settings()
        return {k: getattr(cur, k) for k in USER_KEYS}, {k: getattr(d, k) for k in USER_KEYS}

    def set_settings(self, values: dict) -> None:
        if self.online:
            try:
                self.call("settings.set", values=values)
                return
            except RuntimeError:
                pass
        bad = update_file(self.settings_path, values)
        if bad:
            raise RuntimeError(f"這些設定的值不對：{', '.join(bad)}")

    def get_modes(self) -> dict:
        if self.online:
            try:
                return self.call("modes.list")
            except RuntimeError:
                pass
        return dict(sorted(ModeMemory(self.modes_path).modes.items()))

    def set_mode(self, app: str, mode: str | None) -> None:
        if self.online:
            try:
                self.call("modes.set", app=app, mode=mode)
                return
            except RuntimeError:
                pass
        m = ModeMemory(self.modes_path)
        m.remove(app) if mode is None else m.set(app, mode == "en")


# ---- 給 JS 的 API ----


class JsApi:
    """window.pywebview.api.*：每個方法回傳可轉 JSON 的值；失敗回 {"error": 說明}（JS 顯示給使用者）。"""

    def __init__(self, backend: Backend, progress_path: Path):
        self._backend = backend  # 底線開頭：pywebview 不會把它暴露給 JS
        self._progress_path = progress_path
        self._window = None

    def _err(self, e: Exception) -> dict:
        return {"error": str(e)}

    def state(self) -> dict:
        b = self._backend
        b.check()
        values, defaults = b.get_settings()
        return {
            "online": b.online, "info": b.info, "values": values, "defaults": defaults,
            "style": self.preview_style(values), "modes": b.get_modes(), "progress": self.progress(),
            "dataDir": str(data_dir()),
            "symbolCategories": [[k, name, ex] for k, (name, ex) in CATEGORIES.items()],
            "typoKinds": [[k, name, ex] for k, (name, ex) in TYPO_KINDS.items()],
            "fuzzyPairs": [a + b for a, b in FUZZY_PAIRS],
        }

    def preview_style(self, values: dict) -> dict:
        """預覽用的完整外觀（和後端一樣：主題色推出預設值，再套上使用者的 style）。"""
        accent = values.get("accent_color") if _valid("accent_color", values.get("accent_color")) else Settings().accent_color
        theme = values.get("theme") if _valid("theme", values.get("theme")) else "system"
        style = values.get("style") if isinstance(values.get("style"), dict) else {}
        return merge(default_style(accent, theme), style)

    def composition(self) -> dict | None:
        """試打區：輸入法目前的組字（WebView 不畫組字的底色，由頁面自己畫）。"""
        try:
            return self._backend.call("composition.preview", pid=os.getpid())
        except Exception:
            return None

    def fonts(self) -> list[dict]:
        """系統安裝的字型（中文的在前）。"""
        from .fonts import installed_fonts

        try:
            return installed_fonts()
        except Exception:
            return []

    def mcp_command(self) -> str:
        """加到 Claude Code 的指令（用這個環境的 Python；工作目錄就是專案）。"""
        py = Path(sys.prefix) / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        return f'claude mcp add --scope user monkime -- "{py}" -m monkime.mcp'

    def keymap_info(self) -> dict:
        from .keymap import CONTEXTS, TAP_KEYS, describe

        return {"actions": describe(), "contexts": CONTEXTS, "taps": list(TAP_KEYS)}

    def check_keys(self, keys: dict) -> list[str]:
        """快捷鍵設定的問題（寫錯、衝突）；空的表示可以存。"""
        from .keymap import validate

        return validate(keys)

    def set_settings(self, values: dict) -> dict:
        try:
            self._backend.set_settings(values)
            return {"ok": True, "online": self._backend.online}
        except Exception as e:
            return self._err(e)

    def set_mode(self, app: str, mode: str | None) -> dict:
        try:
            self._backend.set_mode(app, mode)
            return {"modes": self._backend.get_modes()}
        except Exception as e:
            return self._err(e)

    def call(self, method: str, params: dict | None = None) -> dict:
        """要後端才能做的事（資料、診斷）。"""
        if method not in {"data.backups", "data.export", "data.import", "data.restore", "data.reset", "diag",
                          "terms.projects", "terms.remove_project", "stats.summary", "stats.problems", "stats.clear",
                          "history.list", "history.undo", "history.clear"}:
            return {"error": f"不允許：{method}"}
        try:
            return {"result": self._backend.call(method, **(params or {}))}
        except Exception as e:
            return self._err(e)

    def pick_file(self, save: bool) -> str | None:
        import webview

        if self._window is None:
            return None
        if save:
            got = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename="finite-monkime-學習資料.json",
                                                  file_types=("JSON (*.json)",))
        else:
            got = self._window.create_file_dialog(webview.FileDialog.OPEN,
                                                  file_types=("學習資料 (*.json;*.sqlite)", "所有檔案 (*.*)"))
        if not got:
            return None
        return os.path.abspath(got if isinstance(got, str) else got[0])

    # ---- 視窗（無邊框：標題列與按鈕是頁面自己畫的）----

    def win_minimize(self) -> None:
        if self._window is not None:
            self._window.minimize()

    def win_toggle_max(self) -> None:
        if self._window is None:
            return
        self._maximized = not getattr(self, "_maximized", False)
        self._window.maximize() if self._maximized else self._window.restore()

    def win_close(self) -> None:
        if self._window is not None:
            self._window.destroy()

    def win_resize_start(self, edge: str) -> None:
        """拖邊緣調整大小（無邊框視窗沒有原生邊框）：讓 Windows 進入一般的調整大小模式。"""
        ht = RESIZE_HIT.get(edge)
        if ht is None or self._window is None or getattr(self, "_maximized", False):
            return
        start_native_resize(self._window, ht)

    def open_folder(self) -> None:
        if sys.platform == "win32":
            os.startfile(data_dir())  # noqa: S606

    # ---- 教學進度（data_dir/tutorial.json：{課程 id: {"stars": 1-3, "time": 秒}}）----

    def progress(self) -> dict:
        try:
            data = json.loads(self._progress_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_progress(self, lesson: str, stars: int, seconds: float) -> dict:
        data = self.progress()
        old = data.get(lesson) or {}
        if stars >= old.get("stars", 0):
            data[lesson] = {"stars": max(1, min(3, int(stars))), "time": round(float(seconds), 1),
                            "at": time.strftime("%Y-%m-%d %H:%M")}
        try:
            self._progress_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._progress_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self._progress_path)
        except OSError as e:
            return self._err(e)
        return data

    def reset_progress(self) -> dict:
        self._progress_path.unlink(missing_ok=True)
        return {}


def build_html(page: str = "") -> str:
    """把 ui/settings.html 的 CSS、JS 內嵌成一份（pywebview 用 html= 載入，不需要伺服器）。"""
    html = (UI_DIR / "settings.html").read_text(encoding="utf-8")
    css = (UI_DIR / "settings.css").read_text(encoding="utf-8")
    js = (UI_DIR / "settings.js").read_text(encoding="utf-8")
    boot = f"<script>window.START_PAGE={json.dumps(page)};</script>"
    logo = UI_DIR / "logo.svg"  # scripts/make_icons.py 產生
    if logo.exists():
        html = html.replace('src="logo.svg"', f'src="data:image/svg+xml;base64,{base64.b64encode(logo.read_bytes()).decode()}"')
    return (html.replace('<link rel="stylesheet" href="settings.css">', f"<style>{css}</style>")
                .replace('<script src="settings.js"></script>', f"{boot}<script>{js}</script>"))


def round_corners(window) -> None:
    """無邊框視窗也要 Windows 11 的圓角（DWMWA_WINDOW_CORNER_PREFERENCE = 圓角）；舊版 Windows 沒有就算了。"""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(window.native.Handle.ToInt64())
        pref = ctypes.c_int(2)  # DWMWCP_ROUND
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
    except Exception:
        pass


RESIZE_HIT = {"l": 10, "r": 11, "t": 12, "tl": 13, "tr": 14, "b": 15, "bl": 16, "br": 17}  # WM_NCHITTEST 的 HT*


def start_native_resize(window, ht: int) -> None:
    """在視窗的 UI 執行緒放開滑鼠擷取（WebView 拿著），再送 WM_NCLBUTTONDOWN：Windows 接手調整大小（會遵守最小尺寸）。"""
    if sys.platform != "win32":
        return
    try:
        from System import Action  # pythonnet（pywebview 的 WinForms 後端）

        form = window.native
        hwnd = int(form.Handle.ToInt64())
        user32 = ctypes.windll.user32

        def go() -> None:
            user32.ReleaseCapture()
            user32.SendMessageW(hwnd, 0x00A1, ht, 0)  # WM_NCLBUTTONDOWN

        form.BeginInvoke(Action(go))
    except Exception:
        log.exception("調整視窗大小失敗")


def bring_to_front(hwnd: int) -> None:
    """設定視窗是背景的輸入法後端開的，Windows 不讓它自己搶到前景（會開在別的視窗後面）。
    先暫時設成最上層把它拉上來，再用「按一下 Alt」解開前景鎖定後 SetForegroundWindow。"""
    user32 = ctypes.windll.user32
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    flags = 0x0001 | 0x0002 | 0x0040  # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
    user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, flags)  # HWND_TOPMOST
    user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, flags)  # HWND_NOTOPMOST：留在最前面，但不一直蓋住別人
    if user32.GetForegroundWindow() != hwnd:
        user32.keybd_event(0x12, 0, 0, 0)  # VK_MENU 按下
        user32.keybd_event(0x12, 0, 2, 0)  # 放開（KEYEVENTF_KEYUP）
        user32.SetForegroundWindow(hwnd)


def window_icon(window) -> None:
    """工作列和 Alt+Tab 用猴子圖示（不然是 Python 的）。"""
    if sys.platform != "win32":
        return
    try:
        from System import Action
        from System.Drawing import Icon

        icon = UI_DIR / "icon.ico"
        if icon.exists():
            form = window.native
            form.BeginInvoke(Action(lambda: setattr(form, "Icon", Icon(str(icon)))))
    except Exception:
        log.exception("設定視窗圖示失敗")


def on_shown(window) -> None:
    round_corners(window)
    window_icon(window)
    if sys.platform == "win32":
        try:
            bring_to_front(int(window.native.Handle.ToInt64()))
        except Exception:
            log.exception("帶到前面失敗")


def focus_existing() -> bool:
    """已經開著就帶到前面，不開第二個。"""
    if sys.platform != "win32":
        return False
    hwnd = ctypes.windll.user32.FindWindowW(None, TITLE)
    if hwnd:
        bring_to_front(hwnd)
        return True
    return False


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=TITLE)
    ap.add_argument("--page", default="", help="一開始顯示的頁面（例：教學、外觀）")
    ap.add_argument("--debug", action="store_true", help="開 WebView2 的開發者工具")
    args = ap.parse_args(argv)
    if focus_existing():
        return
    if sys.platform == "win32":  # 自己一組工作列按鈕（不跟其他 Python 程式擠在一起、用自己的圖示）
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("FiniteMonkime.Settings")
    try:
        import webview
    except ImportError:
        sys.exit("設定視窗需要 pywebview：在 repo 執行 uv sync --extra ui")
    d = data_dir()
    api = JsApi(Backend(d / "settings.json", d / "app_modes.json"), d / "tutorial.json")
    dark = system_is_dark()
    window = webview.create_window(
        TITLE, html=build_html(args.page), js_api=api, width=1100, height=760, min_size=(880, 620),
        background_color="#1b1d1c" if dark else "#ffffff", frameless=True, easy_drag=False, shadow=True,
    )
    api._window = window
    window.events.shown += lambda: on_shown(window)
    webview.start(debug=args.debug)


if __name__ == "__main__":
    main()
