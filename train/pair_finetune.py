"""Teach the reranker choices of one character (在/再) on minimal pairs, keeping its other choices as they are.

Usage: uv run python pair_finetune.py --init out_rl2/student.pt --out out_pair

Why not only rl_finetune.py: in its sets 在/再 is within reach in 1 of 20, and its objective hardly moves a confidently wrong choice
(the gradient of an expected risk has the factor p(1 - p)), while the KL term holds the model where it started.
Here, per batch:
  pairs  -log P(as written) between the two (build_pairs.py, scored by teacher_score.py): strongest where the model is wrong, no KL.
         The target is the teacher's own preference; pairs where the teacher prefers the swapped one by DROP or more are left out
         (typing errors in the text, or really undecidable). Both see the text before the piece.
         The pairs hold about as many 在 as 再, text does not: --ratio weights them to 在 : 再 = RATIO : 1. (Equal weights overshoot:
         再 right 398 -> 448 of 593, but 在 2107 -> 2087 of 2163 on the forum's fitting users.)
  sets   rl_finetune.py's expected risk + KL to the starting model, on ordinary candidate sets
Kept: the model with the lowest pair loss among those whose mean risk on the ordinary validation sets is not above the start's.
"""
from __future__ import annotations

import argparse
import copy
import json
import random
import time
from collections import Counter
from pathlib import Path

import torch
import torch.nn.functional as F

import rl_finetune as R
from student import Student, Vocab, cosine_lr

PAIRS = R.ROOT / "user_data" / "rerank_pairs_teacher"
DROP = 1.0
WEIGHTS: dict[str, float] = {}  # (written, swapped) -> weight, see --ratio
HERE = Path(__file__).resolve().parent


def pair_rows(path: Path, limit: int = 0) -> list[dict]:
    out = []
    for r in R.read_rows([path], limit):
        m = r["t"][0] - r["t"][1]
        if m > -DROP:
            out.append({**r, "m": m, "costs": [0.0, 0.0], "ok": [True, True], "r": [0.0, 0.0]})
    return out


def margins(model, rows, vocab, device):
    ids, mask, slot, cost, *_ = R.make_batch(rows, vocab, device)
    s, _ = R.scores_of(model, ids, mask, slot, len(rows), 2)
    return s[:, 0] - s[:, 1]


