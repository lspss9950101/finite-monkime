"""New word discovery: find 2–4 character strings that are not in the dictionary but look like words in the Wikipedia sentences, and add them to the dictionary.

Usage: uv run python scripts/build_new_words.py [--max-chars 100000000] [--jobs 10]

Conditions (all three must pass):
- count: occurs >= min-count times
- cohesion: the minimum over every cut point of the mutual information log( P(w) / (P(left) P(right)) ) is >= min-pmi
  (e.g. "的一" is two common characters that happen to meet; cutting them apart is also common, so their mutual information is low)
- freedom: the entropy of the left and right neighbor characters is >= min-entropy, and a single neighbor's share is <= max-neighbor-share
  (e.g. "按部就" almost only goes with "班" on the right, so the right side is not free: it is part of a longer word)
Pronunciation: for each character, take the readings in the dictionary whose share is high enough (>= dominant); when unsure about a polyphonic character, do not add it.
Frequency: using 2–4 character words that exist in both the dictionary and Wikipedia, build a mapping "Wikipedia count -> dictionary frequency" (median per count group), and convert the frequency of new words with it,
so new words are on par with existing words that are equally common, and are not overestimated.

Output data/chinese/wiki_words.tsv (CC-BY-SA: computed from Wikipedia, not in version control), one line each:
    word<TAB>reading (space separated)<TAB>frequency<TAB>Wikipedia count<TAB>cohesion<TAB>freedom
Count cache in user_data/wiki/ngram-<length>.pkl, so changing thresholds does not require recounting.
"""

from __future__ import annotations

import argparse
import bisect
import math
import pickle
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from monkime.bopomofo import format_syllable  # noqa: E402
from monkime.dictionary import Dictionary  # noqa: E402

SENTENCES = ROOT / "user_data" / "wiki" / "sentences.txt"
OUT = ROOT / "data" / "chinese" / "wiki_words.tsv"
_HAN_RUN = re.compile(r"[一-鿿]{2,}")
MAX_N = 4


def read_chunks(path: Path, max_chars: int, lines_per_chunk: int = 50000):
    chars = 0
    with path.open(encoding="utf-8") as f:
        while chars < max_chars:
            lines = [ln for _, ln in zip(range(lines_per_chunk), f)]
            if not lines:
                return
            chars += sum(len(ln) for ln in lines)
            yield [run for ln in lines for run in _HAN_RUN.findall(ln)]


def count_12(runs: list[str]) -> tuple[Counter, Counter]:
    c1: Counter = Counter()
    c2: Counter = Counter()
    for r in runs:
        c1.update(r)
        c2.update(r[i : i + 2] for i in range(len(r) - 1))
    return c1, c2


_FREQ2: set[str] = set()


def _init_freq2(freq2: set[str]) -> None:
    global _FREQ2
    _FREQ2 = freq2


def count_34(runs: list[str]) -> Counter:
    """Count only 3- and 4-character strings whose every 2-character substring is common enough (Apriori pruning)."""
    c: Counter = Counter()
    f2 = _FREQ2
    for r in runs:
        ok = [r[i : i + 2] in f2 for i in range(len(r) - 1)]
        for i in range(len(r) - 2):
            if ok[i] and ok[i + 1]:
                c[r[i : i + 3]] += 1
                if i + 3 < len(r) and ok[i + 2]:
                    c[r[i : i + 4]] += 1
    return c


_CANDS: set[str] = set()


def _init_cands(cands: set[str]) -> None:
    global _CANDS
    _CANDS = cands


def count_neighbors(runs: list[str]) -> tuple[dict, dict, Counter, Counter]:
    """Left and right neighbor character counts of a candidate string; at the start or end of a run of Chinese it counts as a boundary (each time as a different neighbor)."""
    left: dict[str, Counter] = defaultdict(Counter)
    right: dict[str, Counter] = defaultdict(Counter)
    lb: Counter = Counter()
    rb: Counter = Counter()
    cands = _CANDS
    for r in runs:
        n = len(r)
        for i in range(n - 1):
            for k in range(2, MAX_N + 1):
                if i + k > n:
                    break
                w = r[i : i + k]
                if w in cands:
                    if i > 0:
                        left[w][r[i - 1]] += 1
                    else:
                        lb[w] += 1
                    if i + k < n:
                        right[w][r[i + k]] += 1
                    else:
                        rb[w] += 1
    return dict(left), dict(right), lb, rb


def entropy(counter: Counter, boundary: int) -> tuple[float, float]:
    """(entropy, maximum single-neighbor share); each boundary counts as a different neighbor."""
    total = sum(counter.values()) + boundary
    if total == 0:
        return 0.0, 1.0
    h = -sum(c / total * math.log(c / total) for c in counter.values())
    if boundary:
        h += boundary * (1 / total) * math.log(total)
    top = max(counter.values(), default=0) / total
    return h, top


def gather_counts(args) -> tuple[Counter, Counter, int]:
    cache = ROOT / "user_data" / "wiki" / f"ngram-{args.max_chars // 1_000_000}M.pkl"
    if cache.exists():
        with cache.open("rb") as f:
            return pickle.load(f)
    t0 = time.perf_counter()
    c1: Counter = Counter()
    c2: Counter = Counter()
    with ProcessPoolExecutor(args.jobs) as pool:
        for a, b in pool.map(count_12, read_chunks(args.sentences, args.max_chars)):
            c1.update(a)
            c2.update(b)
    freq2 = {k for k, v in c2.items() if v >= args.min_count}
    print(f"round 1: {sum(c1.values())} characters, {len(c2)} kinds of 2-character strings (>= {args.min_count} times: {len(freq2)}), "
          f"{time.perf_counter() - t0:.0f} s", flush=True)
    c34: Counter = Counter()
    with ProcessPoolExecutor(args.jobs, initializer=_init_freq2, initargs=(freq2,)) as pool:
        for c in pool.map(count_34, read_chunks(args.sentences, args.max_chars)):
            c34.update(c)
    grams = Counter({k: v for k, v in c2.items() if v >= 3})
    grams.update({k: v for k, v in c34.items() if v >= 3})
    print(f"round 2: {len(c34)} kinds of 3–4 character strings, {time.perf_counter() - t0:.0f} s", flush=True)
    result = (c1, grams, sum(c1.values()))
    with cache.open("wb") as f:
        pickle.dump(result, f)
    return result


