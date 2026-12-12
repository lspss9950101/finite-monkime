"""Fonts installed on the system (the font list for the settings window): GDI EnumFontFamiliesExW, including fonts the user installed.

Names are GDI font family names (on a Chinese-language system these are localized names such as 微軟正黑體 / Microsoft JhengHei). The PIME DLL and the settings window preview both recognize them.
Fonts that can display Traditional Chinese (charset includes Big5) are listed first. Fonts starting with "@" (used for vertical writing) and bitmap fonts (Fixedsys, Terminal: blurry when enlarged) are excluded.
"""

from __future__ import annotations

import sys

CHINESEBIG5_CHARSET = 136


def installed_fonts() -> list[dict]:
    """[{"name": font family, "cjk": can display Traditional Chinese}]: Chinese-capable fonts first, each group sorted by name; returns an empty list if not on Windows."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    class LOGFONTW(ctypes.Structure):
        _fields_ = [
            ("lfHeight", wintypes.LONG), ("lfWidth", wintypes.LONG), ("lfEscapement", wintypes.LONG),
            ("lfOrientation", wintypes.LONG), ("lfWeight", wintypes.LONG), ("lfItalic", wintypes.BYTE),
            ("lfUnderline", wintypes.BYTE), ("lfStrikeOut", wintypes.BYTE), ("lfCharSet", wintypes.BYTE),
            ("lfOutPrecision", wintypes.BYTE), ("lfClipPrecision", wintypes.BYTE), ("lfQuality", wintypes.BYTE),
            ("lfPitchAndFamily", wintypes.BYTE), ("lfFaceName", ctypes.c_wchar * 32),
        ]

    proc = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.POINTER(LOGFONTW), ctypes.c_void_p, wintypes.DWORD, wintypes.LPARAM)
    fonts: dict[str, bool] = {}

    def on_font(lf, _tm, font_type, _param):
        name = lf.contents.lfFaceName
        if name and not name.startswith("@") and not font_type & 1:  # RASTER_FONTTYPE
            fonts[name] = fonts.get(name, False) or lf.contents.lfCharSet == CHINESEBIG5_CHARSET
        return 1

    callback = proc(on_font)
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    gdi32.EnumFontFamiliesExW.argtypes = [wintypes.HDC, ctypes.POINTER(LOGFONTW), proc, wintypes.LPARAM, wintypes.DWORD]
    hdc = user32.GetDC(None)
    try:
        lf = LOGFONTW()
        lf.lfCharSet = 1  # DEFAULT_CHARSET: every font, each supported charset returned once
        gdi32.EnumFontFamiliesExW(hdc, ctypes.byref(lf), callback, 0, 0)
    finally:
        user32.ReleaseDC(None, hdc)
    return [{"name": n, "cjk": c} for n, c in sorted(fonts.items(), key=lambda x: (not x[1], x[0].lower()))]
