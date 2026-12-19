"""Numbers typed inside Chinese text: 等10分鐘, 2026年, 12:30, 50%; and names that end in digits (utf8, mp3).

On the Dachen keyboard every digit is also Bopomofo (1 ㄅ 2 ㄉ 5 ㄓ 8 ㄚ 9 ㄞ 0 ㄢ) or a tone (3 4 6 7), so 10 is ㄅㄢ as well. What tells them apart:
- the digits cannot be read as syllables at all (2026, 30): a number
- they can, but only with tones left out (10, 100): a number when a measure word or unit follows (10分鐘) or when nothing is typed after them
- they are complete syllables with their tones (284 大, 504 站), also together with what follows (204 + 1u4 但比): Chinese
- a separator inside that Bopomofo does not have there (12:30, 1,000, 2026/12/13, 50%, 1920x1080): a number; but 5/4 is 正 and 294x96 帶來
The costs compete with the Chinese readings in the lattice (Engine.code_edges); the surrounding words decide the rest.
"""

from __future__ import annotations

import re
from functools import lru_cache

from .bopomofo import KEY_TO_SYMBOL, syllable_to_keys

STRONG = re.compile(
    r"\d{1,3}(?:,\d{3})+(?:\.\d+)?%?"
    r"|\d{1,2}:\d{2}(?::\d{2})?(?:[-~]\d{1,2}:\d{2}(?::\d{2})?)?"  # 15:00-17:00
    r"|\d{4}([-/])\d{1,2}\1\d{1,2}"
    r"|\d{1,2}/\d{1,2}[-~]\d{1,2}/\d{1,2}"  # 12/19-12/25
    r"|0\d{1,3}-\d{3,4}-\d{3,4}"  # phone numbers: 0912-345-678, 02-2345-6789
    r"|\d+(?:\.\d+)?%|\d+(?:\.\d+){3}")
WEAK = re.compile(r"\d+\.\d+|\d+[-/~]\d+|\d{2,5}x\d{2,5}")
LIST_MARK = re.compile(r"\d{1,2}\.(?= )")
DECIMAL = re.compile(r"\d+\.(\d+)")
# a number with a unit: 30cm, 64GB, 2.4GHz; left alone when the keys read as Bopomofo (5kg is 這是)
WITH_UNIT = re.compile(r"\d+(?:\.\d+)?(?:cm|mm|km|kg|mg|ml|gb|mb|tb|kb|ghz|mhz|hz|fps|px|mah)(?![A-Za-z])", re.I)
CAPS_NUMBER = re.compile(r"[A-Z]{1,3}\d{1,4}(?!\d)")  # B2, A4, F1: a capital is never a Bopomofo key
COST_UNIT = 5.0
DIGITS = re.compile(r"\d+")
_SYLLABLE = re.compile(r"([125]?[890]|5)([3467]?)")
# a separator that is Bopomofo too, with a tone after it: 5/4 正, 2.4 鬥, 294x96 帶來, 193-4 百二
_READS_AS_CHINESE = re.compile(r"[125][/.][3467]|[890][3467]x[890]\d*[3467]$|[890][3467]-[346]")
_TONED = re.compile(r"[125]?[890][3467]|5[3467]")
# names with digits that are typed often; short ones are Bopomofo too (mp4 運), so only when they stand alone
NAMES = re.compile(
    r"gpt\d|es\d|ps[1-5]|mp[34]|win(?:7|8|10|11)|utf(?:8|16|32)|ipv[46]|sha(?:1|256|512)|md5|base(?:32|64)|usb[234]|h26[456]|x(?:64|86)|a[345]"
    r"|web[23]|log(?:2|10)|u?int(?:8|16|32|64)|float(?:16|32|64)|[234]d|[248]k|[345]g", re.I)

COST_STRONG = 4.0
COST_WEAK = 8.0
COST_NOT_SYLLABLES = 5.0
COST_AT_END = 8.0  # could be syllables without tones, and nothing follows
COST_TONELESS = 11.0  # could be syllables without tones, and something follows
COST_SYLLABLES = 15.0
COST_ONE_KEY = 10.0  # a single digit: for 3 4 6 7 usually a tone typed twice
COST_ONE_MEASURED = 0.0  # 2天, 5分鐘: cheaper than taking the digit for a slip (2ㄊ and 5ㄈ cannot be one syllable)
COST_NAME = 8.0
MEASURE = 6.0  # taken off when a measure word follows
MEASURE_TONELESS = 3.0  # the same without its tone: many homophones
NOT_AT_BOUNDARY = 6.0  # directly after a Bopomofo symbol: the syllable before it has no tone
SPLIT = 1.5  # more digits follow (28折 is 28 + 5k6): only before a measure word

