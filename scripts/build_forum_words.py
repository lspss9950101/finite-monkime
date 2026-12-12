"""Everyday words and short phrases from forum posts (the dictionary and Wikipedia lack spoken and gaming language).

Usage: uv run python scripts/build_forum_words.py

Input: user_data/corpus/bahamut/threads (scripts/crawl_bahamut.py). The posts of the 60 evaluation users (manifest.json) are left out,
so the simulated-user evaluations stay valid. Only aggregated words and counts are written, no posts and no authors.

Output (in version control, so the installer can be built without the posts):
- data/chinese/forum_words.tsv: word, reading, frequency, count. Same conditions as build_new_words.py (count, cohesion, freedom),
  plus at least MIN_AUTHORS different authors
- data/chinese/phrases.tsv: what was typed, the rest, share, count. Short phrases of 2-4 words (4-8 characters) used by many authors whose both
  ends combine freely, stored once per point where the rest is predictable (share >= MIN_SHARE); used for completion (complete.py)

Repeated lines count once, the same sentence at most MAX_REPEATS times (signatures, recruiting templates).
"""

from __future__ import annotations

import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

import build_new_words as bnw  # noqa: E402

from monkime.dictionary import Dictionary  # noqa: E402
from monkime.reverse import ReverseLookupError, sentence_to_words  # noqa: E402

CORPUS = ROOT / "user_data" / "corpus" / "bahamut"
OUT_WORDS = ROOT / "data" / "chinese" / "forum_words.tsv"
OUT_PHRASES = ROOT / "data" / "chinese" / "phrases.tsv"
MIN_COUNT, MIN_AUTHORS = 8, 4
MIN_PMI, MIN_ENTROPY, MAX_NEIGHBOUR = 4.0, 1.3, 0.6
PHRASE_COUNT, PHRASE_AUTHORS, PHRASE_ENTROPY, PHRASE_NEIGHBOUR = 10, 6, 1.8, 0.4
MIN_SHARE = 0.4
MAX_REPEATS = 5  # the same sentence (a template) counts at most this many times


def read_runs() -> list[tuple[str, str]]:
    """(author, run of Chinese characters)."""
    manifest = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
    evaluation = {x["user"] for split in ("sim", "holdout") for x in manifest[split]}
    posts, lines, repeats, out = set(), set(), Counter(), []
    for f in sorted((CORPUS / "threads").glob("*.jsonl")):
        for raw in f.read_text(encoding="utf-8").splitlines():
            r = json.loads(raw)
            key = (r["bsn"], r["snA"], r["floor"])
            if key in posts or r["user"] in evaluation:
                continue
            posts.add(key)
            for line in r["text"].splitlines():
                line = line.strip()
                if len(line) >= 8:
                    if line in lines:
                        continue
                    lines.add(line)
                for run in bnw._HAN_RUN.findall(line):
                    repeats[run] += 1
                    if len(run) < 6 or repeats[run] <= MAX_REPEATS:
                        out.append((r["user"], run))
    return out


def find_words(runs: list[tuple[str, str]], d: Dictionary) -> list[tuple[str, str, int, int]]:
    texts = [t for _, t in runs]
    authors: dict[str, set[str]] = defaultdict(set)
    for user, x in runs:
        for n in (2, 3, 4):
            for i in range(len(x) - n + 1):
                who = authors[x[i : i + n]]
                if len(who) < MIN_AUTHORS:
                    who.add(user)
    c1, c2 = bnw.count_12(texts)
    bnw._init_freq2({k for k, v in c2.items() if v >= 5})
    grams = Counter(c2)
    grams.update(bnw.count_34(texts))
    total = sum(c1.values())

    def count(s: str) -> int:
        return c1[s] if len(s) == 1 else grams.get(s, 0)

    cands = set()
    for w, c in grams.items():
        if c < MIN_COUNT or w in d.word_freq or len(authors[w]) < MIN_AUTHORS:
            continue
        pmi = min(
            math.log(c * total / (count(w[:i]) * count(w[i:]))) if count(w[:i]) and count(w[i:]) else -99
            for i in range(1, len(w))
        )
        if pmi >= MIN_PMI:
            cands.add(w)
    bnw._init_cands(cands)
    left, right, lb, rb = bnw.count_neighbors(texts)
    to_freq, _ = bnw.calibration(d, grams, MIN_COUNT)
    rows = []
    for w in cands:
        hl, tl = bnw.entropy(left.get(w, Counter()), lb[w])
        hr, tr = bnw.entropy(right.get(w, Counter()), rb[w])
        reading = bnw.reading_of(w, d, 0.85)
        if min(hl, hr) >= MIN_ENTROPY and max(tl, tr) <= MAX_NEIGHBOUR and reading:
            rows.append((w, " ".join(reading), to_freq(grams[w]), grams[w]))
    return sorted(rows, key=lambda r: (-r[3], r[0]))


def find_phrases(runs: list[tuple[str, str]], d: Dictionary) -> list[tuple[str, str, float, int]]:
    count: Counter = Counter()  # any run of words
    authors: dict[str, set[str]] = defaultdict(set)
    left: dict[str, Counter] = defaultdict(Counter)
    right: dict[str, Counter] = defaultdict(Counter)
    cuts: dict[str, set[int]] = defaultdict(set)
    for k, (user, text) in enumerate(runs):
        try:
            words = [w for w, _ in sentence_to_words(text, d)]
        except ReverseLookupError:
            continue
        for i in range(len(words)):
            for n in range(1, 5):
                if i + n > len(words):
                    break
                t = "".join(words[i : i + n])
                if len(t) > 8:
                    break
                count[t] += 1
                if n == 1 or len(t) < 4:
                    continue
                authors[t].add(user)
                left[t][words[i - 1] if i else f"^{k}"] += 1
                right[t][words[i + n] if i + n < len(words) else f"${k}"] += 1
                cuts[t].update(sum(map(len, words[i : i + j])) for j in range(1, n))
    phrases = {}
    for t, ends in cuts.items():
        c = count[t]
        if c < PHRASE_COUNT or len(authors[t]) < PHRASE_AUTHORS or t in d.word_freq:
            continue
        if all(bnw.entropy(x, 0)[0] >= PHRASE_ENTROPY and max(x.values()) <= PHRASE_NEIGHBOUR * c for x in (left[t], right[t])):
            phrases[t] = ends
    rows = []
    for t, ends in phrases.items():
        for cut in ends:
            head, rest = t[:cut], t[cut:]
            if len(head) >= 2 and len(rest) >= 2 and count[t] >= MIN_SHARE * count[head]:
                rows.append((head, rest, round(count[t] / count[head], 2), count[t]))
    return sorted(rows, key=lambda r: (-r[3], r[0], r[1]))


def main() -> None:
    runs = read_runs()
    d = Dictionary.load(forum_words=None)
    words = find_words(runs, d)
    note = "# 由 scripts/build_forum_words.py 從論壇文字統計；只有詞與次數，沒有原文\n"
    OUT_WORDS.write_text(note + "".join(f"{w}\t{r}\t{f}\t{c}\n" for w, r, f, c in words), encoding="utf-8")
    phrases = find_phrases(runs, Dictionary.load(forum_words=OUT_WORDS))
    OUT_PHRASES.write_text(note + "".join(f"{h}\t{r}\t{s}\t{c}\n" for h, r, s, c in phrases), encoding="utf-8")
    print(f"{len(runs)} runs; {len(words)} words; {len(phrases)} completions")
    print("、".join(f"{h}｜{r}" for h, r, _, _ in phrases[:80]))


if __name__ == "__main__":
    main()
