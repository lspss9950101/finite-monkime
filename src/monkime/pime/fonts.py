"""系統安裝的字型（設定視窗的字型清單）：GDI EnumFontFamiliesExW，含使用者自己安裝的字型。

名稱用 GDI 的字型家族名稱（中文系統上是「微軟正黑體」這類在地化名稱），PIME DLL 與設定視窗的預覽都認得。
能顯示繁體中文的（字元集有 Big5）排在前面；直書用的「@」開頭字型、點陣字型（Fixedsys、Terminal：放大會糊）不列。
"""

from __future__ import annotations

import sys

CHINESEBIG5_CHARSET = 136


def installed_fonts() -> list[dict]:
    """[{"name": 字型家族, "cjk": 能不能顯示繁體中文}]：中文的在前，各自依名稱排序；不是 Windows 回傳空的。"""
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
        lf.lfCharSet = 1  # DEFAULT_CHARSET：所有字型、每個支援的字元集各回一次
        gdi32.EnumFontFamiliesExW(hdc, ctypes.byref(lf), callback, 0, 0)
    finally:
        user32.ReleaseDC(None, hdc)
    return [{"name": n, "cjk": c} for n, c in sorted(fonts.items(), key=lambda x: (not x[1], x[0].lower()))]
