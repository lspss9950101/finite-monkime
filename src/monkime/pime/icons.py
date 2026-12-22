"""Icons in the theme color, made by recoloring the ones that are shipped (scripts/make_icons.py draws those with Edge, which is too
much to run on the user's computer).

The settings window's icon is used from memory. The taskbar's 「中」 has to be a file: every program loads it itself (PIME's DLL), so
- the name contains the color and a checksum of the drawing: the DLL keeps icons by path for as long as a program runs, and would go
  on showing the earlier color, or after an update the earlier drawing. So the English icons are copied there too (mode_icon);
- programs in a sandbox (Start menu search, Store apps) must be allowed to read the folder, as they are for Program Files;
- a program learns of a new color with the next reply, so chi.txt in the folder holds the current icon's path: our DLL looks at it
  every second in every program (iconFollows), and the icon changes while the settings window is still open. Not only in the one in
  front: right-clicking the taskbar icon puts Explorer in front, which showed the color it had been given last until its next look.
Whenever something fails, the shipped green icon is used.
"""

from __future__ import annotations

import logging
import os
import re
import struct
import subprocess
import sys
import threading
import zlib
from functools import lru_cache
from itertools import combinations
from pathlib import Path

from . import monkey

log = logging.getLogger(__name__)

GOLD, WHITE = "#d2b35c", "#ffffff"
NEW = "#f26b1d"  # the "new version" dot on chi-new.ico (scripts/make_icons.py BADGE): kept as it is
KEEP = 4  # earlier colors' files: a program may just have been told to load one
SANDBOXES = ("*S-1-15-2-1", "*S-1-15-2-2")  # all application packages, all restricted application packages


def _rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def recolor(ico: bytes, colors: dict[str, str]) -> bytes:
    """The .ico with each color replaced. The pixels at edges are mixtures of two of the colors: they become the same mixture of the
    new ones. Only the 32-bit bitmaps are kept (the 256 px PNG is for File Explorer, which shows the shipped file)."""
    old, new = [_rgb(c) for c in colors], [_rgb(c) for c in colors.values()]
    pairs = []
    for i, j in combinations(range(len(old)), 2):
        d = tuple(b - a for a, b in zip(old[i], old[j]))
        pairs.append((i, j, d, sum(x * x for x in d)))

    @lru_cache(maxsize=None)
    def convert(bgr: bytes) -> bytes:
        p = bgr[2], bgr[1], bgr[0]
        best, out = None, new[0]
        for i, j, d, length in pairs:
            t = min(1.0, max(0.0, sum((x - a) * k for x, a, k in zip(p, old[i], d)) / length))
            off = sum((a + k * t - x) ** 2 for x, a, k in zip(p, old[i], d))
            if best is None or off < best:
                best, out = off, tuple(round(a + (b - a) * t) for a, b in zip(new[i], new[j]))
        return bytes((out[2], out[1], out[0]))

    images = []
    for n in range(struct.unpack_from("<H", ico, 4)[0]):
        entry = 6 + 16 * n
        size, start = struct.unpack_from("<II", ico, entry + 8)
        data = bytearray(ico[start:start + size])
        if data[:4] != struct.pack("<I", 40):  # not a bitmap
            continue
        width, height = struct.unpack_from("<ii", data, 4)
        for at in range(40, 40 + width * (height // 2) * 4, 4):
            if data[at + 3]:
                data[at:at + 3] = convert(bytes(data[at:at + 3]))
        images.append((ico[entry:entry + 8], bytes(data)))
    head, offset = struct.pack("<HHH", 0, 1, len(images)), 6 + 16 * len(images)
    for entry, data in images:
        head += entry + struct.pack("<II", len(data), offset)
        offset += len(data)
    return head + b"".join(data for _, data in images)


def monkey_icon(ico: bytes, accent: str) -> bytes:
    shades = monkey.palette(accent)
    return recolor(ico, {**{color: shades[name] for name, color in monkey.SHADES.items()}, GOLD: GOLD})


def icon_folder() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "finite-monkime" / "icons"


def _share(folder: Path) -> None:
    """Let sandboxed programs read what is in the folder (nothing but these icons)."""
    if sys.platform == "win32":
        exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "icacls.exe")
        grants = [a for sid in SANDBOXES for a in ("/grant", f"{sid}:(OI)(CI)(RX)")]
        subprocess.run([exe, str(folder), *grants], check=True, capture_output=True, timeout=5, stdin=subprocess.DEVNULL,
                       creationflags=subprocess.CREATE_NO_WINDOW)


_made: dict[tuple[str, str], str] = {}
_shared: set[Path] = set()
_lock = threading.Lock()  # (settings are applied by the local API's thread too)
_followed: tuple[str, str] | None = None  # (what chi.txt says, its path)


def _ready(folder: Path) -> None:
    if folder not in _shared:
        folder.mkdir(parents=True, exist_ok=True)
        _share(folder)
        _shared.add(folder)


def publish(shipped: str, accent: str, folder: Path | None = None) -> None:
    """chi.txt says which 「中」 is current. Called whenever settings are applied; written only when it changes."""
    global _followed
    with _lock:
        try:
            icon = mode_icon(shipped, accent, folder)
            folder = folder or icon_folder()
            file = folder / "chi.txt"
            if _followed == (icon, str(file)) and file.exists():
                return
            _ready(folder)
            tmp = file.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(icon, encoding="utf-8")
            tmp.replace(file)
            _followed = (icon, str(file))
        except Exception:
            log.exception("Could not say which taskbar icon is current")
            _followed = None


def followed() -> str:
    """The file our DLL follows the 「中」 icon by; "" when it could not be written."""
    return _followed[1] if _followed is not None else ""


def mode_icon(shipped: str, accent: str = "", folder: Path | None = None) -> str:
    """The path of a taskbar icon (`shipped`: chi.ico, eng-dark.ico, ...) under a name that changes with its drawing; 「中」 (chi*)
    in the theme color. Made the first time. Our DLL keeps icons by path for as long as a program runs: under the shipped name, an
    update that redraws an icon would go on showing the old drawing in every program already open (Explorer's taskbar included)."""
    key = (shipped, accent)
    path = _made.get(key)
    if path is not None and (path == shipped or os.path.exists(path)):
        return path
    if not os.path.exists(shipped):
        return shipped
    try:
        ico = Path(shipped).read_bytes()
        crc = f"{zlib.crc32(ico):08x}"
        folder = folder or icon_folder()
        if accent and accent.lower() != monkey.GREEN:
            color = monkey.badge(accent)
            file, kind = folder / f"chi-{color[1:]}-{crc}.ico", r"chi-[0-9a-f]{6}-[0-9a-f]{8}\.ico"
            make = lambda: recolor(ico, {monkey.GREEN: color, WHITE: WHITE, NEW: NEW})  # noqa: E731
        else:
            stem = Path(shipped).stem
            file, kind = folder / f"{stem}-{crc}.ico", re.escape(stem) + r"-[0-9a-f]{8}\.ico"
            make = lambda: ico  # noqa: E731
        if not file.exists():
            _ready(folder)
            tmp = file.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_bytes(make())
            tmp.replace(file)
            same = [f for f in folder.iterdir() if re.fullmatch(kind, f.name)]
            for f in sorted(same, key=lambda f: f.stat().st_mtime, reverse=True)[KEEP:]:
                f.unlink(missing_ok=True)
        path = str(file)
    except Exception:
        log.exception("Could not make the taskbar icon %s", Path(shipped).name)
        path = shipped
    _made[key] = path
    return path
