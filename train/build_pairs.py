"""Minimal pairs for the reranker: a piece of text as written, and the same with one character swapped for one that sounds the same.

Usage: uv run python build_pairs.py [--zai 70000] [--other 30000]

In the candidate sets of scripts/build_rerank_data.py such a choice (在/再) is rare and mixed with other differences; here it is the
only one. Text: the gazette's training turns (user_data/corpus/ly/sentences.txt: early meetings, no evaluation speakers) and
Wikipedia (not the validation lines). Pieces are cut at punctuation, like what is typed and sent; ctx is the text before it.
Validation: sentences_val.txt (other speakers). Output user_data/rerank_pairs/data-0000.jsonl (training), data-0001.jsonl (validation),
scored next by teacher_score.py --in-dir ... --out-dir user_data/rerank_pairs_teacher:
    {"ctx": ..., "cands": [as written, swapped], "gold": 0, "pair": "再在"}

--candidates: pairs of what is really confused instead -> user_data/rerank_cand_pairs/. The swapped one is a candidate of the engine
(scripts/build_rerank_data.py, user_data/rerank_rl2/) with the other of 在/再, where the characters next to it often change too
(在家 / 再加, 再交易 / 在教義). Such a candidate can be just as good as what was written: the teacher's preference is the target, not the text.
Only candidates within MARGIN of the engine's first are used (the others are never reranked), at most two of a set. "dc": how much
more the swapped one costs in the engine.
"""
from __future__ import annotations

import argparse
import json
import random
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "user_data" / "rerank_pairs"
LY = ROOT / "user_data" / "corpus" / "ly"
# (the first is the point; the others: same sound and tone, often wrong, both spellings standard)
OTHER = ("是事", "分份", "他它", "對隊", "做作", "以已", "道到", "位為", "像向", "個各", "又有", "其期", "嗎嘛", "的得", "的地")
PIECE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9 ]+")
CTX = 64


def spots(lines, swap):
    prev = ""
    for line in lines:
        line = line.strip()
        for m in PIECE.finditer(line):
            p = m.group().strip()
            if not 2 <= len(p) <= 30:
                continue
            for i, c in enumerate(p):
                for d in swap.get(c, ()):
                    yield c, d, (prev + line[: m.start()])[-CTX:], p, p[:i] + d + p[i + 1 :]
        prev = line


SETS = ROOT / "user_data" / "rerank_rl2"
MARGIN = 4.0  # rerank.Reranker.margin
VARIANTS = ("臺台", "裡裏", "著着")  # the same word either way: nothing to learn


def candidate_pairs(paths):
    for path in paths:
        with path.open(encoding="utf-8") as f:
            for line in f:
                if "在" not in line or "再" not in line:
                    continue
                r = json.loads(line)
                g = r["cands"][r["gold"]]
                cost = r["costs"]
                if cost[r["gold"]] is None or not r["gold_in_topk"]:
                    continue
                best, found = min(c for c in cost if c is not None), 0
                if cost[r["gold"]] > best + MARGIN:
                    continue
                for x, c in zip(r["cands"], cost):
                    if found == 2 or c is None or c > best + MARGIN or len(x) != len(g):
                        continue
                    diff = [(a, b) for a, b in zip(g, x) if a != b]
                    z = [a + b for a, b in diff if {a, b} == {"在", "再"}]
                    if not z or any({a, b} == set(v) for a, b in diff for v in VARIANTS):
                        continue
                    found += 1
                    yield {"ctx": r["ctx"][-CTX:], "cands": [g, x], "gold": 0, "pair": z[0], "dc": round(c - cost[r["gold"]], 3), "n": len(diff)}


def write_candidate_pairs(out: Path, rng: random.Random, most: int) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for name, dirs, cap in (("data-0000", ("ly", "wiki"), most), ("data-0001", ("val_ly", "val_wiki"), 1000)):
        rows, seen = defaultdict(list), set()
        for r in candidate_pairs(p for d in dirs for p in sorted((SETS / d).glob("data-*.jsonl"))):
            k = (r["ctx"], *r["cands"])
            if k not in seen:  # the same sentence typed with and without tones
                seen.add(k)
                rows[r["pair"]].append(r)
        kept = [r for v in rows.values() for r in rng.sample(v, min(cap, len(v)))]
        rng.shuffle(kept)
        with (out / f"{name}.jsonl").open("w", encoding="utf-8") as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in kept)
        print(name, {p: len(v) for p, v in rows.items()}, "kept", len(kept), "differing in more than 在/再:", sum(r["n"] > 1 for r in kept))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--zai", type=int, default=70000)
    ap.add_argument("--other", type=int, default=30000)
    ap.add_argument("--candidates", type=int, default=0, metavar="N", help="pairs from the engine's candidates, at most N of 在 and of 再")
    args = ap.parse_args()
    rng = random.Random(0)
    if args.candidates:
        write_candidate_pairs(ROOT / "user_data" / "rerank_cand_pairs", rng, args.candidates)
        return
    swap = defaultdict(list)
    for a, b in ("在再", *OTHER):
        swap[a].append(b)
        swap[b].append(a)

    def wiki():
        with (ROOT / "user_data" / "wiki" / "sentences.txt").open(encoding="utf-8") as f:
            for i, line in enumerate(f):
                if not 2_700_000 < i < 3_100_000 and (i % 400 < 8 or "再" in line):
                    yield line

    def pick(source, want):  # reservoir: want[(written, swapped)] of each kind
        got, seen = defaultdict(list), defaultdict(int)
        for c, d, ctx, a, b in source:
            k = (c, d)
            n = want(k)
            seen[k] += 1
            j = len(got[k]) if len(got[k]) < n else rng.randrange(seen[k])
            row = {"ctx": ctx, "cands": [a, b], "gold": 0, "pair": c + d}
            if len(got[k]) < n:
                got[k].append(row)
            elif j < n:
                got[k][j] = row
        return [r for v in got.values() for r in v]

    half = lambda n, z: lambda k: (args.zai // 4 if set(k) == set("在再") else args.other // (4 * len(OTHER))) // z if n else 0
    OUT.mkdir(parents=True, exist_ok=True)
    train = pick(spots((LY / "sentences.txt").open(encoding="utf-8"), swap), half(1, 1)) + pick(spots(wiki(), swap), half(1, 1))
    val = pick(spots((LY / "sentences_val.txt").open(encoding="utf-8"), swap), lambda k: 600 if set(k) == set("在再") else 60)
    for name, rows in (("data-0000", train), ("data-0001", val)):
        rng.shuffle(rows)
        with (OUT / f"{name}.jsonl").open("w", encoding="utf-8") as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        print(name, len(rows), {p: sum(r["pair"] == p for r in rows) for p in ("在再", "再在", "是事", "事是")})


if __name__ == "__main__":
    main()
