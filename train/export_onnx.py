"""把學生模型匯出成 ONNX（含 int8 動態量化），給輸入法在 CPU 上用。

用法：uv run python export_onnx.py

輸出 out/reranker.onnx、out/reranker.int8.onnx。
圖的輸入：ids (B, T) int64、cand_mask (B, T) float32；輸出：scores (B,) = 候選字 log 機率總和。
匯出後用 onnxruntime 跑一組樣本，和 PyTorch 的分數比對。
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import numpy as np
import torch

from student import PAD, Student, Vocab, build_sequence

OUT = Path(__file__).resolve().parent / "out"


class Scorer(torch.nn.Module):
    def __init__(self, m: Student):
        super().__init__()
        self.m = m

    def forward(self, ids: torch.Tensor, cand_mask: torch.Tensor) -> torch.Tensor:
        return self.m.score(ids, cand_mask)


def sample(vocab: Vocab, ctx: str = "數學是研究數量、結構以及空間等概念及其變化的一門學科，",
           cands: tuple[str, ...] = ("屬於形式科學的一種", "屬於形式科學地一種", "屬於型式科學的一種", "屬於刑事科學的一種")):
    seqs = [build_sequence(vocab, ctx, c) for c in cands]
    t = max(len(s) for s, _ in seqs)
    ids = np.full((len(seqs), t), PAD, dtype=np.int64)
    mask = np.zeros((len(seqs), t), dtype=np.float32)
    for i, (s, m) in enumerate(seqs):
        ids[i, : len(s)] = s
        mask[i, : len(m)] = m
    return cands, ids, mask


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()

    import onnxruntime as ort
    from onnxruntime.quantization import QuantType, quantize_dynamic

    model = Student.load(args.out / "student.pt").eval()
    vocab = Vocab.load(args.out / "vocab.json")
    cands, ids, mask = sample(vocab)
    fp32 = args.out / "reranker.onnx"
    torch.onnx.export(
        Scorer(model), (torch.from_numpy(ids), torch.from_numpy(mask)), fp32,
        input_names=["ids", "cand_mask"], output_names=["scores"],
        dynamic_axes={"ids": {0: "batch", 1: "time"}, "cand_mask": {0: "batch", 1: "time"}, "scores": {0: "batch"}},
        opset_version=17, dynamo=False,
    )
    int8 = args.out / "reranker.int8.onnx"
    quantize_dynamic(fp32, int8, weight_type=QuantType.QInt8)

    # 第二組：不同的 batch 與長度，確認匯出的圖沒有把形狀寫死
    cands2, ids2, mask2 = sample(vocab, "這張照片的", ("暗部保持細節", "按部保持細節", "案部保持細節"))
    with torch.no_grad():
        ref = model.score(torch.from_numpy(ids), torch.from_numpy(mask)).numpy()
        ref2 = model.score(torch.from_numpy(ids2), torch.from_numpy(mask2)).numpy()
    for path in (fp32, int8):
        sess = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        got = sess.run(None, {"ids": ids, "cand_mask": mask})[0]
        got2 = sess.run(None, {"ids": ids2, "cand_mask": mask2})[0]
        print(f"{path.name}：不同長度輸入最大誤差 {np.abs(got2 - ref2).max():.4f}")
        t0 = time.perf_counter()
        for _ in range(50):
            sess.run(None, {"ids": ids, "cand_mask": mask})
        ms = (time.perf_counter() - t0) / 50 * 1000
        print(f"{path.name}：{path.stat().st_size / 1e6:.1f} MB，最大誤差 {np.abs(got - ref).max():.4f}，"
              f"{len(cands)} 個候選 {ms:.1f} ms")
        for c, s in sorted(zip(cands, got), key=lambda x: -x[1]):
            print(f"  {s:8.2f}  {c}")
        for c, s in sorted(zip(cands2, got2), key=lambda x: -x[1]):
            print(f"  {s:8.2f}  {c}")


if __name__ == "__main__":
    main()
