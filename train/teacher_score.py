"""Teacher scoring: use a pretrained language model to compute each candidate's log probability given the preceding text.

Usage: uv run python teacher_score.py [--teacher Qwen/Qwen2.5-7B] [--batch 64]

Input ../user_data/rerank/data-*.jsonl; output ../user_data/rerank_teacher/data-*.jsonl (one extra field "t": [scores...]).
Can be interrupted and resumed: finished files are skipped.

Score = sum log P(candidate's tokens | prompt + preceding text). The preceding text and the candidate are tokenized separately and then joined,
so that all candidates of one case have exactly the same context tokens (only their relative scores are compared).
The 8 candidates of one record are packed into one sequence (context + candidate1 + candidate2 ...), and the context is computed only once: each candidate sees only the context and itself,
with position numbers restarting after the context. The result is the same as the one-by-one computation (within bf16 error), and about 3 times faster.
If a 16 GB GPU cannot fit 7B in bf16, add --8bit (needs bitsandbytes), or use Qwen/Qwen2.5-3B instead.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

ROOT = Path(__file__).resolve().parents[1]
IN_DIR = ROOT / "user_data" / "rerank"
OUT_DIR = ROOT / "user_data" / "rerank_teacher"
PROMPT = "以下是一段台灣繁體中文的文字：\n"


@torch.no_grad()
def score_rows(model, rows: list[tuple[list[int], list[list[int]]]], device: str, pad_id: int) -> list[list[float]]:
    """rows: (context ids, [candidate ids, ...]); returns the sum of log probabilities of each candidate for each record."""
    b_n = len(rows)
    t = max(len(p) + sum(len(c) for c in cs) for p, cs in rows)
    ids = torch.full((b_n, t), pad_id, dtype=torch.long)
    pos = torch.zeros((b_n, t), dtype=torch.long)
    allow = torch.zeros((b_n, t, t), dtype=torch.bool)
    # each candidate token: (record index, position that predicts it, target token, (record index, candidate index))
    pr, pp, tt, ck = [], [], [], []
    for b, (p, cs) in enumerate(rows):
        n_p = len(p)
        ids[b, :n_p] = torch.tensor(p)
        pos[b, :n_p] = torch.arange(n_p)
        allow[b, :n_p, :n_p] = torch.tril(torch.ones(n_p, n_p, dtype=torch.bool))
        o = n_p
        for k, c in enumerate(cs):
            n = len(c)
            ids[b, o : o + n] = torch.tensor(c)
            pos[b, o : o + n] = torch.arange(n_p, n_p + n)
            allow[b, o : o + n, :n_p] = True
            allow[b, o : o + n, o : o + n] = torch.tril(torch.ones(n, n, dtype=torch.bool))
            for j in range(n):
                pr.append(b)
                pp.append(n_p - 1 if j == 0 else o + j - 1)
                tt.append(c[j])
                ck.append((b, k))
            o += n
        for i in range(o, t):  # padding attends only to itself, to avoid a whole row being masked and producing NaN
            allow[b, i, i] = True
    mask = torch.zeros((b_n, 1, t, t), dtype=model.dtype)
    mask.masked_fill_(~allow.unsqueeze(1), torch.finfo(model.dtype).min)
    hidden = model.model(input_ids=ids.to(device), position_ids=pos.to(device),
                         attention_mask=mask.to(device)).last_hidden_state
    h = hidden[torch.tensor(pr, device=device), torch.tensor(pp, device=device)]
    logits = model.lm_head(h).float()  # compute vocabulary logits only at candidate positions
    tgt = torch.tensor(tt, device=device)
    lp = (logits.gather(-1, tgt.unsqueeze(-1)).squeeze(-1) - torch.logsumexp(logits, -1)).tolist()
    out = [[0.0] * len(cs) for _, cs in rows]
    for (b, k), v in zip(ck, lp):
        out[b][k] += v
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--teacher", default="Qwen/Qwen2.5-7B")
    ap.add_argument("--in-dir", type=Path, default=IN_DIR)
    ap.add_argument("--out-dir", type=Path, default=OUT_DIR)
    ap.add_argument("--batch", type=int, default=128, help="about how many (context, candidate) sequences per batch; the actual number of records per batch is batch // 8")
    ap.add_argument("--max-files", type=int, default=0, help="only score the first N data-*.jsonl files (0 = all)")
    ap.add_argument("--8bit", dest="eight_bit", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="only the first N records per file (for testing)")
    args = ap.parse_args()

    device = "cuda" if torch.cuda.is_available() else "cpu"
    tok = AutoTokenizer.from_pretrained(args.teacher)
    kw: dict = {"attn_implementation": "sdpa", "dtype": torch.bfloat16 if device == "cuda" else torch.float32}
    if args.eight_bit:
        from transformers import BitsAndBytesConfig

        kw = {"quantization_config": BitsAndBytesConfig(load_in_8bit=True), "device_map": "auto"}
    model = AutoModelForCausalLM.from_pretrained(args.teacher, **kw)
    if not args.eight_bit:
        model.to(device)
    model.eval()
    pad_id = tok.pad_token_id if tok.pad_token_id is not None else tok.eos_token_id
    prompt_ids = tok(PROMPT, add_special_tokens=False)["input_ids"]
    print(f"teacher {args.teacher} ({device})", flush=True)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    paths = sorted(args.in_dir.glob("data-*.jsonl"))
    if args.max_files:
        paths = paths[: args.max_files]
    rows_per_batch = max(1, args.batch // 8)
    for path in paths:
        out_path = args.out_dir / path.name
        if out_path.exists():
            continue
        rows = [json.loads(line) for line in path.open(encoding="utf-8")]
        if args.limit:
            rows = rows[: args.limit]
        t0 = time.perf_counter()
        toks = [(prompt_ids + tok(r["ctx"], add_special_tokens=False)["input_ids"],
                 [tok(c, add_special_tokens=False)["input_ids"] for c in r["cands"]]) for r in rows]
        # sort by packed length so each batch has less padding
        order = sorted(range(len(rows)), key=lambda i: len(toks[i][0]) + sum(len(c) for c in toks[i][1]))
        scores: dict[tuple[int, int], float] = {}
        for i in range(0, len(order), rows_per_batch):
            chunk = order[i : i + rows_per_batch]
            for ri, sc in zip(chunk, score_rows(model, [toks[ri] for ri in chunk], device, pad_id)):
                for ci, v in enumerate(sc):
                    scores[(ri, ci)] = v
        n_items = sum(len(r["cands"]) for r in rows)
        tmp = out_path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8", newline="\n") as f:
            for ri, r in enumerate(rows):
                r["t"] = [round(scores[(ri, ci)], 4) for ci in range(len(r["cands"]))]
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        tmp.replace(out_path)
        secs = time.perf_counter() - t0
        print(f"{path.name}: {len(rows)} records, {n_items} sequences, {secs:.0f} s ({n_items / secs:.0f} sequences/s)", flush=True)


if __name__ == "__main__":
    main()
