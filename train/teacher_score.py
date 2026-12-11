"""老師評分：用預訓練語言模型算每個候選在前文之下的 log 機率。

用法：uv run python teacher_score.py [--teacher Qwen/Qwen2.5-7B] [--batch 64]

輸入 ../user_data/rerank/data-*.jsonl，輸出 ../user_data/rerank_teacher/data-*.jsonl（多一欄 "t": [分數...]）。
可中斷續跑：已完成的檔案跳過。

分數 = sum log P(候選的 token | 提示 + 前文)。前文與候選分開 tokenize 再接起來，
讓同一組候選的前文 token 完全相同（只比較彼此高低）。
同一筆的 8 個候選打包成一條序列（前文 + 候選1 + 候選2 ...），前文只算一次：每個候選只看得到前文與自己，
位置編號在前文之後重新起算。與逐一計算結果相同（bf16 誤差內），約快 3 倍。
16 GB 顯示卡記憶體用 7B 放不下 bf16 時加 --8bit（需要 bitsandbytes），或改用 Qwen/Qwen2.5-3B。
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
    """rows：(前文 ids, [候選 ids, ...])；回傳每筆每個候選的 log 機率總和。"""
    b_n = len(rows)
    t = max(len(p) + sum(len(c) for c in cs) for p, cs in rows)
    ids = torch.full((b_n, t), pad_id, dtype=torch.long)
    pos = torch.zeros((b_n, t), dtype=torch.long)
    allow = torch.zeros((b_n, t, t), dtype=torch.bool)
    # 每個候選 token：(第幾筆, 預測它的位置, 目標 token, (第幾筆, 第幾個候選))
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
        for i in range(o, t):  # padding 只看自己，避免整列被遮住算出 NaN
            allow[b, i, i] = True
    mask = torch.zeros((b_n, 1, t, t), dtype=model.dtype)
    mask.masked_fill_(~allow.unsqueeze(1), torch.finfo(model.dtype).min)
    hidden = model.model(input_ids=ids.to(device), position_ids=pos.to(device),
                         attention_mask=mask.to(device)).last_hidden_state
    h = hidden[torch.tensor(pr, device=device), torch.tensor(pp, device=device)]
    logits = model.lm_head(h).float()  # 只在候選位置算詞表 logits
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
    ap.add_argument("--batch", type=int, default=128, help="每批約幾個（前文, 候選）序列；實際每批 batch // 8 筆")
    ap.add_argument("--max-files", type=int, default=0, help="只評分前 N 個 data-*.jsonl（0 = 全部）")
    ap.add_argument("--8bit", dest="eight_bit", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="每檔只做前 N 筆（測試用）")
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
    print(f"老師 {args.teacher}（{device}）", flush=True)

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
        # 依打包後長度排序，讓同批 padding 少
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
        print(f"{path.name}：{len(rows)} 筆、{n_items} 序列，{secs:.0f} 秒（{n_items / secs:.0f} 序列/秒）", flush=True)


if __name__ == "__main__":
    main()
