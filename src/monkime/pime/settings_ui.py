"""Settings window: uv run python -m monkime.pime.settings_ui [--page 教學] (later opened from the language-bar menu's 「設定…」).

pywebview (the system's WebView2 draws the HTML/CSS; optional dependency: uv sync --extra ui). The page is ui/settings.html,
loaded with html= directly (no local HTTP server, no TCP port opened).
A separate process that talks to the backend through the local API (named pipe, see api.py); when the backend is not running, only settings and the Chinese/English mode can be changed (written directly to the file).
JS calls the methods of JsApi below through window.pywebview.api.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from .. import crashlog, pipe
from . import icons, monkey
from .askrate import ANSWER_NAMES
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


def log_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "finite-monkime"


_JS_FRAME = re.compile(r"^at (?:async )?([\w.$<>]+)?.*?(:\d+:\d+)\)?$")


def describe_js(name: str, message: str, stack: str) -> str:
    """Kind of error and places in settings.js; the text only where it cannot hold what the user typed."""
    if name in ("TypeError", "ReferenceError", "SyntaxError"):
        name += ": " + message[:200]
    frames = [m for line in stack.splitlines()[:15] if (m := _JS_FRAME.search(line.strip()))]
    return "\n".join([name, *(f"  at {m[1] or '(anonymous)'}{m[2]}" for m in frames)])


def system_is_dark() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


# ---- Talking to the backend (when it is not running, read and write the files directly) ----


# what the backend says to a settings window it did not start (api.py _check_mcp): it was restarted after this window was opened
RESTARTED = "設定視窗請關掉再開一次"


class Backend:
    def __init__(self, settings_path: Path, modes_path: Path):
        self.settings_path = settings_path
        self.modes_path = modes_path
        self.online = False
        self.restarted = False  # the backend runs but does not trust this window: it was restarted (an update, a crash) after it opened
        self.info = ""
        self.mcp_pending: list[str] = []
        self.check()

    def check(self) -> bool:
        try:
            r = pipe.call("ping")
            try:
                pipe.call("modes.list")
            except RuntimeError:  # the input method was restarted after this window was opened
                self.online, self.restarted, self.info = False, True, "輸入法重新啟動過，正在重新開啟設定視窗…"
                return False
            self.restarted = False
            self.online, self.info = True, f"已連線到輸入法（版本 {r['version']}，行程 {r['pid']}）"
        except pipe.BackendNotRunning:
            self.online, self.info = False, "輸入法沒在跑：可以改設定與中英模式（存進檔案，下次啟動套用），其他功能要先用一下輸入法"
        except Exception as e:
            self.online, self.info = False, f"連不上輸入法：{e}"
        return self.online

    def call(self, method: str, **params):
        """Things that need the backend; if it cannot be reached, raises RuntimeError (the message is shown to the user)."""
        try:
            return pipe.call(method, **params)
        except pipe.BackendNotRunning as e:
            self.online = False
            raise RuntimeError(str(e)) from None

    def get_settings(self) -> tuple[dict, dict]:
        if self.online:
            try:
                r = self.call("settings.get")
                self.mcp_pending = r.get("mcp_pending", [])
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


# ---- API for JS ----


class JsApi:
    """window.pywebview.api.*: each method returns a JSON-convertible value; on failure returns {"error": description} (JS shows it to the user)."""

    def __init__(self, backend: Backend, progress_path: Path, reopen: bool = True):
        self._backend = backend  # leading underscore: pywebview does not expose it to JS
        self._progress_path = progress_path
        self._window = None
        self._page = ""  # the page shown now (JS reports it), to open the new window at
        self._can_reopen = reopen
        self.reopen_page: str | None = None  # set when this window closed itself to be opened again by the backend (see main)
        self._texts: list[str] = []  # texts to learn from; only here, until the page is left
        self._analysis: dict | None = None
        self._dict = None

    def _err(self, e: Exception) -> dict:
        return {"error": str(e)}

    def page(self, name: str) -> None:
        self._page = str(name)[:40]

    def alive(self) -> bool:
        """The window came to the front: if the input method was restarted meanwhile, this window is replaced by a new one."""
        self._backend.check()
        return not self._reopen_if_restarted()

    def _reopen_if_restarted(self) -> bool:
        """The backend only trusts the windows it started, so after it restarted (an update, a crash) this one can do little.
        Instead of asking the user to close it and open it again: close it, and main asks the backend for a new one at this page."""
        if not (self._backend.restarted and self._can_reopen and self._window is not None):
            return False
        if self.reopen_page is None:
            self.reopen_page = self._page
            log.info("The input method was restarted; opening the settings window again at %r", self._page)
            threading.Thread(target=self._window.destroy, daemon=True).start()
        return True

    def state(self) -> dict:
        b = self._backend
        b.check()
        self._reopen_if_restarted()
        values, defaults = b.get_settings()
        return {
            "online": b.online, "info": b.info, "values": values, "defaults": defaults,
            "style": self.preview_style(values), "modes": b.get_modes(), "progress": self.progress(),
            "dataDir": str(data_dir()), "answerKeys": ANSWER_NAMES, "mcpPending": b.mcp_pending,
            "symbolCategories": [[k, name, ex] for k, (name, ex) in CATEGORIES.items()],
            "typoKinds": [[k, name, ex] for k, (name, ex) in TYPO_KINDS.items()],
            "fuzzyPairs": [a + b for a, b in FUZZY_PAIRS],
            "mcpCommands": self.mcp_commands(),
        }

    def preview_style(self, values: dict) -> dict:
        """Full appearance for preview (same as the backend: theme color gives the defaults, with the user's style applied on top),
        and the monkey's colors ("monkey": only for this page)."""
        accent = values.get("accent_color") if _valid("accent_color", values.get("accent_color")) else Settings().accent_color
        theme = values.get("theme") if _valid("theme", values.get("theme")) else "system"
        style = values.get("style") if _valid("style", values.get("style")) else {}
        return {**merge(default_style(accent, theme), style), "monkey": monkey.palette(accent)}

    def composition(self) -> dict | None:
        """Trial box: the current composition of the input method (WebView does not draw the composition background; the page draws it itself)."""
        try:
            return self._backend.call("composition.preview", pid=os.getpid())
        except Exception:
            return None

    def practice(self, on: bool) -> None:
        """The tutorial box got or lost the focus: what is typed there is not learned."""
        try:
            self._backend.call("practice", pid=os.getpid(), on=bool(on))
        except Exception:  # the input method is not running
            pass

    def fonts(self) -> list[dict]:
        """Fonts installed on the system (Chinese ones first)."""
        from .fonts import installed_fonts

        try:
            return installed_fonts()
        except Exception:
            return []

    def mcp_commands(self) -> list[tuple[str, str]]:
        """(agent, the command that adds the MCP server to it); uses this environment's Python, and the agent starts it in the project folder.
        The "--" is quoted: the .ps1 that npm installs for codex and gemini loses a bare one in PowerShell. Gemini takes it after the program, not before."""
        if sys.platform == "win32":  # .venv is Scripts\python.exe; the installer's embedded Python sits directly under the prefix
            py = next((p for p in (Path(sys.prefix) / "Scripts/python.exe", Path(sys.prefix) / "python.exe") if p.exists()),
                      Path(sys.executable))
        else:
            py = Path(sys.prefix) / "bin/python"
        return [
            ("Claude Code", f'claude mcp add --scope user monkime "--" "{py}" -m monkime.mcp'),
            ("Codex", f'codex mcp add monkime "--" "{py}" -m monkime.mcp'),
            ("Gemini CLI", f'gemini mcp add --scope user monkime "{py}" "--" -m monkime.mcp'),
        ]

    def keymap_info(self) -> dict:
        from .keymap import CONTEXTS, TAP_KEYS, describe

        return {"actions": describe(), "contexts": CONTEXTS, "taps": list(TAP_KEYS)}

    def check_keys(self, keys: dict) -> list[str]:
        """Problem with the keyboard shortcut settings (wrong, conflicting); empty means it can be saved."""
        from .keymap import validate

        return validate(keys)

    def set_settings(self, values: dict) -> dict:
        try:
            self._backend.set_settings(values)
            if "accent_color" in values and self._window is not None:
                window_icon(self._window, self._accent())
            return {"ok": True, "online": self._backend.online}
        except Exception as e:
            return self._err(e)

    def _accent(self) -> str:
        return self._backend.get_settings()[0]["accent_color"]

    def set_mode(self, app: str, mode: str | None) -> dict:
        try:
            self._backend.set_mode(app, mode)
            return {"modes": self._backend.get_modes()}
        except Exception as e:
            return self._err(e)

    def call(self, method: str, params: dict | None = None) -> dict:
        """Things that need the backend (data, diagnostics)."""
        if method not in {"data.backups", "data.export", "data.import", "data.restore", "data.reset", "diag",
                          "terms.projects", "terms.remove_project", "stats.summary", "stats.problems", "stats.clear", "stats.export",
                          "history.list", "history.undo", "history.clear", "words.list", "words.add", "words.forget",
                          "update.status", "update.check", "update.install", "update.skip"}:
            return {"error": f"不允許：{method}"}
        try:
            return {"result": self._backend.call(method, **(params or {}))}
        except Exception as e:
            if RESTARTED in str(e):
                self._backend.restarted = True
                if self._reopen_if_restarted():
                    return {"error": "輸入法重新啟動過，正在重新開啟設定視窗…"}
            return self._err(e)

    def js_error(self, name: str, message: str, stack: str) -> None:
        log.error("Error in the page: %s", describe_js(str(name)[:40], str(message), str(stack)))

    def errors(self) -> dict:
        return crashlog.recent_errors(log_dir())

    def pick_file(self, save: bool, name: str = "finite-monkime-學習資料.json") -> str | None:
        import webview

        if self._window is None:
            return None
        if save:
            got = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=name,
                                                  file_types=("JSON (*.json)",))
        else:
            got = self._window.create_file_dialog(webview.FileDialog.OPEN,
                                                  file_types=("學習資料 (*.json;*.sqlite)", "所有檔案 (*.*)"))
        if not got:
            return None
        return os.path.abspath(got if isinstance(got, str) else got[0])

    # ---- Learning from the user's own text (textlearn.py) ----

    def learn_files(self) -> dict | None:
        """Choose text files; returns what they contain (None: cancelled)."""
        import webview

        if self._window is None:
            return None
        got = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True,
                                              file_types=("文字檔 (*.txt;*.md;*.csv;*.log)", "所有檔案 (*.*)"))
        if not got:
            return None
        from ..textlearn import decode

        texts = []
        for p in [got] if isinstance(got, str) else got:
            path = Path(p)
            try:
                if path.stat().st_size > 50_000_000:
                    return {"error": f"{path.name} 太大（上限 50 MB）"}
                data = path.read_bytes()
            except OSError as e:
                return self._err(e)
            if b"\0" in data[:4096] and data[:2] not in (b"\xff\xfe", b"\xfe\xff"):
                return {"error": f"{path.name} 不是純文字檔。Word 或 PDF 請先複製內容再貼上"}
            texts.append(decode(data))
        return self._learn_texts(texts)

    def learn_paste(self, text: str) -> dict:
        return self._learn_texts([str(text)])

    def _learn_texts(self, texts: list[str]) -> dict:
        from ..textlearn import speakers

        self._texts, self._analysis = texts, None
        who: dict[str, int] = {}
        for t in texts:
            for name, n in speakers(t):
                who[name] = who.get(name, 0) + n
        return {"speakers": sorted(who.items(), key=lambda x: -x[1])}

    def learn_analyse(self, speaker: str = "") -> dict:
        """Analyse the chosen texts (speaker: only this person's messages of a chat export); returns the preview."""
        from ..dictionary import Dictionary
        from ..textlearn import MAX_CHARS, analyse, messages_of, speakers

        try:
            if self._dict is None:
                self._dict = Dictionary.load()
            text = "\n".join(messages_of(t, speaker) if speaker and speakers(t) else t for t in self._texts)
            r = analyse(text, self._dict)
        except Exception as e:
            log.exception("Analysing text failed")
            return self._err(e)
        self._analysis = r
        return {"chars": r["chars"], "cut": len(text) > MAX_CHARS, "kinds": len(r["uni"]), "pairs": len(r["bi"]),
                "words": [[w, n] for w, _, n in r["words"]], "english": [w for w, _ in r["english"]]}

    def learn_apply(self, skip: list[str]) -> dict:
        if self._analysis is None:
            return {"error": "還沒有分析"}
        try:
            result = self._backend.call("data.learn", result=self._analysis, skip=skip)
        except Exception as e:
            return self._err(e)
        self.learn_cancel()
        return {"result": result}

    def learn_cancel(self) -> None:
        self._texts, self._analysis = [], None

    # ---- Window (borderless: the title bar and buttons are drawn by the page itself) ----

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
        """Drag the edge to resize (a borderless window has no native border): makes Windows enter the normal resize mode."""
        ht = RESIZE_HIT.get(edge)
        if ht is None or self._window is None or getattr(self, "_maximized", False):
            return
        start_native_resize(self._window, ht)

    def diag_contents(self) -> dict:
        from .diagexport import EXCLUDED, INCLUDED

        return {"included": INCLUDED, "excluded": EXCLUDED}

    def export_diag(self) -> dict:
        from .diagexport import export, show_in_folder

        try:
            path = export()
        except Exception as e:
            return self._err(e)
        show_in_folder(path)
        return {"path": str(path)}

    def open_folder(self) -> None:
        if sys.platform == "win32":
            os.startfile(data_dir())  # noqa: S606

    def open_release(self, url: str) -> None:
        """A release page of this project in the browser (only those: the page must not open other things)."""
        from .updater import REPO

        if not url.startswith(f"https://github.com/{REPO}/releases/"):
            return
        if sys.platform == "win32":
            os.startfile(url)  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.run(["open", url], check=False)

    # ---- Tutorial progress (data_dir/tutorial.json: {lesson id: true}) ----

    def progress(self) -> dict:
        try:
            data = json.loads(self._progress_path.read_text(encoding="utf-8"))
            return dict.fromkeys(data, True) if isinstance(data, dict) else {}  # earlier versions also kept stars and times
        except (OSError, ValueError):
            return {}

    def save_progress(self, lesson: str) -> dict:
        data = {**self.progress(), str(lesson): True}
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
    """Inline the CSS and JS of ui/settings.html into one document (loaded with html=, so no server is needed)."""
    html = (UI_DIR / "settings.html").read_text(encoding="utf-8")
    css = (UI_DIR / "settings.css").read_text(encoding="utf-8")
    js = (UI_DIR / "settings.js").read_text(encoding="utf-8")
    boot = f"<script>window.START_PAGE={json.dumps(page)};</script>"
    logo = UI_DIR / "logo.svg"  # generated by scripts/make_icons.py
    if logo.exists():
        svg = monkey.themed_svg(logo.read_text(encoding="utf-8")).replace("<svg ", '<svg class="brand-logo" aria-hidden="true" ', 1)
        html = html.replace('<img class="brand-logo" src="logo.svg" alt="">', svg)  # inline: it follows the theme color
    return (html.replace('<link rel="stylesheet" href="settings.css">', f"<style>{css}</style>")
                .replace('<script src="settings.js"></script>', f"{boot}<script>{js}</script>"))


