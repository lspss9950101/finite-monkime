"""詞庫：讀取 libchewing 的 tsi.csv，依音節（不含聲調）建立索引。"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .bopomofo import BOPOMOFO_SYMBOLS, TONE_MARKS, parse_syllable

DEFAULT_TSI = Path(__file__).resolve().parents[2] / "data" / "chewing" / "tsi.csv"
# 單字頻率（scripts/build_zh_freq.py 產生，CC-BY-SA，不進版控）；沒有時只用 libchewing 的數值
DEFAULT_CHAR_FREQ = Path(__file__).resolve().parents[2] / "data" / "chinese" / "char_freq.tsv"
# 從維基發現的新詞（scripts/build_new_words.py 產生，CC-BY-SA，不進版控）；沒有時不加
DEFAULT_WIKI_WORDS = Path(__file__).resolve().parents[2] / "data" / "chinese" / "wiki_words.tsv"
WIKI_WORD_SCALE = 0.25  # 新詞頻率再乘上的比例（維基偏重專有名詞）
CHAR_FREQ_WEIGHT = 0.3  # 同音同調單字重新分配頻率時，外部頻率佔的比重（論壇語料調出來的）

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

    def __init__(self, entries: list[tuple[str, Bases, Tones, int]], norm_words: int | None = None):
        """norm_words：只用前 N 筆計算總量（之後追加的新詞不改變其他詞的成本）。"""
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
        for lst in self.by_bases.values():  # 依頻率由高到低（成本由低到高）：引擎取前幾名就可以停
            lst.sort(key=lambda e: -e.freq)
        self.by_bases = dict(self.by_bases)
        self.readings = dict(self.readings)
        self.word_freq = word_freq
        self.max_word_len = max((len(b) for b in self.by_bases), default=0)
        self.by_initials: dict[tuple[str, ...], list[tuple[str, Bases, int]]] = {
            k: sorted(v.values(), key=lambda e: -e[2])[:MAX_ABBREV_PER_KEY] for k, v in by_initials.items()
        }
        # 平滑：頻率 0 的詞也給一點機率
        self.smoothing = 0.5
        if norm_words is not None:
            # 追加的新詞不能墊高總量：否則每個詞都變貴，等於多一份「段數懲罰」，偏向少切
            base: dict[str, int] = {}
            for word, _, _, freq in entries[:norm_words]:
                base[word] = max(freq, base.get(word, 0))
            self.log_total = math.log(sum(base.values()) + self.smoothing * len(base))
        else:
            self.log_total = math.log(sum(word_freq.values()) + self.smoothing * len(word_freq))

    def cost(self, freq: int) -> float:
        """unigram 成本 = -log P(word)。"""
        return self.log_total - math.log(freq + self.smoothing)

    @classmethod
    def load(
        cls, path: str | Path = DEFAULT_TSI, char_freq: str | Path | None = DEFAULT_CHAR_FREQ,
        char_weight: float = CHAR_FREQ_WEIGHT,
        wiki_words: str | Path | None = DEFAULT_WIKI_WORDS,
        wiki_min_count: int = 0,
        wiki_scale: float = WIKI_WORD_SCALE,
    ) -> Dictionary:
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
        n_base = len(entries)
        if wiki_words is not None and Path(wiki_words).exists():
            entries.extend(_load_wiki_words(wiki_words, {e[0] for e in entries}, wiki_min_count, wiki_scale))
        if char_freq is not None and Path(char_freq).exists() and char_weight > 0:
            entries = _reweight_chars(entries, _load_char_freq(char_freq), char_weight)
        return cls(entries, norm_words=n_base)


def _load_wiki_words(
    path: str | Path, known: set[str], min_count: int, scale: float = 1.0
) -> list[tuple[str, Bases, Tones, int]]:
    """新詞表：詞、讀音（空白分隔）、頻率、維基次數…；詞庫已有的詞略過。"""
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            continue
        parts = line.split("	")
        word, reading, freq = parts[0], parts[1], max(1, round(int(parts[2]) * scale))
        if word in known or (min_count and int(parts[3]) < min_count):
            continue
        syls = [parse_syllable(r) for r in reading.split(" ")]
        if len(syls) != len(word) or any(x is None for x in syls):
            continue
        out.append((word, tuple(x[0] for x in syls), tuple(x[1] for x in syls), freq))  # type: ignore[index]
    return out


def _load_char_freq(path: str | Path) -> dict[str, float]:
    out = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or "	" not in line:
            continue
        ch, f = line.split("	")
        out[ch] = float(f)
    return out


def _reweight_chars(
    entries: list[tuple[str, Bases, Tones, int]], char_freq: dict[str, float], weight: float
) -> list[tuple[str, Bases, Tones, int]]:
    """同音同調的單字之間重新分配頻率：總量維持 libchewing 的，比例混合外部頻率。

    libchewing 的單字頻率是人工排序值，常常整組相同；外部頻率打破並列並修正排序。
    總量不變，所以單字與詞之間的相對成本（影響斷詞）不受影響。
    """
    groups: dict[tuple[Bases, Tones], list[int]] = defaultdict(list)
    for i, (word, bases, tones, _) in enumerate(entries):
        if len(word) == 1:
            groups[(bases, tones)].append(i)
    out = list(entries)
    for idx in groups.values():
        if len(idx) < 2:
            continue
        cw = [entries[i][3] for i in idx]
        ext = [char_freq.get(entries[i][0], 0.0) for i in idx]
        total_cw, total_ext = sum(cw), sum(ext)
        if total_cw <= 0 or total_ext <= 0:
            continue
        for i, c, e in zip(idx, cw, ext):
            share = weight * e / total_ext + (1 - weight) * c / total_cw
            word, bases, tones, _ = entries[i]
            out[i] = (word, bases, tones, round(total_cw * share))
    return out
