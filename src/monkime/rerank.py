"""候選重排（第 6 階段）：用蒸餾出的小型字級語言模型，依前文重新排序引擎的前幾名候選。

模型由 train/ 在 GPU 機器上訓練、匯出；先找 data/reranker/，沒有就用版控裡的 train/out_pt_s13/。
需要選用依賴：uv sync --extra rerank（onnxruntime、numpy）；沒有模型或依賴時 load() 回傳 None，引擎照常運作。

最終成本 = 引擎成本 - weight * 學生分數（候選字在前文之下的 log 機率總和）。
輸入編碼必須和 train/student.py 的 build_packed 一致：同一組候選打包成一條序列，前文只算一次。
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODEL_DIRS = (ROOT / "data" / "reranker", ROOT / "train" / "out_pt_s13")
DEFAULT_MODEL = next((d / "reranker.int8.onnx" for d in MODEL_DIRS if (d / "reranker.int8.onnx").exists()),
                     MODEL_DIRS[0] / "reranker.int8.onnx")
DEFAULT_VOCAB = DEFAULT_MODEL.parent / "vocab.json"
PAD, BOS, UNK = 0, 1, 2
CTX_CHARS = 32
MAX_LEN = 72


class Reranker:
    def __init__(self, session, itos: list[str], weight: float = 0.3, top_k: int = 8, share_prefix: bool = True):
        self.session = session
        self.share_prefix = share_prefix
        self.margin: float | None = 4.0  # 評測：3–6 準確率都一樣，4 中位延遲最低
        # 長度補償：每多一個中文字（log 機率單位），見 length_bonus。s6 模型用 4（多對 1 句）；
        # s13 模型 0–8 評測都一樣、巴哈模擬 4 反而錯 1 句，所以關掉（換模型時再量）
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

    def _pack(self, ctx: str, cands: list[str]) -> dict:
        """與 train/student.py 的 build_packed 相同：<bos> 前文 候選1 候選2 …；
        每個候選只看得到前文與自己前面的字，位置編號在前文之後重新起算。"""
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
        """cands：引擎的 Candidate（依成本排序）。只重排前 top_k 個，回傳新順序（cost 改成合併後的成本）。"""
        if len(cands) < 2:
            return cands
        head, tail = cands[: self.top_k], cands[self.top_k :]
        if self.margin is not None:
            # 只重排成本和第一名接近的：差太多的模型也翻不過來，不用算（第一名遙遙領先時整個跳過）
            near = [c for c in head if c.cost <= head[0].cost + self.margin]
            head, tail = near, head[len(near):] + tail
            if len(head) < 2:
                return cands
        texts = [c.text for c in head]
        if self.share_prefix:
            # 共同開頭對每個候選的分數都一樣（模型由左往右），併進前文，只算不同的部分：快很多
            n = len(_common_prefix(texts))
            if 0 < n:
                ctx, texts = ctx + texts[0][:n], [t[n:] for t in texts]
        # 剩下空字串的（整個就是共同開頭）沒有要評分的字：分數 0
        scored = [i for i, t in enumerate(texts) if t]
        s = [0.0] * len(texts)
        if scored:
            for i, sc in zip(scored, self.scores(ctx, [texts[i] for i in scored])):
                s[i] = sc
        for c, sc, bonus in zip(head, s, self.length_bonus(texts)):
            c.cost = c.cost - self.weight * (sc + bonus)
        head.sort(key=lambda c: c.cost)
        return head + tail

    def length_bonus(self, texts: list[str]) -> list[float]:
        """分數是每個字 log 機率的總和：字少的天生分數高（伺服器 → 夫妻、時候 → 後）。
        只在英數字內容相同的候選之間補：每多一個中文字補 cjk_bonus。英數字和中文之間（fhr ↔ 此之、
        2.42.4 ↔ 豆豆）字數本來就不能比，不補，照模型原本的判斷。"""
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