MEASURES = (
    "個人天年月日號點分秒時元塊次歲本張頁行章集樓倍度週周折萬億千百多種條隻件位筆組套杯瓶片台臺顆份層名家間句段題步班期屆代場遍趟支枝雙"
    "把包盒箱袋頓輛棟座級刻科課版樣項則封幅部架艘匹頭棵朵根串堆排列群對圈格吋尺里斤克噸升坪角毛"
)
UNITS = ("分鐘", "小時", "公斤", "公里", "公分", "公尺", "公克", "毫米", "毫升", "星期", "禮拜", "以上", "以下", "以內", "左右", "幾", "到")


@lru_cache(maxsize=4096)
def toneless(digits: str) -> int | None:
    """How many tones are missing when the digits are read as Bopomofo syllables (the fewest); None if they cannot be."""
    best: list[int | None] = [0] + [None] * len(digits)
    for i in range(len(digits)):
        if best[i] is None:
            continue
        for k in (1, 2, 3):
            m = _SYLLABLE.fullmatch(digits[i : i + k]) if i + k <= len(digits) else None
            if m:
                n = best[i] + (not m[2])  # type: ignore[operator]
                if best[i + k] is None or n < best[i + k]:  # type: ignore[operator]
                    best[i + k] = n
    return best[-1]


