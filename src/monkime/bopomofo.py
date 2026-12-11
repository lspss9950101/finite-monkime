"""大千（標準）鍵盤與注音音節。

音節在引擎內部表示成 (base, tone)：
- base：不含聲調的注音字串，例如 "ㄇㄧㄥ"
- tone：1–5（5 = 輕聲），或 None 表示使用者沒打聲調
"""

from __future__ import annotations

KEY_TO_SYMBOL: dict[str, str] = {
    "1": "ㄅ", "q": "ㄆ", "a": "ㄇ", "z": "ㄈ",
    "2": "ㄉ", "w": "ㄊ", "s": "ㄋ", "x": "ㄌ",
    "e": "ㄍ", "d": "ㄎ", "c": "ㄏ",
    "r": "ㄐ", "f": "ㄑ", "v": "ㄒ",
    "5": "ㄓ", "t": "ㄔ", "g": "ㄕ", "b": "ㄖ",
    "y": "ㄗ", "h": "ㄘ", "n": "ㄙ",
    "u": "ㄧ", "j": "ㄨ", "m": "ㄩ",
    "8": "ㄚ", "i": "ㄛ", "k": "ㄜ", ",": "ㄝ",
    "9": "ㄞ", "o": "ㄟ", "l": "ㄠ", ".": "ㄡ",
    "0": "ㄢ", "p": "ㄣ", ";": "ㄤ", "/": "ㄥ",
    "-": "ㄦ",
}
SYMBOL_TO_KEY: dict[str, str] = {v: k for k, v in KEY_TO_SYMBOL.items()}

KEY_TO_TONE: dict[str, int] = {" ": 1, "6": 2, "3": 3, "4": 4, "7": 5}
TONE_TO_KEY: dict[int, str] = {v: k for k, v in KEY_TO_TONE.items()}

TONE_MARKS: dict[str, int] = {"ˊ": 2, "ˇ": 3, "ˋ": 4, "˙": 5}
TONE_TO_MARK: dict[int, str] = {1: "", **{v: k for k, v in TONE_MARKS.items()}}

BOPOMOFO_SYMBOLS = frozenset(KEY_TO_SYMBOL.values())

# 一個音節最多 4 個注音符號（聲母 + 介音 + 韻母，ㄦ 化不算）
MAX_SYLLABLE_SYMBOLS = 4


def parse_syllable(text: str) -> tuple[str, int] | None:
    """把詞庫的注音（如 "ㄌㄜ˙"、"ㄊㄧㄢ"）拆成 (base, tone)。不合法就回傳 None。"""
    tone = 1
    if text and text[-1] in TONE_MARKS:
        tone = TONE_MARKS[text[-1]]
        text = text[:-1]
    elif text and text[0] == "˙":  # 有些資料把輕聲放在前面
        tone = 5
        text = text[1:]
    if not text or len(text) > MAX_SYLLABLE_SYMBOLS:
        return None
    if any(ch not in BOPOMOFO_SYMBOLS for ch in text):
        return None
    return text, tone


def format_syllable(base: str, tone: int | None) -> str:
    """(base, tone) -> 注音字串；tone 為 None 時只輸出 base。"""
    return base + (TONE_TO_MARK[tone] if tone is not None else "")


def syllable_to_keys(base: str, tone: int | None) -> str:
    """(base, tone) -> 大千按鍵；tone 為 None 時不打聲調鍵。"""
    keys = "".join(SYMBOL_TO_KEY[ch] for ch in base)
    if tone is not None:
        keys += TONE_TO_KEY[tone]
    return keys


def keys_to_zhuyin(keys: str) -> str | None:
    """按鍵串當成要輸出的注音符號（ㄨㄟˋㄓ）：一聲不標、空白去掉；有不是注音的鍵就回傳 None。"""
    out = []
    for k in keys:
        if k in KEY_TO_SYMBOL:
            out.append(KEY_TO_SYMBOL[k])
        elif k in KEY_TO_TONE:
            out.append(TONE_TO_MARK[KEY_TO_TONE[k]] or "")
        else:
            return None
    text = "".join(out)
    return text or None


def is_zhuyin_text(text: str) -> bool:
    return bool(text) and all(ch in BOPOMOFO_SYMBOLS or ch in "ˊˇˋ˙" for ch in text)


def keys_to_display(keys: str) -> str:
    """把按鍵串轉成看得懂的注音（給除錯與預編輯區顯示用）。"""
    out = []
    for k in keys:
        if k in KEY_TO_SYMBOL:
            out.append(KEY_TO_SYMBOL[k])
        elif k in KEY_TO_TONE:
            out.append(TONE_TO_MARK[KEY_TO_TONE[k]] or "ˉ")
        else:
            out.append(k)
    return "".join(out)
