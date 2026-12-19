"""Build the finite-monkime version of the PIME TSF DLL (PIMETextService.dll, x64 and x86).

    uv run python scripts/build_pime_dll.py

Applies the changes in frontend/pime/patches/ to the official PIME source (PIME_TAG, must match the installed PIME version):
- candidate and message windows restyled for Windows 11 (rounded corners, follow the system light/dark theme, theme color #279165, no flicker)
- pick keys draw only digits (not "1."); when all of them are blank, no pick-key column is kept (raw input)
- composition area: unconfirmed characters get a light theme-color background, and the current segment a theme-color background (set by the backend's compositionHighlight: [start, end]); spacing between the candidate window and the text
- candidates listed in the reply's candidateShaded are drawn on a faint background (candStyle light/dark.shade and shadeText; without them, the window background with a little of the text color) (corrected candidates)
- completion drawn faint after the caret (a third display attribute, "ghost"): at the end of the composition (compositionGhost), and in English mode
  as a composition of its own (ghostHint, cleared before every key; the small window in terminals). libIME deletes it before any composition ends
- CMake gets PIME_DLL_ONLY: builds only the DLL, no Rust needed

Requires Visual Studio 2022 or later (C++ desktop development) and the Windows SDK. Output build/pime-dll/{x64,x86}/PIMETextService.dll,
install with scripts/install_pime.py --dll build/pime-dll. PIME is LGPL-2.1: the modified parts (patches/) are published with this repo.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "frontend" / "pime" / "patches"
SRC = ROOT / "build" / "pime-src"
OUT = ROOT / "build" / "pime-dll"
PIME_REPO = "https://github.com/EasyIME/PIME.git"
PIME_TAG = "v2.0.0-beta6"
SDK_ROOT = Path(r"C:\Program Files (x86)\Windows Kits\10")


def run(args: list, cwd: Path | None = None, log: Path | None = None) -> None:
    print("  $", " ".join(str(a) for a in args))
    if log is None:
        subprocess.run(args, cwd=cwd, check=True)
        return
    with open(log, "w", encoding="utf-8", errors="replace") as f:
        r = subprocess.run(args, cwd=cwd, stdout=f, stderr=subprocess.STDOUT)
    if r.returncode != 0:
        tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]
        sys.exit("failed:\n" + "\n".join(tail) + f"\n(full log: {log})")


def find_cmake() -> Path:
    vswhere = Path(r"C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe")
    if vswhere.exists():
        # every installation with the C++ tools, newest first (vswhere's order): the newest may lack the CMake component
        out = subprocess.run(
            [vswhere, "-products", "*", "-sort", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property",
             "installationPath"], capture_output=True, text=True,
        ).stdout
        for vs in filter(None, map(str.strip, out.splitlines())):
            cm = Path(vs) / "Common7/IDE/CommonExtensions/Microsoft/CMake/CMake/bin/cmake.exe"
            if cm.exists():
                return cm
    found = shutil.which("cmake")
    if found:
        return Path(found)
    sys.exit("CMake not found: install Visual Studio (C++ desktop development)")


def generator(cmake: Path) -> str:
    help_text = subprocess.run([cmake, "--help"], capture_output=True, text=True).stdout
    for g in ("Visual Studio 18 2026", "Visual Studio 17 2022"):
        if g in help_text:
            return g
    sys.exit("CMake does not support generators for Visual Studio 2022 or later")


def sdk_versions() -> list[str]:
    """Windows SDKs with complete desktop headers and libraries (newest to oldest)."""
    vs = []
    for d in sorted((SDK_ROOT / "Include").glob("10.*"), reverse=True):
        if (d / "um" / "windows.h").exists() and (SDK_ROOT / "Lib" / d.name / "um" / "x86" / "dwmapi.lib").exists():
            vs.append(d.name)
    return vs


def fetch_source(fresh: bool) -> None:
    if fresh and SRC.exists():
        shutil.rmtree(SRC)
    if not SRC.exists():
        SRC.parent.mkdir(parents=True, exist_ok=True)
        run(["git", "-c", "advice.detachedHead=false", "clone", "--depth", "1", "--branch", PIME_TAG, PIME_REPO, SRC])
        run(["git", "submodule", "update", "--init", "--depth", "1", "libIME2"], cwd=SRC)
    else:  # rebuild: restore first, then apply the patch
        run(["git", "checkout", "--", "."], cwd=SRC)
        run(["git", "checkout", "--", "."], cwd=SRC / "libIME2")
    run(["git", "apply", "--ignore-whitespace", PATCHES / "pime.patch"], cwd=SRC)
    run(["git", "apply", "--ignore-whitespace", PATCHES / "libIME2.patch"], cwd=SRC / "libIME2")


def build(cmake: Path, gen: str, arch: str) -> Path:
    bdir = SRC / f"build_{arch}"
    base = [cmake, "-S", SRC, "-B", bdir, "-G", gen, "-A", arch, "-DPIME_DLL_ONLY=ON", "-DBUILD_TESTING=OFF",
            "-DCMAKE_POLICY_VERSION_MINIMUM=3.5"]
    # MSBuild sometimes does not recognize the newest SDK (only part of it was installed): try from newest to oldest
    for sdk in [None, *sdk_versions()]:
        shutil.rmtree(bdir, ignore_errors=True)
        args = base + ([f"-DCMAKE_SYSTEM_VERSION={sdk}"] if sdk else [])
        r = subprocess.run(args, capture_output=True, text=True, errors="replace")
        if r.returncode == 0:
            print(f"  {arch}: Windows SDK {sdk or '(default)'}")
            break
    else:
        sys.exit(f"{arch} configuration failed:\n{r.stdout[-2000:]}{r.stderr[-2000:]}")
    run([cmake, "--build", bdir, "--config", "Release", "--target", "PIMETextService", "--", "-m"],
        log=SRC / f"build_{arch}.log")
    return bdir / "PIMETextService" / "Release" / "PIMETextService.dll"


def main() -> None:
    # terminals (Git Bash etc.) display UTF-8; Python's default output uses the system code page (Big5) and would garble it
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fresh", action="store_true", help="download the PIME source again")
    args = ap.parse_args()
    cmake = find_cmake()
    gen = generator(cmake)
    print(f"PIME {PIME_TAG}；{gen}")
    fetch_source(args.fresh)
    for arch, name in (("x64", "x64"), ("Win32", "x86")):
        dll = build(cmake, gen, arch)
        dest = OUT / name / "PIMETextService.dll"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dll, dest)
        print(f"  -> {dest}")
    print(f"done. Install with: uv run python scripts/install_pime.py --dll {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
