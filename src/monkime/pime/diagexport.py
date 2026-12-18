"""Diagnostics file for reporting a problem: python -m monkime.pime.diagexport (start menu: 「有限猴子輸入法 匯出診斷檔」).

Writes one zip to the desktop; nothing is sent anywhere. It does not need a working backend.
Included: versions, Windows, the registered DLLs, whether the models are there, settings, the backend and launcher logs.
Left out: typed text and keys, learned words, the typing log, project terms. In the logs, the user and computer names and
the paths of the user's own folders are masked (see Redactor), and requests that old versions wrote into the log are removed.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import sys
import time
import zipfile
from pathlib import Path

from .. import __version__, pipe
from ..crashlog import LOGS
from .dll import BUNDLE, PIME_DIR, dll_kinds

CLSID = "{35F67E9D-A54D-4177-9697-8B0AB71A9E04}"
INCLUDED = [
    "輸入法、Windows、DLL 的版本與安裝位置",
    "語言模型與重排模型有沒有載入",
    "你的設定（外觀、快捷鍵、開關）",
    "執行記錄：啟動、錯誤、斷線重連",
]
EXCLUDED = [
    "打過的字與按鍵",
    "學到的詞、專案用詞",
    "打字狀況的紀錄",
    "使用者名稱、電腦名稱、自己的資料夾路徑（換成代號）",
]
TITLE = "有限猴子輸入法 診斷檔"


class Redactor:
    """Masks names and personal paths. Paths inside the program are shortened to the part that matters (monkime\\pime\\server.py)."""

    _PATH = re.compile(r"""[A-Za-z]:(?:\\\\|[\\/])[^\r\n"'<>|*?:]*""")
    _KEEP = re.compile(r"^[a-z]:/(windows|program files( \(x86\))?|programdata)(/|$)", re.I)
    _OWN = re.compile(r"/(?:src|app/src)/(monkime/.+)$", re.I)
    # old versions wrote the request (it holds the typed keys) into these lines
    _REQUEST = re.compile(r"((?:Request handling failed|處理請求失敗|Malformed request|請求格式不對)[^:：]*[:：]).*")

    def __init__(self, user: str | None = None, computer: str | None = None):
        user = user if user is not None else os.environ.get("USERNAME", "")
        computer = computer if computer is not None else os.environ.get("COMPUTERNAME", "")
        names = [(n, r) for n, r in ((user, "<user>"), (computer, "<computer>")) if len(n) >= 2]
        self._names = [(re.compile(rf"(?<!\w){re.escape(n)}(?!\w)", re.I), r) for n, r in names]

    def _path(self, m: re.Match) -> str:
        raw = m.group()
        p = raw.replace("\\\\", "/").replace("\\", "/")
        own = self._OWN.search(p)
        if own:
            return "<app>/" + own.group(1)
        if self._KEEP.match(p):
            return raw
        data = re.search(r"/AppData/(Roaming|Local)/(finite-monkime(?:/.*)?)$", p, re.I)
        return f"<{data.group(1).lower()}>/{data.group(2)}" if data else "<path>"

    def __call__(self, text: str) -> str:
        text = self._REQUEST.sub(r"\1 <removed>", text)
        text = self._PATH.sub(self._path, text)
        for pat, to in self._names:
            text = pat.sub(to, text)
        return text


def _dirs() -> tuple[Path, Path]:
    home = str(Path.home())
    return (Path(os.environ.get("APPDATA") or home) / "finite-monkime",
            Path(os.environ.get("LOCALAPPDATA") or home) / "finite-monkime")


def _registered() -> dict:
    """Where Windows loads the text service from (64-bit and 32-bit programs)."""
    if sys.platform != "win32":
        return {}
    import winreg

    out = {}
    for name, view in (("x64", winreg.KEY_WOW64_64KEY), ("x86", winreg.KEY_WOW64_32KEY)):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"Software\Classes\CLSID\{CLSID}\InprocServer32", 0,
                                winreg.KEY_READ | view) as k:
                out[name] = winreg.QueryValueEx(k, "")[0]
        except OSError:
            out[name] = None
    return out


