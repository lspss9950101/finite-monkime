"""候選重排（第 6 階段）：用蒸餾出的小型字級語言模型，依前文重新排序引擎的前幾名候選。

模型由 train/ 在 GPU 機器上訓練、匯出（train/out/reranker.int8.onnx、vocab.json）。
需要選用依賴：uv sync --extra rerank（onnxruntime、numpy）；沒有模型或依賴時 load() 回傳 None，引擎照常運作。

最終成本 = 引擎成本 - weight * 學生分數（候選字在前文之下的 log 機率總和）。
輸入編碼必須和 train/student.py 的 build_sequence 一致。
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL = ROOT / "data" / "reranker" / "reranker.int8.onnx"
DEFAULT_VOCAB = ROOT / "data" / "reranker" / "vocab.json"
PAD, BOS, UNK = 0, 1, 2
CTX_CHARS = 32
MAX_LEN = 72


class Reranker:
    def __init__(self, session, itos: list[str], weight: float = 0.3, top_k: int = 8):
        self.session = session
        self.stoi = {c: i for i, c in enumerate(itos)}
        self.weight = weight
        self.top_k = top_k

    @classmethod
    def load(
        cls, model: str | Path = DEFAULT_MODEL, vocab: str | Path = DEFAULT_VOCAB, weight: float = 0.3
    ) -> Reranker | None:
        model, vocab = Path(model), Path(vocab)
        if not model.exists() or not vocab.exists():
            return None
        try:
            import onnxruntime as ort
        except ImportError:
            return None
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1  # 輸入法裡：單執行緒、低延遲
        sess = ort.InferenceSession(str(model), opts, providers=["CPUExecutionProvider"])
        itos = json.loads(vocab.read_text(encoding="utf-8"))["itos"]
        return cls(sess, itos, weight)

    def _encode(self, ctx: str, cand: str) -> tuple[list[int], list[int]]:
        enc = self.stoi
        c = [enc.get(ch, UNK) for ch in cand][: MAX_LEN - 1]
        x = [enc.get(ch, UNK) for ch in ctx[-CTX_CHARS:]]
        x = x[max(0, len(x) + len(c) + 1 - MAX_LEN) :]
        return [BOS] + x + c, [0] * (1 + len(x)) + [1] * len(c)

    def scores(self, ctx: str, cands: list[str]) -> list[float]:
        import numpy as np

        seqs = [self._encode(ctx, c) for c in cands]
        t = max(len(s) for s, _ in seqs)
        ids = np.zeros((len(seqs), t), dtype=np.int64)
        mask = np.zeros((len(seqs), t), dtype=np.float32)
        for i, (s, m) in enumerate(seqs):
            ids[i, : len(s)] = s
            mask[i, : len(m)] = m
        return self.session.run(None, {"ids": ids, "cand_mask": mask})[0].tolist()

    def rerank(self, ctx: str, cands: list) -> list:
        """cands：引擎的 Candidate（依成本排序）。只重排前 top_k 個，回傳新順序（cost 改成合併後的成本）。"""
        if len(cands) < 2:
            return cands
        head, tail = cands[: self.top_k], cands[self.top_k :]
        s = self.scores(ctx, [c.text for c in head])
        for c, sc in zip(head, s):
            c.cost = c.cost - self.weight * sc
        head.sort(key=lambda c: c.cost)
        return head + tail
