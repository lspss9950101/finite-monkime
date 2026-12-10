"""學生模型：小型字級因果 Transformer。

分數 = 候選每個字在「前文」之下的 log 機率總和：
    <bos> 前文 候選  ->  sum log P(候選第 i 字 | <bos> 前文 候選前 i-1 字)
同一組候選共用前文，只比較彼此的分數高低（listwise），所以不需要長度正規化。
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F

PAD, BOS, UNK = 0, 1, 2
SPECIALS = ["<pad>", "<bos>", "<unk>"]
CTX_CHARS = 32
MAX_LEN = 72  # 1 + 前文 32 + 候選（最多約 30 字，含英文時更長就截斷前文）


@dataclass
class StudentConfig:
    vocab_size: int = 8000
    d_model: int = 256
    n_layers: int = 4
    n_heads: int = 4
    d_ff: int = 1024
    max_len: int = MAX_LEN
    dropout: float = 0.1


class Vocab:
    def __init__(self, chars: list[str]):
        self.itos = SPECIALS + chars
        self.stoi = {c: i for i, c in enumerate(self.itos)}

    def __len__(self) -> int:
        return len(self.itos)

    def encode(self, text: str) -> list[int]:
        return [self.stoi.get(c, UNK) for c in text]

    def save(self, path: Path) -> None:
        path.write_text(json.dumps({"itos": self.itos}, ensure_ascii=False), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> Vocab:
        itos = json.loads(path.read_text(encoding="utf-8"))["itos"]
        v = cls([])
        v.itos = itos
        v.stoi = {c: i for i, c in enumerate(itos)}
        return v


def build_sequence(vocab: Vocab, ctx: str, cand: str, max_len: int = MAX_LEN) -> tuple[list[int], list[int]]:
    """(ids, 候選位置遮罩)。太長時先截前文。"""
    c = vocab.encode(cand)[: max_len - 1]
    x = vocab.encode(ctx[-CTX_CHARS:])
    x = x[max(0, len(x) + len(c) + 1 - max_len) :]
    ids = [BOS] + x + c
    mask = [0] * (1 + len(x)) + [1] * len(c)
    return ids, mask


class Block(nn.Module):
    def __init__(self, cfg: StudentConfig):
        super().__init__()
        self.ln1 = nn.LayerNorm(cfg.d_model)
        self.attn = nn.MultiheadAttention(cfg.d_model, cfg.n_heads, dropout=cfg.dropout, batch_first=True)
        self.ln2 = nn.LayerNorm(cfg.d_model)
        self.ff = nn.Sequential(
            nn.Linear(cfg.d_model, cfg.d_ff), nn.GELU(), nn.Linear(cfg.d_ff, cfg.d_model), nn.Dropout(cfg.dropout)
        )

    def forward(self, x: torch.Tensor, causal: torch.Tensor) -> torch.Tensor:
        h = self.ln1(x)
        a, _ = self.attn(h, h, h, attn_mask=causal, need_weights=False)
        x = x + a
        return x + self.ff(self.ln2(x))


class Student(nn.Module):
    def __init__(self, cfg: StudentConfig):
        super().__init__()
        self.cfg = cfg
        self.tok = nn.Embedding(cfg.vocab_size, cfg.d_model, padding_idx=PAD)
        self.pos = nn.Embedding(cfg.max_len, cfg.d_model)
        self.blocks = nn.ModuleList(Block(cfg) for _ in range(cfg.n_layers))
        self.ln = nn.LayerNorm(cfg.d_model)
        self.drop = nn.Dropout(cfg.dropout)
        self.apply(self._init)

    @staticmethod
    def _init(m: nn.Module) -> None:
        if isinstance(m, (nn.Linear, nn.Embedding)):
            nn.init.normal_(m.weight, std=0.02)
        if isinstance(m, nn.Linear) and m.bias is not None:
            nn.init.zeros_(m.bias)

    def logits(self, ids: torch.Tensor) -> torch.Tensor:
        t = ids.shape[1]
        pos = torch.arange(t, device=ids.device)
        x = self.drop(self.tok(ids) + self.pos(pos))
        causal = torch.triu(torch.full((t, t), float("-inf"), device=ids.device), diagonal=1)
        for b in self.blocks:
            x = b(x, causal)
        return self.ln(x) @ self.tok.weight.T  # 輸出層與輸入 embedding 共用

    def token_logprobs(self, ids: torch.Tensor) -> torch.Tensor:
        """每個位置（從第 2 個 token 起）的 log P(該 token | 之前)。shape (B, T-1)。"""
        logp = F.log_softmax(self.logits(ids[:, :-1]).float(), dim=-1)
        return logp.gather(-1, ids[:, 1:].unsqueeze(-1)).squeeze(-1)

    def score(self, ids: torch.Tensor, cand_mask: torch.Tensor) -> torch.Tensor:
        """候選分數 = 候選字的 log 機率總和。shape (B,)。"""
        return (self.token_logprobs(ids) * cand_mask[:, 1:]).sum(-1)

    def save(self, path: Path) -> None:
        torch.save({"config": asdict(self.cfg), "state": self.state_dict()}, path)

    @classmethod
    def load(cls, path: Path, map_location: str = "cpu") -> Student:
        ck = torch.load(path, map_location=map_location)
        m = cls(StudentConfig(**ck["config"]))
        m.load_state_dict(ck["state"])
        return m


def n_params(m: nn.Module) -> str:
    n = sum(p.numel() for p in m.parameters())
    return f"{n / 1e6:.1f}M"


def cosine_lr(step: int, total: int, warmup: int, peak: float) -> float:
    if step < warmup:
        return peak * step / max(warmup, 1)
    return peak * 0.5 * (1 + math.cos(math.pi * (step - warmup) / max(total - warmup, 1)))
