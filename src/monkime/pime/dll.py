"""目前裝的 PIME DLL 是官方版還是 finite-monkime 版（install_pime.py --dll 換 DLL 時會把官方的留成 .orig）。

官方 DLL 不認得 candStyle、spellHint、replaceBeforeCaret：外觀設定沒效果，
英數模式的 Tab 替換也不能用（後端不該吃掉 Tab，否則 Tab 就什麼都不做了）。
"""

from __future__ import annotations

import os
import time
from pathlib import Path

PIME_DIR = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "PIME"


def dll_kinds(pime_dir: Path = PIME_DIR) -> dict:
    """{arch: {"path", "kind": "finite-monkime" | "official", "modified"}}；找不到的架構不列。"""
    dlls = {}
    for arch in ("x64", "x86"):
        dll = pime_dir / arch / "PIMETextService.dll"
        if dll.exists():
            orig = dll.with_name("PIMETextService.dll.orig")
            ours = orig.exists() and orig.read_bytes() != dll.read_bytes()
            dlls[arch] = {
                "path": str(dll),
                "kind": "finite-monkime" if ours else "official",
                "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(dll.stat().st_mtime)),
            }
    return dlls


def custom_dll(pime_dir: Path = PIME_DIR) -> bool:
    """x64 的 DLL 是 finite-monkime 版（後端啟動時判斷一次；換 DLL 時 install_pime.py 會重啟後端）。"""
    try:
        return dll_kinds(pime_dir).get("x64", {}).get("kind") == "finite-monkime"
    except OSError:
        return False
