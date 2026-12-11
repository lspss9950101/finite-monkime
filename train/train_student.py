"""訓練學生模型（蒸餾）。

用法：uv run python train_student.py [--epochs 2] [--batch 256]

輸入 ../user_data/rerank_teacher/data-*.jsonl（老師評分過的候選組）。
損失（每組候選）：
    kd   * KL(softmax(老師分數 / T) || softmax(學生分數 / T)) * T^2   對齊老師在候選間的偏好
  + gold * CE(學生分數, 正解)                                       正解
  + lm   * 正解序列的字級語言模型損失                                 一般語言能力
輸出 out/student.pt、out/vocab.json；定期在驗證分片上報告：
    學生首選正確率、老師首選正確率、引擎原本首選（第 0 名）正確率。

驗證用整個分片（預設 in-dir 裡排序最後的 data-*.jsonl，可用 --val-file 指定），不參與訓練、也不進字表。
相鄰幾筆來自同一篇文章的連續句子（這一筆的候選常是下一筆的前文），從訓練分片隨機抽驗證會高估正確率。
驗證只讀該分片前 --val-rows 筆，老師也只需要評分這麼多筆（teacher_score.py --limit）。
"""

from __future__ import annotations

import argparse
import json
import random
import time
from collections import Counter
from pathlib import Path

import torch
import torch.nn.functional as F

from student import PAD, Student, StudentConfig, Vocab, build_sequence, cosine_lr, n_params

ROOT = Path(__file__).resolve().parents[1]
IN_DIR = ROOT / "user_data" / "rerank_teacher"
OUT = Path(__file__).resolve().parent / "out"


def read_jsonl(path: Path, limit: int = 0) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            rows.append(json.loads(line))
            if limit and len(rows) >= limit:
                break
    return rows


def load_rows(paths: list[Path], limit: int) -> list[dict]:
    rows = []
    for p in paths:
        rows.extend(read_jsonl(p))
        if limit and len(rows) >= limit:
            return rows[:limit]
    return rows


def split_files(in_dir: Path, val_file: Path | None) -> tuple[list[Path], Path]:
    """（訓練分片, 驗證分片）。驗證分片整片不參與訓練。"""
    files = sorted(in_dir.glob("data-*.jsonl"))
    val = val_file if val_file is not None else (files[-1] if files else None)
    train = [p for p in files if val is None or p.resolve() != val.resolve()]
    if val is None or not val.exists() or not train:
        raise SystemExit(f"需要至少一個訓練分片和一個驗證分片（{in_dir}，驗證 {val}）")
    return train, val


def build_vocab(rows: list[dict], size: int) -> Vocab:
    cnt: Counter = Counter()
    for r in rows:
        cnt.update(r["ctx"])
        for c in r["cands"]:
            cnt.update(c)
    return Vocab([c for c, _ in cnt.most_common(size - 3)])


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
    teacher = torch.full((len(rows), k), float("-inf"))
    valid = torch.zeros((len(rows), k), dtype=torch.bool)
    for ri, r in enumerate(rows):
        teacher[ri, : len(r["t"])] = torch.tensor(r["t"])
        valid[ri, : len(r["cands"])] = True
    gold = torch.tensor([r["gold"] for r in rows])
    gold_rows = torch.tensor([i for i, (ri, ci) in enumerate(slot) if rows[ri]["gold"] == ci])
    slot_t = torch.tensor(slot)
    return (ids.to(device), mask.to(device), slot_t.to(device), teacher.to(device), valid.to(device),
            gold.to(device), gold_rows.to(device))


def forward(model: Student, batch, n_rows: int, k: int, temp: float):
    ids, mask, slot, teacher, valid, gold, gold_rows = batch
    tok_lp = model.token_logprobs(ids)  # (N, T-1)
    flat = (tok_lp * mask[:, 1:]).sum(-1)
    scores = torch.full((n_rows, k), float("-inf"), device=ids.device)
    scores[slot[:, 0], slot[:, 1]] = flat
    # 正解序列的語言模型損失（含前文）
    nonpad = (ids[:, 1:] != PAD).float()
    lm = -(tok_lp[gold_rows] * nonpad[gold_rows]).sum() / nonpad[gold_rows].sum().clamp(min=1)
    return scores, lm


