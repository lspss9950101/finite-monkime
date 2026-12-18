"""Fine-tune the reranker with a reinforcement-learning objective: minimum expected risk of what the input method shows.

Usage: uv run python rl_finetune.py --init out_pt_s13/student.pt --out out_rl [--epochs 1]

The policy is the ranking the input method really makes (rerank.Reranker):
    merged cost = engine cost - WEIGHT * student score, over the candidates within MARGIN of the engine's first.
softmax(-merged cost) is the probability of showing each candidate first. A set has at most K candidates, so the expected
risk is computed exactly (no sampling); this is the policy gradient's objective without its variance.

Risk of a candidate (the negative reward):
    character edits from the correct answer (spaces ignored); a substitution between a commonly confused pair costs
    CONFUSED instead of 1
  + WHOLE when the candidate is not entirely right
Commonly confused pairs: the most frequent (correct character, wrong character) pairs of the engine's own first candidates that
together make up CONFUSED_SHARE of its wrong characters in the training data (written to out/confused.tsv), e.g. 再 -> 在.
Regularizers: KL(starting model || student) over each set's candidates (the starting model is frozen) keeps it near what
distillation taught, and the language-model loss of the correct sequence keeps its language ability.

Input: the shards of ../scripts/build_rerank_data.py with engine costs ("costs"), user_data/rerank_rl2/{wiki,ly}/.
Validation: a whole shard from lines the training never saw (val_wiki: the source lines of data-0009; val_ly:
other speakers of the gazette).
The model with the lowest mean validation risk is kept. The forum data is never used for training.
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

from student import PAD, Student, Vocab, build_sequence, cosine_lr, n_params

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "user_data" / "rerank_rl2"
WEIGHT = 0.3  # rerank.Reranker.weight
MARGIN = 4.0  # rerank.Reranker.margin
CONFUSED = 2.0
WHOLE = 1.0
CONFUSED_SHARE = 0.5
TARGET = "在再"  # reported separately


def read_rows(paths: list[Path], limit: int = 0) -> list[dict]:
    rows = []
    for p in paths:
        with p.open(encoding="utf-8") as f:
            for line in f:
                rows.append(json.loads(line))
                if limit and len(rows) >= limit:
                    return rows
    return rows


def plain(s: str) -> str:
    """Spaces ignored; 臺 and 台 are two spellings of one character, not a wrong choice."""
    return s.replace(" ", "").replace("臺", "台")


def confusions(rows: list[dict]) -> dict[tuple[str, str], int]:
    """(correct, wrong) character pairs in the engine's first candidates, where it has the right length."""
    n: Counter = Counter()
    for r in rows:
        if r["gold"] == 0:
            continue
        g, c = plain(r["cands"][r["gold"]]), plain(r["cands"][0])
        if len(g) == len(c):
            n.update((a, b) for a, b in zip(g, c) if a != b)
    return dict(n)


def risk(gold: str, cand: str, confused: set) -> float:
    g, c = plain(gold), plain(cand)
    if g == c:
        return 0.0

    def sub(a: str, b: str) -> float:
        return 0.0 if a == b else CONFUSED if (a, b) in confused else 1.0

    if len(g) == len(c):
        return WHOLE + sum(sub(a, b) for a, b in zip(g, c))
    prev = [float(j) for j in range(len(c) + 1)]
    for i in range(1, len(g) + 1):
        cur = [float(i)] + [0.0] * len(c)
        for j in range(1, len(c) + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + sub(g[i - 1], c[j - 1]))
        prev = cur
    return WHOLE + prev[-1]


def prepare(rows: list[dict], confused: set, keep_all: bool) -> list[dict]:
    """Adds "ok" (candidates the input method could show first) and "r" (risks). Without keep_all, drops sets
    where the choice cannot change the risk (one candidate within reach, or all of the same risk)."""
    out = []
    for r in rows:
        costs = r["costs"]
        best = min(c for c in costs if c is not None)
        ok = [c is not None and c <= best + MARGIN for c in costs]
        gold = r["cands"][r["gold"]]
        rs = [risk(gold, c, confused) for c in r["cands"]]
        if not keep_all and (sum(ok) < 2 or len({x for x, o in zip(rs, ok) if o}) < 2):
            continue
        r["ok"], r["r"] = ok, rs
        out.append(r)
    return out


