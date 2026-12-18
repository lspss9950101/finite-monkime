"""Word pairs for the Chinese completion's prior: what is typed on after a word (completion.py, Lexicon.from_dictionary).

Usage: uv run python scripts/build_zh_pairs.py

The completion learns, at each start, what the user typed on from there: whole segments up to MAX_RUN syllables (林鄭 + 月娥).
Its prior for that comes from Wikipedia: how often word 1 was followed by word 2 (the bigram rows of data/chinese/bigram_wiki.tsv,
scripts/build_bigram.py, segmented with this dictionary as the input method segments). Kept:
- both words Chinese (not the start of a run <s>), MAX_RUN characters together at most
- seen at least MIN_PAIR times. A computation cap: the pairs are loaded with the engine. Below it a pair's share under its
  first word is a small fraction of one of the user's own sightings in the prior (K), so it would change little.

Output data/chinese/pairs.tsv (CC-BY-SA 4.0: computed from Wikipedia, not in version control): word 1, word 2, count.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from monkime.completion import DEFAULT_PAIRS, MAX_RUN  # noqa: E402

WIKI = ROOT / "data" / "chinese" / "bigram_wiki.tsv"  # without the gazette: the completion's parameters are fitted on these pairs
MIN_PAIR = 100
_HAN = re.compile(r"^[一-鿿]+$")


def main() -> None:
    kept = 0
    with WIKI.open(encoding="utf-8") as f, DEFAULT_PAIRS.open("w", encoding="utf-8", newline="\n") as out:
        out.write(f"# scripts/build_zh_pairs.py from {WIKI.name}: pairs seen >= {MIN_PAIR} times, <= {MAX_RUN} characters\n")
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) != 3 or not parts[1]:
                continue
            a, b, c = parts
            if int(c) < MIN_PAIR or len(a) + len(b) > MAX_RUN or not _HAN.match(a) or not _HAN.match(b):
                continue
            out.write(f"{a}\t{b}\t{c}\n")
            kept += 1
    print(f"wrote {DEFAULT_PAIRS.relative_to(ROOT)}: {kept} pairs")


if __name__ == "__main__":
    main()
