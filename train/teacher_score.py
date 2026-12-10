"""老師評分：用預訓練語言模型算每個候選在前文之下的 log 機率。

用法：uv run python teacher_score.py [--teacher Qwen/Qwen2.5-7B] [--batch 64]

輸入 ../user_data/rerank/data-*.jsonl，輸出 ../user_data/rerank_teacher/data-*.jsonl（多一欄 "t": [分數...]）。
可中斷續跑：已完成的檔案跳過。

分數 = sum log P(候選的 token | 提示 + 前文)。前文與候選分開 tokenize 再接起來，
讓同一組候選的前文 token 完全相同（只比較彼此高低）。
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
def score_pairs(model, pairs: list[tuple[list[int], list[int]]], device: str, pad_id: int) -> list[float]:
    """pairs：(前文 ids, 候選 ids)；回傳每對的候選 log 機率總和。"""
    seqs = [p + c for p, c in pairs]
    t = max(len(s) for s in seqs)
    ids = torch.full((len(seqs), t), pad_id, dtype=torch.long)
    att = torch.zeros((len(seqs), t), dtype=torch.long)
    mask = torch.zeros((len(seqs), t), dtype=torch.float32)
    for i, ((p, c), s) in enumerate(zip(pairs, seqs)):
        ids[i, : len(s)] = torch.tensor(s)
        att[i, : len(s)] = 1
        mask[i, len(p) : len(s)] = 1
    ids, att, mask = ids.to(device), att.to(device), mask.to(device)
    logits = model(input_ids=ids, attention_mask=att).logits[:, :-1].float()
    logp = torch.log_softmax(logits, dim=-1).gather(-1, ids[:, 1:].unsqueeze(-1)).squeeze(-1)
    return (logp * mask[:, 1:]).sum(-1).tolist()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--teacher", default="Qwen/Qwen2.5-7B")
    ap.add_argument("--in-dir", type=Path, default=IN_DIR)
    ap.add_argument("--out-dir", type=Path, default=OUT_DIR)
    ap.add_argument("--batch", type=int, default=64, help="每批幾個（前文, 候選）序列")
    ap.add_argument("--8bit", dest="eight_bit", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="每檔只做前 N 筆（測試用）")
    args = ap.parse_args()

    device = "cuda" if torch.cuda.is_available() else "cpu"
    tok = AutoTokenizer.from_pretrained(args.teacher)
    kw: dict = {"torch_dtype": torch.bfloat16 if device == "cuda" else torch.float32}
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
    for path in sorted(args.in_dir.glob("data-*.jsonl")):
        out_path = args.out_dir / path.name
        if out_path.exists():
            continue
        rows = [json.loads(line) for line in path.open(encoding="utf-8")]
        if args.limit:
            rows = rows[: args.limit]
        t0 = time.perf_counter()
        # 攤平成 (列, 候選) 序列；依長度排序讓同批 padding 少
        items = []
        for ri, r in enumerate(rows):
            p = prompt_ids + tok(r["ctx"], add_special_tokens=False)["input_ids"]
            for ci, c in enumerate(r["cands"]):
                items.append((ri, ci, p, tok(c, add_special_tokens=False)["input_ids"]))
        items.sort(key=lambda x: len(x[2]) + len(x[3]))
        scores: dict[tuple[int, int], float] = {}
        for i in range(0, len(items), args.batch):
            chunk = items[i : i + args.batch]
            for (ri, ci, _, _), s in zip(chunk, score_pairs(model, [(x[2], x[3]) for x in chunk], device, pad_id)):
                scores[(ri, ci)] = s
        tmp = out_path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8", newline="\n") as f:
            for ri, r in enumerate(rows):
                r["t"] = [round(scores[(ri, ci)], 4) for ci in range(len(r["cands"]))]
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        tmp.replace(out_path)
        secs = time.perf_counter() - t0
        print(f"{path.name}：{len(rows)} 筆、{len(items)} 序列，{secs:.0f} 秒（{len(items) / secs:.0f} 序列/秒）", flush=True)


if __name__ == "__main__":
    main()
