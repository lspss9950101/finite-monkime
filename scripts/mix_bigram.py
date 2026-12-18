"""Mix spoken text (Legislative Yuan Gazette) into the Wikipedia word bigrams, the share fitted on text the evaluation does not use.

Usage: uv run --extra rerank python scripts/mix_bigram.py fit [--jobs 6]
       uv run python scripts/mix_bigram.py write            (-> data/chinese/bigram.tsv, what the engine reads)

counts = wiki (data/chinese/bigram_wiki.tsv, scripts/build_bigram.py) + w * gazette (user_data/corpus/ly/train_users: early meetings,
no evaluation speakers; scripts/build_ly_corpus.py). One speaker in ten is left out of the counts when fitting (a check on speech).

Fitted: what conversion needs, the right word among those that sound the same (sounds and tones) after the word before it, as the engine scores it:
    P(v | prev, sound) ~ exp(-general cost(v) + weight * clamp(log P(v | prev) / P(v), floor, ceil))       (lm.BigramLM)
by the log likelihood of every word of the forum's fitting users (train_users/, not the evaluation's). Scaling counts also
scales their confidence against beta, so beta (and weight, floor) are fitted along with w.
"""

from __future__ import annotations

import argparse
import itertools
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

import build_bigram as B  # noqa: E402

FORUM = ROOT / "user_data" / "corpus" / "bahamut" / "train_users"
LY = ROOT / "user_data" / "corpus" / "ly" / "train_users"
CEIL = 8.0
W = 3.0  # fitted (flat from 1 to 30); beta 200, weight 0.5, floor 0 kept: a penalty (floor -3) is likelier here but converts worse
MIN_LY = 2


def pieces(files) -> list[str]:
    return [ln.split("\t", 2)[2] for f in files for ln in f.read_text(encoding="utf-8").splitlines()]


def ly_counts(files, jobs: int) -> tuple[Counter, Counter]:
    text = pieces(files)
    uni, bi = Counter(), Counter()
    with ProcessPoolExecutor(jobs, initializer=B._init) as pool:
        for u, b in pool.map(B.count, [text[i : i + 20000] for i in range(0, len(text), 20000)]):
            uni.update(u)
            bi.update(b)
    return uni, Counter({k: c for k, c in bi.items() if c >= MIN_LY})


def read_wiki():
    with B.OUT.open(encoding="utf-8") as f:
        for line in f:
            p = line.rstrip("\n").split("\t")
            yield ("#total", "", int(p[1])) if p[0] == "#total" else (p[0], p[1], int(p[2]))


def bos(bi) -> int:
    return sum(c for (p, _), c in bi.items() if p == B.BOS)


def queries(texts: list[str], d, by_sound) -> list[tuple[str, list[tuple[str, float]]]]:
    """(previous word, [(word, general cost)], the right one first) for every word with homophones."""
    out = []
    for t in texts:
        for run in B._HAN_RUN.findall(t):
            prev = B.BOS
            for w in B.segment(run):
                rs = d.readings.get(w)
                if rs:
                    b, tn, f = max(rs, key=lambda r: r[2])
                    others = [(v, d.cost(g)) for v, g in by_sound[(b, tn)].items() if v != w]
                    if others:
                        out.append((prev, [(w, d.cost(f)), *others]))
                prev = w
    return out