def pair_loss(m, rows):
    t = torch.sigmoid(torch.tensor([r["m"] for r in rows], device=m.device))
    w = torch.tensor([WEIGHTS.get(r["pair"], 1.0) for r in rows], device=m.device)
    return (F.binary_cross_entropy_with_logits(m, t, reduction="none") * w).mean()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pairs", type=Path, nargs="+", default=[PAIRS], help="one or more directories of scored pairs (build_pairs.py, also --candidates)")
    ap.add_argument("--sets", type=Path, default=R.DATA)
    ap.add_argument("--init", type=Path, default=HERE / "out_rl2" / "student.pt")
    ap.add_argument("--out", type=Path, default=HERE / "out_pair")
    ap.add_argument("--limit", type=int, default=0, help="rows per file (for testing)")
    ap.add_argument("--epochs", type=int, default=4, help="over the pairs")
    ap.add_argument("--batch", type=int, default=256, help="pairs per batch, and half as many sets")
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--ratio", type=float, default=3.6, help="how many 在 to a 再 (3.6 in the forum's fitting users' text, 5.8 in the gazette)")
    ap.add_argument("--eval-every", type=int, default=200)
    args = ap.parse_args()
    random.seed(0)
    torch.manual_seed(0)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    pairs, val = ([r for d in args.pairs for r in pair_rows(d / f, args.limit)] for f in ("data-0000.jsonl", "data-0001.jsonl"))
    n = Counter(r["pair"] for r in pairs)
    both, share = n["在再"] + n["再在"], args.ratio / (1 + args.ratio)
    WEIGHTS.update({"在再": share * both / max(1, n["在再"]), "再在": (1 - share) * both / max(1, n["再在"])})
    raw = [r for d in ("wiki", "ly") for r in R.read_rows(sorted((args.sets / d).glob("data-*.jsonl"))[:1], args.limit)]
    confused = {tuple(x.split("\t")[:2]) for x in (args.init.parent / "confused.tsv").read_text(encoding="utf-8").splitlines()}
    sets = R.prepare(raw, confused, keep_all=False)
    vals = {d: R.prepare(R.read_rows([args.sets / d / "data-0000.jsonl"], min(args.limit, 5000) or 5000), confused, keep_all=True)
            for d in ("val_wiki", "val_ly")}
    vocab = Vocab.load(args.init.parent / "vocab.json")
    model = Student.load(args.init).to(device)
    ref = copy.deepcopy(model).eval().requires_grad_(False)
    args.out.mkdir(parents=True, exist_ok=True)
    vocab.save(args.out / "vocab.json")
    print(f"{len(pairs)} pairs, {len(val)} to validate, {len(sets)} ordinary sets; {device}", flush=True)
    amp = lambda: torch.autocast(device_type="cuda", dtype=torch.bfloat16, enabled=device == "cuda")

    def report(tag):
        model.eval()
        right, n, loss = Counter(), Counter(), 0.0
        with torch.no_grad(), amp():
            for i in range(0, len(val), 512):
                b = val[i : i + 512]
                m = margins(model, b, vocab, device)
                loss += pair_loss(m, b).item() * len(b)
                for r, x in zip(b, m.tolist()):
                    k = r["pair"] if set(r["pair"]) == set("在再") else "other"
                    n[k] += 1
                    right[k] += x > 0
        risk = {d: R.evaluate(model, v, vocab, device, 256) for d, v in vals.items()}
        model.train()
        mean = sum(x["risk"] for x in risk.values()) / len(risk)
        print(f"{tag}: pair loss {loss / len(val):.4f} " + " ".join(f"{k} {right[k] / n[k]:.1%}" for k in sorted(n))
              + f" | risk {mean:.4f} right " + " ".join(f"{d} {x['right']:.4f}" for d, x in risk.items()), flush=True)
        return loss / len(val), mean

    start = report("start")
    best = start[0]
    model.save(args.out / "student.pt")
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.01)
    total, step, t0, j = args.epochs * (len(pairs) // args.batch or 1), 0, time.perf_counter(), 0
    random.shuffle(sets)
    for _ in range(args.epochs):
        random.shuffle(pairs)
        for i in range(0, max(len(pairs) - args.batch, 0) + 1, args.batch):
            b = pairs[i : i + args.batch]
            c = [sets[(j + k) % len(sets)] for k in range(args.batch // 2)]
            j += args.batch // 2
            for g in opt.param_groups:
                g["lr"] = cosine_lr(step, total, total // 20, args.lr)
            ids, mask, slot, cost, ok, rk, valid, _ = R.make_batch(c, vocab, device)
            with amp():
                lp_pair = margins(model, b, vocab, device)
                s, _ = R.scores_of(model, ids, mask, slot, len(c), cost.shape[1])
                with torch.no_grad():
                    s0, _ = R.scores_of(ref, ids, mask, slot, len(c), cost.shape[1])
            policy = F.log_softmax((R.WEIGHT * s - cost).masked_fill(~ok, -1e9), -1)
            kl = F.kl_div(F.log_softmax(s.masked_fill(~valid, -1e9), -1), F.log_softmax(s0.masked_fill(~valid, -1e9), -1),
                          log_target=True, reduction="batchmean")
            loss = pair_loss(lp_pair, b) + (policy.exp() * rk).sum(-1).mean() + kl
            opt.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            step += 1
            if step % args.eval_every == 0 or step == total:
                p, risk = report(f"step {step}/{total} {time.perf_counter() - t0:.0f} s")
                if p < best and risk <= start[1]:
                    best = p
                    model.save(args.out / "student.pt")
    print(f"done: best pair loss {best:.4f} (start {start[0]:.4f}) -> {args.out / 'student.pt'}")


if __name__ == "__main__":
    main()