def evaluate(model: Student, rows: list[dict], vocab: Vocab, device: str, bs: int) -> dict:
    model.eval()
    hit = t_hit = e_hit = 0
    with torch.no_grad():
        for i in range(0, len(rows), bs):
            chunk = rows[i : i + bs]
            batch = make_batch(chunk, vocab, device)
            k = batch[3].shape[1]
            with torch.autocast(device_type="cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
                scores, _ = forward(model, batch, len(chunk), k, 1.0)
            hit += (scores.argmax(-1) == batch[5]).sum().item()
            t_hit += (batch[3].argmax(-1) == batch[5]).sum().item()
            e_hit += sum(r["gold"] == 0 for r in chunk)
    model.train()
    n = max(len(rows), 1)
    return {"student": hit / n, "teacher": t_hit / n, "engine": e_hit / n}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--in-dir", type=Path, default=IN_DIR)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--limit", type=int, default=0, help="訓練最多用幾筆（測試用）")
    ap.add_argument("--val-file", type=Path, default=None, help="驗證分片；預設 in-dir 裡排序最後的 data-*.jsonl")
    ap.add_argument("--val-rows", type=int, default=20000, help="驗證只用該分片前 N 筆（0 = 全部）")
    ap.add_argument("--vocab", type=int, default=8000)
    ap.add_argument("--d-model", type=int, default=256)
    ap.add_argument("--layers", type=int, default=4)
    ap.add_argument("--epochs", type=int, default=2)
    ap.add_argument("--batch", type=int, default=256, help="每批幾組候選")
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--temp", type=float, default=1.0)
    ap.add_argument("--kd", type=float, default=1.0)
    ap.add_argument("--gold", type=float, default=0.5)
    ap.add_argument("--lm", type=float, default=0.2)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--init", type=Path, default=None,
                    help="從預訓練的 student.pt 開始（pretrain_lm.py 的輸出）；字表與模型大小沿用它，忽略 --vocab/--d-model/--layers")
    args = ap.parse_args()

    random.seed(args.seed)
    torch.manual_seed(args.seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    train_files, val_file = split_files(args.in_dir, args.val_file)
    train = load_rows(train_files, args.limit)
    random.shuffle(train)
    val = read_jsonl(val_file, args.val_rows)
    print(f"訓練分片 {', '.join(p.name for p in train_files)}；驗證分片 {val_file.name}（前 {len(val)} 筆）", flush=True)
    if args.init:
        vocab = Vocab.load(args.init.parent / "vocab.json")
        model = Student.load(args.init).to(device)
        print(f"從 {args.init} 開始", flush=True)
    else:
        vocab = build_vocab(train, args.vocab)
        cfg = StudentConfig(vocab_size=len(vocab), d_model=args.d_model, n_layers=args.layers,
                            n_heads=args.d_model // 64, d_ff=args.d_model * 4)
        model = Student(cfg).to(device)
    args.out.mkdir(parents=True, exist_ok=True)
    vocab.save(args.out / "vocab.json")
    print(f"{len(train)} 組訓練、{len(val)} 組驗證；字表 {len(vocab)}；模型 {n_params(model)}；{device}", flush=True)
    print(f"訓練前：{evaluate(model, val, vocab, device, args.batch)}", flush=True)

    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.01)
    steps_per_epoch = (len(train) + args.batch - 1) // args.batch
    total = steps_per_epoch * args.epochs
    step = 0
    t0 = time.perf_counter()
    best = -1.0
    for epoch in range(args.epochs):
        random.shuffle(train)
        for i in range(0, len(train), args.batch):
            chunk = train[i : i + args.batch]
            batch = make_batch(chunk, vocab, device)
            k = batch[3].shape[1]
            for g in opt.param_groups:
                g["lr"] = cosine_lr(step, total, min(1000, total // 20), args.lr)
            with torch.autocast(device_type="cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
                scores, lm = forward(model, batch, len(chunk), k, args.temp)
            scores = scores.float()
            teacher, valid, gold = batch[3], batch[4], batch[5]
            neg = torch.finfo(scores.dtype).min
            s_t = (scores / args.temp).masked_fill(~valid, neg)
            t_t = (teacher / args.temp).masked_fill(~valid, neg)
            kd = F.kl_div(F.log_softmax(s_t, -1), F.log_softmax(t_t, -1), log_target=True,
                          reduction="batchmean") * args.temp**2
            ce = F.cross_entropy(scores.masked_fill(~valid, neg), gold)
            loss = args.kd * kd + args.gold * ce + args.lm * lm
            opt.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            step += 1
            if step % 200 == 0:
                print(f"epoch {epoch} step {step}/{total} loss {loss.item():.3f}（kd {kd.item():.3f} ce {ce.item():.3f} "
                      f"lm {lm.item():.3f}）{time.perf_counter() - t0:.0f} 秒", flush=True)
            if step % 5000 == 0 or step == total:
                m = evaluate(model, val, vocab, device, args.batch)
                print(f"驗證：{m}", flush=True)
                if m["student"] > best:
                    best = m["student"]
                    model.save(args.out / "student.pt")
    print(f"完成：最佳驗證首選正確率 {best:.1%} -> {args.out / 'student.pt'}")


if __name__ == "__main__":
    main()
