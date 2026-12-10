"""詞庫：讀取 libchewing 的 tsi.csv，依音節（不含聲調）建立索引。"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .bopomofo import BOPOMOFO_SYMBOLS, TONE_MARKS, parse_syllable

DEFAULT_TSI = Path(__file__).resolve().parents[2] / "data" / "chewing" / "tsi.csv"

Bases = tuple[str, ...]
MAX_ABBREV_LEN = 6
MAX_ABBREV_PER_KEY = 50
Tones = tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Entry:
    word: str
    tones: Tones
    freq: int


class Dictionary:
    """詞庫索引。

    - by_bases：音節 base 序列 -> 這組音的所有詞（各帶聲調與頻率）
    - prefixes：所有 base 序列的前綴，用來在 lattice 上提早剪枝
    - syllables：詞庫出現過的音節 base，用來判斷按鍵片段是不是合法音節
    - readings：詞 -> 讀音列表（依頻率高到低），給評測反查按鍵用
    - by_initials：每個音節的第一個符號序列 -> [(詞, bases, 頻率)]，給簡拼用（2–6 字的詞，各組依頻率排序、最多留 MAX_ABBREV_PER_KEY 個）
    """

    def __init__(self, entries: list[tuple[str, Bases, Tones, int]]):
        self.by_bases: dict[Bases, list[Entry]] = defaultdict(list)
        self.prefixes: set[Bases] = set()
        self.syllables: set[str] = set()
        self.readings: dict[str, list[tuple[Bases, Tones, int]]] = defaultdict(list)
        word_freq: dict[str, int] = {}
        by_initials: dict[tuple[str, ...], dict[str, tuple[str, Bases, int]]] = defaultdict(dict)

        for word, bases, tones, freq in entries:
            if 2 <= len(bases) <= MAX_ABBREV_LEN:
                group = by_initials[tuple(b[0] for b in bases)]
                if word not in group or group[word][2] < freq:
                    group[word] = (word, bases, freq)
            self.by_bases[bases].append(Entry(word, tones, freq))
            for i in range(1, len(bases) + 1):
                self.prefixes.add(bases[:i])
            self.syllables.update(bases)
            self.readings[word].append((bases, tones, freq))
            word_freq[word] = max(freq, word_freq.get(word, 0))

        for lst in self.readings.values():
            lst.sort(key=lambda r: -r[2])
        self.by_bases = dict(self.by_bases)
        self.readings = dict(self.readings)
        self.word_freq = word_freq
        self.max_word_len = max((len(b) for b in self.by_bases), default=0)
        self.by_initials: dict[tuple[str, ...], list[tuple[str, Bases, int]]] = {
            k: sorted(v.values(), key=lambda e: -e[2])[:MAX_ABBREV_PER_KEY] for k, v in by_initials.items()
        }
        # 平滑：頻率 0 的詞也給一點機率
        self.smoothing = 0.5
        self.log_total = math.log(sum(word_freq.values()) + self.smoothing * len(word_freq))

    def cost(self, freq: int) -> float:
        """unigram 成本 = -log P(word)。"""
        return self.log_total - math.log(freq + self.smoothing)

    @classmethod
    def load(cls, path: str | Path = DEFAULT_TSI) -> Dictionary:
        entries: list[tuple[str, Bases, Tones, int]] = []
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.startswith("#"):
                    continue
                parts = line.rstrip("\n").split(",")
                if len(parts) != 3:
                    continue
                word, freq_s, reading = parts
                syls = [parse_syllable(s) for s in reading.split(" ")]
                if not word or any(s is None for s in syls) or len(syls) != len(word):
                    continue
                # 詞庫裡有注音符號本身（如「ㄉ,1,ㄉ」），是給打符號用的，不參與轉換，
                # 也不能讓「ㄉ」被當成合法音節
                if any(ch in BOPOMOFO_SYMBOLS or ch in TONE_MARKS for ch in word):
                    continue
                bases = tuple(s[0] for s in syls)  # type: ignore[index]
                tones = tuple(s[1] for s in syls)  # type: ignore[index]
                entries.append((word, bases, tones, int(freq_s)))
        return cls(entries)
