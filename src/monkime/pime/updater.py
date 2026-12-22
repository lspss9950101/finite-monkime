"""Checking for new releases on GitHub (setting check_updates, on by default); downloading and starting the installer when the user says so.

- What is sent: one request for the release list (api.github.com, no account), with the User-Agent finite-monkime/<version>.
  Nothing about the user; GitHub sees the IP address. At most once a day (and when asked in the settings window).
- Which releases count: a newer version than this one (semver: 0.1.0-alpha < 0.1.0 < 0.2.0-alpha). Pre-releases are included when
  this version is one, or when the setting update_channel says so ("auto" / "stable" / "prerelease"). Drafts never; a version the user
  skipped neither.
- Checking downloads nothing: a newer one is only offered (the language bar menu, the settings window). When the user chooses to install,
  its installer is downloaded in the background (data folder\\updates; status() has the progress), checked against the SHA-256 GitHub
  gives for the file (asset digest) and started. A file that does not match is deleted and never started; a release without a digest is
  not offered. A verified file is kept, so installing again (administrator rights refused) does not download it again.
- The installer is started by File Explorer, with
  /SILENT: it asks for administrator rights, saves what was learned, replaces the files and starts the new version; nothing needs a
  restart. Not as a child of this process: PIMELauncher keeps itself and its backends in a job object that kills everything in it when
  it closes, and the installer stops PIMELauncher, so a child of the backend would be killed halfway (the launcher never came back).
  Its log goes to updates\\install.log.
- On macOS the asset is the .pkg, opened with the Installer (it asks the user itself and restarts the input method when done).
- Running from a git checkout (development) does not check by itself.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

log = logging.getLogger("monkime.updater")

REPO = "lspss9950101/finite-monkime"
RELEASES = f"https://api.github.com/repos/{REPO}/releases?per_page=20"
CHECK_EVERY = 24 * 3600  # seconds between automatic checks
FIRST_DELAY = 90  # after the backend starts (it is busy loading)
TIMEOUT = 20
CHANNELS = ("auto", "stable", "prerelease")
ON_MAC = sys.platform == "darwin"
ASSET = "-macos-arm64.pkg" if ON_MAC else ".exe"  # the end of the installer's file name; every version of the Windows one is an .exe
INSTALLER_ARGS = "/SILENT /SP- /NORESTART"

_VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")


def parse_version(text: str) -> tuple | None:
    """A sortable key for a semver version (v prefix allowed); None if it is not one. A release sorts after its pre-releases."""
    m = _VERSION.match(text.strip())
    if not m:
        return None
    major, minor, patch, pre = int(m[1]), int(m[2]), int(m[3]), m[4]
    if pre is None:
        return (major, minor, patch, 1, ())
    parts = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split("."))
    return (major, minor, patch, 0, parts)


def is_prerelease(version: str) -> bool:
    key = parse_version(version)
    return key is not None and key[3] == 0


@dataclass
class Release:
    version: str  # without the v
    page: str  # the release page
    asset: str  # file name of the installer
    url: str  # where to download it
    size: int
    sha256: str  # "" when GitHub gave no digest (then it is never offered)


def pick(releases: list[dict], current: str, channel: str = "auto", skipped: str = "") -> Release | None:
    """The newest release newer than current that has an installer for this system (ASSET), from the GitHub API's release list."""
    now = parse_version(current)
    if now is None:
        return None
    pre = channel == "prerelease" or (channel == "auto" and is_prerelease(current))
    best: tuple | None = None
    for r in releases:
        if r.get("draft") or (r.get("prerelease") and not pre):
            continue
        version = str(r.get("tag_name", "")).lstrip("v")
        key = parse_version(version)
        if key is None or key <= now or version == skipped or (is_prerelease(version) and not pre):
            continue
        exe = next((a for a in r.get("assets", []) if str(a.get("name", "")).lower().endswith(ASSET)), None)
        if exe is None:
            continue
        digest = str(exe.get("digest") or "")
        rel = Release(version, str(r.get("html_url", "")), str(exe["name"]), str(exe.get("browser_download_url", "")),
                      int(exe.get("size") or 0), digest[7:].lower() if digest.startswith("sha256:") else "")
        if best is None or key > best[0]:
            best = (key, rel)
    return best[1] if best else None


def _fetch_json(url: str, version: str) -> list[dict]:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": f"finite-monkime/{version}"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8"))


