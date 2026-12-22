"""Generate the icons for PIME (Windows only: draws the SVG to a bitmap with headless Edge).

    uv run python scripts/make_icons.py

Output in frontend/pime/monkime/:
- icon.ico: input method icon, a monkey wearing a doctor's cap (16–64 px bitmaps + 256 px PNG)
- chi.ico: Chinese mode, theme-green background with 「中」 in white
- eng-light.ico / eng-dark.ico: English mode, hollow frame + 「英」; dark ink for light taskbars, light ink for dark taskbars
- chi-new.ico / eng-light-new.ico / eng-dark-new.ico: the same with an orange dot in the top right corner (a new version is downloaded and ready)
- also copied to src/monkime/pime/ui/: icon.ico (settings window icon), logo.svg (top left of the settings window)

At 48 px and below, a close-up version is used (the taskbar scales 32 or 48 px images down): the head nearly fills the frame, the ears show only a little, the eyes are enlarged, and the cap is simplified to a flat soft cushion plus one gold button.
"""

from __future__ import annotations

import base64
import os
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

from monkime.pime.monkey import SHADES

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "frontend" / "pime" / "monkime"
UI = ROOT / "src" / "monkime" / "pime" / "ui"  # settings window: logo.svg at top left, window icon icon.ico
SIZES = (16, 20, 24, 32, 40, 48, 64)
BIG = 256  # only put into icon.ico, saved as PNG

G, GD, GL, INK = (SHADES[k] for k in ("face", "ear", "light", "ink"))  # theme green, dark green, light green, eyes
HAT, HAT_HI = SHADES["hat"], SHADES["hat-hi"]
GOLD, GOLD_D = "#d2b35c", "#a8873a"
ENG_INK = {"light": "#1f1f1f", "dark": "#f3f3f3"}  # by taskbar brightness
BADGE = "#f26b1d"  # the "new version" dot: orange, clear of the green and of both taskbar inks


def monkey_small(size: int) -> str:
    """Close-up for 48 px and below: the head enlarged to nearly fill the frame, the ears showing only a little, the eyes enlarged, and the cap simplified to a flat soft cushion plus one gold button on the right corner."""
    cx, cy, r = 32, 39, 24
    k = r / 22.5
    hat_top, hat_bot = 4, 24
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
            f'<circle cx="7" cy="40" r="7" fill="{GD}"/><circle cx="57" cy="40" r="7" fill="{GD}"/>'
            f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{G}"/>'
            f'<circle cx="{cx - 7.4 * k}" cy="{cy - 2 * k}" r="{9.2 * k}" fill="{GL}"/><circle cx="{cx + 7.4 * k}" cy="{cy - 2 * k}" r="{9.2 * k}" fill="{GL}"/>'
            f'<ellipse cx="{cx}" cy="{cy + 11.5 * k}" rx="{10 * k}" ry="{7.2 * k}" fill="{GL}"/>'
            f'<circle cx="{cx - 7.4 * k}" cy="{cy - 1.5 * k}" r="4.4" fill="{INK}"/><circle cx="{cx + 7.4 * k}" cy="{cy - 1.5 * k}" r="4.4" fill="{INK}"/>'
            f'<path d="M2 {hat_bot - 3}C4 {hat_top + 5} 16 {hat_top} 32 {hat_top}C48 {hat_top} 60 {hat_top + 5} 62 {hat_bot - 3}'
            f'C56 {hat_bot + 1} 8 {hat_bot + 1} 2 {hat_bot - 3}Z" fill="{HAT}"/>'
            f'<circle cx="57" cy="{hat_bot - 2}" r="4.2" fill="{GOLD}"/></svg>')


