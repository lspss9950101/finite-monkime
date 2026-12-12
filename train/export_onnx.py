"""Export the student model to ONNX (with int8 dynamic quantization) for the input method to run on the CPU.

Usage: uv run python export_onnx.py [--out out]

Outputs out/reranker.onnx and out/reranker.int8.onnx. The candidates for one case are packed into one sequence (student.build_packed), and the preceding text is computed only once.
Graph inputs (batch dimension = 1):
    ids (1, T) int64、pos (1, T) int64、attn_bias (1, T, T) float32、
    pred_idx (1, N) int64、tgt (1, N) int64、assign (1, K, N) float32
Output: scores (1, K) = the sum of character log probabilities of each candidate.
After export, samples are run with onnxruntime and compared with the scores computed one by one in PyTorch (Student.score); CPU latency is also measured.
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
    """Compute one by one (the training algorithm), as the reference for comparison."""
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
    ap.add_argument("--threads", type=int, default=1, help="number of onnxruntime threads for measuring latency (1 is recommended for the input method)")
    args = ap.parse_args()

    import onnxruntime as ort
    from onnxruntime.quantization import QuantType, quantize_dynamic

    model = Student.load(args.out / "student.pt").eval()
    vocab = Vocab.load(args.out / "vocab.json")
    ex = build_packed(vocab, *SAMPLES[0])
    fp32 = args.out / "reranker.onnx"
    torch.onnx.export(
        # the wrapper must be set to eval first: at the end of export, the wrapper's original training state is applied back to all submodules (including the student)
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
        print(f"{path.name}: {path.stat().st_size / 1e6:.1f} MB ({args.threads} threads)")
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
            print(f"  {len(cands)} candidates {ms:.2f} ms, max error vs PyTorch {np.abs(got - ref).max():.4f}, "
                  f"top choice {'matches' if got.argmax() == ref.argmax() else 'does not match'}")
            for c, sc in sorted(zip(cands, got), key=lambda x: -x[1])[:4]:
                print(f"    {sc:8.2f}  {c}")


if __name__ == "__main__":
    main()