def make_batch(rows: list[dict], vocab: Vocab, device: str):
    k = max(len(r["cands"]) for r in rows)
    seqs, masks, slot = [], [], []
    for ri, r in enumerate(rows):
        for ci, c in enumerate(r["cands"]):
            ids, m = build_sequence(vocab, r["ctx"], c)
            seqs.append(ids)
            masks.append(m)
            slot.append((ri, ci))
    t = max(len(s) for s in seqs)
    ids = torch.full((len(seqs), t), PAD, dtype=torch.long)
    mask = torch.zeros((len(seqs), t))
    for i, (s, m) in enumerate(zip(seqs, masks)):
        ids[i, : len(s)] = torch.tensor(s)
        mask[i, : len(m)] = torch.tensor(m, dtype=torch.float32)
    cost = torch.zeros((len(rows), k))
    ok = torch.zeros((len(rows), k), dtype=torch.bool)
    rk = torch.zeros((len(rows), k))
    valid = torch.zeros((len(rows), k), dtype=torch.bool)
    for ri, r in enumerate(rows):
        n = len(r["cands"])
        cost[ri, :n] = torch.tensor([c if c is not None else 0.0 for c in r["costs"]])
        ok[ri, :n] = torch.tensor(r["ok"])
        rk[ri, :n] = torch.tensor(r["r"])
        valid[ri, :n] = True
    gold_rows = torch.tensor([i for i, (ri, ci) in enumerate(slot) if rows[ri]["gold"] == ci])
    to = lambda x: x.to(device)
    return to(ids), to(mask), to(torch.tensor(slot)), to(cost), to(ok), to(rk), to(valid), to(gold_rows)


def scores_of(model: Student, ids, mask, slot, n_rows: int, k: int):
    tok_lp = model.token_logprobs(ids)
    flat = (tok_lp * mask[:, 1:]).sum(-1).float()
    s = torch.zeros((n_rows, k), device=ids.device)
    s[slot[:, 0], slot[:, 1]] = flat
    return s, tok_lp