def monkey(size: int) -> str:
    small = size <= 48  # the taskbar scales 32/48 px images down to 16 px, so small icons all use the close-up version
    if small:
        return monkey_small(size)
    eye = 3.4 if small else 2.9
    inner = "" if small else (f'<circle cx="10.5" cy="33" r="4" fill="{GL}" opacity=".5"/>'
                              f'<circle cx="53.5" cy="33" r="4" fill="{GL}" opacity=".5"/>')
    mouth = "" if small else f'<path d="M28.6 47.2q3.4 2.2 6.8 0" stroke="{INK}" stroke-width="2.2" fill="none" stroke-linecap="round"/>'
    head = (f'<g transform="translate(32 40.5) scale(.86) translate(-32 -33)">'
            f'<circle cx="10.5" cy="33" r="8.3" fill="{GD}"/><circle cx="53.5" cy="33" r="8.3" fill="{GD}"/>{inner}'
            f'<circle cx="32" cy="33" r="22.5" fill="{G}"/>'
            f'<circle cx="24.6" cy="31" r="9.2" fill="{GL}"/><circle cx="39.4" cy="31" r="9.2" fill="{GL}"/>'
            f'<ellipse cx="32" cy="44.5" rx="10" ry="7.2" fill="{GL}"/>'
            f'<circle cx="24.6" cy="31.5" r="{eye}" fill="{INK}"/><circle cx="39.4" cy="31.5" r="{eye}" fill="{INK}"/>{mouth}</g>')
    # the doctor's cap: straight cap body + flat soft cushion crown (corners stick out left and right), gold button on top, gold cord to the right corner, tassel hanging down
    crease = "" if small else (
        f'<path d="M31.5 10.68C24 12.84 13.5 15.72 7 19.39M34 10.68C42.5 12.48 51.5 15 57.8 17.95M32.8 11.04C32.6 14.64 32.3 18.96 32 23.71" '
        f'stroke="{HAT_HI}" stroke-width="1.1" fill="none" stroke-linecap="round"/>')
    tassel = (f'<path d="M32.8 10.18C42 11.4 52 14.28 57.5 18.1C58.5 19.32 58.6 20.98 58.6 {21.84 if small else 22.56}" stroke="{GOLD}" '
              f'stroke-width="{2 if small else 1.3}" fill="none" stroke-linecap="round"/>'
              f'<circle cx="32.8" cy="10.18" r="{2.4 if small else 1.9}" fill="{GOLD}"/>'
              f'<circle cx="58.6" cy="{22 if small else 22.8}" r="{2.3 if small else 1.8}" fill="{GOLD}"/>'
              f'<path d="M56.7 {23.5 if small else 24}h3.8l1 {8.5 if small else 8}h-5.8z" fill="{GOLD}"/>'
              + ("" if small else f'<path d="M58 26v5.4M59.3 26v5.4" stroke="{GOLD_D}" stroke-width=".6" opacity=".8"/>'))
    hat = (f'<g transform="translate(0 3.5)"><path d="M14 18V26C22 29.5 42 29.5 50 26V18Z" fill="{HAT_HI}"/>'
           f'<path d="M5 19.68C6.5 14.64 12 11.04 20 9.74C25 9.02 29 10.03 32.5 10.03C36 10.03 40 8.88 45 9.74C52.5 11.04 57.5 14.28 59.5 17.88'
           f'C58.5 20.76 54 22.92 47 23.71C38 24.58 26 24.58 17 23.71C10.5 23.14 6.5 21.7 5 19.68Z" fill="{HAT}"/>{crease}{tassel}</g>')
    # the whole thing (x 5–61.5, y 12.4–59.9) is centered and slightly enlarged
    body = f'<g transform="translate(32 32) scale(1.04) translate(-33.25 -36.1)">{head}{hat}</g>'
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">{body}</svg>'


GLYPHS = {"中": 0.74, "英": 0.66}  # character: font size as a share of the icon
SHIFT: dict[tuple[str, int], tuple[float, float]] = {}  # (character, size) -> how far to move it to sit in the middle (main fills it)


def _glyph(ch: str, size: int, fill: str) -> str:
    """The character centered by its strokes: the font's own center (dominant-baseline) leaves it about 6 % of the icon too low."""
    dx, dy = SHIFT.get((ch, size), (0.0, 0.0))
    return (f'<text x="{size / 2 + dx:.2f}" y="{size / 2 + dy:.2f}" font-family="Microsoft JhengHei" font-weight="700" '
            f'font-size="{size * GLYPHS[ch]:.2f}" fill="{fill}" text-anchor="middle" dominant-baseline="central">{ch}</text>')


def glyph_only(ch: str, size: int) -> str:
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}">{_glyph(ch, size, "#000")}</svg>'