def round_corners(window) -> None:
    """The borderless window also needs Windows 11 rounded corners (DWMWA_WINDOW_CORNER_PREFERENCE = round); older Windows versions just skip it."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(window.native.Handle.ToInt64())
        pref = ctypes.c_int(2)  # DWMWCP_ROUND
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
    except Exception:
        pass


RESIZE_HIT = {"l": 10, "r": 11, "t": 12, "tl": 13, "tr": 14, "b": 15, "bl": 16, "br": 17}  # HT* for WM_NCHITTEST


def start_native_resize(window, ht: int) -> None:
    """Release the mouse capture on the window's UI thread (WebView holds it), then send WM_NCLBUTTONDOWN: Windows takes over the resize (it respects the minimum size)."""
    if sys.platform != "win32":
        return
    try:
        from System import Action  # pythonnet (pywebview's WinForms backend)

        form = window.native
        hwnd = int(form.Handle.ToInt64())
        user32 = ctypes.windll.user32

        def go() -> None:
            user32.ReleaseCapture()
            user32.SendMessageW(hwnd, 0x00A1, ht, 0)  # WM_NCLBUTTONDOWN

        form.BeginInvoke(Action(go))
    except Exception:
        log.exception("Window resize failed")


def bring_to_front(hwnd: int) -> None:
    """The settings window is opened by the backend input method in the background, and Windows does not let it take the foreground itself (it opens behind other windows).
    First set it temporarily topmost to bring it up, then unlock the foreground lock with a single Alt press and call SetForegroundWindow."""
    user32 = ctypes.windll.user32
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    flags = 0x0001 | 0x0002 | 0x0040  # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
    user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, flags)  # HWND_TOPMOST
    user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, flags)  # HWND_NOTOPMOST: stay in front, but do not cover other windows all the time
    if user32.GetForegroundWindow() != hwnd:
        user32.keybd_event(0x12, 0, 0, 0)  # VK_MENU down
        user32.keybd_event(0x12, 0, 2, 0)  # up (KEYEVENTF_KEYUP)
        user32.SetForegroundWindow(hwnd)


