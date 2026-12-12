"""Build the Windows installer: build/installer/finite-monkime-setup-<version>.exe.

    uv run python scripts/build_installer.py [--skip-dll]

The installer bundles everything itself, so users do not need to install PIME, Python, uv or Rust first:
- slim PIME: PIMELauncher (built with cargo from the PIME source) + the finite-monkime TSF DLL (x64, x86)
- embedded Python (python.org embeddable version, same version as .venv) + packages locked in uv.lock (including the Rust core, onnxruntime, pywebview)
- program (src/monkime), dictionary and language model (data/), reranking model (train/out_pt_s13/)

Requires: Visual Studio Build Tools (C++), Rust, Inno Setup 6 (winget install JRSoftware.InnoSetup),
and the generated data files such as data/chinese/bigram.tsv (see README).

Installed folder (default C:\\Program Files\\finite-monkime):
    PIMELauncher.exe, backends.json, x64\\, x86\\     the PIME part (the DLL finds this folder from its own location)
    monkime\\input_methods\\monkime\\               ime.json and icons
    monkime\\python\\                               embedded Python and packages
    monkime\\app\\{src,data,train}\\                 program and data (same relative locations as in the repo)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build" / "installer"
STAGE = OUT / "stage"
CACHE = OUT / "cache"
PIME_SRC = ROOT / "build" / "pime-src"
DLL_DIR = ROOT / "build" / "pime-dll"
ISS = ROOT / "frontend" / "installer" / "monkime.iss"
DATA_FILES = [  # data needed at runtime (not the evaluation and training material)
    "data/chewing", "data/chinese/bigram.tsv", "data/chinese/char_freq.tsv", "data/chinese/wiki_words.tsv",
    "data/chinese/forum_words.tsv", "data/chinese/phrases.tsv",
    "data/chinese/README.md", "data/english", "train/out_pt_s13",
]


def run(cmd: list, **kw) -> None:
    print("  $", " ".join(str(c) for c in cmd))
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    return re.search(r'^version\s*=\s*"([^"]+)"', text, re.M).group(1)


def find_iscc() -> Path:
    for base in (os.environ.get("LOCALAPPDATA", "") + r"\Programs", os.environ.get("ProgramFiles(x86)", ""),
                 os.environ.get("ProgramFiles", "")):
        p = Path(base) / "Inno Setup 6" / "ISCC.exe"
        if p.exists():
            return p
    found = shutil.which("iscc")
    if found:
        return Path(found)
    sys.exit("Inno Setup 6 (ISCC.exe) not found: winget install JRSoftware.InnoSetup")


def copy(src: Path, dst: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"), dirs_exist_ok=True)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def embedded_python(dest: Path) -> None:
    """python.org embeddable zip (same version as .venv, so the Rust core and other packages match)."""
    v = sys.version_info
    ver = f"{v.major}.{v.minor}.{v.micro}"
    name = f"python-{ver}-embed-amd64.zip"
    CACHE.mkdir(parents=True, exist_ok=True)
    zpath = CACHE / name
    if not zpath.exists():
        url = f"https://www.python.org/ftp/python/{ver}/{name}"
        print("  downloading", url)
        with urllib.request.urlopen(url) as r, open(zpath.with_suffix(".part"), "wb") as f:
            shutil.copyfileobj(r, f)
        zpath.with_suffix(".part").replace(zpath)
    with zipfile.ZipFile(zpath) as z:
        z.extractall(dest)
    # ._pth: embedded Python ignores environment variables and site-packages; all paths are written here (relative to the python folder)
    pth = next(dest.glob("python*._pth"))
    zipname = next(dest.glob("python*.zip")).name
    pth.write_text(f"{zipname}\n.\nLib\\site-packages\n..\\app\\src\nimport site\n", encoding="utf-8")


def packages(site: Path) -> None:
    """Runtime packages locked in uv.lock (including rerank and ui), installed into the embedded Python's site-packages."""
    with tempfile.TemporaryDirectory() as tmp:
        req = Path(tmp) / "requirements.txt"
        run(["uv", "export", "--frozen", "--no-dev", "--extra", "rerank", "--extra", "ui", "--no-hashes",
             "--no-emit-project", "-o", req], cwd=ROOT, stdout=subprocess.DEVNULL)
        run(["uv", "pip", "install", "--target", site, "--python", sys.executable, "--no-deps", "-r", req], cwd=ROOT)
    for junk in [d for d in site.rglob("tests") if d.is_dir()]:  # the packages' own tests (including deeply nested ones such as numpy/_core/tests)
        shutil.rmtree(junk, ignore_errors=True)