def calibration(d: Dictionary, grams: Counter, min_count: int):
    """Dictionary words of 2–4 characters: Wikipedia count (log2 groups) -> median dictionary frequency."""
    bins: dict[int, list[int]] = defaultdict(list)
    for w, f in d.word_freq.items():
        if 2 <= len(w) <= MAX_N and grams.get(w, 0) >= min_count and f > 0:
            bins[int(math.log2(grams[w]))].append(f)
    keys = sorted(k for k in bins if len(bins[k]) >= 20)
    table = [(k, statistics.median(bins[k])) for k in keys]

    def to_freq(count: int) -> int:
        b = math.log2(count)
        ks = [k for k, _ in table]
        i = bisect.bisect_left(ks, b)
        if i <= 0:
            return int(table[0][1])
        if i >= len(table):
            return int(table[-1][1])
        (k0, f0), (k1, f1) = table[i - 1], table[i]
        t = (b - k0) / (k1 - k0)
        return int(round(math.exp(math.log(f0) * (1 - t) + math.log(f1) * t)))

    return to_freq, table


def reading_of(word: str, d: Dictionary, dominant: float) -> tuple[str, ...] | None:
    out = []
    for ch in word:
        rs = [r for r in d.readings.get(ch, []) if len(r[0]) == 1]
        total = sum(r[2] for r in rs)
        if not rs or total <= 0:
            return None
        bases, tones, f = rs[0]  # already sorted by frequency
        if f / total < dominant:
            return None
        out.append(format_syllable(bases[0], tones[0]))
    return tuple(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sentences", type=Path, default=SENTENCES)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--max-chars", type=int, default=100_000_000)
    ap.add_argument("--jobs", type=int, default=10)
    ap.add_argument("--min-count", type=int, default=30)
    ap.add_argument("--min-pmi", type=float, default=4.0)
    ap.add_argument("--min-entropy", type=float, default=1.5)
    ap.add_argument("--max-neighbor-share", type=float, default=0.6)
    ap.add_argument("--dominant", type=float, default=0.85, help="share threshold for a character's dominant reading (polyphonic characters)")
    ap.add_argument("--show", type=int, default=0, help="print the first N new words (by count)")
    args = ap.parse_args()

    t0 = time.perf_counter()
    c1, grams, total = gather_counts(args)
    d = Dictionary.load(char_freq=None)

    def count(s: str) -> int:
        return c1[s] if len(s) == 1 else grams.get(s, 0)

    stage = Counter()
    cands: dict[str, float] = {}
    for w, c in grams.items():
        if c < args.min_count or w in d.word_freq:
            continue
        stage["count"] += 1
        pmi = min(
            math.log(c * total / (count(w[:i]) * count(w[i:]))) if count(w[:i]) and count(w[i:]) else -99
            for i in range(1, len(w))
        )
        if pmi < args.min_pmi:
            continue
        stage["cohesion"] += 1
        cands[w] = pmi

    with ProcessPoolExecutor(args.jobs, initializer=_init_cands, initargs=(set(cands),)) as pool:
        left: dict[str, Counter] = defaultdict(Counter)
        right: dict[str, Counter] = defaultdict(Counter)
        lb: Counter = Counter()
        rb: Counter = Counter()
        for lft, rgt, a, b in pool.map(count_neighbors, read_chunks(args.sentences, args.max_chars)):
            for w, cc in lft.items():
                left[w].update(cc)
            for w, cc in rgt.items():
                right[w].update(cc)
            lb.update(a)
            rb.update(b)

    to_freq, table = calibration(d, grams, args.min_count)
    rows = []
    for w, pmi in cands.items():
        hl, tl = entropy(left.get(w, Counter()), lb[w])
        hr, tr = entropy(right.get(w, Counter()), rb[w])
        if min(hl, hr) < args.min_entropy or max(tl, tr) > args.max_neighbor_share:
            continue
        stage["freedom"] += 1
        reading = reading_of(w, d, args.dominant)
        if reading is None:
            stage["polyphonic skipped"] += 1
            continue
        stage["accepted"] += 1
        rows.append((w, reading, to_freq(grams[w]), grams[w], pmi, min(hl, hr)))

    rows.sort(key=lambda r: -r[3])
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8", newline="\n") as f:
        f.write(f"# 由 scripts/build_new_words.py 從維基統計（{total / 1e6:.0f}M 字）；CC-BY-SA 4.0\n")
        for w, reading, freq, c, pmi, h in rows:
            f.write(f"{w}\t{' '.join(reading)}\t{freq}\t{c}\t{pmi:.2f}\t{h:.2f}\n")
    print(f"frequency mapping (log2 Wikipedia count -> median dictionary frequency): {[(k, int(v)) for k, v in table]}")
    print(f"filter: {dict(stage)}; {time.perf_counter() - t0:.0f} s -> {args.out}")
    for w, reading, freq, c, pmi, h in rows[: args.show]:
        print(f"  {w}\t{' '.join(reading)}\tfrequency {freq}\tcount {c}\tcohesion {pmi:.1f}\tfreedom {h:.1f}")


if __name__ == "__main__":
    main()