def _download(url: str, dest: Path, version: str, progress: Callable[[int], None]) -> None:
    """progress is told the bytes so far."""
    req = urllib.request.Request(url, headers={"User-Agent": f"finite-monkime/{version}"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r, dest.open("wb") as f:
        done = 0
        while chunk := r.read(1 << 16):
            f.write(chunk)
            done += len(chunk)
            progress(done)


def installer_command(path: Path) -> str:
    """The batch file that starts the installer (start: its console window closes right away), with a log next to it."""
    log_file = path.parent / "install.log"
    return f'@start "" "{path}" {INSTALLER_ARGS} /LOG="{log_file}"\r\n'


def _start_installer(path: Path) -> None:
    """Handed to File Explorer, which runs it: outside PIMELauncher's job object (see the module docstring), so it outlives the backend
    and the launcher it stops. File Explorer passes no arguments to a program, so it runs a batch file that starts the installer."""
    if ON_MAC:
        subprocess.run(["open", str(path)], check=True)
        return
    cmd = path.parent / "install.cmd"
    text = installer_command(path)
    try:  # cmd.exe reads a batch file in the console (OEM) code page; a user name it cannot hold: switch to UTF-8 first
        data = text.encode("oem" if os.name == "nt" else "utf-8")
    except UnicodeEncodeError:
        data = ("@chcp 65001 >nul\r\n" + text).encode("utf-8")
    cmd.write_bytes(data)
    subprocess.Popen(["explorer.exe", str(cmd)], close_fds=True)  # an explorer.exe started here hands it to the running one and exits


def is_dev_checkout() -> bool:
    return (Path(__file__).resolve().parents[3] / ".git").exists()


class Updater:
    """State in folder/state.json: last check, the newest release found, the downloaded installer, the version the user skipped,
    and which versions were already announced."""

    def __init__(self, current: str, folder: Path, fetch: Callable[[str], list[dict]] | None = None,
                 download: Callable[[str, Path, Callable[[int], None]], None] | None = None, launch: Callable[[Path], None] | None = None,
                 clock: Callable[[], float] = time.time):
        self.current = current
        self.folder = folder
        self._fetch = fetch or (lambda url: _fetch_json(url, current))
        self._download = download or (lambda url, dest, progress: _download(url, dest, current, progress))
        self._launch = launch or _start_installer
        self.clock = clock
        self.channel = "auto"
        self.lock = threading.Lock()
        self.error = ""
        self.phase = ""  # what is going on: "check", "download", "verify", or "" (_claim)
        self.done = 0  # bytes downloaded so far
        self.started = ""  # version whose installer was started
        self._stop = threading.Event()
        self.state = self._load()

    # ---- state ----

    def _load(self) -> dict:
        try:
            return json.loads((self.folder / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            (self.folder / "state.json").write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")
        except OSError:
            log.exception("Could not save the update state")

    @property
    def latest(self) -> Release | None:
        r = self.state.get("latest")
        return Release(**r) if r else None

    @property
    def busy(self) -> bool:
        return bool(self.phase)

    def _newer(self) -> Release | None:
        rel = self.latest
        if rel is None or parse_version(rel.version) is None or parse_version(rel.version) <= parse_version(self.current):
            return None
        return rel

    def available(self) -> Release | None:
        """The newer release that can be installed (what the menu offers). Nothing of it has to be downloaded yet."""
        rel = self._newer()
        return rel if rel is not None and rel.sha256 and rel.version != self.state.get("skipped") else None

    def announce(self) -> Release | None:
        """The available release, once per version (for a one-time hint)."""
        rel = self.available()
        if rel is None or rel.version in self.state.get("announced", []):
            return None
        self.state.setdefault("announced", []).append(rel.version)
        self._save()
        return rel

    def status(self) -> dict:
        rel = self._newer()
        return {
            "current": self.current, "latest": rel.version if rel else None, "page": rel.page if rel else None,
            "available": self.available() is not None, "skipped": self.state.get("skipped") or None,
            "phase": self.phase, "done": self.done, "size": rel.size if rel else 0, "started": self.started or None,
            "last_check": self.state.get("checked"), "error": self.error or None, "dev": is_dev_checkout(),
        }

    # ---- actions ----

    def check_in_background(self) -> None:
        """check() in a thread; phase is already set when this returns."""
        if self._claim("check"):
            threading.Thread(target=self._check, name="monkime-update-check", daemon=True).start()

    def _claim(self, phase: str) -> bool:
        """One thing at a time: false if a check or an installation is going on."""
        with self.lock:
            if self.phase:
                return False
            self.phase, self.error, self.done, self.started = phase, "", 0, ""
            return True

    def check(self) -> Release | None:
        """Ask GitHub now. Returns the newer release (None if up to date, busy or on error)."""
        return self._check() if self._claim("check") else None

    def _check(self) -> Release | None:
        try:
            rel = pick(self._fetch(RELEASES), self.current, self.channel, self.state.get("skipped", ""))
            self.state["checked"] = self.clock()
            self.state["latest"] = asdict(rel) if rel else None
            self._save()
            if rel is not None and not rel.sha256:
                self.error = "GitHub 沒有提供這個版本的 SHA-256，不能從這裡安裝"
            return rel
        except Exception as e:  # offline, rate limited, ...: try again next time
            self.error = f"{type(e).__name__}: {e}"
            log.info("Update check failed: %s", self.error)
            return None
        finally:
            self.phase = ""

    def install(self, before: Callable[[], None] = lambda: None) -> str:
        """Download the available release, verify it and start its installer, in a thread: status() tells how far it is. before runs right
        before the installer starts. Returns "" or why it did not begin; asking again while it is going on changes nothing."""
        rel = self.available()
        if rel is None:
            return "沒有可以安裝的新版本"
        if not self._claim("download"):
            return "正在檢查更新，請稍後再試" if self.phase == "check" else ""
        threading.Thread(target=self._install, args=(rel, before), name="monkime-update-install", daemon=True).start()
        return ""

    def _install(self, rel: Release, before: Callable[[], None]) -> None:
        try:
            path = self._fetch_installer(rel)
            if path is None:
                self.error = "下載的檔案和 GitHub 給的 SHA-256 不符，已刪除。請再按一次安裝"
                log.warning("Downloaded installer %s does not match its digest; deleted", rel.asset)
                return
            before()
            log.info("Starting the installer of %s", rel.version)
            self._launch(path)
            self.started = rel.version
        except Exception as e:  # offline, disk full, ...: the user can try again
            self.error = f"安裝沒有完成：{type(e).__name__}: {e}"
            log.warning("Installing %s failed", rel.version, exc_info=True)
        finally:
            self.phase = ""

    def _fetch_installer(self, rel: Release) -> Path | None:
        """The verified installer, downloaded unless it already is there; None (and no file) if it is not what GitHub says it is."""
        dest = self.folder / rel.asset
        if dest.exists() and _sha256(dest) == rel.sha256:  # also catches a file changed after the download
            self.done = rel.size
            return dest
        self.folder.mkdir(parents=True, exist_ok=True)
        for old in self.folder.glob(f"*{ASSET}*"):  # earlier downloads, also unfinished ones
            old.unlink(missing_ok=True)
        part = dest.with_suffix(dest.suffix + ".part")

        def progress(done: int) -> None:
            self.done = done

        try:
            self._download(rel.url, part, progress)
            self.phase = "verify"
            if _sha256(part) != rel.sha256:
                return None
            part.replace(dest)
            return dest
        finally:
            part.unlink(missing_ok=True)

    def skip(self, version: str | None) -> None:
        """Do not offer this version (None: offer again)."""
        if version:
            self.state["skipped"] = version
        else:
            self.state.pop("skipped", None)
        self._save()

    # ---- background ----

    def start(self, enabled: Callable[[], bool]) -> None:
        """Check after FIRST_DELAY, then whenever CHECK_EVERY has passed since the last check, while enabled() is true."""
        if is_dev_checkout() and not os.environ.get("MONKIME_UPDATE_DEV"):
            log.info("Running from a git checkout: no automatic update check")
            return

        def loop() -> None:
            if self._stop.wait(FIRST_DELAY):
                return
            while True:
                if enabled() and self.clock() - float(self.state.get("checked") or 0) >= CHECK_EVERY:
                    self.check()
                if self._stop.wait(3600):
                    return

        threading.Thread(target=loop, name="monkime-updater", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with path.open("rb") as f:
            while chunk := f.read(1 << 20):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


if __name__ == "__main__" and sys.argv[1:] == ["check"]:  # development: python -m monkime.pime.updater check
    from .. import __version__

    print(pick(_fetch_json(RELEASES, __version__), __version__))
