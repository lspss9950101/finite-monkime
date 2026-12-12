# /// script
# requires-python = ">=3.13"
# pinned version, so everyone generates the same word list
# ///
"""Generate data/english/words.tsv: common English words and their frequency (occurrences per billion words).

Usage: uv run scripts/build_english.py [--top 50000]

Data source: wordfreq (program: Apache-2.0; word frequency data: CC-BY-SA 4.0),
the generated words.tsv is distributed under CC-BY-SA 4.0, see data/english/README.md.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from wordfreq import top_n_list, word_frequency

OUT = Path(__file__).resolve().parents[1] / "data" / "english" / "words.tsv"
# single letters are mostly noise (part of abbreviations), keep only real one-letter words
SINGLE_LETTER_WORDS = {"a", "i"}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--top", type=int, default=50000)
    args = parser.parse_args()

    rows = []
    for w in top_n_list("en", args.top):
        if not (w.isascii() and w.isalpha()):
            continue
        if len(w) == 1 and w not in SINGLE_LETTER_WORDS:
            continue
        per_billion = word_frequency(w, "en") * 1e9
        if per_billion > 0:
            rows.append((w, per_billion))

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"# 英文詞頻：wordfreq top {args.top}（CC-BY-SA 4.0），每十億字出現次數\n")
        for w, n in rows:
            f.write(f"{w}\t{n:.0f}\n")
    print(f"wrote {OUT}: {len(rows)} words")


if __name__ == "__main__":
    main()
