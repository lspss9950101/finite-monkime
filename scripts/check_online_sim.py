"""Check online.gradients against features.explain on a sample of the simulation's convert() calls (development only).

    uv run python scripts/check_online_sim.py 0.2 --users 4 --per-user 200 --jobs 1 --noise 0.1 --habits 2

The first argument is the share of convert() calls checked; the rest go to monkime.simulate (use --jobs 1). Prints, per parameter,
how many candidates agree (to 1e-6) and the largest difference."""
import collections, random, sys
from monkime.engine import Engine
from monkime import features as F, online as O, simulate

orig = Engine.convert
rng = random.Random(0)
agree = collections.Counter()
seen = collections.Counter()
worst = collections.defaultdict(float)
example = {}

def checked(self, keys, n=5, constraints=(), scorer=None, prev=None, context=None, before="", after="", avoid=()):
    out = orig(self, keys, n, constraints, scorer, prev, context, before, after, avoid)
    if not keys or constraints or rng.random() > float(sys.argv[1]):
        return out
    w = F.weights(self, scorer)
    plain = orig(self, keys, max(n, 8), (), scorer, prev, None, before, after, avoid)  # explain works without the reranker
    rr = F.rerank_features(self, context, plain) if context is not None and self.reranker is not None else [{} for _ in plain]
    reranked = {c.text: c for c in orig(self, keys, max(n, 8), (), scorer, prev, context, before, after, avoid)} if context is not None else {}
    for c, r in zip(plain, rr):
        f = F.explain(self, keys, c, scorer, prev=prev, before=before, after=after, avoid=avoid)
        g = O.gradients(self, keys, reranked.get(c.text, c), prev)
        want = {
            "toneless": w["toneless"] * f.get("toneless", 0),
            "space_after_toneless": w["space_after_toneless"] * f.get("space_after_toneless", 0),
            "lm_bigram": w["lm_bigram"] * f.get("lm_bigram", 0),
            "typo": sum(w[k] * v for k, v in f.items() if k.startswith("typo_") and k != "typo_untoned_drop"),
            "rerank": w.get("rerank", 0) * r.get("rerank", 0.0),
        }
        for k in O.PARAMS:
            seen[k] += 1
            diff = abs(g[k] - want[k])
            if diff < 1e-6:
                agree[k] += 1
            elif diff > worst[k]:
                worst[k] = diff
                example[k] = (keys, c.text, g[k], want[k])
    return out

Engine.convert = checked
simulate.main(sys.argv[2:])
for k in O.PARAMS:
    print(f"{k:22} {agree[k]}/{seen[k]}  worst {worst[k]:.4f}  {example.get(k, '')}")
