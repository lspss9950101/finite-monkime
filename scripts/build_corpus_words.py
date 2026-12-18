"""Candidate words grown from everyday text, a weak prior for the dictionary (data/chinese/corpus_words.tsv).

Usage: uv run python scripts/build_corpus_words.py [--rounds 6]

Text: forum posts (user_data/corpus/bahamut/threads) of authors that are neither the evaluation's (manifest.json) nor the ones the
scale is fitted on (train_users/, build_bahamut_corpus.py --train), so both stay fair. Repeated lines count once.
--ly adds spoken text from the Legislative Yuan Gazette (user_data/corpus/ly/train_users: speakers other than its evaluation users,
scripts/build_ly_corpus.py), up to that many characters spread over the speakers.

Each run of Han characters is cut with the dictionary (sentence_to_words: readings with tones). A bigram model over the units:
    Pu(c) = (n(c) + alpha P0(c)) / (N + alpha),   P0 = exp(-prior_cost): composing the unit from dictionary words
    P(c | a) = (n(a, c) + beta Pu(c)) / (n(a) + beta)
alpha and beta are fitted on held-out sentences. A neighbouring pair a + b becomes one unit when the corpus is likelier with it
(leave-one-out log likelihood: each token predicted by the counts without itself, so a new unit pays for itself) and the prior odds
of a pair being a word (LearnConfig.grow_prior); cut again with the new units and repeat. Up to MAX_GROWN characters from
dictionary words, MAX_PHRASE when a part is grown already (learning.py).

This also grows collocations (的時候: a unit carries the context a bigram lacks). That is fine for a weak prior: the user's own
typing (UserModel uni / bi) decides what is used; the dictionary scales these down (CORPUS_WORD_SCALE, fitted by simulation).

Output: word, reading (space separated, with tones), frequency (libchewing scale: median dictionary frequency of dictionary words
with about the same count), count, log odds (its prior in learning.py: UserModel.candidates), its first unit (the other is the rest). Words in data/chinese/excluded_words.txt are left out. Only words and counts, no posts.
"""

from __future__ import annotations

import argparse
import bisect
import itertools
import json
import math
import random
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]

from monkime import Dictionary, Engine, EnglishLexicon  # noqa: E402
from monkime.bopomofo import format_syllable  # noqa: E402
from monkime.learning import MAX_GROWN, MAX_PHRASE, LearnConfig  # noqa: E402
from monkime.reverse import ReverseLookupError, sentence_to_words  # noqa: E402

CORPUS = ROOT / "user_data" / "corpus" / "bahamut"
LY = ROOT / "user_data" / "corpus" / "ly"
OUT = ROOT / "data" / "chinese" / "corpus_words.tsv"
EXCLUDED = ROOT / "data" / "chinese" / "excluded_words.txt"
HAN = re.compile(r"[\u4e00-\u9fff]+")
MAX_READINGS = 4  # tone variants written for one word (a computation cap)
S, E = ("<s>", ()), ("</s>", ())


def ly_lines(limit: int) -> list[str]:
    """Up to limit characters of the gazette's non-evaluation speakers (-1: all), the same share of each speaker's pieces."""
    if not limit:
        return []
    per = [[ln.split("\t", 2)[2] for ln in f.read_text(encoding="utf-8").splitlines()]
           for f in sorted((LY / "train_users").glob("*.tsv"))]
    total = sum(len(x) for p in per for x in p)
    share = 1.0 if limit < 0 else min(1.0, limit / max(total, 1))
    rng = random.Random(0)
    return [x for p in per for x in p if share >= 1.0 or rng.random() < share]


