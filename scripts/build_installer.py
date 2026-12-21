"""Build the Windows installer: build/installer/finite-monkime-setup-<version>.exe.

    uv run python scripts/build_installer.py [--skip-dll]
    uv run python scripts/build_installer.py --write-hashes     after regenerating data files: record the new versions

The installer bundles everything itself, so users do not need to install PIME, Python, uv or Rust first:
- slim PIME: PIMELauncher (built with cargo from the PIME source) + the finite-monkime TSF DLL (x64, x86)
- embedded Python (python.org embeddable version, same version as .venv) + packages locked in uv.lock (including the Rust core, onnxruntime, pywebview)
- program (src/monkime), dictionary and language model (data/), reranking model (train/out_homo2_c/)

Requires: Visual Studio Build Tools (C++), Rust, Inno Setup 6 (winget install JRSoftware.InnoSetup),
and the generated data files (not in git; HASHES lists them with the version to ship). All of it is checked before anything is built.

Installed folder (default C:\\Program Files\\finite-monkime):
    PIMELauncher.exe, backends.json, x64\\, x86\\     the PIME part (the DLL finds this folder from its own location)
    monkime\\input_methods\\monkime\\               ime.json and icons
    monkime\\python\\                               embedded Python and packages
    monkime\\app\\{src,data,train}\\                 program and data (same relative locations as in the repo)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from importlib.metadata import distributions
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build" / "installer"
STAGE = OUT / "stage"
CACHE = OUT / "cache"
PIME_SRC = ROOT / "build" / "pime-src"
DLL_DIR = ROOT / "build" / "pime-dll"
REPO_URL = "https://github.com/lspss9950101/finite-monkime"
ISS = ROOT / "frontend" / "installer" / "monkime.iss"
# sha256 of the python.org embeddable zip (checked on every build). A new Python version: compute it from a download checked against python.org
PYTHON_SHA256 = {
    "3.14.6": "df901e84a896ff1ee720ad03377e0c8d8c2244fda79808aeeaff6316df1cb75c",
}
DATA_FILES = [  # data needed at runtime (not the evaluation and training material)
    "data/chewing", "data/chinese/bigram.tsv", "data/chinese/pairs.tsv", "data/chinese/char_freq.tsv",
    "data/chinese/forum_words.tsv", "data/chinese/official_words.tsv", "data/chinese/corpus_words.tsv",
    "data/chinese/README.md", "data/english", "train/out_homo2_c",
]

HASHES = ROOT / "data" / "generated.sha256"  # the runtime data that is not in git, in the format of sha256sum


def generated() -> dict[str, str]:
    """Path -> sha256 of the data files to ship that are not in git."""
    rows = (line.split(maxsplit=1) for line in HASHES.read_text(encoding="utf-8").splitlines() if line.strip())
    return {path.strip(): digest for digest, path in rows}


def sha256(path: Path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def data_problems(root: Path = ROOT) -> list[str]:
    """What is missing or not the version to ship. Without this a missing words.tsv or an old bigram.tsv would go unnoticed."""
    out = [f"missing: {rel}" for rel in DATA_FILES if rel not in generated() and not (root / rel).exists()]
    for rel, digest in generated().items():
        if not (root / rel).is_file():
            out.append(f"missing: {rel} (not in git: copy or generate it)")
        elif (have := sha256(root / rel)) != digest:
            out.append(f"another version: {rel} (sha256 {have[:12]}…, expected {digest[:12]}…)")
    return out


def check_inputs() -> None:
    """Before the slow part: data files, Python version, Inno Setup."""
    problems = data_problems()
    ver = ".".join(map(str, sys.version_info[:3]))
    if ver not in PYTHON_SHA256:
        problems.append(f"Python {ver}: .venv must use one of {', '.join(PYTHON_SHA256)} (PYTHON_SHA256)")
    if problems:
        sys.exit("cannot build the installer:\n" + "\n".join(f"- {p}" for p in problems)
                 + f"\n(if the data was regenerated on purpose: --write-hashes, and commit {HASHES.relative_to(ROOT).as_posix()})")
    find_iscc()


def write_hashes() -> None:
    HASHES.write_text("".join(f"{sha256(ROOT / rel)}  {rel}\n" for rel in generated()), encoding="utf-8", newline="\n")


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
    digest = hashlib.sha256(zpath.read_bytes()).hexdigest()
    if digest != PYTHON_SHA256.get(ver):
        sys.exit(f"{zpath}: sha256 {digest} is not the one in PYTHON_SHA256 for {ver}")
    with zipfile.ZipFile(zpath) as z:
        z.extractall(dest)
    # ._pth: embedded Python ignores environment variables and site-packages; all paths are written here (relative to the python folder)
    pth = next(dest.glob("python*._pth"))
    zipname = next(dest.glob("python*.zip")).name
    pth.write_text(f"{zipname}\n.\nLib\\site-packages\n..\\app\\src\nimport site\n", encoding="utf-8")


def vc_runtime(python: Path) -> None:
    """The C++ runtime onnxruntime needs: not part of Windows, and the embedded Python only brings vcruntime140. Next to python.exe it is found first."""
    vswhere = Path(r"C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe")
    # every installation, not only -latest: a newer Visual Studio may be there without the C++ redistributable (VS 18 next to 2022)
    out = subprocess.run([vswhere, "-products", "*", "-property", "installationPath"], capture_output=True, text=True).stdout
    found = sorted((p for vs in out.splitlines() if vs.strip() for p in Path(vs.strip()).glob("VC/Redist/MSVC/14.*/x64/Microsoft.VC*.CRT")),
                   key=lambda p: tuple(int(x) for x in p.parents[1].name.split(".")))
    if not found:
        sys.exit("The Visual C++ redistributable files (VC/Redist/MSVC) were not found: install Visual Studio Build Tools (C++)")
    # onnxruntime is built with MSVC 14.40 or later: with an older msvcp140.dll it crashes on import (std::mutex, 0xC0000005)
    newest = found[-1].parents[1].name
    if tuple(int(x) for x in newest.split(".")[:2]) < (14, 40):
        sys.exit(f"The newest Visual C++ redistributable found is {newest}; onnxruntime needs 14.40 or later. "
                 "Add the latest MSVC build tools in the Visual Studio Installer (C++ desktop development)")
    for name in ("msvcp140.dll", "msvcp140_1.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        shutil.copy2(found[-1] / name, python / name)


def check_runtime(python: Path) -> None:
    """The staged Python must be able to load everything, with only the files that are installed (PATH reduced to Windows)."""
    env = {"SystemRoot": os.environ["SystemRoot"], "PATH": os.environ["SystemRoot"] + r"\System32", "TEMP": tempfile.gettempdir(),
           "APPDATA": tempfile.gettempdir(), "LOCALAPPDATA": tempfile.gettempdir(), "USERPROFILE": tempfile.gettempdir()}
    code = (
        "import sys, ctypes, onnxruntime, numpy, webview, monkime, monkime_core\n"
        "from pathlib import Path\n"
        "from monkime.rerank import Reranker\n"
        "from monkime import Engine, EnglishLexicon\n"
        "assert Reranker.load() is not None, 'reranker'\n"
        "from monkime import snapshot\n"
        "d, zh_words = snapshot.load() or sys.exit('the dictionary snapshot is not used')\n"
        "assert Engine(d, EnglishLexicon.load(), zh_words=zh_words).convert('su3cl3', n=1)[0].text == '你好'\n"
        "buf = ctypes.create_unicode_buffer(260)\n"
        "h = ctypes.windll.kernel32.GetModuleHandleW; h.restype = ctypes.c_void_p\n"
        "ctypes.windll.kernel32.GetModuleFileNameW(ctypes.c_void_p(h('msvcp140.dll')), buf, 260)\n"
        "assert Path(buf.value).parent == Path(sys.executable).parent, 'msvcp140.dll comes from ' + buf.value\n"
    )
    run([python / "python.exe", "-X", "utf8", "-c", code], env=env, cwd=python.parent)


def versions_agree(ver: str) -> None:
    init = (ROOT / "src" / "monkime" / "__init__.py").read_text(encoding="utf-8")
    if f'__version__ = "{ver}"' not in init:
        sys.exit(f"pyproject.toml says {ver}, src/monkime/__init__.py does not")


def licenses(dest: Path, site: Path) -> None:
    copy(ROOT / "LICENSE", dest / "finite-monkime-GPL-3.0.txt")
    copy(PIME_SRC / "LICENSE.txt", dest / "PIME-LICENSE.txt")
    copy(PIME_SRC / "LGPL-2.0.txt", dest / "PIME-LGPL-2.1.txt")  # PIME's file name says 2.0, the text is version 2.1
    copy(ROOT / "frontend" / "pime" / "patches", dest / "pime-patches")
    sys.path.insert(0, str(ROOT / "scripts"))
    from build_pime_dll import PIME_REPO, PIME_TAG

    lines = [
        "有限猴子輸入法 包含的其他軟體", "",
        "原始碼", f"- 有限猴子輸入法：{REPO_URL}（GPL-3.0-or-later）",
        f"- PIME 與 libIME2：{PIME_REPO}，版本 {PIME_TAG}（LGPL-2.1）。",
        "  我們的修改在同資料夾的 pime-patches，套用後以 scripts/build_pime_dll.py 就能重新編譯並替換 PIMETextService.dll。", "",
        "Python 與套件（各套件的授權全文在 monkime\\python\\Lib\\site-packages 的 *.dist-info）",
        f"- Python {sys.version.split()[0]}：PSF License（monkime\\python\\LICENSE.txt）",
        "- Microsoft Visual C++ Runtime：依 Microsoft Visual Studio 的可散布元件條款", "",
        "資料（授權全文在 monkime 資料夾，與資料檔同名）",
        "- 符號與 emoji 名稱：Unicode CLDR（Unicode License v3）、GitHub gemoji（MIT）：symbols_unicode.LICENSE",
        "- 顏文字：kaomoji-collection（kaomojiya.org，MIT）：symbols_kaomoji.LICENSE",
    ]
    for d in distributions(path=[str(site)]):
        m = d.metadata
        kind = m.get("License-Expression") or next((c.split("::")[-1].strip() for c in m.get_all("Classifier") or () if c.startswith("License")), None)
        lines.append(f"- {m['Name']} {d.version}：{kind or (m.get('License') or '見套件').splitlines()[0]}")
    lines += ["", "Rust 套件（編進 PIMELauncher.exe 與 monkime_core）"]
    crates = set()
    for manifest in (PIME_SRC / "PIMELauncher", ROOT / "core"):
        meta = json.loads(subprocess.run([_cargo(), "metadata", "--format-version", "1", "--filter-platform", "x86_64-pc-windows-msvc"],
                                         cwd=manifest, capture_output=True, check=True, text=True, encoding="utf-8",
                                         env=_cargo_env()).stdout)
        crates |= {(p["name"], p["version"], p.get("license") or "?") for p in meta["packages"] if p["source"]}
    lines += [f"- {n} {v}：{k}" for n, v, k in sorted(crates)]
    (dest / "THIRD-PARTY.txt").write_text("\n".join(lines) + "\n", encoding="utf-8-sig")


def packages(site: Path) -> None:
    """Runtime packages locked in uv.lock (including rerank and ui), installed into the embedded Python's site-packages."""
    with tempfile.TemporaryDirectory() as tmp:
        req = Path(tmp) / "requirements.txt"
        run(["uv", "export", "--frozen", "--no-dev", "--extra", "rerank", "--extra", "ui", "--no-hashes",
             "--no-emit-project", "-o", req], cwd=ROOT, stdout=subprocess.DEVNULL)
        run(["uv", "pip", "install", "--target", site, "--python", sys.executable, "--no-deps", "-r", req], cwd=ROOT)
    for junk in [d for d in site.rglob("tests") if d.is_dir()]:  # the packages' own tests (including deeply nested ones such as numpy/_core/tests)
        shutil.rmtree(junk, ignore_errors=True)


