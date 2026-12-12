"""Self-supervised pretraining of the student model: a character-level language model (predicts the next character) on Wikipedia sentences; then distill it with train_student.py --init.

Usage: uv run python pretrain_lm.py [--passes 1.0] [--out out_pt]

- the model is exactly the same as the student (StudentConfig); the vocabulary takes the most common characters in Wikipedia (same size as --vocab).
- sentences are concatenated directly (consistent with the distillation data, where "preceding text = previous line + this line"); random windows of 71 characters are cut, with <bos> in front.
- source sentences of the validation shard must not be used for pretraining, or validation would be overestimated: --exclude gives the range of excluded lines (start inclusive, end exclusive, counting from 1);
  by default these are the lines of data-0009 (plus a buffer). The excluded part is used to compute the validation loss.
- outputs out_pt/student.pt and out_pt/vocab.json, which can be passed directly to train_student.py --init out_pt/student.pt.
"""

from __future__ import annotations

import argparse
import math
import time
from pathlib import Path

import numpy as np
import torch

from student import BOS, MAX_LEN, UNK, Student, StudentConfig, Vocab, cosine_lr, n_params

ROOT = Path(__file__).resolve().parents[1]
SENTENCES = ROOT / "user_data" / "wiki" / "sentences.txt"
OUT = Path(__file__).resolve().parent / "out_pt"
# data-0009 (validation shard) comes from lines 2,750,271–3,061,580; buffers are kept before and after
DEFAULT_EXCLUDE = (2_749_000, 3_063_000)


def read_text(path: Path, exclude: tuple[int, int]) -> tuple[str, str]:
    """(pretraining text, excluded text)."""
    keep, held = [], []
    lo, hi = exclude
    with path.open(encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            (held if lo <= i < hi else keep).append(line.rstrip("\n"))
    return "".join(keep), "".join(held)


def codepoints(text: str) -> np.ndarray:
    return np.frombuffer(text.encode("utf-32-le"), dtype=np.uint32)


def build_vocab(cps: np.ndarray, size: int) -> Vocab:
    counts = np.bincount(cps)
    top = np.argsort(-counts)[: size - 3]
    top = top[counts[top] > 0]
    return Vocab([chr(c) for c in top])


def encode(cps: np.ndarray, vocab: Vocab) -> np.ndarray:
    table = np.full(int(cps.max()) + 1, UNK, dtype=np.int32)
    for i, ch in enumerate(vocab.itos):
        if len(ch) == 1 and ord(ch) < len(table):
            table[ord(ch)] = i
    return table[cps].astype(np.int32)


def windows(ids: torch.Tensor, starts: torch.Tensor, n: int) -> torch.Tensor:
    w = ids[starts.unsqueeze(1) + torch.arange(n, device=ids.device)]
    return torch.cat([torch.full((len(starts), 1), BOS, dtype=w.dtype, device=w.device), w], dim=1)


def lm_loss(model: Student, x: torch.Tensor) -> torch.Tensor:
    return -model.token_logprobs(x).mean()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sentences", type=Path, default=SENTENCES)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--exclude", type=int, nargs=2, default=DEFAULT_EXCLUDE, metavar=("FROM", "TO"))
    ap.add_argument("--vocab", type=int, default=8000)
    ap.add_argument("--d-model", type=int, default=256)
    ap.add_argument("--layers", type=int, default=4)
    ap.add_argument("--passes", type=float, default=1.0, help="characters seen = total characters of the pretraining text × passes")
    ap.add_argument("--batch", type=int, default=512)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    torch.manual_seed(args.seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    t0 = time.perf_counter()
    text, held = read_text(args.sentences, tuple(args.exclude))
    cps = codepoints(text)
    vocab = build_vocab(cps, args.vocab)
    ids = torch.from_numpy(encode(cps, vocab)).to(device)
    held_ids = torch.from_numpy(encode(codepoints(held), vocab)).to(device)
    del text, held, cps
    unk = (ids == UNK).float().mean().item()
    print(f"pretraining {len(ids) / 1e6:.0f}M characters (excluding lines {args.exclude[0]:,}–{args.exclude[1]:,}, "
          f"validation {len(held_ids) / 1e6:.1f}M characters); vocabulary {len(vocab)}, <unk> {unk:.2%}; "
          f"read in {time.perf_counter() - t0:.0f} s", flush=True)

    args.out.mkdir(parents=True, exist_ok=True)
    vocab.save(args.out / "vocab.json")
    cfg = StudentConfig(vocab_size=len(vocab), d_model=args.d_model, n_layers=args.layers,
                        n_heads=args.d_model // 64, d_ff=args.d_model * 4)
    model = Student(cfg).to(device)
    n = MAX_LEN - 1
    total = max(1, int(len(ids) * args.passes / (args.batch * n)))
    print(f"model {n_params(model)}; {total} steps × {args.batch} windows × {MAX_LEN} characters; {device}", flush=True)

    g = torch.Generator(device=device).manual_seed(args.seed)
    val_starts = torch.randint(0, len(held_ids) - n, (4096,), generator=g, device=device)

    def evaluate() -> float:
        model.eval()
        with torch.no_grad(), torch.autocast(device_type="cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
            losses = [lm_loss(model, windows(held_ids, val_starts[i : i + 512], n)).item()
                      for i in range(0, len(val_starts), 512)]
        model.train()
        return sum(losses) / len(losses)

    print(f"validation loss before training {evaluate():.3f}", flush=True)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.01)
    best = math.inf
    t0 = time.perf_counter()
    for step in range(1, total + 1):
        for grp in opt.param_groups:
            grp["lr"] = cosine_lr(step, total, min(1000, total // 20), args.lr)
        starts = torch.randint(0, len(ids) - n, (args.batch,), generator=g, device=device)
        with torch.autocast(device_type="cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
            loss = lm_loss(model, windows(ids, starts, n))
        opt.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        if step % 500 == 0:
            print(f"step {step}/{total} loss {loss.item():.3f} {time.perf_counter() - t0:.0f} s", flush=True)
        if step % 5000 == 0 or step == total:
            v = evaluate()
            print(f"validation loss {v:.3f} (perplexity {math.exp(v):.0f})", flush=True)
            if v < best:
                best = v
                model.save(args.out / "student.pt")
    print(f"done: best validation loss {best:.3f} -> {args.out / 'student.pt'}", flush=True)


if __name__ == "__main__":
    main()
