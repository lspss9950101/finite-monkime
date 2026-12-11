"""把學生模型匯出成 ONNX（含 int8 動態量化），給輸入法在 CPU 上用。

用法：uv run python export_onnx.py [--out out]

輸出 out/reranker.onnx、out/reranker.int8.onnx。同一組候選打包成一條序列（student.build_packed），前文只算一次。
圖的輸入（batch 維 = 1）：
    ids (1, T) int64、pos (1, T) int64、attn_bias (1, T, T) float32、
    pred_idx (1, N) int64、tgt (1, N) int64、assign (1, K, N) float32
輸出：scores (1, K) = 每個候選的字 log 機率總和。
匯出後用 onnxruntime 跑樣本，和 PyTorch 逐一計算（Student.score）的分數比對，並量 CPU 延遲。
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import numpy as np
import torch

from student import PAD, Packed, Student, Vocab, build_packed, build_sequence

OUT = Path(__file__).resolve().parent / "out"
INPUTS = ["ids", "pos", "attn_bias", "pred_idx", "tgt", "assign"]


class Scorer(torch.nn.Module):
    def __init__(self, m: Student):
        super().__init__()
        self.m = m

    def forward(self, ids, pos, attn_bias, pred_idx, tgt, assign):
        return self.m.score_packed(ids, pos, attn_bias, pred_idx, tgt, assign)


SAMPLES = [
    ("數學是研究數量、結構以及空間等概念及其變化的一門學科，",
     ["屬於形式科學的一種", "屬於形式科學地一種", "屬於型式科學的一種", "屬於刑事科學的一種"]),
    ("他說明天會",
     ["在來", "再來", "在來的", "再來的", "載來", "再賴", "在賴", "載賴"]),
]


def feeds(p: Packed) -> dict[str, np.ndarray]:
    return {k: getattr(p, k) for k in INPUTS}


def reference(model: Student, vocab: Vocab, ctx: str, cands: list[str]) -> np.ndarray:
    """逐一計算（訓練時的算法），作為比對基準。"""
    seqs = [build_sequence(vocab, ctx, c) for c in cands]
    t = max(len(s) for s, _ in seqs)
    ids = torch.full((len(seqs), t), PAD, dtype=torch.long)
    mask = torch.zeros((len(seqs), t))
    for i, (s, m) in enumerate(seqs):
        ids[i, : len(s)] = torch.tensor(s)
        mask[i, : len(m)] = torch.tensor(m, dtype=torch.float32)
    with torch.no_grad():
        return model.score(ids, mask).numpy()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--threads", type=int, default=1, help="量延遲用的 onnxruntime 執行緒數（輸入法裡建議 1）")
    args = ap.parse_args()

    import onnxruntime as ort
    from onnxruntime.quantization import QuantType, quantize_dynamic

    model = Student.load(args.out / "student.pt").eval()
    vocab = Vocab.load(args.out / "vocab.json")
    ex = build_packed(vocab, *SAMPLES[0])
    fp32 = args.out / "reranker.onnx"
    torch.onnx.export(
        # 包裝要先切成 eval：export 結束時會把包裝原本的 training 狀態套回所有子模組（含學生）
        Scorer(model).eval(), tuple(torch.from_numpy(v) for v in feeds(ex).values()), fp32,
        input_names=INPUTS, output_names=["scores"],
        dynamic_axes={"ids": {1: "T"}, "pos": {1: "T"}, "attn_bias": {1: "T", 2: "T"},
                      "pred_idx": {1: "N"}, "tgt": {1: "N"}, "assign": {1: "K", 2: "N"}, "scores": {1: "K"}},
        opset_version=17, dynamo=False,
    )
    model.eval()
    int8 = args.out / "reranker.int8.onnx"
    quantize_dynamic(fp32, int8, weight_type=QuantType.QInt8)

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = args.threads
    opts.inter_op_num_threads = 1
    for path in (fp32, int8):
        sess = ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])
        print(f"{path.name}：{path.stat().st_size / 1e6:.1f} MB（{args.threads} 執行緒）")
        for ctx, cands in SAMPLES:
            f = feeds(build_packed(vocab, ctx, cands))
            got = sess.run(None, f)[0][0]
            ref = reference(model, vocab, ctx, cands)
            for _ in range(5):
                sess.run(None, f)
            t0 = time.perf_counter()
            for _ in range(100):
                sess.run(None, f)
            ms = (time.perf_counter() - t0) / 100 * 1000
            print(f"  {len(cands)} 個候選 {ms:.2f} ms，與 PyTorch 最大誤差 {np.abs(got - ref).max():.4f}，"
                  f"首選{'一致' if got.argmax() == ref.argmax() else '不一致'}")
            for c, sc in sorted(zip(cands, got), key=lambda x: -x[1])[:4]:
                print(f"    {sc:8.2f}  {c}")


if __name__ == "__main__":
    main()
