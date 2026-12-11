"""編譯 finite-monkime 版的 PIME TSF DLL（PIMETextService.dll，x64 與 x86）。

    uv run python scripts/build_pime_dll.py

從官方 PIME（PIME_TAG，要和安裝的 PIME 同版）的原始碼套上 frontend/pime/patches/ 的修改：
- 候選／訊息視窗改成 Windows 11 風格（圓角、跟系統深淺色、主題色 #279165、不閃）
- 選字鍵只畫數字（不畫「1.」），全部是空白時不留選字鍵欄（原始輸入）
- 組字區：還沒確認的字淡主題色底，目前分段主題色底（由後端的 compositionHighlight: [起, 迄] 指定）；候選視窗和文字留間距
- CMake 加 PIME_DLL_ONLY：只編 DLL，不需要 Rust

需要 Visual Studio 2022 以上（C++ 桌面開發）與 Windows SDK。輸出 build/pime-dll/{x64,x86}/PIMETextService.dll，
用 scripts/install_pime.py --dll build/pime-dll 安裝。PIME 是 LGPL-2.1：修改的部分（patches/）跟著這個 repo 公開。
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
        sys.exit("失敗：\n" + "\n".join(tail) + f"\n（完整記錄：{log}）")


def find_cmake() -> Path:
    vswhere = Path(r"C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe")
    if vswhere.exists():
        vs = subprocess.run(
            [vswhere, "-latest", "-products", "*", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property",
             "installationPath"], capture_output=True, text=True,
        ).stdout.strip()
        cm = Path(vs) / "Common7/IDE/CommonExtensions/Microsoft/CMake/CMake/bin/cmake.exe"
        if vs and cm.exists():
            return cm
    found = shutil.which("cmake")
    if found:
        return Path(found)
    sys.exit("找不到 CMake：請安裝 Visual Studio（C++ 桌面開發）")


def generator(cmake: Path) -> str:
    help_text = subprocess.run([cmake, "--help"], capture_output=True, text=True).stdout
    for g in ("Visual Studio 18 2026", "Visual Studio 17 2022"):
        if g in help_text:
            return g
    sys.exit("CMake 不支援 Visual Studio 2022 以上的產生器")


def sdk_versions() -> list[str]:
    """有完整桌面標頭與函式庫的 Windows SDK（新到舊）。"""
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
    else:  # 重編：先還原再套 patch
        run(["git", "checkout", "--", "."], cwd=SRC)
        run(["git", "checkout", "--", "."], cwd=SRC / "libIME2")
    run(["git", "apply", "--ignore-whitespace", PATCHES / "pime.patch"], cwd=SRC)
    run(["git", "apply", "--ignore-whitespace", PATCHES / "libIME2.patch"], cwd=SRC / "libIME2")


def build(cmake: Path, gen: str, arch: str) -> Path:
    bdir = SRC / f"build_{arch}"
    base = [cmake, "-S", SRC, "-B", bdir, "-G", gen, "-A", arch, "-DPIME_DLL_ONLY=ON", "-DBUILD_TESTING=OFF",
            "-DCMAKE_POLICY_VERSION_MINIMUM=3.5"]
    # MSBuild 有時認不得最新的 SDK（只裝了一部分）：從新到舊試
    for sdk in [None, *sdk_versions()]:
        shutil.rmtree(bdir, ignore_errors=True)
        args = base + ([f"-DCMAKE_SYSTEM_VERSION={sdk}"] if sdk else [])
        r = subprocess.run(args, capture_output=True, text=True, errors="replace")
        if r.returncode == 0:
            print(f"  {arch}：Windows SDK {sdk or '（預設）'}")
            break
    else:
        sys.exit(f"{arch} 設定失敗：\n{r.stdout[-2000:]}{r.stderr[-2000:]}")
    run([cmake, "--build", bdir, "--config", "Release", "--target", "PIMETextService", "--", "-m"],
        log=SRC / f"build_{arch}.log")
    return bdir / "PIMETextService" / "Release" / "PIMETextService.dll"


def main() -> None:
    # 終端機（Git Bash 等）用 UTF-8 顯示；Python 預設照系統字碼頁（Big5）輸出會變亂碼
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fresh", action="store_true", help="重新下載 PIME 原始碼")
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
    print(f"完成。安裝：uv run python scripts/install_pime.py --dll {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