def ink_center(px: list[tuple[int, int, int, int]], size: int) -> tuple[float, float]:
    """The middle of the strokes' extent, to a fraction of a pixel (a partly covered edge pixel counts in part)."""
    rows = [max(px[y * size + x][3] for x in range(size)) / 255 for y in range(size)]
    cols = [max(px[y * size + x][3] for y in range(size)) / 255 for x in range(size)]

    def middle(line: list[float]) -> float:
        on = [i for i, a in enumerate(line) if a > 0.02]
        start, end = on[0] + 1 - line[on[0]], on[-1] + line[on[-1]]
        return (start + end) / 2
    return middle(cols), middle(rows)


def center_glyphs(sizes: tuple[int, ...]) -> None:
    """Draw each character alone at each size, see where its strokes are, and fill SHIFT (sizes are measured one by one: the font
    is hinted differently at each)."""
    jobs = [(ch, s) for ch in GLYPHS for s in sizes]
    best: dict[tuple[str, int], list[tuple[float, float]]] = {}  # per axis: (how far off the middle, shift)
    for _ in range(4):  # moved by a fraction of a pixel, the strokes snap to the pixels anew: measure again where they went
        for (ch, s), px in zip(jobs, rasterize([(glyph_only(ch, s), s) for ch, s in jobs])):
            shift = SHIFT.get((ch, s), (0.0, 0.0))
            off = [c - s / 2 for c in ink_center(px, s)]
            kept = best.setdefault((ch, s), [(abs(o), d) for o, d in zip(off, shift)])
            for axis in (0, 1):
                if abs(off[axis]) < kept[axis][0]:
                    kept[axis] = (abs(off[axis]), shift[axis])
            SHIFT[ch, s] = (shift[0] - off[0], shift[1] - off[1])
    for key, kept in best.items():
        SHIFT[key] = (kept[0][1], kept[1][1])


def mode_chi(size: int) -> str:
    r = max(2.5, size * 0.22)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}">'
            f'<rect width="{size}" height="{size}" rx="{r}" fill="{G}"/>{_glyph("中", size, "#ffffff")}</svg>')


def mode_eng(size: int, ink: str) -> str:
    sw = 1 if size <= 20 else 1.5 if size <= 32 else 2 if size <= 48 else 2.5  # keep the frame line at about one or two pixels
    r = max(2.5, size * 0.22)
    h = sw / 2
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}">'
            f'<rect x="{h}" y="{h}" width="{size - sw}" height="{size - sw}" rx="{r - h}" fill="none" stroke="{ink}" stroke-width="{sw}"/>'
            f'{_glyph("英", size, ink)}</svg>')


def with_badge(svg: str, size: int) -> str:
    """The icon with a dot in the top right corner, cut out of it with a transparent ring so it reads on any background."""
    r = max(2.6, size * 0.2)
    gap = max(1.0, size * 0.06)
    cx, cy = size - r, r
    head, _, rest = svg.partition(">")
    body = rest.removesuffix("</svg>")
    return (f'{head}><defs><mask id="b"><rect width="{size}" height="{size}" fill="#fff"/>'
            f'<circle cx="{cx}" cy="{cy}" r="{r + gap}" fill="#000"/></mask></defs>'
            f'<g mask="url(#b)">{body}</g><circle cx="{cx}" cy="{cy}" r="{r}" fill="{BADGE}"/></svg>')


# ---- Drawing with headless Edge: all images are laid out on one transparent-background page, then cut apart after the screenshot ----

def _edge() -> str:
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.exists():
                return str(p)
    raise SystemExit("msedge.exe not found")


