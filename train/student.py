"""Student model: a small character-level causal Transformer.

Score = the sum of log probabilities of each candidate's characters given the preceding text:
    <bos> context candidate  ->  sum log P(candidate char i | <bos> context, candidate chars 1..i-1)
All candidates of one case share the same preceding text, and only their relative scores are compared (listwise), so no length normalization is needed.

Inference (score_packed) packs all candidates of one case into one sequence: <bos> context candidate1 candidate2 ..., and the context is computed only once.
Each candidate sees only the context and the characters before it within its own candidate; position numbers restart after the context, so the scores are the same as the one-by-one computation (score).
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

PAD, BOS, UNK = 0, 1, 2
SPECIALS = ["<pad>", "<bos>", "<unk>"]
CTX_CHARS = 32
MAX_LEN = 72  # 1 + context 32 + candidate (up to about 30 characters; when English makes it longer, the context is truncated)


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
    """(ids, candidate position mask). When too long, the context is truncated first."""
    c = vocab.encode(cand)[: max_len - 1]
    x = vocab.encode(ctx[-CTX_CHARS:])
    x = x[max(0, len(x) + len(c) + 1 - max_len) :]
    ids = [BOS] + x + c
    mask = [0] * (1 + len(x)) + [1] * len(c)
    return ids, mask


@dataclass
class Packed:
    """Pack one case's candidates into one sequence (numpy arrays, batch dimension = 1)."""

    ids: np.ndarray  # (1, T) int64: <bos> context candidate1 candidate2 ...
    pos: np.ndarray  # (1, T) int64: position numbers; each candidate restarts from the context length
    attn_bias: np.ndarray  # (1, T, T) float32: 0 = visible, -inf = not visible
    pred_idx: np.ndarray  # (1, N) int64: position that predicts the n-th candidate character (the position before it)
    tgt: np.ndarray  # (1, N) int64: the n-th candidate character
    assign: np.ndarray  # (1, K, N) float32: 1 when the n-th candidate character belongs to the k-th candidate


def build_packed(vocab: Vocab, ctx: str, cands: list[str], max_len: int = MAX_LEN) -> Packed:
    """Pack the candidates of one case. The context is truncated according to the longest candidate (same rule as build_sequence, but based on the longest candidate)."""
    cs = [vocab.encode(c)[: max_len - 1] for c in cands]
    x = vocab.encode(ctx[-CTX_CHARS:])
    longest = max((len(c) for c in cs), default=0)
    x = x[max(0, len(x) + longest + 1 - max_len) :]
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
    return Packed(ids, pos, bias, np.array([pred], dtype=np.int64), np.array([tgt], dtype=np.int64), assign)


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
        x = x + self._attend(h, causal)
        return x + self.ff(self.ln2(x))

    def _attend(self, h: torch.Tensor, mask: torch.Tensor) -> torch.Tensor:
        """Same computation as nn.MultiheadAttention (same weights), but written out explicitly:
        nn.MultiheadAttention fixes its shapes when exported to ONNX, so changing the number of candidates or their length would make it fail to run.
        mask: (T, T) or (B * heads, T, T) additive mask (0 / -inf)."""
        a = self.attn
        b, t, d = h.shape
        nh = a.num_heads
        q, k, v = F.linear(h, a.in_proj_weight, a.in_proj_bias).chunk(3, dim=-1)
        q, k, v = (z.reshape(b, t, nh, d // nh).transpose(1, 2) for z in (q, k, v))  # (B, H, T, Dh)
        att = (q @ k.transpose(-1, -2)) * (d // nh) ** -0.5
        att = att + (mask if mask.dim() == 2 else mask.reshape(b, nh, t, t))
        att = F.dropout(att.softmax(-1), a.dropout, self.training)
        o = (att @ v).transpose(1, 2).reshape(b, t, d)
        return a.out_proj(o)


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
        return self.ln(x) @ self.tok.weight.T  # the output layer shares weights with the input embedding

    def token_logprobs(self, ids: torch.Tensor) -> torch.Tensor:
        """log P(this token | the tokens before it) at each position (from the 2nd token on). shape (B, T-1)."""
        logp = F.log_softmax(self.logits(ids[:, :-1]).float(), dim=-1)
        return logp.gather(-1, ids[:, 1:].unsqueeze(-1)).squeeze(-1)

    def score_packed(self, ids: torch.Tensor, pos: torch.Tensor, attn_bias: torch.Tensor, pred_idx: torch.Tensor,
                     tgt: torch.Tensor, assign: torch.Tensor) -> torch.Tensor:
        """Scores of the packed candidates (see Packed). shape (B, K)."""
        x = self.drop(self.tok(ids) + self.pos(pos))
        mask = attn_bias.repeat_interleave(self.cfg.n_heads, dim=0)  # (B * heads, T, T)
        for b in self.blocks:
            x = b(x, mask)
        h = self.ln(x)
        h = h.gather(1, pred_idx.unsqueeze(-1).expand(-1, -1, h.shape[-1]))  # (B, N, d)
        logp = F.log_softmax((h @ self.tok.weight.T).float(), dim=-1)
        lp = logp.gather(-1, tgt.unsqueeze(-1)).squeeze(-1)  # (B, N)
        return (assign @ lp.unsqueeze(-1)).squeeze(-1)

    def score(self, ids: torch.Tensor, cand_mask: torch.Tensor) -> torch.Tensor:
        """Candidate score = sum of the log probabilities of the candidate's characters. shape (B,)."""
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