def evaluate(model: Student, rows: list[dict], vocab: Vocab, device: str, bs: int) -> dict:
    model.eval()
    m: Counter = Counter()
    with torch.no_grad():
        for i in range(0, len(rows), bs):
            chunk = rows[i : i + bs]
            ids, mask, slot, cost, ok, rk, valid, _ = make_batch(chunk, vocab, device)
            with torch.autocast(device_type="cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
                s, _ = scores_of(model, ids, mask, slot, len(chunk), cost.shape[1])
            pick = (-(cost - WEIGHT * s)).masked_fill(~ok, float("-inf")).argmax(-1).tolist()
            for r, p in zip(chunk, pick):
                gold = plain(r["cands"][r["gold"]])
                got = plain(r["cands"][p])
                m["n"] += 1
                m["risk"] += r["r"][p]
                m["right"] += got == gold
                m["engine right"] += r["gold"] == 0
                m["engine risk"] += r["r"][0]
                if len(got) == len(gold):
                    for a, b in zip(gold, got):
                        if a in TARGET:
                            m[a, "n"] += 1
                            m[a, "right"] += a == b
    model.train()
    n = max(m["n"], 1)
    out = {"risk": round(m["risk"] / n, 4), "right": round(m["right"] / n, 4),
           "engine right": round(m["engine right"] / n, 4), "engine risk": round(m["engine risk"] / n, 4)}
    for a in TARGET:
        out[a] = f"{m[a, 'right']}/{m[a, 'n']}"
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--train", type=Path, nargs="+", default=[DATA / "wiki", DATA / "ly"])
    ap.add_argument("--val", type=Path, nargs="+", default=[DATA / "val_wiki", DATA / "val_ly"])
    ap.add_argument("--init", type=Path, default=Path(__file__).resolve().parent / "out_pt_s13" / "student.pt")
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "out_rl")
    ap.add_argument("--limit", type=int, default=0, help="maximum number of training sets (for testing)")
    ap.add_argument("--epochs", type=int, default=1)
    ap.add_argument("--batch", type=int, default=256)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--kl", type=float, default=1.0)
    ap.add_argument("--lm", type=float, default=0.2)
    ap.add_argument("--eval-every", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    random.seed(args.seed)
    torch.manual_seed(args.seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    files = [p for d in args.train for p in sorted(d.glob("data-*.jsonl"))]
    raw = read_rows(files, args.limit)
    n_conf = confusions(raw)
    confused, seen = set(), 0
    for pair, c in Counter(n_conf).most_common():
        if seen >= CONFUSED_SHARE * sum(n_conf.values()):
            break
        confused.add(pair)
        seen += c
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "confused.tsv").open("w", encoding="utf-8") as f:
        for (a, b), c in sorted(n_conf.items(), key=lambda x: -x[1]):
            if (a, b) in confused:
                f.write(f"{a}\t{b}\t{c}\n")
    print(f"{len(confused)} commonly confused pairs; most common: "
          + ", ".join(f"{a}->{b} {c}" for (a, b), c in Counter(n_conf).most_common(12)), flush=True)
    train = prepare(raw, confused, keep_all=False)
    del raw
    vals = {d.name: prepare(read_rows(sorted(d.glob("data-*.jsonl"))), confused, keep_all=True) for d in args.val if d.exists()}
    print(f"{len(train)} training sets where the choice matters; validation "
          + ", ".join(f"{k} {len(v)}" for k, v in vals.items()), flush=True)

    vocab = Vocab.load(args.init.parent / "vocab.json")
    model = Student.load(args.init).to(device)
    ref = copy.deepcopy(model).eval()
    for p in ref.parameters():
        p.requires_grad_(False)
    vocab.save(args.out / "vocab.json")
    print(f"model {n_params(model)}; {device}", flush=True)

    def report(tag: str) -> float:
        res = {k: evaluate(model, v, vocab, device, args.batch) for k, v in vals.items()}
        print(f"{tag}: {json.dumps(res, ensure_ascii=False)}", flush=True)
        return sum(r["risk"] for r in res.values()) / len(res)

    best = report("before fine-tuning")
    model.save(args.out / "student.pt")
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.01)
    total = ((len(train) + args.batch - 1) // args.batch) * args.epochs
    step = 0
    t0 = time.perf_counter()
    for epoch in range(args.epochs):
        random.shuffle(train)
        for i in range(0, len(train), args.batch):
            chunk = train[i : i + args.batch]
            ids, mask, slot, cost, ok, rk, valid, gold_rows = make_batch(chunk, vocab, device)
            k = cost.shape[1]
            for g in opt.param_groups:
                g["lr"] = cosine_lr(step, total, min(300, total // 20), args.lr)
            with torch.autocast(device_type="cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
                s, tok_lp = scores_of(model, ids, mask, slot, len(chunk), k)
                with torch.no_grad():
                    s_ref, _ = scores_of(ref, ids, mask, slot, len(chunk), k)
            neg = -1e9
            policy = F.log_softmax((-(cost - WEIGHT * s)).masked_fill(~ok, neg), -1)
            exp_risk = (policy.exp() * rk).sum(-1).mean()
            lp = F.log_softmax(s.masked_fill(~valid, neg), -1)
            lp_ref = F.log_softmax(s_ref.masked_fill(~valid, neg), -1)
            kl = F.kl_div(lp, lp_ref, log_target=True, reduction="batchmean")
            nonpad = (ids[:, 1:] != PAD).float()
            lm = -(tok_lp[gold_rows] * nonpad[gold_rows]).sum() / nonpad[gold_rows].sum().clamp(min=1)
            loss = exp_risk + args.kl * kl + args.lm * lm
            opt.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            step += 1
            if step % 100 == 0:
                print(f"epoch {epoch} step {step}/{total} loss {loss.item():.3f} (risk {exp_risk.item():.3f} "
                      f"kl {kl.item():.4f} lm {lm.item():.3f}) {time.perf_counter() - t0:.0f} s", flush=True)
            if step % args.eval_every == 0 or step == total:
                r = report(f"step {step}")
                if r < best:
                    best = r
                    model.save(args.out / "student.pt")
    print(f"done: best validation risk {best:.4f} -> {args.out / 'student.pt'}")


if __name__ == "__main__":
    main()
