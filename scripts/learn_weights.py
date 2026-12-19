"""Learn the engine's weights from the Bahamut simulation (docs/weights.md, "統一成 log-linear", step 3). For development only.

    uv run python scripts/learn_weights.py collect --out w0.npz [--weights w.json] [--per-user 400] [--jobs 14]
    uv run python scripts/learn_weights.py fit w0.npz [w1.npz ...] --out w1.json [--l2 0.01]
    uv run python scripts/learn_weights.py eval --weights w1.json [w2.json ...] [--split holdout] [--per-user 1000] [--jobs 14]

collect: runs the simulation (forum users outside the evaluation, split "learn", learning on, prequential) under several typing conditions. When a sentence has been typed,
the same convert() call that gives Session.best is asked for its N-best; each candidate is taken apart with features.explain and the
one that is the reference sentence is the label. The weights the simulation runs with are --weights (default: the current ones), so
after a fit, collect again with the new weights: pruning depends on the weights, so the N-best changes too.
fit: conditional log-likelihood of the label over the N-best, P ∝ exp(−cost), with w = exp(θ) (weights stay positive) and an L2 pull of
θ toward the weights the data was collected with. Weights outside LEARN (and FIXED features) are a fixed offset.
eval: simulation with the weights vs the current ones, paired by user, per condition.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import time
import zlib
from dataclasses import replace
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from monkime import features as F  # noqa: E402
from monkime import simulate as S  # noqa: E402
from monkime.learning import LearnConfig  # noqa: E402
from monkime.session import BEFORE, Session  # noqa: E402

# Also used as thresholds or inside composites (smart punctuation, "is this English"), so a feature does not show all they do
NOT_LEARNED = {"raw", "literal", "en_oov"}
LEARN = [n for n in F.WEIGHTS if n not in NOT_LEARNED]
# The N-best is the reranker's head (top_k), every candidate scored by it: the margin gate ("within 4 of the first") is off when
# collecting, so rerank is an ordinary feature. A weights file may set "_margin" (null = off); eval of the current weights keeps 4.

FIT = ROOT / "user_data" / "cw" / "fit"  # users/*.tsv of forum users that are not the evaluation's

CONDITIONS = {
    "clean": {},
    "typo": {"noise": 0.08, "habits": 2, "adapt": True},
    "drop": {"tone_drop": 0.5},
    "notone": {"no_tone": True},
}


# ---- workers ----

_W: dict[str, float] = {}
_CAP: dict = {}


def _init(weights: dict[str, float], capture: bool) -> None:
    S._worker_init()
    engine = S._WORKER[0]
    engine.lm, engine.reranker = S._LM, S._RR
    _W.clear()
    _W.update({k: v for k, v in weights.items() if k in F.WEIGHTS})
    F.set_weights(engine, {k: v for k, v in _W.items() if F.WEIGHTS[k].owner != "learn"})
    if "_margin" in weights and S._RR is not None:
        S._RR.margin = weights["_margin"]
    # simulate_user restores the engine config and reranker from the values it first sees: these
    if capture:
        _patch()


def _learn_config() -> LearnConfig:
    cfg = LearnConfig()
    for k, v in _W.items():
        if F.WEIGHTS[k].owner == "learn":
            setattr(cfg, F.WEIGHTS[k].attr, v)
    return cfg


def _patch() -> None:
    best = Session.best.fget
    sentence = S.simulate_sentence

    def captured_best(self):
        if self._best is None and _CAP.get("keys") == self.keys and not self.constraints:
            _CAP["keys"] = None
            _record(self)
        return best(self)

    def captured_sentence(session, text, units, *a, **kw):
        if _ONLINE is not None:
            _ONLINE.step(session.engine)
        _CAP["keys"] = "".join(k for _, k in units)
        _CAP["ref"] = text.replace(" ", "")
        _CAP["units"] = units
        return sentence(session, text, units, *a, **kw)

    Session.best = property(captured_best)
    S.simulate_sentence = captured_sentence


def _record(session) -> None:
    """The N-best of the call that gives Session.best, with features. When the reference is not in it, it is decoded with the
    reference's segmentation as constraints and added at the end (label = that row): otherwise a weight that pushes the right
    answer out of the N-best would only make the sentence leave the data, never count against it."""
    from monkime.engine import Constraint

    engine = session.engine
    keys = session.keys
    ref = _CAP["ref"]
    kw = dict(prev=session.prev_context, before=session.text_before()[-BEFORE:],
              after=session.after_text, avoid=session._avoid())
    rr = engine.reranker
    cands = engine.convert(keys, n=rr.top_k, scorer=session.user, **kw)
    w = F.weights(engine, session.user)
    feats = [F.explain(engine, keys, c, session.user, **kw) for c in cands]
    label = next((i for i, c in enumerate(cands) if c.text.replace(" ", "") == ref), -1)
    oracle = False
    if label < 0:
        cons, pos = [], 0
        for text, k in _CAP["units"]:
            cons.append(Constraint(pos, pos + len(k), text))
            pos += len(k)
        found = engine.convert(keys, n=1, constraints=cons, scorer=session.user, **kw)
        if found and found[0].text.replace(" ", "") == ref:
            f = F.explain(engine, keys, found[0], session.user, constraints=tuple(cons), **kw)
            if "forced" not in f:
                cands.append(found[0])
                feats.append(f)
                label = len(cands) - 1
                oracle = True
    # every row scored by the reranker (a constant shift from a shorter common prefix does not change the softmax)
    top_k = rr.top_k
    rr.top_k = len(cands)
    try:
        for f, r in zip(feats, F.rerank_features(engine, session.context_text, cands)):
            f.update(r)
    finally:
        rr.top_k = top_k
    rows = []
    for f in feats:
        row = [f.get(n, 0.0) for n in LEARN]
        row.append(sum(w[k] * v for k, v in f.items() if k not in LEARN))  # fixed offset
        rows.append(row)
    _CAP["out"].append((np.array(rows, dtype=np.float64), label, oracle))
    if _ONLINE is not None and label >= 0:
        _ONLINE.gradient(feats, label, w)


# ---- online learning (per user, while typing) ----

TYPO_SCALED = [n for n in F.WEIGHTS if n.startswith("typo_") and n != "typo_untoned_drop"]


class Online:
    """A few weights learned per user from each committed sentence: SGD on the bounded log-likelihood of the committed text over
    the N-best of its first conversion, θ = log w, Adagrad, L2 pull toward the global weights, clamped to ×1/4…×4 of them.
    "typo" is engine.config.typo_scale, the multiplier of all typo costs (what TypoRate adapts now)."""

    PARAMS = ("toneless", "space_after_toneless", "lm_bigram", "rerank", "typo")

    def __init__(self, global_w: dict, lr: float, l2: float, cap: float = 3.0, every: str = ""):
        self.w0 = {k: (1.0 if k == "typo" else global_w[k]) for k in self.PARAMS}
        self.theta = {k: 0.0 for k in self.PARAMS}  # log(w / w0)
        self.G = {k: 1e-6 for k in self.PARAMS}
        self.lr, self.l2, self.cap = lr, l2, cap
        self.pending: dict | None = None

    def value(self, k: str) -> float:
        return self.w0[k] * math.exp(self.theta[k])

    def gradient(self, feats: list[dict], label: int, w: dict) -> None:
        cost = np.array([sum(w[k] * v for k, v in f.items()) for f in feats])
        p = np.exp(-(cost - cost.min()))
        p /= p.sum()
        nll = float(cost[label] - cost.min() + math.log(np.exp(-(cost - cost.min())).sum()))
        damp = 1 - math.tanh(nll / self.cap) ** 2
        g = {}
        for k in self.PARAMS:
            names = TYPO_SCALED if k == "typo" else (k,)
            d = np.array([sum(w[n] * f.get(n, 0.0) for n in names) for f in feats])  # d cost / d log w
            g[k] = damp * float(d[label] - p @ d)
        self.pending = g

    def step(self, engine) -> None:
        if self.pending is not None:
            for k, g in self.pending.items():
                g += self.l2 * self.theta[k]
                self.G[k] += g * g
                self.theta[k] = min(math.log(4), max(-math.log(4), self.theta[k] - self.lr * g / math.sqrt(self.G[k])))
            self.pending = None
        cfg = engine.config
        cfg.toneless_penalty = self.value("toneless")
        cfg.space_after_toneless = self.value("space_after_toneless")
        engine.lm.config.weight = self.value("lm_bigram")
        engine.reranker.weight = self.value("rerank")
        cfg.typo_scale = self.value("typo")
        engine._memo_keys = None


_ONLINE: Online | None = None


def _online_user(args):
    global _ONLINE
    user, cond, per_user, corpus, lr, l2 = args
    _CAP["out"] = []
    _ONLINE = Online(_W, lr, l2)
    opts = S.SimOptions(corpus=corpus, per_user=per_user, config=_learn_config(), **{**CONDITIONS[cond], "adapt": False})
    t, _, _ = S.simulate_user(S._WORKER[0], S._WORKER[1], user, opts)
    _CAP.pop("out")
    learned = {k: round(_ONLINE.value(k), 3) for k in Online.PARAMS}
    _ONLINE = None
    return user, cond, (t.first_correct, t.sentences, t.actions), learned


def _collect_user(args):
    user, cond, per_user, corpus = args
    _CAP["out"] = []
    opts = S.SimOptions(corpus=corpus, per_user=per_user, config=_learn_config(), **CONDITIONS[cond])
    t, _, _ = S.simulate_user(S._WORKER[0], S._WORKER[1], user, opts)
    return user, cond, _CAP.pop("out"), (t.first_correct, t.sentences, t.actions)


def _run_user(args):
    user, cond, per_user, corpus = args
    opts = S.SimOptions(corpus=corpus, per_user=per_user, config=_learn_config(), **CONDITIONS[cond])
    t, _, _ = S.simulate_user(S._WORKER[0], S._WORKER[1], user, opts)
    return user, cond, (t.first_correct, t.sentences, t.actions)


def _corpus(split: str) -> str:
    """learn and dev: the forum's users outside the evaluation (--fit-users); sim and holdout are the evaluation's, only to check at the end."""
    return str(FIT) if split in ("learn", "dev") else "bahamut"


def _users(split: str, n: int) -> list[str]:
    if split in ("learn", "dev"):  # by a hash of the code: the same split every time
        users = sorted(f.stem for f in (FIT / "users").glob("*.tsv"))
        users = [u for u in users if (zlib.crc32(u.encode()) % 100 < 65) == (split == "learn")]
        return users[:n] if n else users
    manifest = json.loads((S.CORPUS / "manifest.json").read_text(encoding="utf-8"))
    users = [x["user"] for x in sorted(manifest[split], key=lambda x: -x["chunks"])]
    return users[:n] if n else users


def _pool(weights, capture, jobs):
    from concurrent.futures import ProcessPoolExecutor

    return ProcessPoolExecutor(max_workers=jobs, initializer=_init, initargs=(weights, capture))


def current_weights() -> dict[str, float]:
    from monkime import Dictionary, Engine, EnglishLexicon
    from monkime.learning import UserModel
    from monkime.lm import BigramLM
    from monkime.rerank import Reranker

    e = Engine(Dictionary.load(), EnglishLexicon.load(), lm=BigramLM.load(), reranker=Reranker.load())
    w = F.weights(e, UserModel())
    return {k: w[k] for k in F.WEIGHTS}


def _load_weights(path: Path | None, margin_off: bool = True) -> dict:
    w: dict = current_weights()
    if margin_off:
        w["_margin"] = None
    if path is not None:
        w.update(json.loads(path.read_text(encoding="utf-8")))
    return w


# ---- commands ----

def collect(args) -> None:
    w = _load_weights(args.weights)
    users = _users("learn", args.users)
    conds = args.conds.split(",")
    tasks = [(u, c, args.per_user, _corpus("learn")) for c in conds for u in users]
    X: list[np.ndarray] = []
    y, cond_of, oracles = [], [], []
    score = {c: [0, 0, 0] for c in conds}
    t0 = time.time()
    with _pool(w, True, args.jobs) as pool:
        for user, cond, out, (right, n, actions) in pool.map(_collect_user, tasks):
            for rows, label, oracle in out:
                X.append(rows)
                y.append(label)
                cond_of.append(cond)
                oracles.append(oracle)
            s = score[cond]
            s[0] += right
            s[1] += n
            s[2] += actions
    k = max(len(r) for r in X)
    n_feat = len(LEARN) + 1
    data = np.zeros((len(X), k, n_feat))
    mask = np.zeros((len(X), k), dtype=bool)
    for i, rows in enumerate(X):
        data[i, : len(rows)] = rows
        mask[i, : len(rows)] = True
    np.savez_compressed(args.out, X=data, mask=mask, y=np.array(y), cond=np.array(cond_of),
                        names=np.array(LEARN), w=np.array([w[n] for n in LEARN]), oracle=np.array(oracles))
    y_ = np.array(y)
    print(f"{len(X)} sentences, label in the N-best: {np.mean((y_ >= 0) & ~np.array(oracles)):.1%},"
          f" added by constraints: {np.mean(oracles):.1%}, none: {np.mean(y_ < 0):.1%} ({time.time() - t0:.0f} s)")
    for c, (right, n, actions) in score.items():
        print(f"  {c:8} right first time {right / max(n, 1):.1%}  actions {actions / max(n, 1):.3f}")


def fit(args) -> None:
    parts = [np.load(p) for p in args.data]
    names = list(parts[0]["names"])
    assert names == LEARN, "collected with another set of weights to learn"
    X = np.concatenate([p["X"] for p in parts])
    mask = np.concatenate([p["mask"] for p in parts])
    y = np.concatenate([p["y"] for p in parts])
    w_data = parts[-1]["w"]
    oracle = np.concatenate([p["oracle"] if "oracle" in p else np.zeros(len(p["y"]), bool) for p in parts])
    keep = (y >= 0) & ~(oracle & args.no_oracle)
    X, mask, y, oracle = X[keep], mask[keep], y[keep], oracle[keep]
    n = len(y)
    theta0 = np.log(w_data)
    theta = theta0.copy()
    L = len(LEARN)
    rows = np.arange(n)

    frozen = np.array([any(p and str(k).startswith(p) for p in args.freeze.split(",")) for k in LEARN])

    def loss_grad(theta):
        w = np.exp(theta)
        cost = X[..., :L] @ w + X[..., L]
        cost = np.where(mask, cost, np.inf)
        lo = cost.min(axis=1, keepdims=True)
        e = np.where(mask, np.exp(-(cost - lo)), 0.0)
        z = e.sum(axis=1)
        p = e / z[:, None]
        nll = cost[rows, y] - lo[:, 0] + np.log(z)
        g_i = X[rows, y, :L] - np.einsum("nk,nkf->nf", p, X[..., :L])
        if args.cap:  # bounded: a sentence far from right stops pulling (cap·tanh(nll/cap))
            t = np.tanh(nll / args.cap)
            nll, g_i = args.cap * t, g_i * (1 - t * t)[:, None]
        reg = args.l2 * np.sum((theta - theta0) ** 2)
        grad = g_i.mean(axis=0) * w + 2 * args.l2 * (theta - theta0)
        return nll.mean() + reg, np.where(frozen, 0.0, grad), cost

    def top1(cost):
        right = cost.argmin(axis=1) == y
        return f"{np.mean(right):.2%} (in the N-best {np.mean(right[~oracle]):.2%})"

    loss, _, cost = loss_grad(theta)
    print(f"{n} sentences ({oracle.mean():.1%} added by constraints); before: loss {loss:.4f}, top-1 {top1(cost)}")
    m = np.zeros(L)
    v = np.zeros(L)
    lr, b1, b2 = args.lr, 0.9, 0.999
    for it in range(1, args.iters + 1):
        loss, g, cost = loss_grad(theta)
        m = b1 * m + (1 - b1) * g
        v = b2 * v + (1 - b2) * g * g
        theta -= lr * (m / (1 - b1**it)) / (np.sqrt(v / (1 - b2**it)) + 1e-8)
        if it % 100 == 0:
            print(f"  {it}: loss {loss:.4f}, top-1 {top1(cost)}")
    loss, _, cost = loss_grad(theta)
    print(f"after: loss {loss:.4f}, top-1 {top1(cost)}")
    w = np.exp(theta)
    for name, a, b in sorted(zip(LEARN, w_data, w), key=lambda x: -abs(math.log(x[2] / x[1]))):
        print(f"  {name:26} {a:8.3f} → {b:8.3f}")
    args.out.write_text(json.dumps({k: round(float(x), 4) for k, x in zip(LEARN, w)}, indent=1), encoding="utf-8")


def evaluate(args) -> None:
    """Arms: the current settings (margin 4), the current weights without the margin gate, then each weights file. Each is paired by
    user against the first."""
    arms = [("current", current_weights()), ("no margin", _load_weights(None))]
    arms += [(p.stem, _load_weights(p)) for p in args.weights]
    users = _users(args.split, args.users)
    conds = args.conds.split(",")
    tasks = [(u, c, args.per_user, _corpus(args.split)) for c in conds for u in users]
    res: list[dict] = []
    t0 = time.time()
    for _, w in arms:
        out = {}
        with _pool(w, False, args.jobs) as pool:
            for user, cond, r in pool.map(_run_user, tasks):
                out[(cond, user)] = r
        res.append(out)
    # online arms: the last weights (or the current ones) plus per-user SGD, TypoRate off
    base_w = arms[-1][1]
    learned: dict = {}
    for spec in args.online:
        lr, l2 = (float(x) for x in spec.split(","))
        name = f"+online {lr:g}/{l2:g}"
        arms.append((name, base_w))
        out = {}
        with _pool(base_w, True, args.jobs) as pool:
            for user, cond, r, val in pool.map(_online_user, [(*t, lr, l2) for t in tasks]):
                out[(cond, user)] = r
                learned.setdefault((name, cond), []).append(val)
        res.append(out)
    print(f"{args.split}: {len(users)} users × {args.per_user or 'all'} sentences ({time.time() - t0:.0f} s)")
    print(f"{'':8} {'':12} {'right 1st':>9} {'actions':>8} {'Δ right (95%)':>16} {'Δ actions':>10} {'better/worse':>13}")
    for c in conds:
        a = [res[0][(c, u)] for u in users]
        n = sum(x[1] for x in a)
        for i, (name, _) in enumerate(arms):
            b = [res[i][(c, u)] for u in users]
            line = f"{c if i == 0 else '':8} {name:12} {sum(x[0] for x in b) / n:9.1%} {sum(x[2] for x in b) / n:8.3f}"
            if i:
                d = [y[0] - x[0] for x, y in zip(a, b)]
                half = 1.96 * statistics.stdev(d) * math.sqrt(len(d)) if len(d) > 1 else 0.0
                line += (f" {sum(d):+8d} (±{half:4.0f}) {sum(y[2] - x[2] for x, y in zip(a, b)):+10d}"
                         f" {sum(x > 0 for x in d):>6}/{sum(x < 0 for x in d)}")
            print(line)
    for (name, cond), vals in learned.items():
        med = {k: statistics.median(v[k] for v in vals) for k in Online.PARAMS}
        lo = {k: min(v[k] for v in vals) for k in Online.PARAMS}
        hi = {k: max(v[k] for v in vals) for k in Online.PARAMS}
        print(f"{name} {cond:7} learned (median [min, max]): "
              + ", ".join(f"{k} {med[k]:.2f} [{lo[k]:.2f}, {hi[k]:.2f}]" for k in Online.PARAMS))


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    jobs = min(6, max(1, (os.cpu_count() or 2) - 2))
    c = sub.add_parser("collect")
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--weights", type=Path)
    c.add_argument("--users", type=int, default=0)
    c.add_argument("--per-user", type=int, default=400)
    c.add_argument("--conds", default=",".join(CONDITIONS))
    c.add_argument("--jobs", type=int, default=jobs)
    f = sub.add_parser("fit")
    f.add_argument("data", type=Path, nargs="+")
    f.add_argument("--out", type=Path, required=True)
    f.add_argument("--l2", type=float, default=0.01)
    f.add_argument("--lr", type=float, default=0.02)
    f.add_argument("--iters", type=int, default=800)
    f.add_argument("--cap", type=float, default=0.0, help="bound of each sentence's loss (0 = plain log-likelihood)")
    f.add_argument("--no-oracle", action="store_true", help="leave out the sentences whose reference was added by constraints")
    f.add_argument("--freeze", default="typo_", help="prefixes of weights kept as collected (comma separated; typo costs are set per user online)")
    e = sub.add_parser("eval")
    e.add_argument("--weights", type=Path, nargs="*", default=[])
    e.add_argument("--split", choices=["learn", "dev", "sim", "holdout"], default="dev")
    e.add_argument("--users", type=int, default=0)
    e.add_argument("--per-user", type=int, default=1000)
    e.add_argument("--conds", default=",".join(CONDITIONS))
    e.add_argument("--online", action="append", default=[], help="LR,L2: add an arm with per-user online SGD (repeatable)")
    e.add_argument("--jobs", type=int, default=jobs)
    args = ap.parse_args()
    {"collect": collect, "fit": fit, "eval": evaluate}[args.cmd](args)


if __name__ == "__main__":
    main()
