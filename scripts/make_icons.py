"""產生 PIME 用的圖示（Windows 限定：用 GDI 畫微軟正黑體的字）。

    uv run python scripts/make_icons.py

輸出 frontend/pime/monkime/{icon,chi,eng}.ico（16/20/24/32/48 px，32 位元含 alpha）。
"""

from __future__ import annotations

import ctypes
import struct
from ctypes import wintypes
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "frontend" / "pime" / "monkime"
SIZES = (16, 20, 24, 32, 48)
ICONS = {
    "icon.ico": ("猴", (0x8A, 0x5A, 0x2B)),  # 輸入法圖示
    "chi.ico": ("中", (0x1F, 0x5F, 0xA8)),  # 中文模式
    "eng.ico": ("英", (0x6B, 0x6B, 0x6B)),  # 英數模式
}

gdi32 = ctypes.windll.gdi32
user32 = ctypes.windll.user32


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
    ]


def glyph_coverage(ch: str, size: int) -> list[float]:
    """白字黑底畫在 size x size 的 DIB 上，回傳每個像素的覆蓋率（0–1，由上到下）。"""
    hdc = gdi32.CreateCompatibleDC(None)
    bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), size, -size, 1, 32, 0, 0, 0, 0, 0, 0)
    bits = ctypes.c_void_p()
    hbmp = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    old = gdi32.SelectObject(hdc, hbmp)
    height = -round(size * 0.82)
    font = gdi32.CreateFontW(height, 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 4, 0, "Microsoft JhengHei")  # 4 = ANTIALIASED
    old_font = gdi32.SelectObject(hdc, font)
    gdi32.SetBkMode(hdc, 1)
    gdi32.SetTextColor(hdc, 0x00FFFFFF)
    rect = wintypes.RECT(0, 0, size, size)
    user32.DrawTextW(hdc, ch, -1, ctypes.byref(rect), 0x1 | 0x4 | 0x20)  # CENTER | VCENTER | SINGLELINE
    gdi32.GdiFlush()
    raw = ctypes.string_at(bits, size * size * 4)
    cov = [raw[i * 4 + 1] / 255 for i in range(size * size)]  # 取綠色通道
    gdi32.SelectObject(hdc, old_font)
    gdi32.DeleteObject(font)
    gdi32.SelectObject(hdc, old)
    gdi32.DeleteObject(hbmp)
    gdi32.DeleteDC(hdc)
    return cov


def render(ch: str, color: tuple[int, int, int], size: int) -> bytes:
    """回傳 BGRA 像素（由下到上，ICO 的 BMP 格式）：圓角底色 + 白字。"""
    cov = glyph_coverage(ch, size)
    r = max(2.0, size * 0.2)
    rows = []
    for y in range(size):
        row = bytearray()
        for x in range(size):
            # 圓角：到最近角落圓心的距離
            cx = min(max(x + 0.5, r), size - r)
            cy = min(max(y + 0.5, r), size - r)
            d = ((x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2) ** 0.5
            a = max(0.0, min(1.0, r - d + 0.5))
            c = cov[y * size + x]
            b, g, rr = (round(color[i] * (1 - c) + 255 * c) for i in (2, 1, 0))
            row += bytes((b, g, rr, round(a * 255)))
        rows.append(bytes(row))
    return b"".join(reversed(rows))


def write_ico(path: Path, ch: str, color: tuple[int, int, int]) -> None:
    images = []
    for size in SIZES:
        pixels = render(ch, color, size)
        mask_row = ((size + 31) // 32) * 4
        header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
        images.append((size, header + pixels + b"\0" * mask_row * size))
    out = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    for size, data in images:
        out += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    out += b"".join(d for _, d in images)
    path.write_bytes(out)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, (ch, color) in ICONS.items():
        write_ico(OUT / name, ch, color)
        print(OUT / name)


if __name__ == "__main__":
    main()
