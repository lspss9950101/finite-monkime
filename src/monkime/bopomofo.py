"""Dachen (standard) keyboard layout and Bopomofo syllables.

Inside the engine a syllable is represented as (base, tone):
- base: the Bopomofo string without the tone, e.g. "ㄇㄧㄥ"
- tone: 1-5 (5 = neutral tone), or None when the user did not type a tone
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

# At most 4 Bopomofo symbols per syllable (initial + medial + final; the ㄦ erhua suffix is not counted)
MAX_SYLLABLE_SYMBOLS = 4


def parse_syllable(text: str) -> tuple[str, int] | None:
    """Split a dictionary Bopomofo reading (e.g. "ㄌㄜ˙", "ㄊㄧㄢ") into (base, tone). Returns None if it is not valid."""
    tone = 1
    if text and text[-1] in TONE_MARKS:
        tone = TONE_MARKS[text[-1]]
        text = text[:-1]
    elif text and text[0] == "˙":  # some data puts the neutral tone first
        tone = 5
        text = text[1:]
    if not text or len(text) > MAX_SYLLABLE_SYMBOLS:
        return None
    if any(ch not in BOPOMOFO_SYMBOLS for ch in text):
        return None
    return text, tone


def format_syllable(base: str, tone: int | None) -> str:
    """(base, tone) -> Bopomofo string; when tone is None, only base is output."""
    return base + (TONE_TO_MARK[tone] if tone is not None else "")


def syllable_to_keys(base: str, tone: int | None) -> str:
    """(base, tone) -> Dachen keystrokes; when tone is None, no tone key is typed."""
    keys = "".join(SYMBOL_TO_KEY[ch] for ch in base)
    if tone is not None:
        keys += TONE_TO_KEY[tone]
    return keys


def keys_to_zhuyin(keys: str) -> str | None:
    """Treat the keystrokes as Bopomofo symbols to output (ㄨㄟˋㄓ): first tone unmarked, spaces removed; returns None if a key is not a Bopomofo key."""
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
    """Convert keystrokes to readable Bopomofo (for debugging and the pre-edit display)."""
    out = []
    for k in keys:
        if k in KEY_TO_SYMBOL:
            out.append(KEY_TO_SYMBOL[k])
        elif k in KEY_TO_TONE:
            out.append(TONE_TO_MARK[KEY_TO_TONE[k]] or "ˉ")
        else:
            out.append(k)
    return "".join(out)
