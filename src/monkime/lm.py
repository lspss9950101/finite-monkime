"""通用語言模型：從維基統計的詞 bigram（scripts/build_bigram.py 產生 data/chinese/bigram.tsv）。

引擎的分段成本已經是 libchewing 的 unigram（-log P(w)），這裡只補「上下文」：
    加分 = weight * log( P(w | 前一詞) / P(w) )
P(w | 前一詞) 以 unigram 平滑：(c(p, w) + beta * P(w)) / (c(p) + beta)。
- 前一詞後面常接 w -> 加分；比平常少見 -> 不扣分（floor = 0，見 LMConfig）
- 前一詞或 w 沒統計到（英文、使用者詞、罕用詞）-> 0，不影響
- 組字區開頭、標點或英文之後，前一詞視為段首 <s>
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
    # log 比值的下限。0 = 只加分不扣分：「沒見過的搭配」多半只是語料沒涵蓋到（維基是書面語），
    # 扣分在論壇語料上明顯變差
    floor: float = 0.0
    ceil: float = 8.0


class BigramLM:
    """core 有值時（Rust 版 monkime_core.Bigram，load 時讀檔）uni／bi 是空的，查詢都交給它。"""

    def __init__(self, uni: dict[str, int], bi: dict[str, dict[str, int]], total: int, config: LMConfig | None = None,
                 core=None):
        self.uni = uni
        self.bi = bi
        self.total = total
        self.config = config or LMConfig()
        self.core = core

    @classmethod
    def load(cls, path: str | Path = DEFAULT_BIGRAM, config: LMConfig | None = None, pure: bool = False) -> BigramLM | None:
        """pure：用 Python 版（比對 Rust 版用）。"""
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

    def log_ratio(self, prev: str | None, word: str) -> float:
        """log P(w|prev)/P(w)，沒有資料時 0。"""
        if self.core is not None:
            cfg = self.config
            return self.core.log_ratio(prev, word, cfg.beta, cfg.floor, cfg.ceil)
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
        return min(max(math.log(p_bi / p_w), cfg.floor), cfg.ceil)

    def adjust(self, prev: str | None, seg: Segment) -> float:
        if seg.kind not in ("zh", "abbrev"):
            return 0.0
        return -self.config.weight * self.log_ratio(prev, seg.text)

    def predict(self, prev: str | None, n: int = 10) -> list[tuple[str, int]]:
        """下一詞預測：前一詞之後最常接的詞。"""
        if self.core is not None:
            return self.core.predict(prev, n)
        nxt = self.bi.get(self.context(prev), {})
        return sorted(nxt.items(), key=lambda x: -x[1])[:n]
