"""Candidate reranking (stage 6): uses the distilled small character-level language model to re-sort the engine's top candidates according to the preceding text.

The model is trained and exported by train/ on a GPU machine. It looks in data/reranker/ first; if that is missing it uses the copy under version control at train/out_pair_r2/.
Optional dependencies: uv sync --extra rerank (onnxruntime, numpy). Without a model or the dependencies, load() returns None and the engine works as usual.

Final cost = engine cost - weight * student score (the sum of the log probabilities of the candidate characters given the preceding text).
The input encoding must match build_packed in train/student.py: the candidates are packed into one sequence, and the preceding text is computed only once.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

log = logging.getLogger("monkime.pime")

ROOT = Path(__file__).resolve().parents[2]
MODEL_DIRS = (ROOT / "data" / "reranker", ROOT / "train" / "out_pair_r2")
DEFAULT_MODEL = next((d / "reranker.int8.onnx" for d in MODEL_DIRS if (d / "reranker.int8.onnx").exists()),
                     MODEL_DIRS[0] / "reranker.int8.onnx")
DEFAULT_VOCAB = DEFAULT_MODEL.parent / "vocab.json"
PAD, BOS, UNK = 0, 1, 2
CTX_CHARS = 32
MAX_LEN = 72


class Reranker:
    def __init__(self, session, itos: list[str], weight: float = 0.3, top_k: int = 12, share_prefix: bool = True):
        self.session = session
        self.share_prefix = share_prefix
        self.margin: float | None = 4.0  # evaluation: accuracy is the same for 3-6; 4 has the lowest median latency
        # Length compensation: per extra Chinese character (in log-probability units), see length_bonus. The s6 model
        # uses 4 (many-to-one sentences); for the s13 model 0-8 evaluate the same, so it is off. pair_r2, forum's fitting users, 0 -> 4: no difference with
        # full tones or 10% typos, 1153 -> 1160 of 1680 with 30% of the tones left out (re-measure when the model changes)
        self.cjk_bonus = 0.0
        self.stoi = {c: i for i, c in enumerate(itos)}
        self.weight = weight
        self.top_k = top_k

    @classmethod
    def load(
        cls, model: str | Path = DEFAULT_MODEL, vocab: str | Path = DEFAULT_VOCAB, weight: float = 0.3
    ) -> Reranker | None:
        model, vocab = Path(model), Path(vocab)
        if not model.exists() or not vocab.exists():
            log.warning("Reranking is off: the model files are missing (%s)", model.name)
            return None
        try:
            import onnxruntime as ort
        except ImportError as e:  # not installed, or a DLL it needs (msvcp140.dll) is missing
            log.warning("Reranking is off: onnxruntime cannot be loaded: %s", e)
            return None
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1  # inside the input method: single thread, low latency
        sess = ort.InferenceSession(str(model), opts, providers=["CPUExecutionProvider"])
        itos = json.loads(vocab.read_text(encoding="utf-8"))["itos"]
        return cls(sess, itos, weight)

    def _pack(self, ctx: str, cands: list[str]) -> dict:
        """Same as build_packed in train/student.py: <bos> context candidate1 candidate2 ...;
        each candidate sees only the context and the characters before it in its own candidate, and its position numbers restart after the context."""
        import numpy as np

        enc = self.stoi
        cs = [[enc.get(ch, UNK) for ch in c][: MAX_LEN - 1] for c in cands]
        x = [enc.get(ch, UNK) for ch in ctx[-CTX_CHARS:]]
        longest = max((len(c) for c in cs), default=0)
        x = x[max(0, len(x) + longest + 1 - MAX_LEN) :]
        prefix = [BOS] + x
        n_p = len(prefix)
        t = n_p + sum(len(c) for c in cs)
        ids = np.zeros((1, t), dtype=np.int64)
        pos = np.zeros((1, t), dtype=np.int64)
        allow = np.zeros((t, t), dtype=bool)
        ids[0, :n_p] = prefix
        pos[0, :n_p] = np.arange(n_p)
        allow[:n_p, :n_p] = np.tril(np.ones((n_p, n_p), dtype=bool))
        pred, tgt, owner = [], [], []
        o = n_p
        for k, c in enumerate(cs):
            n = len(c)
            ids[0, o : o + n] = c
            pos[0, o : o + n] = np.arange(n_p, n_p + n)
            allow[o : o + n, :n_p] = True
            allow[o : o + n, o : o + n] = np.tril(np.ones((n, n), dtype=bool))
            for j in range(n):
                pred.append(n_p - 1 if j == 0 else o + j - 1)
                tgt.append(c[j])
                owner.append(k)
            o += n
        assign = np.zeros((1, len(cs), len(tgt)), dtype=np.float32)
        assign[0, owner, np.arange(len(tgt))] = 1.0
        bias = np.where(allow, 0.0, -np.inf).astype(np.float32)[None]
        return {"ids": ids, "pos": pos, "attn_bias": bias, "pred_idx": np.array([pred], dtype=np.int64),
                "tgt": np.array([tgt], dtype=np.int64), "assign": assign}

    def scores(self, ctx: str, cands: list[str]) -> list[float]:
        return self.session.run(None, self._pack(ctx, cands))[0][0].tolist()

    def rerank(self, ctx: str, cands: list) -> list:
        """cands: the engine's Candidate objects (sorted by cost). Only the first top_k are reranked; returns the new order (cost is replaced by the merged cost)."""
        if len(cands) < 2:
            return cands
        head, tail = cands[: self.top_k], cands[self.top_k :]
        if self.margin is not None:
            # Only rerank candidates whose cost is close to the first one's: a model that is far apart cannot flip them, so skip them (when the first is far ahead, skip everything)
            near = [c for c in head if c.cost <= head[0].cost + self.margin]
            head, tail = near, head[len(near):] + tail
            if len(head) < 2:
                return cands
        texts = [c.text for c in head]
        if self.share_prefix:
            # A shared prefix gives every candidate the same score (the model reads left to right), so fold it into the context and score only the differing parts: much faster
            n = len(_common_prefix(texts))
            if 0 < n:
                ctx, texts = ctx + texts[0][:n], [t[n:] for t in texts]
        # Empty strings (the whole candidate is the shared prefix) have no characters to score: score 0
        scored = [i for i, t in enumerate(texts) if t]
        s = [0.0] * len(texts)
        if scored:
            for i, sc in zip(scored, self.scores(ctx, [texts[i] for i in scored])):
                s[i] = sc
        for c, sc, bonus in zip(head, s, self.length_bonus(texts)):
            c.cost = c.cost - self.weight * (sc + bonus)
            c.rerank = sc + bonus
        head.sort(key=lambda c: c.cost)
        return head + tail

    def length_bonus(self, texts: list[str]) -> list[float]:
        """The score is the sum of per-character log probabilities, so short candidates score higher by nature (伺服器 → 夫妻, 時候 → 後).
        The compensation is applied only between candidates with the same ASCII/alphanumeric content: each extra Chinese character adds cjk_bonus.
        Between alphanumeric and Chinese candidates (fhr ↔ 此之, 2.42.4 ↔ 豆豆) the character counts are not comparable, so nothing is added and the model's own judgment is kept."""
        if not self.cjk_bonus:
            return [0.0] * len(texts)
        sig = ["".join(ch for ch in t if ch.isascii() and not ch.isspace()) for t in texts]
        n = [sum(1 for ch in t if not ch.isascii() and not ch.isspace()) for t in texts]
        least: dict[str, int] = {}
        for g, k in zip(sig, n):
            least[g] = min(least.get(g, k), k)
        return [self.cjk_bonus * (k - least[g]) for g, k in zip(sig, n)]


def _common_prefix(texts: list[str]) -> str:
    if not texts:
        return ""
    lo, hi = min(texts), max(texts)
    i = 0
    while i < len(lo) and i < len(hi) and lo[i] == hi[i]:
        i += 1
    return lo[:i]