def launcher(dest: Path) -> None:
    """PIMELauncher (Rust): x64; PIME's .cargo/config defaults to i686, so it is set explicitly here."""
    cargo_dir = PIME_SRC / "PIMELauncher"
    if not cargo_dir.exists():
        sys.exit("build/pime-src not found: run scripts/build_pime_dll.py first (it downloads the PIME source)")
    target = "x86_64-pc-windows-msvc"
    run(["cargo", "build", "--release", "--target", target], cwd=cargo_dir)
    shutil.copy2(cargo_dir / "target" / target / "release" / "PIMELauncher.exe", dest / "PIMELauncher.exe")


def stage(skip_dll: bool) -> None:
    if STAGE.exists():
        shutil.rmtree(STAGE)
    STAGE.mkdir(parents=True)
    mk = STAGE / "monkime"

    print("TSF DLL")
    if not skip_dll:
        run([sys.executable, ROOT / "scripts" / "build_pime_dll.py"])
    for arch in ("x64", "x86"):
        copy(DLL_DIR / arch / "PIMETextService.dll", STAGE / arch / "PIMETextService.dll")

    print("PIMELauncher")
    launcher(STAGE)
    (STAGE / "backends.json").write_text(json.dumps([{
        "name": "monkime", "command": "monkime\\python\\python.exe", "workingDir": "monkime",
        "params": "-X utf8 -m monkime.pime.server",
    }], indent=4), encoding="utf-8")
    copy(ROOT / "frontend" / "pime" / "monkime", mk / "input_methods" / "monkime")

    print("embedded Python and packages")
    embedded_python(mk / "python")
    packages(mk / "python" / "Lib" / "site-packages")

    print("program and data")
    app = mk / "app"
    copy(ROOT / "src" / "monkime", app / "src" / "monkime")
    for rel in DATA_FILES:
        src = ROOT / rel
        if not src.exists():
            sys.exit(f"missing {rel}: see the 「資料」 generation steps in the README")
        copy(src, app / rel)
    # precompile .pyc: Program Files is not writable, otherwise every start would recompile
    run([sys.executable, "-m", "compileall", "-q", "-j", "0", app / "src", mk / "python" / "Lib" / "site-packages"],
        stdout=subprocess.DEVNULL)

    print("license")
    lic = STAGE / "licenses"
    copy(ROOT / "LICENSE", lic / "finite-monkime-GPL-3.0.txt")
    for name in ("LICENSE.txt", "LGPL-2.0.txt"):
        if (PIME_SRC / name).exists():
            copy(PIME_SRC / name, lic / f"PIME-{name}")
    copy(ROOT / "README.md", STAGE / "README.md")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--skip-dll", action="store_true", help="do not rebuild the DLL; use the one in build/pime-dll")
    args = ap.parse_args()
    if sys.platform != "win32":
        sys.exit("can only build on Windows")
    ver = version()
    stage(args.skip_dll)
    print("installer")
    run([find_iscc(), f"/DAppVersion={ver}", f"/DStageDir={STAGE}", f"/DOutputDir={OUT}",
         f"/DRepoDir={ROOT}", ISS])
    print("done:", OUT / f"finite-monkime-setup-{ver}.exe")


if __name__ == "__main__":
    main()
