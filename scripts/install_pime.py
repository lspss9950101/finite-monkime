"""Install 有限猴子輸入法 (finite-monkime) into PIME (Windows).

    uv run python scripts/install_pime.py              # install or update
    uv run python scripts/install_pime.py --uninstall  # remove

Prerequisite: PIME is installed (https://github.com/EasyIME/PIME/releases), and uv sync has been run in this repo.

What it does (steps that need administrator rights pop up a UAC prompt):
1. copies frontend/pime/monkime (ime.json, icons) to PIME\\monkime\\input_methods\\monkime
2. adds a "monkime" backend to PIME\\backends.json: runs -m monkime.pime.server with this repo's .venv Python
   (before the first change, backed up as backends.json.monkime-bak)
3. re-registers PIME's TSF DLL (regsvr32 /u, then register again; the DLL rescans the input methods of all backends)
4. restarts PIMELauncher as a normal user (it must not be started as administrator, or normal programs cannot connect)

Notes:
- the code runs directly from this repo: after git pull, just switch the input method once more (PIMELauncher restarts the backend); no reinstall needed
- updating PIME overwrites backends.json: run this script again after updating
- user data is in %APPDATA%\\finite-monkime (uninstalling does not delete it); the log is %LOCALAPPDATA%\\finite-monkime\\pime.log
- after the first install you may need to add 「有限猴子輸入法」 under 「設定 > 時間與語言 > 語言與地區 > 中文（台灣）> 語言選項 > 鍵盤」 (Windows Settings path, in Chinese)
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import subprocess
import sys
import time
import winreg
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "pime" / "monkime"
BACKEND = "monkime"


def find_pime() -> Path | None:
    for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"Software\PIME", 0, winreg.KEY_READ | view) as k:
                p = Path(winreg.QueryValue(k, None))
                if (p / "backends.json").exists():
                    return p
        except OSError:
            pass
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if base and (Path(base) / "PIME" / "backends.json").exists():
            return Path(base) / "PIME"
    return None


def python_exe() -> Path:
    exe = ROOT / ".venv" / "Scripts" / "python.exe"
    if not exe.exists():
        sys.exit(f"not found: {exe}; run uv sync in the repo first")
    return exe


# ---- Steps that need administrator rights ----


def regsvr32(dll: Path, is64: bool, unregister: bool = False) -> None:
    windir = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    # a 64-bit Python sees the real System32; the 32-bit DLL needs SysWOW64's regsvr32
    exe = windir / ("System32" if is64 else "SysWOW64") / "regsvr32.exe"
    if not exe.exists():
        exe = windir / "System32" / "regsvr32.exe"
    args = [str(exe), "/s"] + (["/u"] if unregister else []) + [str(dll)]
    r = subprocess.run(args)
    print(f"  regsvr32 {'/u ' if unregister else ''}{dll}: {'success' if r.returncode == 0 else f'failed ({r.returncode})'}")


def reregister(pime: Path) -> None:
    dlls = [(pime / "x86" / "PIMETextService.dll", False)]
    for arch in ("x64", "arm64"):
        if (pime / arch / "PIMETextService.dll").exists():
            dlls.append((pime / arch / "PIMETextService.dll", True))
    for dll, is64 in dlls:
        if dll.exists():
            regsvr32(dll, is64, unregister=True)
            regsvr32(dll, is64)


def elevated_install(pime: Path, python: Path) -> None:
    dest = pime / BACKEND / "input_methods" / BACKEND
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(SRC, dest)
    print(f"  copied input method settings and icons to {dest}")

    backends_path = pime / "backends.json"
    backup = pime / "backends.json.monkime-bak"
    if not backup.exists():
        shutil.copy2(backends_path, backup)
    backends = [b for b in json.loads(backends_path.read_text(encoding="utf-8")) if b.get("name") != BACKEND]
    backends.append({
        "name": BACKEND,
        "command": str(python),
        "workingDir": BACKEND,
        "params": "-X utf8 -m monkime.pime.server",
    })
    backends_path.write_text(json.dumps(backends, ensure_ascii=False, indent=4), encoding="utf-8")
    print(f"  backends.json: added backend: {python} -m monkime.pime.server")
    reregister(pime)


def replace_dll(pime: Path, src_dir: Path | None) -> None:
    """Replace with the finite-monkime PIMETextService.dll (src_dir=None: restore the original).

    A DLL that a program has loaded cannot be overwritten but can be renamed: the old file is renamed to .old-<time> and the new one is copied in. Programs that are already open must be restarted to load the new version.
    The first time, the official DLL is kept as .orig.
    """
    stamp = time.strftime("%Y%m%d%H%M%S")
    for arch, src_name in (("x64", "x64"), ("x86", "x86")):
        dll = pime / arch / "PIMETextService.dll"
        orig = dll.with_name("PIMETextService.dll.orig")
        src = (src_dir / src_name / "PIMETextService.dll") if src_dir else orig
        if not src.exists():
            print(f"  skipped {arch}: not found: {src}")
            continue
        for old in dll.parent.glob("PIMETextService.dll.old-*"):  # left over from the last swap, no longer in use
            try:
                old.unlink()
            except OSError:
                pass
        if dll.exists():
            if src_dir and not orig.exists():
                shutil.copy2(dll, orig)
            dll.rename(dll.with_name(f"PIMETextService.dll.old-{stamp}"))
        shutil.copy2(src, dll)
        print(f"  {dll} <- {src}")


def elevated_uninstall(pime: Path) -> None:
    backends_path = pime / "backends.json"
    backends = json.loads(backends_path.read_text(encoding="utf-8"))
    backends_path.write_text(
        json.dumps([b for b in backends if b.get("name") != BACKEND], ensure_ascii=False, indent=4), encoding="utf-8"
    )
    print("  backends.json: removed the monkime backend")
    # unregister while the input method can still be found, then remove the files and re-register the other input methods
    for arch, is64 in (("x86", False), ("x64", True), ("arm64", True)):
        dll = pime / arch / "PIMETextService.dll"
        if dll.exists():
            regsvr32(dll, is64, unregister=True)
    shutil.rmtree(pime / BACKEND, ignore_errors=True)
    print(f"  deleted {pime / BACKEND}")
    for arch, is64 in (("x86", False), ("x64", True), ("arm64", True)):
        dll = pime / arch / "PIMETextService.dll"
        if dll.exists():
            regsvr32(dll, is64)


# ---- Elevation and restart ----


class SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE),
    ]


def run_elevated(args: list[str], log: Path) -> int:
    """Run ourselves (the same Python) via UAC and wait for it to finish; output is written to the log."""
    params = subprocess.list2cmdline([str(Path(__file__).resolve()), *args, "--log", str(log)])
    info = SHELLEXECUTEINFOW(cbSize=ctypes.sizeof(SHELLEXECUTEINFOW), fMask=0x40, lpVerb="runas",
                             lpFile=sys.executable, lpParameters=params, nShow=0)  # SEE_MASK_NOCLOSEPROCESS, SW_HIDE
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):
        sys.exit("administrator rights were not obtained (UAC cancelled?)")
    ctypes.windll.kernel32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
    code = wintypes.DWORD()
    ctypes.windll.kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    ctypes.windll.kernel32.CloseHandle(info.hProcess)
    return code.value


def restart_launcher(pime: Path) -> None:
    launcher = pime / "PIMELauncher.exe"
    subprocess.run([str(launcher), "/quit"], timeout=30)
    time.sleep(1.5)
    # /quit sometimes does not exit (it looks like an old launcher is still running): force it to exit before starting again
    subprocess.run(["taskkill", "/f", "/im", "PIMELauncher.exe"], capture_output=True)
    time.sleep(1)
    # start via File Explorer: always a normal user (even if this script was run as administrator)
    subprocess.run(["explorer.exe", str(launcher)])
    print(f"  restarted {launcher}")


def main() -> None:
    # terminals (Git Bash etc.) display UTF-8; Python's default output uses the system code page (Big5) and would garble it
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--pime-dir", type=Path)
    ap.add_argument("--dll", type=Path, help="also install the finite-monkime PIME DLL (the output folder of scripts/build_pime_dll.py)")
    ap.add_argument("--restore-dll", action="store_true", help="switch back to PIME's original DLL")
    ap.add_argument("--elevated", choices=["install", "uninstall"], help=argparse.SUPPRESS)
    ap.add_argument("--python", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--log", type=Path, help=argparse.SUPPRESS)
    args = ap.parse_args()

    if args.elevated:  # child process after elevation
        with open(args.log, "w", encoding="utf-8") as f:
            sys.stdout = sys.stderr = f
            try:
                if args.dll or args.restore_dll:
                    replace_dll(args.pime_dir, args.dll)
                if args.elevated == "install":
                    elevated_install(args.pime_dir, args.python)
                else:
                    elevated_uninstall(args.pime_dir)
            except Exception:
                import traceback

                traceback.print_exc()
                sys.exit(1)
        return

    pime = args.pime_dir or find_pime()
    if pime is None:
        sys.exit("PIME not found: install it first from https://github.com/EasyIME/PIME/releases (or specify it with --pime-dir)")
    print(f"PIME：{pime}")
    step = ["--elevated", "uninstall" if args.uninstall else "install", "--pime-dir", str(pime)]
    if not args.uninstall:
        step += ["--python", str(python_exe())]
    if args.dll:
        dll_dir = args.dll.resolve()
        if not (dll_dir / "x64" / "PIMETextService.dll").exists():
            sys.exit(f"{dll_dir} has no x64/PIMETextService.dll: run scripts/build_pime_dll.py first")
        step += ["--dll", str(dll_dir)]
    if args.restore_dll or args.uninstall:
        step += ["--restore-dll"]
    log = Path(os.environ.get("TEMP", ".")) / "monkime-install.log"
    print("administrator rights are needed: press 「是」 (Yes) in the UAC window")
    code = run_elevated(step, log)
    if log.exists():
        print(log.read_text(encoding="utf-8").rstrip())
    if code != 0:
        sys.exit(f"failed ({code}), PIMELauncher did not restart")
    restart_launcher(pime)
    if args.uninstall:
        print("removed. User data is kept in %APPDATA%\\finite-monkime")
    else:
        if args.dll:
            print("switched to the finite-monkime PIME DLL: programs that are already open must be restarted to use the new look (to switch back: --restore-dll)")
        print("done. Switch to 「有限猴子輸入法」 with Win+Space; if it is not in the list, add it under 「設定 > 時間與語言 > 語言與地區 >"
              " 中文（台灣）> 語言選項 > 鍵盤」.")


if __name__ == "__main__":
    main()
