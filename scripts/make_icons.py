"""產生 PIME 用的圖示（Windows 限定：用無頭 Edge 把 SVG 畫成點陣）。

    uv run python scripts/make_icons.py

輸出 frontend/pime/monkime/ 下：
- icon.ico：輸入法圖示，戴博士帽的猴子（16–64 px 點陣＋256 px PNG）
- chi.ico：中文模式，主題綠底白字「中」
- eng-light.ico / eng-dark.ico：英數模式，空心框＋「英」，深色字給淺色工作列、淺色字給深色工作列
- 另外複製到 src/monkime/pime/ui/：icon.ico（設定視窗的圖示）、logo.svg（設定視窗左上角）

48 px 以下用特寫版（工作列會拿 32 或 48 px 的圖縮小顯示）：頭幾乎滿版、耳朵只露一點、眼睛加大，帽子簡化成扁軟墊＋一顆金鈕。
"""

from __future__ import annotations

import base64
import os
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "frontend" / "pime" / "monkime"
UI = ROOT / "src" / "monkime" / "pime" / "ui"  # 設定視窗：左上角的 logo.svg、視窗圖示 icon.ico
SIZES = (16, 20, 24, 32, 40, 48, 64)
BIG = 256  # 只放進 icon.ico，以 PNG 存

G, GD, GL, INK = "#279165", "#1d7550", "#e3f4ea", "#123a2a"  # 主題綠、深綠、淺綠、眼睛
HAT, HAT_HI = "#183f2e", "#225a41"
GOLD, GOLD_D = "#d2b35c", "#a8873a"
ENG_INK = {"light": "#1f1f1f", "dark": "#f3f3f3"}  # 依工作列深淺


def monkey_small(size: int) -> str:
    """48 px 以下的特寫：頭放大到快滿版、耳朵只露一點、眼睛加大，帽子簡化成扁軟墊＋右角一顆金鈕。"""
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
    small = size <= 48  # 工作列會拿 32/48 px 的圖縮成 16 px，所以小圖示都用特寫版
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
    # 博士帽：直筒帽身＋扁的軟墊帽冠（左右兩角尖出去），頂上金鈕、金繩拉到右角、流蘇垂下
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
    # 整體（x 5–61.5、y 12.4–59.9）放到正中間、稍微放大
    body = f'<g transform="translate(32 32) scale(1.04) translate(-33.25 -36.1)">{head}{hat}</g>'
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">{body}</svg>'


def _glyph(ch: str, size: int, fill: str, scale: float) -> str:
    return (f'<text x="{size / 2}" y="{size / 2}" dy=".05em" font-family="Microsoft JhengHei" font-weight="700" '
            f'font-size="{size * scale:.2f}" fill="{fill}" text-anchor="middle" dominant-baseline="central">{ch}</text>')


def mode_chi(size: int) -> str:
    r = max(2.5, size * 0.22)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}">'
            f'<rect width="{size}" height="{size}" rx="{r}" fill="{G}"/>{_glyph("中", size, "#ffffff", 0.74)}</svg>')


def mode_eng(size: int, ink: str) -> str:
    sw = 1 if size <= 20 else 1.5 if size <= 32 else 2 if size <= 48 else 2.5  # 框線維持約一兩個像素
    r = max(2.5, size * 0.22)
    h = sw / 2
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}">'
            f'<rect x="{h}" y="{h}" width="{size - sw}" height="{size - sw}" rx="{r - h}" fill="none" stroke="{ink}" stroke-width="{sw}"/>'
            f'{_glyph("英", size, ink, 0.66)}</svg>')


# ---- 用無頭 Edge 畫：所有圖排在一張透明底的頁面上，截圖後再切開 ----

def _edge() -> str:
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.exists():
                return str(p)
    raise SystemExit("找不到 msedge.exe")


def rasterize(jobs: list[tuple[str, int]]) -> list[list[tuple[int, int, int, int]]]:
    """jobs: (svg, size)。回傳每張圖的 RGBA 像素（由上到下）。"""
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
    """只讀 Edge 截圖會出的格式：8 位元 RGB/RGBA、不交錯。"""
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
    """ICO 裡的 32 位元 BMP：BGRA、由下到上，後面接全 0 的 AND 遮罩。"""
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
    }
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
