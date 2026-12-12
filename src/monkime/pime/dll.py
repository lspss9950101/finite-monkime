"""Whether the installed PIME DLL is the official one or the finite-monkime one (install_pime.py --dll swaps in our DLL and keeps the official one as .orig).

The official DLL does not recognize candStyle, spellHint or replaceBeforeCaret: the appearance settings have no effect, and Tab replacement in English mode does not work either (the backend must not swallow Tab, or Tab would do nothing).
Tab replacement in English mode also does not work (the backend must not swallow Tab, or Tab would do nothing).
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path


def bundle_dir() -> Path | None:
    """Version installed by the installer (scripts/build_installer.py): <install folder>\\monkime\\python\\python.exe,
    the install folder has its own PIMELauncher and finite-monkime DLL. Returns None in the development environment (.venv)."""
    root = Path(sys.executable).resolve().parents[2]
    return root if (root / "PIMELauncher.exe").exists() and (root / "monkime" / "app").is_dir() else None


BUNDLE = bundle_dir()
PIME_DIR = BUNDLE or Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "PIME"


def dll_kinds(pime_dir: Path = PIME_DIR) -> dict:
    """{arch: {"path", "kind": "finite-monkime" | "official", "modified"}}; architectures that are not found are not listed."""
    dlls = {}
    for arch in ("x64", "x86"):
        dll = pime_dir / arch / "PIMETextService.dll"
        if dll.exists():
            orig = dll.with_name("PIMETextService.dll.orig")
            ours = pime_dir == BUNDLE or (orig.exists() and orig.read_bytes() != dll.read_bytes())  # the installer only ships our DLL
            dlls[arch] = {
                "path": str(dll),
                "kind": "finite-monkime" if ours else "official",
                "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(dll.stat().st_mtime)),
            }
    return dlls


def custom_dll(pime_dir: Path = PIME_DIR) -> bool:
    """Whether the x64 DLL is the finite-monkime build (checked once at backend startup; install_pime.py restarts the backend when it swaps the DLL)."""
    try:
        return dll_kinds(pime_dir).get("x64", {}).get("kind") == "finite-monkime"
    except OSError:
        return False