def window_icon(window, accent: str) -> None:
    """The taskbar and Alt+Tab use the monkey icon (otherwise it would be Python's), in the theme color."""
    if sys.platform == "darwin":
        dock_icon(accent)
        return
    if sys.platform != "win32":
        return
    try:
        from System import Action, Array, Byte
        from System.Drawing import Icon
        from System.IO import MemoryStream

        file = UI_DIR / "icon.ico"
        if file.exists():
            data = file.read_bytes()
            if accent.lower() != monkey.GREEN:
                data = icons.monkey_icon(data, accent)
            form = window.native
            form.BeginInvoke(Action(lambda: setattr(form, "Icon", Icon(MemoryStream(Array[Byte](data))))))
    except Exception:
        log.exception("Settings window icon failed")


def dock_icon(accent: str) -> None:
    """Mac: the Dock shows this window's process as python3, with no icon of its own: the monkey in the theme color instead.
    From the SVG, so it is sharp at any size."""
    try:
        import AppKit
        from Foundation import NSData
        from PyObjCTools import AppHelper

        logo = UI_DIR / "logo.svg"
        if not logo.exists():
            return
        data = monkey.colored_svg(logo.read_text(encoding="utf-8"), accent).encode()

        def apply() -> None:
            image = AppKit.NSImage.alloc().initWithData_(NSData.dataWithBytes_length_(data, len(data)))
            if image is not None:
                AppKit.NSApplication.sharedApplication().setApplicationIconImage_(image)

        AppHelper.callAfter(apply)  # AppKit only on the main thread
    except Exception:
        log.exception("Dock icon failed")