def load_runs(d: Dictionary, ly: int = 0) -> list[list[tuple[str, tuple, tuple]]]:
    """Runs of Han characters cut into (word, bases, tones)."""
    skip = {x["user"] for x in json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))["sim"]}
    skip |= {p.stem for p in (CORPUS / "train_users").glob("*.tsv")}
    seen: set[str] = set()
    runs = []
    texts = []
    for f in sorted((CORPUS / "threads").glob("*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r.get("user") not in skip:
                texts += r["text"].splitlines()
    texts += ly_lines(ly)
    for text in texts:
        text = text.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        for run in HAN.findall(text):
            try:
                ws = sentence_to_words(run, d)
            except ReverseLookupError:
                continue
            runs.append([(w, tuple(b for b, _ in rd), tuple(t for _, t in rd)) for w, rd in ws])
    return runs


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rounds", type=int, default=6)
    ap.add_argument("--min-k", type=int, default=2, help="pairs seen fewer times are not looked at (a computation cap)")
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--ly", type=int, default=0, help="characters of gazette text to add (-1: all of it)")
    args = ap.parse_args()

    d = Dictionary.load(corpus_words=None)
    e = Engine(d, EnglishLexicon.load())
    pi = LearnConfig().grow_prior
    excluded = set(EXCLUDED.read_text(encoding="utf-8").split())
    runs = load_runs(d, args.ly)
    # (word, bases) -> its tones: every reading with these sounds as frequent as the most frequent (覺得 is ㄉㄜˊ and ㄉㄜ˙ alike)
    tones: dict[tuple, list[tuple]] = {}
    sents = []
    for r in runs:
        for w, b, _ in r:
            if (w, b) not in tones:
                rs = [(t, f) for bb, t, f in d.readings[w] if bb == b]
                top = max(f for _, f in rs)
                tones[(w, b)] = list(dict.fromkeys(t for t, f in rs if f == top))
        sents.append([(w, b) for w, b, _ in r])
    print(f"{len(sents)} runs, {sum(map(len, sents))} units", file=sys.stderr)

    p0cache: dict = {}

    def p0(u) -> float:
        if u in (S, E):
            return 1.0
        if u not in p0cache:
            p0cache[u] = math.exp(-e.prior_cost(u[0], u[1]))
        return p0cache[u]

    def counts(ss):
        uni, bi, ctx = Counter(), Counter(), Counter()
        for s in ss:
            t = [S, *s, E]
            for u in t[1:]:
                uni[u] += 1
            for a, b in zip(t, t[1:]):
                bi[(a, b)] += 1
                ctx[a] += 1
        return uni, bi, ctx

    # alpha, beta: held-out bigram log likelihood
    rng = random.Random(0)
    order = list(range(len(sents)))
    rng.shuffle(order)
    held = [sents[i] for i in order[: len(order) // 10]]
    uni, bi, ctx = counts([sents[i] for i in order[len(order) // 10 :]])
    n_all = sum(uni.values())

    def heldout(alpha: float, beta: float) -> float:
        ll = 0.0
        for s in held:
            t = [S, *s, E]
            for a, b in zip(t, t[1:]):
                ll += math.log((bi[(a, b)] + beta * (uni[b] + alpha * p0(b)) / (n_all + alpha)) / (ctx[a] + beta))
        return ll

    _, alpha, beta = max((heldout(a, b), a, b) for a in (1e2, 1e3, 1e4, 1e5, 1e6) for b in (1, 3, 10, 30, 100, 300, 1000))
    print(f"alpha {alpha:g}, beta {beta:g}", file=sys.stderr)

    grown: dict[str, tuple] = {}  # word -> (bases, tones, log odds)
    for rnd in range(args.rounds):
        uni, bi, ctx = counts(sents)
        n_all = sum(uni.values())
        log = math.log

        def pu(cnt: int, p: float) -> float:  # leave-one-out unigram
            return (cnt - 1 + alpha * p) / (n_all - 1 + alpha) if cnt > 0 else alpha * p / (n_all + alpha)

        def g(n: int, p: float) -> float:  # n tokens of one (context, word), each predicted by the other n - 1
            return n * log(n - 1 + beta * p) if n > 0 else 0.0

        def tot(n: int) -> float:  # a context followed n times
            return -n * log(n - 1 + beta) if n > 0 else 0.0

        left: dict = defaultdict(Counter)
        right: dict = defaultdict(Counter)
        for s in sents:
            t = [S, *s, E]
            for i in range(1, len(t) - 2):
                a, b = t[i], t[i + 1]
                cap = MAX_PHRASE if a[0] in grown or b[0] in grown else MAX_GROWN
                if len(a[0]) + len(b[0]) > cap or bi[(a, b)] < args.min_k:
                    continue
                left[(a, b)][t[i - 1]] += 1
                right[(a, b)][t[i + 2]] += 1
        merges = {}
        for (a, b), lx in left.items():
            w = (a[0] + b[0], a[1] + b[1])
            if w[0] in grown or any(x.word == w[0] for x in d.by_bases.get(w[1], ())):
                continue
            k = bi[(a, b)]
            pa, pb = pu(uni[a], p0(a)), pu(uni[b], p0(b))
            pa2 = pu(uni[a] - k, p0(a))
            pw = pu(k, p0(w))
            before = after = 0.0
            for x, m in lx.items():  # x -> a becomes x -> ab (and the rest of x -> a)
                before += g(bi[(x, a)], pa)
                after += g(bi[(x, a)] - m, pa2) + g(m, pw)
            before += g(k, pb) + tot(ctx[a])  # b after a; a as a context
            after += tot(ctx[a] - k)
            for y, m in right[(a, b)].items():  # b -> y becomes ab -> y (and the rest of b -> y)
                py = pu(uni[y], p0(y))
                before += g(bi[(b, y)], py)
                after += g(bi[(b, y)] - m, py) + g(m, py)
            before += tot(ctx[b])
            after += tot(ctx[b] - k) + tot(k)
            score = log(pi / (1 - pi)) + after - before
            if score > 0:
                merges[(a, b)] = score
        print(f"round {rnd}: {len(merges)} merges", file=sys.stderr)
        if not merges:
            break
        for (a, b), score in merges.items():
            both = [x + y for x, y in itertools.product(tones[a], tones[b])][:MAX_READINGS]
            grown[a[0] + b[0]] = (a[1] + b[1], both, score, a[0])
            tones[(a[0] + b[0], a[1] + b[1])] = both
        out = []
        for s in sents:
            s = list(s)
            while True:
                best = None
                for i in range(len(s) - 1):
                    v = merges.get((s[i], s[i + 1]))
                    if v is not None and (best is None or v > best[0]):
                        best = (v, i)
                if best is None:
                    break
                i = best[1]
                s[i : i + 2] = [(s[i][0] + s[i + 1][0], s[i][1] + s[i + 1][1])]
            out.append(s)
        sents = out

    # frequency: the final cut's counts, on libchewing's scale (median dictionary frequency of dictionary words with about the count)
    uni, _, _ = counts(sents)
    count = Counter()
    for (w, _), n in uni.items():
        count[w] += n
    bins: dict[int, list[int]] = defaultdict(list)
    for w, f in d.word_freq.items():
        if len(w) >= 2 and count.get(w, 0) > 0 and f > 0:
            bins[int(math.log2(count[w]))].append(f)
    table = [(k, statistics.median(v)) for k, v in sorted(bins.items()) if len(v) >= 20]
    ks = [k for k, _ in table]

    def to_freq(n: int) -> int:
        b = math.log2(max(n, 1))
        i = bisect.bisect_left(ks, b)
        if i <= 0:
            return int(table[0][1])
        if i >= len(table):
            return int(table[-1][1])
        (k0, f0), (k1, f1) = table[i - 1], table[i]
        t = (b - k0) / (k1 - k0)
        return int(round(math.exp(math.log(f0) * (1 - t) + math.log(f1) * t)))

    rows = []
    for w, (bases, tns, score, first) in grown.items():
        n = count.get(w, 0)
        if n <= 0 or w in excluded:
            continue
        for t in tns:
            rows.append((w, " ".join(format_syllable(b, x) for b, x in zip(bases, t)), to_freq(n), n, score, first))
    rows.sort(key=lambda r: -r[3])
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as f:
        f.write("# 由 scripts/build_corpus_words.py 從論壇文字長出（不含評測與擬合用的作者）；只有詞、讀音與次數\n")
        for w, r, fr, n, score, first in rows:
            f.write(f"{w}\t{r}\t{fr}\t{n}\t{score:.1f}\t{first}\n")
    print(f"{len(rows)} words -> {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
