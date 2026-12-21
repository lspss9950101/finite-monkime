"""Build the macOS shell (frontend/macos) into Monkime.app.

    uv run python scripts/build_macos.py            # build/macos/Monkime.app
    uv run python scripts/build_macos.py --install  # and put it into ~/Library/Input Methods (again after every change to the shell)

Needs the Command Line Tools (xcode-select --install). The app runs the backend from this repo with its .venv, so changes to the Python
code only need the input method to restart. Signed for this computer only.
"""

from __future__ import annotations

import argparse
import plistlib
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "macos"
NAME = "Monkime"
BUNDLE_ID = "io.github.lspss9950101.inputmethod.Monkime"  # macOS wants ".inputmethod." in it


def info() -> dict:
    from monkime import __version__

    return {
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleName": "有限猴子輸入法",
        "CFBundleDisplayName": "有限猴子輸入法",
        "CFBundleExecutable": NAME,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": __version__,
        "CFBundleVersion": __version__,
        "LSMinimumSystemVersion": "13.0",
        "LSUIElement": True,
        "NSPrincipalClass": "NSApplication",
        "InputMethodConnectionName": f"{BUNDLE_ID}_Connection",
        "InputMethodServerControllerClass": "MonkimeInputController",
        "TISInputSourceID": BUNDLE_ID,
        "TISIntendedLanguage": "zh-Hant",
        "tsInputMethodCharacterRepertoireKey": ["Hant", "Bopo"],
        "tsInputMethodIconFileKey": "icon.tiff",
        "NSDocumentsFolderUsageDescription": "輸入法的引擎從這個資料夾裡的原始碼執行",
        "MonkimeBackend": [str(ROOT / ".venv" / "bin" / "python"), "-X", "utf8", "-m", "monkime.pime.server"],
    }


def build(out: Path) -> Path:
    app = out / f"{NAME}.app"
    shutil.rmtree(app, ignore_errors=True)
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "Resources").mkdir()
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(info()))
    subprocess.run(["swiftc", "-swift-version", "5", "-O", "-module-cache-path", out / "modules",
                    "-o", app / "Contents" / "MacOS" / NAME, *sorted((SRC / "Sources").glob("*.swift"))], check=True)
    icon = ROOT / "frontend" / "pime" / "monkime" / "chi.ico"
    subprocess.run(["sips", "-s", "format", "tiff", "-z", "16", "16", icon, "--out", app / "Contents" / "Resources" / "icon.tiff"],
                   check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["codesign", "--force", "--sign", "-", app], check=True)
    return app


def install(app: Path) -> None:
    target = Path.home() / "Library" / "Input Methods" / app.name
    subprocess.run(["pkill", "-x", NAME])  # the running one; its backend saves and leaves with it
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(app, target, symlinks=True)
    subprocess.run([target / "Contents" / "MacOS" / NAME, "--register"], check=True)
    print(f"已安裝到 {target}\n第一次安裝：「系統設定 > 鍵盤 > 輸入方式 > 編輯 > ＋ > 繁體中文」加入「有限猴子輸入法」；清單裡沒有就登出再登入")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--install", action="store_true")
    a = p.parse_args()
    built = build(ROOT / "build" / "macos")
    print(built)
    if a.install:
        install(built)
