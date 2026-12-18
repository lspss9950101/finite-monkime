"""General language model: word bigrams from Wikipedia statistics (scripts/build_bigram.py produces data/chinese/bigram.tsv).

The engine's segment cost is already libchewing's unigram (-log P(w)); this module only adds the context:
    bonus = weight * log( P(w | previous word) / P(w) )
P(w | previous word) is smoothed with the unigram: (c(p, w) + beta * P(w)) / (c(p) + beta).
- A word that often follows the previous word -> bonus; rarer than usual -> no penalty (floor = 0, see LMConfig)
- If the previous word or w has no statistics (English, user words, rare words) -> 0, no effect
- At the start of the composition area, or after punctuation or English, the previous word is treated as the sentence start <s>

The engine's segment costs are already libchewing's unigram (-log P(w)); this only adds the "context":
    bonus = weight * log( P(w | previous word) / P(w) )
P(w | previous word) is smoothed with the unigram: (c(p, w) + beta * P(w)) / (c(p) + beta).
- when w often follows the previous word -> bonus; less common than usual -> no penalty (floor = 0, see LMConfig)
- the previous word or w is not counted (English, user words, rare words) -> 0, no effect
- at the start of the composition area, or after punctuation or English, the previous word is treated as the start of a run <s>
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .engine import Segment, _core

DEFAULT_BIGRAM = Path(__file__).resolve().parents[2] / "data" / "chinese" / "bigram.tsv"
BOS = "<s>"
_HAN = re.compile(r"^[一-鿿]+$")


@dataclass(slots=True)
class LMConfig:
    weight: float = 0.5
    beta: float = 200.0
    # Lower bound of the log ratio. 0 = bonus only, never a penalty: an unseen pairing is mostly just
    # not covered by the corpus (Wikipedia is written language); penalizing it clearly hurt on forum text
    floor: float = 0.0
    ceil: float = 8.0


class BigramLM:
    """When core has a value (the Rust monkime_core.Bigram, which reads the file at load time), uni and bi are empty and all queries go to it."""

    def __init__(self, uni: dict[str, int], bi: dict[str, dict[str, int]], total: int, config: LMConfig | None = None,
                 core=None):
        self.uni = uni
        self.bi = bi
        self.total = total
        self.config = config or LMConfig()
        self.core = core

    @classmethod
    def load(cls, path: str | Path = DEFAULT_BIGRAM, config: LMConfig | None = None, pure: bool = False) -> BigramLM | None:
        """pure: use the Python version (for comparing against the Rust version)."""
        path = Path(path)
        if not path.exists():
            return None
        if _core is not None and not pure:
            return cls({}, {}, 0, config, core=_core.Bigram.load(str(path)))
        uni: dict[str, int] = {}
        bi: dict[str, dict[str, int]] = defaultdict(dict)
        total = 0
        bos = 0
        with path.open(encoding="utf-8") as f:
            for line in f:
                parts = line.rstrip("\n").split("\t")
                if parts[0] == "#total":
                    total = int(parts[1])
                    continue
                a, b, c = parts
                if not b:
                    uni[a] = int(c)
                else:
                    bi[a][b] = int(c)
                    if a == BOS:
                        bos += int(c)
        uni[BOS] = bos
        return cls(uni, dict(bi), total, config)

    def context(self, prev: str | None) -> str:
        return prev if prev is not None and _HAN.match(prev) else BOS

    def log_ratio(self, prev: str | None, word: str, floor: float | None = None, ceil: float | None = None) -> float:
        """log P(w|prev)/P(w); 0 when there is no data. floor, ceil: instead of the configured ones."""
        floor = self.config.floor if floor is None else floor
        ceil = self.config.ceil if ceil is None else ceil
        if self.core is not None:
            cfg = self.config
            return self.core.log_ratio(prev, word, cfg.beta, floor, ceil)
        cw = self.uni.get(word)
        if not cw:
            return 0.0
        p = self.context(prev)
        cp = self.uni.get(p)
        if not cp:
            return 0.0
        cfg = self.config
        p_w = cw / self.total
        c_pw = self.bi.get(p, {}).get(word, 0)
        p_bi = (c_pw + cfg.beta * p_w) / (cp + cfg.beta)
        return min(max(math.log(p_bi / p_w), floor), ceil)

    def adjust(self, prev: str | None, seg: Segment) -> float:
        if seg.kind not in ("zh", "abbrev"):
            return 0.0
        return -self.config.weight * self.log_ratio(prev, seg.text)

    def predict(self, prev: str | None, n: int = 10) -> list[tuple[str, int]]:
        """Next-word prediction: the words most often seen after the previous word."""
        if self.core is not None:
            return self.core.predict(prev, n)
        nxt = self.bi.get(self.context(prev), {})
        return sorted(nxt.items(), key=lambda x: -x[1])[:n]
