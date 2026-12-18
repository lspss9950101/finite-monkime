"""Count unigrams and bigrams of words from the wiki sentences (the output of scripts/build_wiki_corpus.py).

Usage: uv run python scripts/build_bigram.py [--max-chars 200000000] [--min-count 3] [--jobs 10]

- Segmentation uses this project's dictionary (best unigram segmentation), so the definition of a "word" matches the engine
- Non-Chinese characters (punctuation, digits, English) act as breakpoints: bigrams are counted only for adjacent words within one run of Chinese, plus the run start <s>
- Keep only bigrams that occur at least min-count times (to control size)

Output data/chinese/bigram_wiki.tsv (CC-BY-SA 4.0: computed from Wikipedia, not in version control); scripts/mix_bigram.py adds
spoken text and writes the data/chinese/bigram.tsv the engine reads. Format of both:
    #total<TAB>total word count
    word<TAB><TAB>count          (unigram)
    previous word<TAB>word<TAB>count    (bigram; previous word <s> means the start of a run)
"""

from __future__ import annotations

import argparse
import math
import re
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from monkime.dictionary import Dictionary  # noqa: E402

SENTENCES = ROOT / "user_data" / "wiki" / "sentences.txt"
OUT = ROOT / "data" / "chinese" / "bigram_wiki.tsv"
_HAN_RUN = re.compile(r"[一-鿿]+")
BOS = "<s>"

_D: Dictionary | None = None
_COST: dict[str, float] = {}
_MAXLEN = 0


def _init() -> None:
    global _D, _COST, _MAXLEN
    _D = Dictionary.load()
    _COST = {w: _D.cost(f) for w, f in _D.word_freq.items()}
    _MAXLEN = min(_D.max_word_len, 8)


def segment(run: str) -> list[str]:
    """Best segmentation of a run of Chinese characters; characters not in the dictionary become single words on their own (high cost)."""
    n = len(run)
    best_cost = [math.inf] * (n + 1)
    back = [0] * (n + 1)
    best_cost[0] = 0.0
    cost = _COST
    for i in range(n):
        base = best_cost[i]
        if base == math.inf:
            continue
        # fallback for unknown characters
        c = base + 30.0
        if c < best_cost[i + 1]:
            best_cost[i + 1] = c
            back[i + 1] = i
        for j in range(i + 1, min(n, i + _MAXLEN) + 1):
            w = cost.get(run[i:j])
            if w is not None:
                c = base + w
                if c < best_cost[j]:
                    best_cost[j] = c
                    back[j] = i
    words = []
    pos = n
    while pos > 0:
        words.append(run[back[pos] : pos])
        pos = back[pos]
    words.reverse()
    return words


def count(lines: list[str]) -> tuple[Counter, Counter]:
    uni: Counter = Counter()
    bi: Counter = Counter()
    for line in lines:
        for run in _HAN_RUN.findall(line):
            prev = BOS
            for w in segment(run):
                uni[w] += 1
                bi[(prev, w)] += 1
                prev = w
    return uni, bi


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sentences", type=Path, default=SENTENCES)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--max-chars", type=int, default=200_000_000)
    ap.add_argument("--min-count", type=int, default=3)
    ap.add_argument("--jobs", type=int, default=10)
    ap.add_argument("--batch", type=int, default=20000)
    args = ap.parse_args()

    t0 = time.perf_counter()
    uni: Counter = Counter()
    bi: Counter = Counter()
    chars = 0
    with args.sentences.open(encoding="utf-8") as f, ProcessPoolExecutor(args.jobs, initializer=_init) as pool:
        futures = []
        batch: list[str] = []
        for line in f:
            batch.append(line)
            chars += len(line)
            if len(batch) >= args.batch:
                futures.append(pool.submit(count, batch))
                batch = []
            if chars >= args.max_chars:
                break
        if batch:
            futures.append(pool.submit(count, batch))
        for i, fut in enumerate(futures):
            u, b = fut.result()
            uni.update(u)
            bi.update(b)
            if i % 50 == 0:
                print(f"{i + 1}/{len(futures)} batches, {len(bi)} kinds of bigram, {time.perf_counter() - t0:.0f} s", flush=True)
            # memory control: drop bigrams seen only once partway through (most of them can never reach min-count later)
            if len(bi) > 40_000_000:
                bi = Counter({k: v for k, v in bi.items() if v > 1})

    total = sum(uni.values())
    kept = {k: v for k, v in bi.items() if v >= args.min_count}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8", newline="\n") as out:
        out.write(f"#total\t{total}\n")
        for w, c in uni.most_common():
            if c >= args.min_count:
                out.write(f"{w}\t\t{c}\n")
        for (p, w), c in sorted(kept.items(), key=lambda x: -x[1]):
            out.write(f"{p}\t{w}\t{c}\n")
    print(
        f"done: {chars / 1e6:.0f}M characters, {total} words, unigrams {sum(1 for c in uni.values() if c >= args.min_count)}, "
        f"bigrams {len(kept)} (>= {args.min_count} times), {time.perf_counter() - t0:.0f} s -> {args.out}"
    )


if __name__ == "__main__":
    main()
