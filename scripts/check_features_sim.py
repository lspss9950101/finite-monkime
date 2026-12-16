"""Run the simulation in one process and check that features.explain gives back the cost of every candidate of a sample of
convert() calls, and that the reranked order matches (docs/roadmap.md, 「(1)(2) 盤點與特徵拆解」).

    uv run python scripts/check_features_sim.py 0.15 --users 6 --per-user 300 --jobs 1 --noise 0.1 --habits 2 --adapt

The first argument is the share of convert() calls checked; the rest go to monkime.simulate (use --jobs 1: the check patches
Engine.convert in this process). Prints the counts and the total of each feature; MISMATCH / FORCED / RERANK lines are problems."""
import collections, sys, random
from monkime.engine import Engine
from monkime import features as F
from monkime import simulate

orig = Engine.convert
stats = collections.Counter()
used = collections.Counter()
rng = random.Random(0)

def checked(self, keys, n=5, constraints=(), scorer=None, prev=None, context=None, before="", after="", avoid=()):
    out = orig(self, keys, n, constraints, scorer, prev, context, before, after, avoid)
    if not keys or rng.random() > float(sys.argv[1]):
        return out
    stats["calls"] += 1
    w = F.weights(self, scorer)
    rr = self.reranker if context is not None else None
    k = max(n, rr.top_k) if rr is not None else max(n, 4) if avoid else n
    base = orig(self, keys, k, constraints, scorer, prev, None, before, after, avoid)
    feats = []
    for c in base:
        stats["cands"] += 1
        try:
            f = F.explain(self, keys, c, scorer, prev, before, after, avoid, tuple(constraints))
        except Exception as e:
            stats["err"] += 1; print("ERR", repr(keys), c.text, repr(e)); f = {}
        used.update(f)
        if "forced" in f and stats["forced_shown"] < 8:
            stats["forced_shown"] += 1
            for sg in c.segments:
                sf = F.segment_features(self, keys, sg, scorer)
                if "forced" in sf: print("FORCED", repr(keys), sg, [ (x.start,x.end,x.text) for x in constraints])
        if abs(F.total(w, f) - c.cost) > 1e-6:
            stats["bad"] += 1
            if stats["bad"] < 3:
                pp = prev; tot = 0.0
                for sg in c.segments:
                    a = scorer.adjust(pp, sg) if scorer else 0.0
                    l = self.lm.adjust(pp, sg) if self.lm else 0.0
                    ap = scorer.adjust_parts(pp, sg) if scorer else {}
                    print("   STEP", pp, sg.text, sg.cost, a, F.total(w, ap), ap, l, self._punct_bonus(pp, sg))
                    tot += sg.cost + a + l - self._punct_bonus(pp, sg); pp = sg.text
                print("   DIRECT", tot, "prev", prev, "before", before, "after", after, "avoid", avoid, "constraints", constraints)
                for sg in c.segments:
                    sf = F.segment_features(self, keys, sg, scorer)
                    print("   SEG", sg.text, sg.kind, sg.reading, sg.typo, sg.cost, F.total(w, sf), sf, "scale", self.typo_scale)
                    if scorer: print("   ADJ", scorer.adjust_parts(None, sg))
            if stats["bad"] < 20: print("MISMATCH", repr(keys), c.text, c.cost, F.total(w, f), f, [(s.text, s.kind, s.cost) for s in c.segments])
        feats.append(f)
    if rr is not None:
        for f, r in zip(feats, F.rerank_features(self, context, base)):
            f.update(r)
        order = sorted(range(len(base)), key=lambda i: F.total(w, feats[i]))  # stable, like list.sort
        # the reranker sorts only the head it scored; the rest keep their order after it
        head = [i for i in range(len(base)) if "rerank" in feats[i]]
        if head:
            hs = sorted(head, key=lambda i: F.total(w, feats[i]))
            order = hs + [i for i in range(len(base)) if i not in head]
        else:
            order = list(range(len(base)))
        mine = [(base[i].text, round(F.total(w, feats[i]), 6)) for i in order][:n]
        real = [(c.text, round(c.cost, 6)) for c in out]
        stats["rr"] += 1
        if mine != real:
            stats["rr_bad"] += 1
            if stats["rr_bad"] < 10: print("RERANK", mine, real)
    return out

Engine.convert = checked
simulate.main(sys.argv[2:])
print(dict(stats))
print(used.most_common())