class Numbers:
    def __init__(self, by_bases: dict) -> None:
        """by_bases: Dictionary.by_bases, for the keys of the measure words and of all syllables."""
        want = set(MEASURES) | set(UNITS)
        toned: set[str] = set()
        plain: dict[str, float] = {}
        syllables: set[str] = set()
        for bases, entries in by_bases.items():
            if len(bases) == 1:
                syllables.add(syllable_to_keys(bases[0], None))
            if len(bases) > 2:
                continue
            for e in entries:
                if e.word in want and e.freq >= 20:
                    toned.add("".join(syllable_to_keys(b, t) for b, t in zip(bases, e.tones)))
                    plain["".join(syllable_to_keys(b, None) for b in bases)] = MEASURE if len(bases) > 1 else MEASURE_TONELESS
        self.longest = max(map(len, toned), default=0)
        self.toned, self.syllables = frozenset(toned), frozenset(syllables)
        self.plain = {p: v for p, v in plain.items() if len(p) > 1}

    def measure(self, keys: str, i: int) -> float:
        """What a measure word at keys[i] takes off the cost; 0 if there is none."""
        found = 0.0
        for k in range(1, self.longest + 1):
            part = keys[i : i + k]
            if len(part) < k:
                break
            if part in self.toned:
                return MEASURE
            if part in self.plain and keys[i + k : i + k + 1] not in tuple("3467 "):
                found = max(found, self.plain[part])
        return found

    def _reads(self, keys: str) -> bool:
        """Whether all of keys reads as Bopomofo syllables, each with or without its tone."""
        ok = [True] + [False] * len(keys)
        for i in range(len(keys)):
            if not ok[i]:
                continue
            for k in (1, 2, 3, 4):
                if i + k <= len(keys) and keys[i : i + k] in self.syllables:
                    ok[i + k] = True
                    if i + k < len(keys) and keys[i + k] in "3467":
                        ok[i + k + 1] = True
        return ok[-1]

    def _starts_syllable(self, keys: str, i: int) -> bool:
        """Whether keys[i] is the first key of a syllable that goes on after it (the 1 in 1u4)."""
        return any(keys[i : i + k] in self.syllables for k in (2, 3, 4) if i + k <= len(keys) and not keys[i + 1 : i + k].isdigit())

    def spans(self, keys: str, i: int) -> list[tuple[int, float]]:
        """[(end, cost)] of the numbers and names with digits that start at keys[i]."""
        ch = keys[i]
        if not ch.isascii() or not ch.isalnum():
            return []
        before = keys[i - 1 : i]
        free = before in tuple(" 3467") or before not in KEY_TO_SYMBOL and not (before.isascii() and before.isalnum())  # "" too
        n = len(keys)
        out: dict[int, float] = {}
        if free and (m := NAMES.match(keys, i)) and (m.end() == n or keys[m.end()] == " " or not keys[m.end()].isascii()):
            out[m.end()] = COST_NAME
        # only standing alone: PVP28 is PVP + 達人 (28 ㄉㄚ ㄖㄣ), GB2k7 is GB + 的
        if free and (m := CAPS_NUMBER.match(keys, i)) and keys[m.end() : m.end() + 1] in ("", " "):
            out[m.end()] = min(out.get(m.end(), 99.0), COST_NAME)
        if not ch.isdigit():
            return list(out.items())
        extra = 0.0 if free else NOT_AT_BOUNDARY

        def add(end: int, cost: float) -> None:
            out[end] = min(out.get(end, 99.0), cost + extra)

        if (m := STRONG.match(keys, i)) and not keys[m.end() : m.end() + 1].isdigit():
            add(m.end(), COST_STRONG)
        if (m := WEAK.match(keys, i)) and not keys[m.end() : m.end() + 1].isdigit():
            if _READS_AS_CHINESE.search(m[0]):
                add(m.end(), COST_SYLLABLES)
            else:
                off, after = self.measure(keys, m.end()), keys[m.end() : m.end() + 1]
                add(m.end(), (COST_TONELESS if ch in "125" and after != " " and after in KEY_TO_SYMBOL else COST_WEAK) - off)
        if free and (m := WITH_UNIT.match(keys, i)) and not self._reads(m[0].lower()):
            add(m.end(), COST_UNIT)
        if (m := DECIMAL.match(keys, i)) and not _READS_AS_CHINESE.search(m[0]):
            # 1.5倍: the measure word may begin with a digit key (倍 is 1o4), so the decimal can end before the last digits
            for end in range(m.start(1) + 1, m.end()):
                if (off := self.measure(keys, end)) == MEASURE:  # only with its tone: 3.13 + 1p3 is not 3.1 + 3本
                    add(end, COST_WEAK - off + SPLIT)
        if before == "" and (m := LIST_MARK.match(keys)) and m[0][-2:] not in self.syllables:
            add(m.end(), COST_NOT_SYLLABLES)
        run = DIGITS.match(keys, i).end()  # type: ignore[union-attr]
        for end in range(i + 1, run + 1):
            off = self.measure(keys, end)
            if end == run or off:
                add(end, self._cost(keys, i, end, free, off) + (SPLIT if end < run else 0.0))
        return list(out.items())

    def _cost(self, keys: str, i: int, end: int, free: bool, off: float) -> float:
        digits, after, before = keys[i:end], keys[end : end + 1], keys[i - 1 : i]
        if after and after in "()+*=<>:~%" and toneless(digits) != 0:  # 2) or 3+: no syllable goes on there
            return COST_NOT_SYLLABLES
        if before and before in "+(#$" and toneless(digits) != 0:  # +886, (02), #3, $5: after these the digits are a number
            return COST_NOT_SYLLABLES
        missing = toneless(digits)
        if missing and len(digits) > 5 and len(_TONED.findall(digits)) > 1:  # 5458420: 滯炸彈, only the last tone is missing
            return COST_SYLLABLES
        if after == " " and missing:  # the space can be the first tone (10 followed by a space: 班), or only a space
            spaced = keys[i - 1 : i] == " "  # not at the start: 10 ru8 is 搬家
            off = min(MEASURE_TONELESS, self.measure(keys, end + 1)) if spaced else 0.0
            if not off and missing == 1:
                return COST_SYLLABLES if not spaced else COST_TONELESS
        if digits[-1] in "125" and self._starts_syllable(keys, end - 1):  # the last digit belongs to what follows (204 + 1u4)
            rest = toneless(digits[:-1])
            if rest is not None and (missing is None or rest <= missing):
                return COST_SYLLABLES if rest == 0 else COST_TONELESS
        if missing == 0:
            return COST_SYLLABLES
        if len(digits) == 1:
            return COST_ONE_MEASURED if off == MEASURE and digits not in "3467" else COST_ONE_KEY - off
        if missing is None:
            return COST_NOT_SYLLABLES - min(off, 3.0)
        return (COST_AT_END if after in ("", " ") else COST_TONELESS) - off
