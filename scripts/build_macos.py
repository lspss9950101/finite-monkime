"""Build the macOS shell (frontend/macos) into Monkime.app.

    uv run python scripts/build_macos.py            # build/macos/Monkime.app
    uv run python scripts/build_macos.py --package  # build/macos/finite-monkime-<version>-macos-arm64.pkg, for a release
    uv run python scripts/build_macos.py --install  # and put it into ~/Library/Input Methods (again after every change to the shell)

Needs the Command Line Tools (xcode-select --install) and a .venv with uv's own Python (uv sync -p 3.13 --extra rerank --extra ui).
Without --package the app runs the backend from this repo with its .venv, so changes to the Python code only need the input method to
restart. With it the app has everything inside, like the Windows installer (scripts/build_installer.py):
    Contents/Resources/python/                  Python and packages locked in uv.lock
    Contents/Resources/app/{src,data,train}/    program and data (same relative locations as in the repo)
Only ad-hoc signed: whoever downloads the package has to allow it in System Settings.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from importlib.metadata import distributions
from pathlib import Path

import build_installer as windows

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "macos"
NAME = "Monkime"
BUNDLE_ID = "io.github.lspss9950101.inputmethod.Monkime"  # macOS wants ".inputmethod." in it
MIN_MACOS = "14.0"  # onnxruntime and numpy need it
PYTHON = f"python{sys.version_info.major}.{sys.version_info.minor}"
OUT = ROOT / "build" / "macos"
# parts of Python that are not used: Tk, its own tests, pip, headers
UNUSED = ("BUILD", "include", "share", "lib/pkgconfig", "lib/tcl*", "lib/tk*", "lib/itcl*", "lib/thread*", "lib/libtcl*", "lib/libpython*",
          f"lib/{PYTHON}/test", f"lib/{PYTHON}/tkinter", f"lib/{PYTHON}/idlelib", f"lib/{PYTHON}/turtledemo", f"lib/{PYTHON}/ensurepip",
          f"lib/{PYTHON}/config-*", f"lib/{PYTHON}/lib-dynload/_tkinter*", f"lib/{PYTHON}/site-packages/*")


def info(package: bool) -> dict:
    ver = windows.version()
    python = "python/bin/python3" if package else str(ROOT / ".venv" / "bin" / "python")
    out = {
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleName": "有限猴子輸入法",
        "CFBundleDisplayName": "有限猴子輸入法",
        "CFBundleExecutable": NAME,
        "CFBundleIconFile": "AppIcon",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": ver,
        "CFBundleVersion": ver.split("-")[0],
        "LSMinimumSystemVersion": MIN_MACOS,
        "LSUIElement": True,
        "NSPrincipalClass": "NSApplication",
        "InputMethodConnectionName": f"{BUNDLE_ID}_Connection",
        "InputMethodServerControllerClass": "MonkimeInputController",
        "TISInputSourceID": BUNDLE_ID,
        "TISIntendedLanguage": "zh-Hant",
        "tsInputMethodCharacterRepertoireKey": ["Hant", "Bopo"],
        "tsInputMethodIconFileKey": "icon.tiff",
        "MonkimeBackend": [python, "-X", "utf8", "-m", "monkime.pime.server"],
    }
    if not package:
        out["NSDocumentsFolderUsageDescription"] = "輸入法的引擎從這個資料夾裡的原始碼執行"
    return out


def icons(resources: Path, work: Path) -> None:
    """icon.tiff for the input menu and AppIcon.icns for Finder, each also in the size for Retina screens."""
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()

    def png(points: int, scale: int) -> Path:
        to, px = work / f"icon_{points}x{points}{'@2x' if scale == 2 else ''}.png", str(points * scale)
        subprocess.run(["sips", "-s", "format", "png", "-z", px, px, "-s", "dpiWidth", str(72 * scale), "-s", "dpiHeight", str(72 * scale),
                        ROOT / "frontend" / "pime" / "monkime" / "icon.ico", "--out", to], check=True, stdout=subprocess.DEVNULL)
        return to

    small, *_ = [[png(points, scale) for scale in (1, 2)] for points in (16, 32, 128)]
    subprocess.run(["tiffutil", "-cathidpicheck", *small, "-out", resources / "icon.tiff"], check=True, stderr=subprocess.DEVNULL)
    subprocess.run(["iconutil", "-c", "icns", work, "-o", resources / "AppIcon.icns"], check=True)


def runtime(resources: Path) -> None:
    """Python, packages, program and data."""
    base = Path(sys.base_prefix).resolve()
    if not (base / "BUILD").exists():
        sys.exit(f"{base} is not a Python that can be moved: make .venv with uv's own (uv sync -p 3.13 --managed-python)")
    python = resources / "python"
    shutil.copytree(base, python, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
    for pattern in UNUSED:
        for p in python.glob(pattern):
            shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
    for p in (python / "bin").iterdir():  # pip, idle...: scripts with the path of this computer
        if p.name not in ("python", "python3", PYTHON):
            p.unlink()
    site = python / "lib" / PYTHON / "site-packages"
    windows.packages(site)
    core(site)
    shutil.rmtree(site / "bin", ignore_errors=True)
    for p in site.glob("*.dist-info/direct_url.json"):  # where the package was on this computer
        p.unlink()
    for p in (python / "lib" / PYTHON).glob("_sysconfigdata*.py"):
        p.write_text(p.read_text(encoding="utf-8").replace(str(base), "/install"), encoding="utf-8")
    (site / "monkime.pth").write_text("../../../../app/src\n", encoding="utf-8")
    app = resources / "app"
    windows.copy(ROOT / "src" / "monkime", app / "src" / "monkime")
    for rel in windows.DATA_FILES:
        windows.copy(ROOT / rel, app / rel)
    licenses(resources / "licenses", site)
    # nothing is written into the installed app: without these every start would compile again
    windows.run([python / "bin" / PYTHON, "-B", "-m", "compileall", "-q", "-j", "0", "--invalidation-mode", "unchecked-hash", "-s", resources,
                 app / "src", python / "lib" / PYTHON],
                stdout=subprocess.DEVNULL)
    windows.run([python / "bin" / PYTHON, "-B", "-X", "utf8", "-m", "monkime.snapshot"])  # a faster start; made by the Python that reads it


def core(site: Path) -> None:
    """monkime_core once more, without the paths of this computer in it (Rust puts them into its error messages)."""
    env = {**os.environ, "RUSTFLAGS": f"--remap-path-prefix={Path.home()}=/build"}
    with tempfile.TemporaryDirectory() as tmp:
        windows.run(["uv", "build", "--wheel", "--python", sys.executable, "--out-dir", tmp, ROOT / "core"], env=env)
        windows.run(["uv", "pip", "install", "--target", site, "--python", sys.executable, "--no-deps", "--reinstall", *Path(tmp).glob("*.whl")])
    for p in site.glob("monkime_core-*.dist-info/sboms/*.json"):
        p.write_text(p.read_text(encoding="utf-8").replace(str(ROOT), "/build").replace(str(Path.home()), "/build"), encoding="utf-8")


def check_no_local_paths(app: Path) -> None:
    home = str(Path.home()).encode()
    if found := [str(p.relative_to(app)) for p in app.rglob("*") if p.is_file() and not p.is_symlink() and home in p.read_bytes()]:
        sys.exit("these files have the home folder of this computer in them:\n" + "\n".join(found[:20]))


def licenses(dest: Path, site: Path) -> None:
    windows.copy(ROOT / "LICENSE", dest / "finite-monkime-GPL-3.0.txt")
    lines = [
        "有限猴子輸入法 包含的其他軟體", "", f"原始碼：{windows.REPO_URL}（GPL-3.0-or-later）", "",
        f"Python 與套件（各套件的授權全文在 python/lib/{PYTHON}/site-packages 的 *.dist-info）",
        f"- Python {sys.version.split()[0]}：PSF License（python/lib/{PYTHON}/LICENSE.txt）", "",
        "資料（授權全文在 app 資料夾，與資料檔同名）",
        "- 符號與 emoji 名稱：Unicode CLDR（Unicode License v3）、GitHub gemoji（MIT）：symbols_unicode.LICENSE",
        "- 顏文字：kaomoji-collection（kaomojiya.org，MIT）：symbols_kaomoji.LICENSE", "", "套件",
    ]
    for d in distributions(path=[str(site)]):
        m = d.metadata
        kind = m.get("License-Expression") or next((c.split("::")[-1].strip() for c in m.get_all("Classifier") or () if c.startswith("License")), None)
        lines.append(f"- {m['Name']} {d.version}：{kind or (m.get('License') or '見套件').splitlines()[0]}")
    cargo, env = shutil.which("cargo"), None
    if cargo is None:  # the toolchain maturin downloaded
        private = Path.home() / "Library" / "Caches" / "puccinialin"
        cargo = next(private.glob("rustup/toolchains/*/bin/cargo"), None)
        if cargo is None:
            sys.exit("cargo not found: install Rust (https://rustup.rs/)")
        env = {**os.environ, "PATH": f"{cargo.parent}:{os.environ['PATH']}", "CARGO_HOME": str(private / "cargo"), "RUSTUP_HOME": str(private / "rustup")}
    meta = json.loads(subprocess.run([cargo, "metadata", "--format-version", "1", "--locked", "--filter-platform", "aarch64-apple-darwin"],
                                     cwd=ROOT / "core", env=env, capture_output=True, check=True, text=True).stdout)
    lines += ["", "Rust 套件（編進 monkime_core）"]
    lines += sorted(f"- {p['name']} {p['version']}：{p.get('license') or '?'}" for p in meta["packages"] if p["source"])
    (dest / "THIRD-PARTY.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def check_runtime(app: Path) -> None:
    """The app's Python loads everything, from inside the app only."""
    code = (
        "import sys, onnxruntime, numpy, webview, monkime, monkime_core\n"
        "from monkime.rerank import Reranker\n"
        "from monkime import Engine, EnglishLexicon\n"
        "assert Reranker.load() is not None, 'reranker'\n"
        "from monkime import snapshot\n"
        "d, zh_words = snapshot.load() or sys.exit('the dictionary snapshot is not used')\n"
        "assert Engine(d, EnglishLexicon.load(), zh_words=zh_words).convert('su3cl3', n=1)[0].text == '你好'\n"
        "out = [m.__file__ for m in list(sys.modules.values()) if getattr(m, '__file__', None) and not m.__file__.startswith(sys.argv[1])]\n"
        "assert not out, out\n"
    )
    with tempfile.TemporaryDirectory() as home:
        subprocess.run([app / "Contents/Resources/python/bin/python3", "-X", "utf8", "-c", code, app.resolve()], check=True, cwd=home,
                       env={"HOME": home, "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"})