def fit(args) -> None:
    import numpy as np

    files = sorted(LY.glob("*.tsv"))
    held = files[::10]
    lu, lb = ly_counts([f for f in files if f not in set(held)], args.jobs)
    ltot = sum(lu.values())
    lu[B.BOS] = bos(lb)
    B._init()
    d = B._D
    by_sound: dict = defaultdict(dict)
    for w, rs in d.readings.items():
        for b, tn, f in rs:
            by_sound[(b, tn)][w] = max(f, by_sound[(b, tn)].get(w, 0))
    sets = {"forum": queries(pieces(sorted(FORUM.glob("*.tsv"))), d, by_sound),
            "gazette held out": queries(pieces(held)[:40000], d, by_sound)}
    need = {(p, v) for q in sets.values() for p, vs in q for v, _ in vs}
    words = {x for k in need for x in k}
    wu, wb, wtot, wbos = {}, {}, 0, 0
    for a, b, c in read_wiki():
        if a == "#total":
            wtot = c
        elif not b:
            if a in words:
                wu[a] = c
        else:
            wbos += c if a == B.BOS else 0
            if (a, b) in need:
                wb[(a, b)] = c
    wu[B.BOS] = wbos
    print(f"wiki {wtot} words, gazette {ltot} words; " + ", ".join(f"{k} {len(q)} choices" for k, q in sets.items()), flush=True)

    data = {}
    for k, q in sets.items():
        cols = np.array([(g, wu.get(v, 0), wu.get(p, 0), wb.get((p, v), 0), lu.get(v, 0), lu.get(p, 0), lb.get((p, v), 0))
                         for p, vs in q for v, g in vs], dtype=np.float64).T
        start = np.cumsum([0] + [len(vs) for _, vs in q[:-1]])
        zai = np.array([vs[0][0] if vs[0][0] in "在再" else "" for _, vs in q])
        data[k] = (cols, start, zai)

    def score(k, w, beta, weight, floor):
        (g, cv, cp, cpv, lv, lp, lpv), start, zai = data[k]
        cv, cp, cpv = cv + w * lv, cp + w * lp, cpv + w * lpv
        pv = np.maximum(cv, 1e-9) / (wtot + w * ltot)
        r = np.clip(np.log((cpv + beta * pv) / (cp + beta) / pv), floor, CEIL)
        s = -g + weight * np.where((cv > 0) & (cp > 0), r, 0.0)
        top = np.maximum.reduceat(s, start)
        z = np.log(np.add.reduceat(np.exp(s - np.repeat(top, np.diff(np.append(start, len(s))))), start)) + top
        hit = s[start] >= top - 1e-12
        return (s[start] - z).mean(), hit.mean(), hit[zai == "再"].mean(), hit[zai == "在"].mean()

    def show(tag, p):
        print(f"{tag}: w={p[0]:g} beta={p[1]:g} weight={p[2]:g} floor={p[3]:g}")
        for k in data:
            ll, acc, z, i = score(k, *p)
            print(f"    {k:17} ll {ll:.4f}  right {acc:.2%}  再 {z:.1%}  在 {i:.1%}", flush=True)

    ws = (0, 0.3, 1, 3, 10, 30, 100, 300)
    show("now", (0, 200, 0.5, 0))
    for w in ws[1:]:
        show("w only", (w, 200, 0.5, 0))
    grid = lambda ws: itertools.product(ws, (50, 200, 1000, 5000, 20000), (0.3, 0.5, 0.7, 1.0), (0, -1, -3))
    show("wiki only, rest fitted", max(grid((0,)), key=lambda p: score("forum", *p)[0]))
    show("all fitted", max(grid(ws), key=lambda p: score("forum", *p)[0]))


def write(args) -> None:
    lu, lb = ly_counts(sorted(LY.glob("*.tsv")), args.jobs)
    uni, bi = Counter(), Counter()
    total = 0
    for a, b, c in read_wiki():
        if a == "#total":
            total = c
        elif b:
            bi[(a, b)] = c
        else:
            uni[a] = c
    total += round(args.w * sum(lu.values()))
    for src, dst in ((lu, uni), (lb, bi)):
        for k, c in src.items():
            dst[k] += args.w * c
    with args.out.open("w", encoding="utf-8", newline="\n") as f:
        f.write(f"#total\t{total}\n")
        for w, c in uni.items():
            if round(c) >= 1:
                f.write(f"{w}\t\t{round(c)}\n")
        for (p, w), c in bi.items():
            if round(c) >= 1:
                f.write(f"{p}\t{w}\t{round(c)}\n")
    print(f"{len(uni)} words, {len(bi)} bigrams -> {args.out}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["fit", "write"])
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--w", type=float, default=W, help="write: what a gazette count is worth in Wikipedia counts")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "chinese" / "bigram.tsv")
    args = ap.parse_args()
    fit(args) if args.step == "fit" else write(args)


if __name__ == "__main__":
    main()
