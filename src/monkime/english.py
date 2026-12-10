"""英文詞表。

檔案格式：一行一詞，`詞<TAB>每十億字出現次數`；沒有頻率欄的詞用預設成本。# 開頭為註解。
- data/english/words.tsv：一般英文詞頻表（由 scripts/build_english.py 產生，可能不存在）
- data/english/seed.txt：中英混打常見詞（手動維護，無頻率）
"""

from __future__ import annotations

import math
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "english"
DEFAULT_FILES = (DATA_DIR / "words.tsv", DATA_DIR / "seed.txt")

PER_BILLION = 1e9


class EnglishLexicon:
    def __init__(self, words: dict[str, float | None], default_cost: float = 11.0):
        """words：小寫詞 -> 每十億字次數（None 表示未知頻率）。"""
        self.default_cost = default_cost
        self.costs: dict[str, float] = {}
        for w, f in words.items():
            self.costs[w] = default_cost if not f else math.log(PER_BILLION / f)

    def cost(self, word: str) -> float | None:
        """-log P(word)；不在詞表回傳 None。大小寫不分。"""
        return self.costs.get(word.lower())

    def __contains__(self, word: str) -> bool:
        return word.lower() in self.costs

    def __len__(self) -> int:
        return len(self.costs)

    @classmethod
    def load(cls, paths: tuple[Path, ...] | list[Path] = DEFAULT_FILES) -> EnglishLexicon:
        words: dict[str, float | None] = {}
        for path in paths:
            if not Path(path).exists():
                continue
            for line in Path(path).read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                w = parts[0].strip().lower()
                if not w.isascii() or not w.isalpha():
                    continue
                f = float(parts[1]) if len(parts) > 1 and parts[1].strip() else None
                # 同一詞出現在多個檔：有頻率的優先，取較高者
                old = words.get(w)
                if old is None or (f is not None and f > old):
                    words[w] = f
        return cls(words)