def _try(f):
    try:
        return f()
    except Exception as e:
        return f"error: {type(e).__name__}: {e}"


def _backend() -> dict:
    """What the running backend says; only the parts that hold no user data."""
    return pipe.call("diag.brief")


def _dlls() -> dict:
    out = dll_kinds()
    for d in out.values():
        d["sha256"] = hashlib.sha256(Path(d["path"]).read_bytes()).hexdigest()[:16]
    return out


def _onnxruntime() -> str:
    import onnxruntime

    return onnxruntime.__version__


def collect(data: Path | None = None, logs: Path | None = None) -> dict[str, str]:
    """{file name in the zip: contents}."""
    d, ldir = _dirs()
    data, logs = data or d, logs or ldir
    from ..rerank import DEFAULT_MODEL
    from ..typinglog import version_tag

    info = {
        "version": __version__,
        "build": _try(version_tag),
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "windows": platform.platform(),
        "machine": platform.machine(),
        "python": sys.version.split()[0],
        "installed": BUNDLE is not None,
        "folder": str(PIME_DIR),
        "dll": _try(_dlls),
        "registered_dll": _try(_registered),
        "old_dlls": _try(lambda: sorted(p.name for p in PIME_DIR.glob("x*/PIMETextService.dll.old-*"))),
        "reranker_model": DEFAULT_MODEL.exists(),
        "onnxruntime": _try(_onnxruntime),
        "backend": _try(_backend),
    }
    red = Redactor()
    # the paths this report is about are shown as they are, only without the user's name
    files = {"info.json": red(json.dumps(info, ensure_ascii=False, indent=2))}
    settings = data / "settings.json"
    if settings.exists():
        files["settings.json"] = red(_without_phrases(settings.read_text(encoding="utf-8", errors="replace")))
    for pattern in (*LOGS, "crash-*.txt", "launcher.log*"):
        for p in sorted(logs.glob(pattern)):
            text = p.read_text(encoding="utf-8", errors="replace")
            files[p.name] = red(text[-1_000_000:])
    return files


def _without_phrases(text: str) -> str:
    """settings.json without the quick phrases (addresses, phone numbers...): only how many there are."""
    try:
        data = json.loads(text)
    except ValueError:
        return text if "phrases" not in text else "(unreadable, and it may hold quick phrases: left out)"
    if isinstance(data, dict) and data.get("phrases"):
        data["phrases"] = f"({len(data['phrases']) if isinstance(data['phrases'], list) else '?'} left out)"
    return json.dumps(data, ensure_ascii=False, indent=2)


def desktop() -> Path:
    if sys.platform == "win32":
        import winreg

        try:  # the desktop may be redirected (OneDrive)
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                p = Path(os.path.expandvars(winreg.QueryValueEx(k, "Desktop")[0]))
            if p.is_dir():
                return p
        except OSError:
            pass
    p = Path.home() / "Desktop"
    return p if p.is_dir() else Path.home()


def export(folder: Path | None = None, **kw) -> Path:
    path = (folder or desktop()) / f"finite-monkime-診斷-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in collect(**kw).items():
            z.writestr(name, text)
    return path


def show_in_folder(path: Path) -> None:
    if sys.platform == "win32":
        import subprocess

        subprocess.Popen(f'explorer.exe /select,"{path}"')


def main() -> None:
    """Start-menu entry: says what is in the file, then writes it (message boxes only: it must work when the settings window does not)."""
    import ctypes

    box = ctypes.windll.user32.MessageBoxW
    text = ("會在桌面產生一個 zip 檔，不會自動傳送給任何人。\n\n包含：\n" + "\n".join("・" + x for x in INCLUDED)
            + "\n\n不包含：\n" + "\n".join("・" + x for x in EXCLUDED) + "\n\n要產生嗎？")
    if box(None, text, TITLE, 0x1 | 0x40 | 0x10000) != 1:  # OK/Cancel, information icon, bring to front
        return
    try:
        show_in_folder(export())
    except Exception as e:
        box(None, f"產生失敗：{e}", TITLE, 0x10 | 0x10000)


if __name__ == "__main__":
    main()