def package(app: Path) -> Path:
    """A .pkg for the user's own ~/Library/Input Methods: no administrator password."""
    ver = windows.version()
    work = OUT / "pkg"
    shutil.rmtree(work, ignore_errors=True)
    (work / "root").mkdir(parents=True)
    app.rename(work / "root" / app.name)
    # not "relocatable": the Installer would otherwise update whichever copy of the app it finds, also the one in build/
    (work / "components.plist").write_bytes(plistlib.dumps([{
        "RootRelativeBundlePath": app.name, "BundleIsRelocatable": False, "BundleIsVersionChecked": False, "BundleHasStrictIdentifier": True,
        "BundleOverwriteAction": "upgrade"}]))
    windows.run(["pkgbuild", "--root", work / "root", "--component-plist", work / "components.plist", "--identifier", BUNDLE_ID,
                 "--version", ver, "--install-location", "/Library/Input Methods", "--scripts", SRC / "Installer" / "scripts",
                 "--min-os-version", MIN_MACOS, "--compression", "latest", work / "monkime.pkg"])
    (work / "distribution.xml").write_text(f"""<?xml version="1.0" encoding="utf-8"?>
<installer-gui-script minSpecVersion="2">
  <title>有限猴子輸入法 {ver}</title>
  <options customize="never" require-scripts="false" hostArchitectures="arm64"/>
  <domains enable_anywhere="false" enable_currentUserHome="true" enable_localSystem="false"/>
  <volume-check><allowed-os-versions><os-version min="{MIN_MACOS}"/></allowed-os-versions></volume-check>
  <conclusion file="conclusion.html" mime-type="text/html"/>
  <choices-outline><line choice="main"/></choices-outline>
  <choice id="main" title="有限猴子輸入法"><pkg-ref id="{BUNDLE_ID}"/></choice>
  <pkg-ref id="{BUNDLE_ID}" version="{ver}" auth="none">monkime.pkg</pkg-ref>
</installer-gui-script>
""", encoding="utf-8")
    out = OUT / f"finite-monkime-{ver}-macos-arm64.pkg"
    windows.run(["productbuild", "--distribution", work / "distribution.xml", "--package-path", work, "--resources", SRC / "Installer" / "resources", out])
    return out