# Without Rust installed, maturin (which builds core/ during uv sync) downloads a private toolchain here and leaves PATH alone
_PUCCINIALIN = Path(os.environ.get("LOCALAPPDATA", "")) / "puccinialin" / "puccinialin" / "Cache"


def _cargo() -> str:
    """cargo on PATH, or the toolchain maturin downloaded."""
    if found := shutil.which("cargo"):
        return found
    private = _PUCCINIALIN / "rustup" / "toolchains" / "stable-x86_64-pc-windows-msvc" / "bin" / "cargo.exe"
    if private.exists():
        return str(private)
    sys.exit("cargo not found: install Rust (https://rustup.rs/)")


def _cargo_env() -> dict | None:
    """With maturin's toolchain, its rustc must be found next to cargo."""
    if shutil.which("cargo"):
        return None
    bin_dir = _PUCCINIALIN / "rustup" / "toolchains" / "stable-x86_64-pc-windows-msvc" / "bin"
    return {**os.environ, "PATH": f"{bin_dir};{os.environ.get('PATH', '')}",
            "CARGO_HOME": str(_PUCCINIALIN / "cargo"), "RUSTUP_HOME": str(_PUCCINIALIN / "rustup")}


def launcher(dest: Path) -> None:
    """PIMELauncher (Rust): x64; PIME's .cargo/config defaults to i686, so it is set explicitly here."""
    cargo_dir = PIME_SRC / "PIMELauncher"
    if not cargo_dir.exists():
        sys.exit("build/pime-src not found: run scripts/build_pime_dll.py first (it downloads the PIME source)")
    target = "x86_64-pc-windows-msvc"
    run([_cargo(), "build", "--release", "--target", target], cwd=cargo_dir, env=_cargo_env())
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
    vc_runtime(mk / "python")
    packages(mk / "python" / "Lib" / "site-packages")

    print("program and data")
    app = mk / "app"
    copy(ROOT / "src" / "monkime", app / "src" / "monkime")
    for rel in DATA_FILES:
        src = ROOT / rel
        if not src.exists():
            sys.exit(f"missing {rel}: see the 「資料」 generation steps in the README")
        copy(src, app / rel)
    run([mk / "python" / "python.exe", "-X", "utf8", "-m", "monkime.snapshot"], cwd=mk)  # a faster start; made by the Python that reads it
    check_runtime(mk / "python")
    # precompile .pyc: Program Files is not writable, otherwise every start would recompile
    run([sys.executable, "-m", "compileall", "-q", "-j", "0", app / "src", mk / "python" / "Lib" / "site-packages"],
        stdout=subprocess.DEVNULL)

    print("license")
    licenses(STAGE / "licenses", mk / "python" / "Lib" / "site-packages")
    copy(ROOT / "README.md", STAGE / "README.md")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--skip-dll", action="store_true", help="do not rebuild the DLL; use the one in build/pime-dll")
    ap.add_argument("--write-hashes", action="store_true", help="record the data files as they are now in data/generated.sha256, and stop")
    args = ap.parse_args()
    if args.write_hashes:
        write_hashes()
        return
    if sys.platform != "win32":
        sys.exit("can only build on Windows")
    ver = version()
    versions_agree(ver)
    check_inputs()
    stage(args.skip_dll)
    print("installer")
    run([find_iscc(), f"/DAppVersion={ver}", f"/DStageDir={STAGE}", f"/DOutputDir={OUT}",
         f"/DRepoDir={ROOT}", ISS])
    print("done:", OUT / f"finite-monkime-setup-{ver}.exe")


if __name__ == "__main__":
    main()
