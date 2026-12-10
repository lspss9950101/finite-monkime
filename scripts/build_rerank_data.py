"""產生候選重排（第 6 階段）的訓練資料：維基句子 -> 模擬打字 -> 引擎前 K 名候選。

用法：uv run python scripts/build_rerank_data.py [--examples 2000000] [--jobs 10]

每句維基依標點切成小段，每段當成一次組字；隨機選打法：
    完整聲調 60%、省略聲調 25%、完整聲調但 3% 音節打錯 15%
引擎（含打錯校正、有 bigram 時也用）取前 K 名候選。正解不在前 K 名時換掉最後一名（gold_in_topk = false），
讓訓練一定看得到正解。只有一個候選的段落跳過。

輸出 user_data/rerank/data-XXXX.jsonl（不進版控；維基內容 CC-BY-SA），每行：
    {"ctx": 前文（最多 32 字）, "cands": [候選...], "gold": 正解在 cands 的索引,
     "gold_in_topk": bool, "mode": "tone" | "toneless" | "noise"}
論壇（巴哈）資料不用在這裡：只用來評測。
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
from monkime.typo import Typist  # noqa: E402

SENTENCES = ROOT / "user_data" / "wiki" / "sentences.txt"
OUT_DIR = ROOT / "user_data" / "rerank"
CTX_CHARS = 32
_PIECE = re.compile(r"[一-鿿A-Za-z ]+")
_HAN = re.compile(r"[一-鿿]")

_W: tuple[Engine, Dictionary] | None = None


def _init() -> None:
    global _W
    d = Dictionary.load()
    _W = (Engine(d, EnglishLexicon.load(), lm=BigramLM.load()), d)


def pieces(sentence: str) -> list[tuple[int, str]]:
    """(起點, 片段)：依標點切開，留 2–30 字、至少 2 個漢字的片段。"""
    out = []
    for m in _PIECE.finditer(sentence):
        p = m.group().strip()
        if 2 <= len(p) <= 30 and len(_HAN.findall(p)) >= 2:
            out.append((m.start() + (len(m.group()) - len(m.group().lstrip())), p))
    return out


def work(args: tuple[list[str], int, int]) -> list[dict]:
    assert _W is not None
    engine, d = _W
    lines, k, seed = args
    rng = random.Random(seed)
    typist = Typist(0.03, seed=seed)
    out = []
    prev_line = ""
    for line in lines:
        line = line.rstrip("\n")
        for start, piece in pieces(line):
            r = rng.random()
            mode = "tone" if r < 0.6 else "toneless" if r < 0.85 else "noise"
            try:
                units = sentence_to_units(
                    piece, d, with_tones=mode != "toneless", typist=typist if mode == "noise" else None
                )
            except ReverseLookupError:
                continue
            keys = "".join(kk for _, kk in units)
            ctx = (prev_line + line[:start])[-CTX_CHARS:]
            cands = []
            for c in engine.convert(keys, n=k):
                if c.text not in cands:
                    cands.append(c.text)
            if len(cands) < 2:
                continue
            gold_text = piece
            norm = [c.replace(" ", "") for c in cands]
            if gold_text.replace(" ", "") in norm:
                gold, in_topk = norm.index(gold_text.replace(" ", "")), True
            else:
                cands[-1] = gold_text
                gold, in_topk = len(cands) - 1, False
            out.append({"ctx": ctx, "cands": cands, "gold": gold, "gold_in_topk": in_topk, "mode": mode})
        prev_line = line
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sentences", type=Path, default=SENTENCES)
    ap.add_argument("--out-dir", type=Path, default=OUT_DIR)
    ap.add_argument("--examples", type=int, default=2_000_000)
    ap.add_argument("--k", type=int, default=8)
    ap.add_argument("--jobs", type=int, default=10)
    ap.add_argument("--batch", type=int, default=2000, help="每批幾行句子（連續的，保留前文）")
    ap.add_argument("--shard", type=int, default=200_000, help="每個輸出檔幾筆")
    ap.add_argument("--skip-lines", type=int, default=0, help="跳過前 N 行（和別的資料集錯開）")
    ap.add_argument("--stride", type=int, default=5, help="每 stride 批只取 1 批，讓資料分散在整份維基")
    args = ap.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    n = shard_i = 0
    shard_f = None
    stats = {"tone": 0, "toneless": 0, "noise": 0, "in_topk": 0}

    def batches():
        with args.sentences.open(encoding="utf-8") as f:
            for _ in range(args.skip_lines):
                next(f, None)
            i = 0
            while True:
                lines = [ln for _, ln in zip(range(args.batch), f)]
                if not lines:
                    return
                if i % args.stride == 0:
                    yield (lines, args.k, i)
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
            print(f"{n} 筆，{time.perf_counter() - t0:.0f} 秒", flush=True)
    if shard_f:
        shard_f.close()
    print(
        f"完成：{n} 筆（{shard_i} 檔）；完整聲調 {stats['tone']}、省略聲調 {stats['toneless']}、打錯 {stats['noise']}；"
        f"正解在前 K 名 {stats['in_topk'] / max(n, 1):.1%}；{time.perf_counter() - t0:.0f} 秒 -> {args.out_dir}"
    )


if __name__ == "__main__":
    main()
