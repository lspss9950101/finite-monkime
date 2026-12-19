"""Online learning: a few engine weights adjusted per user from each committed sentence (docs/weights.md, 「線上學習」).

Offline learning gives the weights of the average user; the ones that differ most between people are kept here and nudged by
SGD on every commit: how much a syllable typed without a tone costs (toneless), a space right after it (space_after_toneless),
the bigram LM and reranker weights, and the multiplier of all typo costs (typo, which replaces typo.TypoRate).

- Signal: the N-best of the sentence's keys (no constraints, as its first conversion) and the committed text as the answer; one
  step on the bounded log-likelihood of the answer. A sentence the user corrected counts fully; one committed untouched counts
  `accept_weight` (an error the user did not notice would be learned as right). A sentence whose answer is not in the N-best
  is skipped (picked from far down, a typo the N-best does not reach).
- Parameters: θ = log(w / w0), w0 the engine's values at start (the global weights); Adagrad per parameter, L2 pulling θ back
  to 0 (with little data the values stay global), clamped to ×1/4…×4. Only θ and the Adagrad sums are saved (in the user
  model), so retrained global weights keep the user's offsets. Undo of the commit puts θ back.
- Features: what d cost / d log w is for each candidate, read straight from its segments (features.explain is for development
  only; tests compare the two).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .bopomofo import KEY_TO_SYMBOL, KEY_TO_TONE

PARAMS = ("toneless", "space_after_toneless", "lm_bigram", "rerank", "typo")
CLAMP = math.log(4)


@dataclass
class OnlineConfig:
    lr: float = 0.05
    l2: float = 0.01
    cap: float = 3.0  # bounded loss: a sentence the N-best gets badly wrong moves the weights no more than a moderate one
    accept_weight: float = 0.5  # a sentence committed without any correction


def _base(engine) -> dict[str, float]:
    rr = engine.reranker
    return {
        "toneless": engine.config.toneless_penalty,
        "space_after_toneless": engine.config.space_after_toneless,
        "lm_bigram": engine.lm.config.weight if engine.lm is not None else 0.0,
        "rerank": rr.weight if rr is not None else 0.0,
        "typo": engine.config.typo_scale,
    }


def gradients(engine, keys: str, cand, prev: str | None) -> dict[str, float]:
    """d cost / d log w of one Engine.convert candidate for each parameter (= that parameter's share of the cost)."""
    cfg = engine.config
    lm = engine.lm
    out = dict.fromkeys(PARAMS, 0.0)
    p = prev
    for seg in cand.segments:
        if seg.kind == "zh":
            body = keys[seg.start : seg.end]
            toned = sum(1 for c in body if c in KEY_TO_TONE)  # each syllable ends in at most one tone key
            out["toneless"] += cfg.toneless_penalty * max(0, len(seg.reading) - toned)
            if seg.typo:
                out["typo"] += seg.typo_cost - _unscaled(engine, keys, seg)
        elif seg.kind == "space" and seg.start > 0 and keys[seg.start - 1] in KEY_TO_SYMBOL:
            if abs(seg.cost - cfg.space_cost - cfg.space_after_toneless) < 1e-9:
                out["space_after_toneless"] += cfg.space_after_toneless
        if lm is not None and seg.kind in ("zh", "abbrev"):
            out["lm_bigram"] -= lm.config.weight * lm.log_ratio(p, seg.text)
        p = seg.text
    rr = engine.reranker
    if rr is not None:
        out["rerank"] = -rr.weight * (cand.rerank or 0.0)
    return out


def _unscaled(engine, keys: str, seg) -> float:
    """The part of seg.typo_cost the typo multiplier does not scale: a dropped tone after an extra key (typo_untoned_drop) and
    symbols typed in another order on the syllables that were not corrected. Found on the syllable path the lattice used."""
    from .bopomofo import format_syllable

    descs = tuple(d for d in seg.typo if d[0] != "tone")  # () for a wrong tone alone: its syllables can still be in another order
    syl = engine.syllable_edges(keys)
    n = len(seg.reading)
    best = None

    def walk(pos: int, path: tuple) -> None:
        nonlocal best
        if best is not None:
            return
        if len(path) == n:
            if pos == seg.end and tuple(e[4] for e in path if e[4] is not None) == descs:
                best = path
            return
        if pos >= len(keys):
            return
        for e in syl[pos]:
            if format_syllable(e[1], e[2]) == seg.reading[len(path)]:
                walk(e[0], path + (e,))

    walk(seg.start, ())
    if best is None:
        return 0.0
    cfg = engine.config
    return sum(
        (cfg.typo_untoned_drop if e[2] is None and e[4][0] in ("over", "ins") else 0.0) if e[4] is not None else e[3]
        for e in best
    )


class OnlineWeights:
    """The per-user part, kept in the user model. attach() binds it to the engine; observe() takes one commit's step and applies it."""

    def __init__(self, config: OnlineConfig | None = None):
        self.config = config or OnlineConfig()
        self.theta = dict.fromkeys(PARAMS, 0.0)
        self.G = dict.fromkeys(PARAMS, 1e-6)
        self.steps = 0
        self.engine = None
        self.w0: dict[str, float] = {}

    # ---- engine ----

    def attach(self, engine) -> None:
        """Remember the engine's own values once (the global weights; several user models may share an engine only one at a time)
        and apply this user's offsets. TypoRate is switched off: the typo multiplier is learned here."""
        if not hasattr(engine, "_online_base"):
            engine._online_base = _base(engine)
        self.engine = engine
        self.w0 = dict(engine._online_base)
        engine.typo_rate = None
        self.apply()

    def detach(self) -> None:
        """Put the engine's own values back."""
        if self.engine is not None:
            self._write(self.w0)
            self.engine = None

    def value(self, k: str) -> float:
        return self.w0[k] * math.exp(self.theta[k])

    def values(self) -> dict[str, float]:
        return {k: self.value(k) for k in PARAMS} if self.w0 else {}

    def apply(self) -> None:
        if self.engine is not None:
            self._write({k: self.value(k) for k in PARAMS})

    def _write(self, w: dict[str, float]) -> None:
        e = self.engine
        e.config.toneless_penalty = w["toneless"]
        e.config.space_after_toneless = w["space_after_toneless"]
        if e.lm is not None:
            e.lm.config.weight = w["lm_bigram"]
        if e.reranker is not None:
            e.reranker.weight = w["rerank"]
        e.config.typo_scale = w["typo"]
        e._memo_keys = None  # costs are cached per keys

    # ---- learning ----

    def observe(self, keys: str, answer: str, prev: str | None, corrected: bool, **convert) -> bool:
        """One commit: decode keys again without constraints (its first conversion, with the weights it was typed with) and take a
        step toward the committed text. Returns False when nothing was learned."""
        e = self.engine
        if e is None or not keys or not answer:
            return False
        rr = e.reranker
        n = max(rr.top_k if rr is not None else 0, 8)
        cands = e.convert(keys, n=n, prev=prev, **convert)
        if any(c.rerank is not None for c in cands):
            # Only the candidates close to the first are reranked (Reranker.margin): their costs carry −weight × score and the
            # others' do not, so the two cannot be compared. Learn among the reranked ones
            cands = [c for c in cands if c.rerank is not None]
        want = answer.replace(" ", "")
        label = next((i for i, c in enumerate(cands) if c.text.replace(" ", "") == want), -1)
        if label < 0 or len(cands) < 2:
            return False
        cost = [c.cost for c in cands]
        lo = min(cost)
        z = sum(math.exp(-(c - lo)) for c in cost)
        p = [math.exp(-(c - lo)) / z for c in cost]
        nll = cost[label] - lo + math.log(z)
        weight = (1.0 if corrected else self.config.accept_weight) * (1 - math.tanh(nll / self.config.cap) ** 2)
        if weight <= 0:
            return False
        d = [gradients(e, keys, c, prev) for c in cands]
        for k in PARAMS:
            g = weight * (d[label][k] - sum(pi * di[k] for pi, di in zip(p, d)))
            g += self.config.l2 * self.theta[k]
            self.G[k] += g * g
            self.theta[k] = min(CLAMP, max(-CLAMP, self.theta[k] - self.config.lr * g / math.sqrt(self.G[k])))
        self.steps += 1
        self.apply()
        return True

    # ---- saving ----

    def snapshot(self) -> tuple:
        return dict(self.theta), dict(self.G), self.steps

    def restore(self, snap: tuple) -> None:
        theta, G, steps = snap
        self.theta, self.G, self.steps = dict(theta), dict(G), steps
        self.apply()

    def dump(self) -> dict:
        return {"theta": self.theta, "G": self.G, "steps": self.steps}

    @classmethod
    def from_dump(cls, data: dict | None) -> OnlineWeights:
        m = cls()
        if data:
            m.theta.update({k: v for k, v in data.get("theta", {}).items() if k in PARAMS})
            m.G.update({k: v for k, v in data.get("G", {}).items() if k in PARAMS})
            m.steps = data.get("steps", 0)
        return m
