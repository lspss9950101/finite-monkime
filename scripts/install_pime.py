"""把有限猴子輸入法裝進 PIME（Windows）。

    uv run python scripts/install_pime.py              # 安裝或更新
    uv run python scripts/install_pime.py --uninstall  # 移除

前提：已安裝 PIME（https://github.com/EasyIME/PIME/releases），並在這個 repo 執行過 uv sync。

做的事（需要系統管理員權限的步驟會跳出 UAC）：
1. 把 frontend/pime/monkime（ime.json、圖示）複製到 PIME\\monkime\\input_methods\\monkime
2. 在 PIME\\backends.json 加一個 "monkime" 後端：用這個 repo 的 .venv Python 執行 -m monkime.pime.server
   （第一次修改前備份成 backends.json.monkime-bak）
3. 重新註冊 PIME 的 TSF DLL（regsvr32 /u 再註冊；DLL 會重新掃描所有後端的輸入法）
4. 以一般使用者身分重啟 PIMELauncher（不能用系統管理員身分啟動，否則一般程式連不上）

注意：
- 程式碼直接從這個 repo 執行：git pull 之後重新切換一次輸入法即可（PIMELauncher 會重啟後端），不用重裝
- 更新 PIME 會覆蓋 backends.json：更新後重跑這個腳本
- 使用者資料在 %APPDATA%\\finite-monkime（解除安裝不會刪除）；記錄檔在 %LOCALAPPDATA%\\finite-monkime\\pime.log
- 第一次安裝後，可能要到「設定 > 時間與語言 > 語言與地區 > 中文（台灣）> 語言選項 > 鍵盤」加入「有限猴子輸入法」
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
        sys.exit(f"找不到 {exe}：請先在 repo 執行 uv sync")
    return exe


# ---- 需要系統管理員權限的步驟 ----


def regsvr32(dll: Path, is64: bool, unregister: bool = False) -> None:
    windir = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    # 64 位元 Python 看到的 System32 就是真的 System32；32 位元 DLL 要用 SysWOW64 的 regsvr32
    exe = windir / ("System32" if is64 else "SysWOW64") / "regsvr32.exe"
    if not exe.exists():
        exe = windir / "System32" / "regsvr32.exe"
    args = [str(exe), "/s"] + (["/u"] if unregister else []) + [str(dll)]
    r = subprocess.run(args)
    print(f"  regsvr32 {'/u ' if unregister else ''}{dll}：{'成功' if r.returncode == 0 else f'失敗（{r.returncode}）'}")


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
    print(f"  複製輸入法設定與圖示到 {dest}")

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
    print(f"  backends.json 加入後端：{python} -m monkime.pime.server")
    reregister(pime)


def replace_dll(pime: Path, src_dir: Path | None) -> None:
    """換成 finite-monkime 版的 PIMETextService.dll（src_dir=None：換回原本的）。

    正在被程式載入的 DLL 不能覆蓋但可以改名：舊檔改名成 .old-<時間>，新檔複製進去。已經開著的程式要重開才會載入新版。
    第一次換時把官方的 DLL 留成 .orig。
    """
    stamp = time.strftime("%Y%m%d%H%M%S")
    for arch, src_name in (("x64", "x64"), ("x86", "x86")):
        dll = pime / arch / "PIMETextService.dll"
        orig = dll.with_name("PIMETextService.dll.orig")
        src = (src_dir / src_name / "PIMETextService.dll") if src_dir else orig
        if not src.exists():
            print(f"  略過 {arch}：找不到 {src}")
            continue
        for old in dll.parent.glob("PIMETextService.dll.old-*"):  # 上次換下來、現在沒人用的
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
    print("  backends.json 移除 monkime 後端")
    # 先在輸入法還找得到時取消註冊，再移除檔案、重新註冊其他輸入法
    for arch, is64 in (("x86", False), ("x64", True), ("arm64", True)):
        dll = pime / arch / "PIMETextService.dll"
        if dll.exists():
            regsvr32(dll, is64, unregister=True)
    shutil.rmtree(pime / BACKEND, ignore_errors=True)
    print(f"  刪除 {pime / BACKEND}")
    for arch, is64 in (("x86", False), ("x64", True), ("arm64", True)):
        dll = pime / arch / "PIMETextService.dll"
        if dll.exists():
            regsvr32(dll, is64)


# ---- 提權與重啟 ----


class SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE),
    ]


def run_elevated(args: list[str], log: Path) -> int:
    """用 UAC 執行自己（同一個 Python），等它結束；輸出寫到 log。"""
    params = subprocess.list2cmdline([str(Path(__file__).resolve()), *args, "--log", str(log)])
    info = SHELLEXECUTEINFOW(cbSize=ctypes.sizeof(SHELLEXECUTEINFOW), fMask=0x40, lpVerb="runas",
                             lpFile=sys.executable, lpParameters=params, nShow=0)  # SEE_MASK_NOCLOSEPROCESS, SW_HIDE
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):
        sys.exit("沒有取得系統管理員權限（UAC 被取消？）")
    ctypes.windll.kernel32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
    code = wintypes.DWORD()
    ctypes.windll.kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    ctypes.windll.kernel32.CloseHandle(info.hProcess)
    return code.value


def restart_launcher(pime: Path) -> None:
    launcher = pime / "PIMELauncher.exe"
    subprocess.run([str(launcher), "/quit"], timeout=30)
    time.sleep(1.5)
    # /quit 有時不會結束（看起來是舊的啟動器還在）：強制結束後再啟動
    subprocess.run(["taskkill", "/f", "/im", "PIMELauncher.exe"], capture_output=True)
    time.sleep(1)
    # 透過檔案總管啟動：一定是一般使用者身分（即使這個腳本是用系統管理員身分執行的）
    subprocess.run(["explorer.exe", str(launcher)])
    print(f"  重啟 {launcher}")


def main() -> None:
    # 終端機（Git Bash 等）用 UTF-8 顯示；Python 預設照系統字碼頁（Big5）輸出會變亂碼
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--pime-dir", type=Path)
    ap.add_argument("--dll", type=Path, help="同時安裝 finite-monkime 版的 PIME DLL（scripts/build_pime_dll.py 的輸出資料夾）")
    ap.add_argument("--restore-dll", action="store_true", help="換回 PIME 原本的 DLL")
    ap.add_argument("--elevated", choices=["install", "uninstall"], help=argparse.SUPPRESS)
    ap.add_argument("--python", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--log", type=Path, help=argparse.SUPPRESS)
    args = ap.parse_args()

    if args.elevated:  # 提權後的子行程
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
        sys.exit("找不到 PIME：請先安裝 https://github.com/EasyIME/PIME/releases（或用 --pime-dir 指定）")
    print(f"PIME：{pime}")
    step = ["--elevated", "uninstall" if args.uninstall else "install", "--pime-dir", str(pime)]
    if not args.uninstall:
        step += ["--python", str(python_exe())]
    if args.dll:
        dll_dir = args.dll.resolve()
        if not (dll_dir / "x64" / "PIMETextService.dll").exists():
            sys.exit(f"{dll_dir} 裡沒有 x64/PIMETextService.dll：先執行 scripts/build_pime_dll.py")
        step += ["--dll", str(dll_dir)]
    if args.restore_dll or args.uninstall:
        step += ["--restore-dll"]
    log = Path(os.environ.get("TEMP", ".")) / "monkime-install.log"
    print("需要系統管理員權限：請在 UAC 視窗按「是」")
    code = run_elevated(step, log)
    if log.exists():
        print(log.read_text(encoding="utf-8").rstrip())
    if code != 0:
        sys.exit(f"失敗（{code}），PIMELauncher 沒有重啟")
    restart_launcher(pime)
    if args.uninstall:
        print("已移除。使用者資料保留在 %APPDATA%\\finite-monkime")
    else:
        if args.dll:
            print("已換成 finite-monkime 版的 PIME DLL：已經開著的程式要重開才會用新外觀（換回原版：--restore-dll）")
        print("完成。用 Win+空白 切換到「有限猴子輸入法」；如果清單裡沒有，到「設定 > 時間與語言 > 語言與地區 >"
              " 中文（台灣）> 語言選項 > 鍵盤」加入。")


if __name__ == "__main__":
    main()
