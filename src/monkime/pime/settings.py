"""使用者設定：%APPDATA%\\finite-monkime\\settings.json（第一次執行時寫入預設值）。

存檔後會自動套用（後端最多每 2 秒檢查一次檔案有沒有變）。不認得或格式錯的值會略過並寫進記錄。

| 鍵 | 預設 | 說明 |
|---|---|---|
| font | "Microsoft JhengHei UI" | 候選視窗字型 |
| font_size | 12 | 字級（點數，跟著螢幕縮放） |
| accent_color | "#279165" | 主題色：反白的細條、選字中範圍的底色 |
| theme | "system" | 候選視窗的深淺色："system" 跟系統、"light" 淺色、"dark" 深色。組字區畫在程式裡，一律跟著系統的程式深淺色 |
| show_reading | true | 候選沒開時顯示實際打的注音／英文 |
| ctrl_punct | true | Ctrl+按鍵輸入標點 |
| symbols | true | 選字清單裡列出名稱對得到的符號與 emoji（第一頁最多兩個、在最後） |
| symbol_off | [] | 關掉的符號類別（arrows、math、emoji_people…，見 symbols.CATEGORIES） |
| spell_candidates | true | 注音模式：英文段打錯時，選字清單放修正（teh → the） |
| typing_log | true | 打字紀錄：統計首選直接送出的比例、修正次數，並記下值得分析的問題（刪掉重打、分段不對…）；只存在這台電腦，可在設定的「打字狀況」清除 |
| ask_rating | true | 出了嚴重問題（刪掉重打、改分段…）時在游標旁問「影響大嗎？」，F1 很卡、F2 還好、F3 這類別再問；按別的鍵或 10 秒沒回答就消失。一開始問得多，回答或忽略後越問越少，只問還不確定感受的問題 |
| typo_off | [] | 關掉的打錯校正：neighbor（隔壁鍵）、delete（漏打）、insert（多打）、swap（顛倒）、overwrite（先錯再對）、tone（聲調）、fuzzy（模糊音） |
| fuzzy_off | [] | 關掉的模糊音組合："ㄣㄥ"、"ㄓㄗ"、"ㄔㄘ"、"ㄕㄙ"、"ㄈㄏ"、"ㄌㄋ"、"ㄢㄤ" |
| setup_done | false | 做過（或略過）設定視窗的「快速設定」；false 時第一次打開設定視窗會先進問答 |
| default_mode | "zh" | 沒切換過模式的程式從中文（"zh"）還是英數（"en"）開始 |
| complete_en | true | 英數模式、以及中文模式組字中的英文、檔名、函式名打到一半：專案用詞或你的英文詞裡只有一個對得上時，游標旁提示，Tab 補完（需要 finite-monkime 版 DLL） |
| complete_zh | true | 你自己打過 3 次以上、而且幾乎每次都這樣接的詞組（天賦 → 天賦樹）：游標旁提示，Tab 補完（需要 finite-monkime 版 DLL） |
| learn_history | false | 學習紀錄：每次送出學到的東西（親自選的字、改掉的、打錯習慣、新詞；不存整句）記下來，設定視窗可以逐筆撤銷；保留 30 天 |
| explain_candidates | false | 選字時在候選視窗旁說明反白的候選為什麼排在這裡（你打過幾次、前面的詞後面常接、打錯習慣）（需要 finite-monkime 版 DLL） |
| spell_tab | true | 打錯的英文字在小視窗顯示修正，Tab 直接替換：英數模式、以及中文模式組字中的英文分段（需要 finite-monkime 版 DLL） |
| ask_words | true | 沒見過的英文字第二次送出時，在游標旁問要不要記住（F1 記住、F2 不用、F3 不要再問）；記住的到處都認得，也是拼字修正的目標 |
| sel_keys | "123456789" | 選字鍵 |
| style | {} | 外觀細節（覆蓋預設值）：間距、圓角、反白樣式、各種顏色。完整的鍵與目前的值見同資料夾的
|  |  | settings.reference.json（每次啟動重寫）；例：{"radius": 6, "light": {"compBg": "#e0f0e8"}} |
| keys | {} | 快捷鍵（覆蓋預設值）：{"動作": ["按鍵組合", ...]}，動作與寫法見 keymap.py；例：{"toggle_raw": ["Ctrl+R"]} |
| mcp_enabled | false | 允許 agent 透過 MCP 呼叫本機 API（只有加詞等低風險的寫入） |
| mcp_read | false | 另外允許 agent 讀學到的詞（隱私，要 mcp_enabled 也打開） |

外觀（主題色、深淺色、style）需要 finite-monkime 版的 PIME DLL（scripts/build_pime_dll.py）；官方 DLL 只認字型與字級。
顏色是 "#rrggbb"；組字區的顏色（comp*、target*）可以是 null，表示用程式自己的顏色。
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field, fields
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
    symbols: bool = True  # 選字清單裡列出符號與 emoji（見 symbols.py）
    symbol_off: list = field(default_factory=list)  # 關掉的符號類別（硬開關；學習照舊）
    spell_candidates: bool = True  # 注音模式：英文打錯，選字清單放修正
    spell_tab: bool = True  # 打錯的英文字顯示修正，Tab 替換（英數模式、中文模式組字中）
    complete_en: bool = True  # 英文、識別字打到一半：Tab 補完（專案用詞、使用者英文詞）
    complete_zh: bool = True  # 中文：使用者常這樣接的詞組，Tab 補完
    learn_history: bool = False  # 學習紀錄（逐筆撤銷；history.py）
    explain_candidates: bool = False  # 選字時說明反白的候選為什麼排在這裡
    ask_words: bool = True  # 沒見過的英文字第二次送出時問要不要記住
    style: dict = field(default_factory=dict)  # 外觀細節的覆蓋值（見 default_style）
    keys: dict = field(default_factory=dict)  # 快捷鍵覆蓋值（見 keymap.py）
    mcp_enabled: bool = False  # 允許 MCP（agent）呼叫本機 API
    mcp_read: bool = False  # 允許 MCP 讀使用者的學習資料
    typing_log: bool = True  # 打字紀錄：統計次數與值得分析的問題（只存在這台電腦）
    ask_rating: bool = True  # 出了嚴重問題時自動問「影響大嗎？」（F1／F2／F3 回答；要開著打字紀錄）
    typo_off: list = field(default_factory=list)  # 關掉的打錯校正種類（typo.TYPO_KINDS 的鍵）
    fuzzy_off: list = field(default_factory=list)  # 關掉的模糊音組合（"ㄣㄥ"）
    default_mode: str = "zh"  # 沒記過模式的程式從中文（zh）或英數（en）開始
    setup_done: bool = False  # 做過（或略過）設定視窗的「快速設定」問答
    # 按住選字的鍵。TSF 不會把 Alt 送給輸入法，server 裝了鍵盤攔截（althook）時改成 F24（不開放設定）
    pick_key: int = VK_MENU
    version: int = 0  # 每次從檔案套用新設定就加一；service 用來判斷要不要重送外觀

    def keymap(self):
        """目前的快捷鍵（依 version 快取；keys 改了就重建）。"""
        from .keymap import Keymap

        cached = self.__dict__.get("_keymap")
        if cached is None or cached[0] != (self.version, id(self.keys)):
            cached = ((self.version, id(self.keys)), Keymap(self.keys))
            self.__dict__["_keymap"] = cached
        return cached[1]

    def full_style(self) -> dict:
        """預設外觀（由主題色推出）再套上使用者的 style。"""
        return merge(default_style(self.accent_color, self.theme), self.style)

    def ui(self) -> dict:
        """送給 PIME 的 customizeUI（candStyle 只有 finite-monkime 版 DLL 認得，官方 DLL 會忽略）。"""
        return {
            "candFontName": self.font, "candFontSize": self.font_size, "candPerRow": 1,
            "candStyle": self.full_style(),
        }


def _rgb(hex_color: str) -> tuple[int, int, int]:
    v = int(hex_color[1:], 16)
    return (v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF


def _hex(rgb: tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % rgb


def mix(a: str, b: str, percent_a: int) -> str:
    """a 佔 percent_a%% 疊在 b 上（像半透明的 a）。"""
    return _hex(tuple((x * percent_a + y * (100 - percent_a)) // 100 for x, y in zip(_rgb(a), _rgb(b))))


def default_style(accent: str, theme: str = "system") -> dict:
    """候選視窗與組字區的完整外觀參數（DLL 的 ImeStyle，見 frontend/pime/patches）。"""
    light_bg, dark_bg = "#f9f9f9", "#2b2b2b"
    return {
        "theme": theme,
        "light": {
            "bg": light_bg, "border": "#dcdcdc", "text": "#1a1a1a", "subtext": "#808080",
            "hilite": mix(accent, light_bg, 14), "accent": accent,
            # 組字區（程式自己畫；null = 用程式的顏色）：還沒確認的字是淡主題色底，目前分段是主題色底白字。
            # 字色要明確給：Windows Terminal 只在字色和底色都有給時才套用（只給底色會整組忽略）；
            # 組字區跟著系統的程式深淺色（DLL 的 ApplyCompositionStyle），所以字色和程式的背景配得上。
            # 底線也是主題色：有畫底色的程式裡融進色塊看不出來；Chrome 這類不畫底色的（DLL 也不給字色）就靠底線
            "compBg": mix(accent, "#ffffff", 22), "compText": "#1a1a1a", "compLine": accent,
            "targetBg": accent, "targetText": "#ffffff", "targetLine": accent,
        },
        "dark": {
            "bg": dark_bg, "border": "#464646", "text": "#ffffff", "subtext": "#a0a0a0",
            "hilite": mix(accent, dark_bg, 25), "accent": mix(accent, "#ffffff", 80),
            "compBg": mix(accent, "#1e1e1e", 40), "compText": "#f0f0f0", "compLine": mix(accent, "#ffffff", 80),
            "targetBg": accent, "targetText": "#ffffff", "targetLine": mix(accent, "#ffffff", 80),
        },
        # 候選視窗（96 DPI 的像素，會隨螢幕縮放）
        "margin": 4, "padX": 10, "padY": 4, "rowSpacing": 2, "colSpacing": 2, "selKeyGap": 8,
        "radius": 4,  # 反白的圓角
        "hiliteFill": True, "hiliteBar": True, "barWidth": 3, "barHeightPct": 50,  # 反白：淡色底、左側細條
        "corner": 3,  # 視窗圓角：0 系統預設、1 不圓、2 圓、3 小圓（Windows 11）
        "windowGap": 4,  # 候選視窗和文字的間距
        "msgPadX": 10, "msgPadY": 5,
        # 組字區的線：0 無、1 實線、2 點、3 虛線、4 波浪
        "compLineStyle": 3, "compLineBold": False, "targetLineStyle": 1, "targetLineBold": True,
    }


def merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


USER_KEYS = (
    "font", "font_size", "accent_color", "theme", "show_reading", "ctrl_punct", "symbols", "symbol_off", "spell_candidates", "spell_tab", "complete_en", "complete_zh", "learn_history", "explain_candidates", "sel_keys", "style",
    "keys", "mcp_enabled", "mcp_read", "typing_log", "ask_rating", "ask_words",
    "typo_off", "fuzzy_off", "default_mode", "setup_done",
)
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
    if key in ("show_reading", "ctrl_punct", "symbols", "spell_candidates", "spell_tab", "complete_en", "complete_zh", "learn_history", "explain_candidates", "mcp_enabled", "mcp_read", "typing_log", "ask_rating", "ask_words", "setup_done"):
        return isinstance(value, bool)
    if key == "typo_off":
        from ..typo import TYPO_KINDS

        return isinstance(value, list) and all(v in TYPO_KINDS for v in value)
    if key == "fuzzy_off":
        from ..typo import FUZZY_PAIRS

        return isinstance(value, list) and all(v in {a + b for a, b in FUZZY_PAIRS} for v in value)
    if key == "default_mode":
        return value in ("zh", "en")
    if key == "symbol_off":
        from ..symbols import CATEGORIES

        return isinstance(value, list) and all(v in CATEGORIES for v in value)
    if key == "style":
        return isinstance(value, dict)
    if key == "keys":
        from .keymap import validate

        return not validate(value)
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
        self.write_reference()
        if skipped:
            log.warning("設定檔裡這些值不認得或格式不對，已略過：%s", ", ".join(skipped))
        log.info("套用設定檔 %s", self.path)
        return True

    def write_reference(self) -> None:
        """settings.reference.json：目前完整的外觀參數（可以複製想改的鍵到 settings.json 的 style）。"""
        try:
            ref = self.path.with_name("settings.reference.json")
            ref.write_text(json.dumps({"style": self.settings.full_style()}, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
        except OSError as e:
            log.warning("參考設定檔寫入失敗：%s", e)

    def write_defaults(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        d = Settings()
        self.path.write_text(
            json.dumps({k: getattr(d, k) for k in USER_KEYS}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )


def update_file(path: Path, values: dict) -> list[str]:
    """把 values 寫進設定檔（值為 None 表示拿掉、回到預設）；不合法的鍵不寫、回傳它們。

    後端的本機 API 與設定視窗（後端沒在跑時）共用。檔案壞了就用這次的值重寫。
    """
    bad = [k for k, v in values.items() if k not in USER_KEYS or (v is not None and not _valid(k, v))]
    if bad:
        return bad
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    for k, v in values.items():
        if v is None:
            data.pop(k, None)
        else:
            data[k] = v
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return []


def read_file(path: Path) -> Settings:
    """讀設定檔成 Settings（壞檔或不存在就是預設值）。"""
    s = Settings()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            apply(s, data)
    except (OSError, ValueError):
        pass
    return s


def field_names() -> set[str]:
    return {f.name for f in fields(Settings)}