def on_shown(window, accent: str) -> None:
    round_corners(window)
    window_icon(window, accent)
    if sys.platform == "win32":
        try:
            bring_to_front(int(window.native.Handle.ToInt64()))
        except Exception:
            log.exception("Bringing to front failed")


def focus_existing() -> bool:
    """If already open, bring it to the front instead of opening a second one."""
    if sys.platform != "win32":
        return False
    hwnd = ctypes.windll.user32.FindWindowW(None, TITLE)
    if hwnd:
        bring_to_front(hwnd)
        return True
    return False


def webview2_missing() -> bool:
    """The page needs the WebView2 runtime (part of Windows 11; an old or trimmed Windows 10 may lack it: pywebview would fall back to Internet Explorer, where the page stays blank)."""
    if sys.platform != "win32":
        return False
    import winreg

    key = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for root, base in ((winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\WOW6432Node\\"), (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\"),
                       (winreg.HKEY_CURRENT_USER, "Software\\")):
        try:
            with winreg.OpenKey(root, base + key) as k:
                if winreg.QueryValueEx(k, "pv")[0] not in ("", "0.0.0.0"):
                    return False
        except OSError:
            continue
    return True


def wait_for_backend(seconds: float) -> bool:
    """Right after the installation the engine is still loading (about 3 seconds): a window opened now would stay offline."""
    end = time.monotonic() + seconds
    while True:
        try:
            pipe.call("ping")
            return True
        except (OSError, RuntimeError):
            if time.monotonic() >= end:
                return False
            time.sleep(0.3)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=TITLE)
    ap.add_argument("--page", default="", help="一開始顯示的頁面（例：教學、外觀）")
    ap.add_argument("--debug", action="store_true", help="開 WebView2 的開發者工具")
    ap.add_argument("--wait", type=float, default=0, help="輸入法還在啟動時，最多等幾秒再開")
    ap.add_argument("--from-backend", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if focus_existing():
        return
    if args.wait:
        wait_for_backend(args.wait)
    if not args.from_backend and not args.debug:  # the backend only trusts windows it started itself (Server.trusts)
        try:
            if sys.platform == "win32":
                ctypes.windll.user32.AllowSetForegroundWindow(-1)  # the user clicked us; pass the right to come to the front on to the new window
            pipe.call("settings.open", page=args.page)
            return
        except (OSError, RuntimeError):  # not running: open with the functions that work on the files
            pass
    crashlog.setup(log_dir(), "settings")
    if sys.platform == "win32":  # its own taskbar button (not mixed with other Python programs; uses its own icon)
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("FiniteMonkime.Settings")
    try:
        import webview
    except ImportError:
        sys.exit("設定視窗需要 pywebview：在 repo 執行 uv sync --extra ui")
    if webview2_missing():
        if ctypes.windll.user32.MessageBoxW(None, "設定視窗需要 Microsoft Edge WebView2 執行階段，這台電腦沒有裝。\n\n要開啟 Microsoft 的下載頁嗎？（輸入法本身不受影響）",
                                            TITLE, 0x4 | 0x40) == 6:  # MB_YESNO | MB_ICONINFORMATION; IDYES
            os.startfile("https://go.microsoft.com/fwlink/p/?LinkId=2124703")  # noqa: S606
        return
    d = data_dir()
    api = JsApi(Backend(d / "settings.json", d / "app_modes.json"), d / "tutorial.json", reopen=not args.debug)
    api.page(args.page)  # until the page reports where it is (it may notice the restart before it shows any page)
    dark = system_is_dark()
    window = webview.create_window(
        TITLE, html=build_html(args.page), js_api=api, width=1100, height=760, min_size=(880, 620),
        background_color="#1b1d1c" if dark else "#ffffff", frameless=True, easy_drag=False, shadow=True,
    )
    api._window = window
    window.events.shown += lambda: on_shown(window, api._accent())
    webview.start(debug=args.debug)
    if api.reopen_page is not None:  # closed itself after the input method restarted: the backend opens the new one (one it trusts)
        for page in dict.fromkeys([api.reopen_page, ""]):  # a version before 0.2.4 knows only the Chinese page names: then the first page
            try:
                pipe.call("settings.open", page=page)
                break
            except (OSError, RuntimeError):
                log.exception("Could not ask the input method to open the settings window again (page %r)", page)


def leave(timeout: float = 3.0) -> None:
    """End the process now that the window is closed. Calls from the page run in threads that hand their result back to it: pywebview
    waits forever when the page is gone by then (its answer never comes), so the process stayed, on macOS as a dead icon in the Dock.
    Threads that still save something get a moment to finish."""
    end = time.monotonic() + timeout
    for t in threading.enumerate():
        if t is not threading.current_thread() and not t.daemon:
            t.join(max(0.0, end - time.monotonic()))
    logging.shutdown()
    os._exit(0)


if __name__ == "__main__":
    main()
    leave()