def build(out: Path, package: bool = False) -> Path:
    app = out / f"{NAME}.app"
    shutil.rmtree(app, ignore_errors=True)
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "Resources").mkdir()
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(info(package)))
    subprocess.run(["swiftc", "-swift-version", "5", "-O", "-target", f"arm64-apple-macos{MIN_MACOS}", "-module-cache-path", OUT / "modules",
                    "-o", app / "Contents" / "MacOS" / NAME, *sorted((SRC / "Sources").glob("*.swift"))], check=True)
    icons(app / "Contents" / "Resources", out / "icon.iconset")
    if package:
        runtime(app / "Contents" / "Resources")
        check_runtime(app)
        check_no_local_paths(app)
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
    how = p.add_mutually_exclusive_group()
    how.add_argument("--install", action="store_true", help="put it into ~/Library/Input Methods")
    how.add_argument("--package", action="store_true", help="make the installer for a release")
    a = p.parse_args()
    if a.package:
        windows.versions_agree(windows.version())
        if problems := windows.data_problems():
            sys.exit("cannot build the installer:\n" + "\n".join(f"- {x}" for x in problems))
        done = package(build(OUT / "stage", package=True))
        print(f"done: {done}\nSHA-256: {hashlib.sha256(done.read_bytes()).hexdigest()}")
        sys.exit()
    built = build(OUT)
    print(built)
    if a.install:
        install(built)
