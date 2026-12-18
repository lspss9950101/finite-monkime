"""Training data for candidate reranking (stage 6): Wikipedia sentences -> simulated typing -> the engine's top-K candidates.

Usage: uv run python scripts/build_rerank_data.py [--examples 2000000] [--jobs 10]

Each Wikipedia sentence is split at punctuation into short pieces, and each piece is one composition; the typing style is chosen at random:
    full tone 60%, tone omitted 25%, full tone but 3% of syllables mistyped 15%
    (--mix changes the shares; its fourth style leaves out each tone with probability 0.3, --noise the rate of mistyped syllables)
The engine (including typo correction, and bigram when it is present) takes the top K candidates. When the correct answer is not in the top K, the last candidate is replaced (gold_in_topk = false),
so training always sees the correct answer. Pieces with only one candidate are skipped.

Output user_data/rerank/data-XXXX.jsonl (not in version control; Wikipedia content is CC-BY-SA), one line each:
    {"ctx": preceding text (up to 32 characters), "cands": [candidates...], "gold": index of the correct answer in cands,
     "gold_in_topk": bool, "mode": "tone" | "toneless" | "noise" | "partial",
     "costs": the engine's cost of each candidate (null for a correct answer put in place of the last one)}
The engine costs are for fine-tuning the reranker against the ranking the input method really makes (train/rl_finetune.py).
The forum data (Bahamut) is not used here: it is only for evaluation.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from monkime import Dictionary, Engine, EnglishLexicon  # noqa: E402
from monkime.lm import BigramLM  # noqa: E402
from monkime.reverse import ReverseLookupError, sentence_to_units  # noqa: E402
from monkime.simulate import _is_toned  # noqa: E402
from monkime.typo import Typist  # noqa: E402

SENTENCES = ROOT / "user_data" / "wiki" / "sentences.txt"
OUT_DIR = ROOT / "user_data" / "rerank"
CTX_CHARS = 32
MODES = ("tone", "toneless", "noise", "partial")
_PIECE = re.compile(r"[一-鿿A-Za-z ]+")
_HAN = re.compile(r"[一-鿿]")

_W: tuple[Engine, Dictionary] | None = None


def _init() -> None:
    global _W
    d = Dictionary.load()
    _W = (Engine(d, EnglishLexicon.load(), lm=BigramLM.load()), d)


def pieces(sentence: str) -> list[tuple[int, str]]:
    """(start, piece): split at punctuation; keep pieces of 2–30 characters with at least 2 Chinese characters."""
    out = []
    for m in _PIECE.finditer(sentence):
        p = m.group().strip()
        if 2 <= len(p) <= 30 and len(_HAN.findall(p)) >= 2:
            out.append((m.start() + (len(m.group()) - len(m.group().lstrip())), p))
    return out


def work(args: tuple) -> list[dict]:
    assert _W is not None
    engine, d = _W
    lines, k, seed, need, mix, noise = args
    rng = random.Random(seed)
    typist = Typist(noise, seed=seed)
    out = []
    prev_line = ""
    for line in lines:
        line = line.rstrip("\n")
        for start, piece in pieces(line):
            if need and not any(ch in piece for ch in need):
                continue
            r = rng.random()
            mode = next((m for m, upto in zip(MODES, mix) if r < upto), "tone")
            try:
                units = sentence_to_units(
                    piece, d, with_tones=mode != "toneless", typist=typist if mode == "noise" else None
                )
            except ReverseLookupError:
                continue
            if mode == "partial":
                units = [(t, kk[:-1]) if _is_toned(t, kk) and rng.random() < 0.3 else (t, kk) for t, kk in units]
            keys = "".join(kk for _, kk in units)
            ctx = (prev_line + line[:start])[-CTX_CHARS:]
            cands, costs = [], []
            for c in engine.convert(keys, n=k):
                if c.text not in cands:
                    cands.append(c.text)
                    costs.append(round(c.cost, 3))
            if len(cands) < 2:
                continue
            gold_text = piece
            norm = [c.replace(" ", "") for c in cands]
            if gold_text.replace(" ", "") in norm:
                gold, in_topk = norm.index(gold_text.replace(" ", "")), True
            else:
                cands[-1] = gold_text
                costs[-1] = None
                gold, in_topk = len(cands) - 1, False
            out.append({"ctx": ctx, "cands": cands, "gold": gold, "gold_in_topk": in_topk, "mode": mode,
                        "costs": costs})
        prev_line = line
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sentences", type=Path, default=SENTENCES)
    ap.add_argument("--out-dir", type=Path, default=OUT_DIR)
    ap.add_argument("--examples", type=int, default=2_000_000)
    ap.add_argument("--k", type=int, default=8)
    ap.add_argument("--jobs", type=int, default=10)
    ap.add_argument("--batch", type=int, default=2000, help="lines of sentences per batch (consecutive, keeps the preceding text)")
    ap.add_argument("--shard", type=int, default=200_000, help="number of records per output file")
    ap.add_argument("--skip-lines", type=int, default=0, help="skip the first N lines (to keep apart from other datasets)")
    ap.add_argument("--stride", type=int, default=5, help="take 1 batch out of every stride batches, so the data spreads over the whole Wikipedia dump")
    ap.add_argument("--stop-line", type=int, default=0, help="stop before this line (0 = the end of the file)")
    ap.add_argument("--exclude", default="", help="skip the lines a-b (e.g. the validation shard's source lines)")
    ap.add_argument("--need", default="", help="keep only pieces containing one of these characters (e.g. 再, to have more of them)")
    ap.add_argument("--mix", default="60,25,15,0", help="percent of full tone, tone omitted, mistyped, some tones omitted")
    ap.add_argument("--noise", type=float, default=0.03, help="share of syllables mistyped in the mistyped style")
    args = ap.parse_args()
    share = [float(x) / 100 for x in args.mix.split(",")]
    if len(share) != 4 or abs(sum(share) - 1) > 1e-6:
        ap.error("--mix needs four percentages that add up to 100")
    mix = (share[0], sum(share[:2]), sum(share[:3]), 1.0)
    exclude = tuple(int(x) for x in args.exclude.split("-")) if args.exclude else None

    args.out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    n = shard_i = 0
    shard_f = None
    stats = {"tone": 0, "toneless": 0, "noise": 0, "partial": 0, "in_topk": 0}

    def batches():
        with args.sentences.open(encoding="utf-8") as f:
            for _ in range(args.skip_lines):
                next(f, None)
            i = 0
            line_no = args.skip_lines
            while True:
                lines = [ln for _, ln in zip(range(args.batch), f)]
                if not lines or (args.stop_line and line_no >= args.stop_line):
                    return
                lo, line_no = line_no, line_no + len(lines)
                if exclude and lo < exclude[1] and line_no > exclude[0]:
                    i += 1
                    continue
                if i % args.stride == 0:
                    yield (lines, args.k, i, args.need, mix, args.noise)
                i += 1

    with ProcessPoolExecutor(args.jobs, initializer=_init) as pool:
        for result in pool.map(work, batches(), chunksize=1):
            for ex in result:
                if shard_f is None or n % args.shard == 0:
                    if shard_f:
                        shard_f.close()
                    shard_f = (args.out_dir / f"data-{shard_i:04d}.jsonl").open("w", encoding="utf-8", newline="\n")
                    shard_i += 1
                shard_f.write(json.dumps(ex, ensure_ascii=False) + "\n")
                n += 1
                stats[ex["mode"]] += 1
                stats["in_topk"] += ex["gold_in_topk"]
                if n >= args.examples:
                    break
            if n >= args.examples:
                pool.shutdown(wait=False, cancel_futures=True)
                break
            print(f"{n} records, {time.perf_counter() - t0:.0f} s", flush=True)
    if shard_f:
        shard_f.close()
    print(
        f"done: {n} records ({shard_i} files); full tone {stats['tone']}, tone omitted {stats['toneless']}, mistyped {stats['noise']}, some tones omitted {stats['partial']}; "
        f"correct answer in top K {stats['in_topk'] / max(n, 1):.1%}; {time.perf_counter() - t0:.0f} s -> {args.out_dir}"
    )


if __name__ == "__main__":
    main()