def rasterize(jobs: list[tuple[str, int]]) -> list[list[tuple[int, int, int, int]]]:
    """jobs: (svg, size). Returns the RGBA pixels of each image (top to bottom)."""
    gap = 8
    places, x, y, row_h, width = [], gap, gap, 0, 1200
    for _, size in jobs:
        if x + size + gap > width:
            x, y, row_h = gap, y + row_h + gap, 0
        places.append((x, y))
        x += size + gap
        row_h = max(row_h, size)
    height = y + row_h + gap
    imgs = "".join(
        f'<img style="position:absolute;left:{px}px;top:{py}px" width="{size}" height="{size}" '
        f'src="data:image/svg+xml;base64,{base64.b64encode(svg.encode()).decode()}">'
        for (svg, size), (px, py) in zip(jobs, places))
    with tempfile.TemporaryDirectory() as tmp:
        page, shot = Path(tmp) / "icons.html", Path(tmp) / "icons.png"
        page.write_text(f'<!doctype html><meta charset=utf-8><body style="margin:0;background:transparent">{imgs}', encoding="utf-8")
        subprocess.run([_edge(), "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
                        f"--user-data-dir={Path(tmp) / 'profile'}", "--default-background-color=00000000",
                        f"--window-size={width},{height}", f"--screenshot={shot}", page.as_uri()],
                       check=True, capture_output=True, timeout=120)
        w, _, pixels = read_png(shot.read_bytes())
    return [[pixels[(py + j) * w + px + i] for j in range(size) for i in range(size)]
            for (_, size), (px, py) in zip(jobs, places)]


def read_png(data: bytes) -> tuple[int, int, list[tuple[int, int, int, int]]]:
    """Only reads the format Edge screenshots produce: 8-bit RGB/RGBA, not interlaced."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat = 8, b""
    while pos < len(data):
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", body)
            assert depth == 8 and ctype in (2, 6) and not interlace
        elif kind == b"IDAT":
            idat += body
        pos += 12 + n
    bpp = 4 if ctype == 6 else 3
    raw, stride = zlib.decompress(idat), w * bpp
    prev, out = bytearray(stride), []
    for row in range(h):
        f, line = raw[row * (stride + 1)], bytearray(raw[row * (stride + 1) + 1:(row + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if f == 1:
                line[i] = (line[i] + a) & 255
            elif f == 2:
                line[i] = (line[i] + b) & 255
            elif f == 3:
                line[i] = (line[i] + (a + b) // 2) & 255
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        out.extend(tuple(line[i:i + 4]) if bpp == 4 else (*line[i:i + 3], 255) for i in range(0, stride, bpp))
        prev = line
    return w, h, out


def write_png(size: int, px: list[tuple[int, int, int, int]]) -> bytes:
    raw = b"".join(b"\0" + bytes(v for p in px[y * size:(y + 1) * size] for v in p) for y in range(size))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def bmp_entry(size: int, px: list[tuple[int, int, int, int]]) -> bytes:
    """32-bit BMP inside an ICO: BGRA, bottom to top, followed by an all-zero AND mask."""
    rows = [bytes(v for r, g, b, a in px[y * size:(y + 1) * size] for v in (b, g, r, a)) for y in range(size)]
    mask_row = ((size + 31) // 32) * 4
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    return header + b"".join(reversed(rows)) + b"\0" * mask_row * size


def write_ico(path: Path, images: list[tuple[int, bytes]]) -> None:
    out = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    for size, data in images:
        out += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.write_bytes(out + b"".join(d for _, d in images))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    icons = {
        "icon.ico": (monkey, (*SIZES, BIG)),
        "chi.ico": (mode_chi, SIZES),
        "eng-light.ico": (lambda s: mode_eng(s, ENG_INK["light"]), SIZES),
        "eng-dark.ico": (lambda s: mode_eng(s, ENG_INK["dark"]), SIZES),
        "chi-new.ico": (lambda s: with_badge(mode_chi(s), s), SIZES),
        "eng-light-new.ico": (lambda s: with_badge(mode_eng(s, ENG_INK["light"]), s), SIZES),
        "eng-dark-new.ico": (lambda s: with_badge(mode_eng(s, ENG_INK["dark"]), s), SIZES),
    }
    center_glyphs(SIZES)
    jobs = [(make(s), s) for make, sizes in icons.values() for s in sizes]
    pixels = iter(rasterize(jobs))
    for name, (_, sizes) in icons.items():
        images = []
        for s in sizes:
            px = next(pixels)
            images.append((s, write_png(s, px) if s >= BIG else bmp_entry(s, px)))
        write_ico(OUT / name, images)
        print(OUT / name)
    (UI / "icon.ico").write_bytes((OUT / "icon.ico").read_bytes())
    (UI / "logo.svg").write_text(monkey(64), encoding="utf-8")
    print(UI / "icon.ico", UI / "logo.svg", sep="\n")
    old = OUT / "eng.ico"
    if old.exists():
        old.unlink()


if __name__ == "__main__":
    main()
