"""使用者設定：%APPDATA%\\finite-monkime\\settings.json（第一次執行時寫入預設值）。

存檔後會自動套用（後端最多每 2 秒檢查一次檔案有沒有變）。不認得或格式錯的值會略過並寫進記錄。

| 鍵 | 預設 | 說明 |
|---|---|---|
| font | "Microsoft JhengHei UI" | 候選視窗字型 |
| font_size | 12 | 字級（點數，跟著螢幕縮放） |
| accent_color | "#279165" | 主題色：反白的細條、選字中範圍的底色 |
| theme | "system" | "system" 跟系統、"light" 淺色、"dark" 深色 |
| show_reading | true | 候選沒開時顯示實際打的注音／英文 |
| ctrl_punct | true | Ctrl+按鍵輸入標點 |
| sel_keys | "123456789" | 選字鍵 |

外觀（主題色、深淺色）需要 finite-monkime 版的 PIME DLL（scripts/build_pime_dll.py）；官方 DLL 只認字型與字級。
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, fields
from pathlib import Path

log = logging.getLogger("monkime.pime")

VK_MENU = 0x12


@dataclass
class Settings:
    sel_keys: str = "123456789"
    font: str = "Microsoft JhengHei UI"
    font_size: int = 12
    accent_color: str = "#279165"
    theme: str = "system"
    # 候選沒開時，在候選視窗顯示實際打的注音／英文（原始輸入）。用候選視窗而不是訊息視窗：
    # PIME 每次顯示訊息都會重建視窗（會閃），候選視窗則是同一個視窗只換內容
    show_reading: bool = True
    ctrl_punct: bool = True  # Ctrl+按鍵輸入標點（會蓋過程式的 Ctrl+, Ctrl+[ 等快捷鍵）
    # 按住選字的鍵。TSF 不會把 Alt 送給輸入法，server 裝了鍵盤攔截（althook）時改成 F24（不開放設定）
    pick_key: int = VK_MENU
    version: int = 0  # 每次從檔案套用新設定就加一；service 用來判斷要不要重送外觀

    def ui(self) -> dict:
        """送給 PIME 的 customizeUI（candAccentColor、candTheme 只有 finite-monkime 版 DLL 認得）。"""
        return {
            "candFontName": self.font, "candFontSize": self.font_size, "candPerRow": 1,
            "candAccentColor": self.accent_color, "candTheme": self.theme,
        }


USER_KEYS = ("font", "font_size", "accent_color", "theme", "show_reading", "ctrl_punct", "sel_keys")
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def _valid(key: str, value: object) -> bool:
    if key == "font":
        return isinstance(value, str) and 0 < len(value) < 32
    if key == "font_size":
        return isinstance(value, int) and not isinstance(value, bool) and 6 <= value <= 48
    if key == "accent_color":
        return isinstance(value, str) and bool(_COLOR.match(value))
    if key == "theme":
        return value in ("system", "light", "dark")
    if key in ("show_reading", "ctrl_punct"):
        return isinstance(value, bool)
    if key == "sel_keys":
        return isinstance(value, str) and 1 <= len(value) <= 10 and len(set(value)) == len(value)
    return False


def apply(settings: Settings, data: dict) -> list[str]:
    """把檔案內容套到 settings（只改合法的值）；回傳被略過的鍵。"""
    skipped = []
    defaults = Settings()
    for key in USER_KEYS:
        value = data.get(key, getattr(defaults, key))  # 檔案拿掉的鍵回到預設
        if _valid(key, value):
            setattr(settings, key, value)
        else:
            skipped.append(key)
    skipped += [k for k in data if k not in USER_KEYS]
    settings.version += 1
    return skipped


class SettingsFile:
    def __init__(self, path: Path, settings: Settings):
        self.path = path
        self.settings = settings
        self._mtime: float | None = None
        self._checked = 0.0

    def refresh(self, force: bool = False) -> bool:
        """檔案有變就重新套用；回傳是否套用了新設定。"""
        now = time.monotonic()
        if not force and now - self._checked < 2.0:
            return False
        self._checked = now
        try:
            if not self.path.exists():
                self.write_defaults()
            mtime = self.path.stat().st_mtime
            if mtime == self._mtime:
                return False
            self._mtime = mtime
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("最外層要是物件")
        except Exception as e:
            log.warning("設定檔讀取失敗（%s），沿用目前的設定：%s", self.path, e)
            return False
        skipped = apply(self.settings, data)
        if skipped:
            log.warning("設定檔裡這些值不認得或格式不對，已略過：%s", ", ".join(skipped))
        log.info("套用設定檔 %s", self.path)
        return True

    def write_defaults(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        d = Settings()
        self.path.write_text(
            json.dumps({k: getattr(d, k) for k in USER_KEYS}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )


def field_names() -> set[str]:
    return {f.name for f in fields(Settings)}
