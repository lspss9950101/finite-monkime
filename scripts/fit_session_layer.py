"""Fit the session layer's strength (LearnConfig.session_gamma_uni / session_gamma_bi) on text the evaluation does not use.

The session layer is a hierarchical Dirichlet over the user's distribution (learning.UserModel._gain):
    own(w)   = P_general(w) + n(w) / A + n_s(w) / gamma_u                           (A = prior_words)
    P(w)     = own(w) / (1 + N / A + N_s / gamma_u)
    P(b | a) = (own(b) + n(a, b) / B + n_s(a, b) / gamma_b) / (sum own + n(a) / B + n_s(a) / gamma_b)    (B = prior_after)
n: what the user typed before (all sessions), n_s: in this session. Each text is read word by word, in order, as if typed: the
log likelihood of every word given what came before is summed, for a grid of gamma; the best is the fitted value.

What conversion needs is not which word comes next but which of the words that sound the same (the same sounds and tones as
the word's most common reading): the likelihood is of P(w | its sound) = P(w | a) / sum over its homophones v of P(v | a).
(Fitted on P(w | a) alone the layer comes out several times stronger: a topic's words come back, which says much about the next
word and little about its homophones; that strength made conversion worse.) --any: P(w | a) alone.

Words: each piece cut into dictionary words by the cheapest path (Dictionary.cost of the words' frequencies), what the input
method sends. General probability: the dictionary's (Engine.general_cost), as the user model's.

Data (neither the evaluation's):
  forum  the forum's other users (train_users/), a session a sitting (build_bahamut_sessions.py --train)
  wiki   Wikipedia articles from another file than the evaluation's (build_wiki_articles.py --fit), a session an article,
         each article a user of its own (what a long document gives on its own)

With --prior FILE: the session layer's prior over its weight (learning.SESSION_PRIOR) instead. FILE holds each user's log likelihood
of their choices under each of SESSION_WEIGHTS (scripts/eval_new_words.py --train --sittings --session-ll FILE): the prior is the
share of users at each weight that makes all of them likeliest (empirical Bayes, EM on the mixture). A floor keeps every weight
possible (FLOOR).

Usage: uv run python scripts/fit_session_layer.py [--data forum|wiki] [--users 112] [--per-user 1000]
       uv run python scripts/fit_session_layer.py --prior FILE
"""

from __future__ import annotations

import argparse
import math
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from monkime.dictionary import Dictionary  # noqa: E402
from monkime.learning import LearnConfig  # noqa: E402

FORUM = ROOT / "user_data" / "corpus" / "bahamut" / "train_users"
WIKI = ROOT / "user_data" / "eval" / "wiki_articles_fit.tsv"
MAX_WORD = 8  # computation cap: longest word looked up when cutting
FLOOR = 0.002  # least prior share of any weight (a user unlike the fitting users can still get there)


def fit_prior(path: Path, completion: bool = False) -> None:
    import json

    from monkime.learning import SESSION_BI_WEIGHTS, SESSION_WEIGHTS, session_pairs

    lls = list(json.loads(path.read_text(encoding="utf-8")).values())
    if completion:  # completion.SESSION_WEIGHTS, one weight
        from monkime import completion as C

        pairs = [(w, None) for w in C.SESSION_WEIGHTS]
        SESSION_WEIGHTS, SESSION_BI_WEIGHTS = C.SESSION_WEIGHTS, (None,)
    else:
        pairs = session_pairs()
    k = len(pairs)
    pi = [1.0 / k] * k
    for _ in range(500):
        resp = [0.0] * k
        for ll in lls:
            top = max(math.log(p) + x for p, x in zip(pi, ll))
            post = [p * math.exp(x - top) for p, x in zip(pi, ll)]
            z = sum(post)
            for i in range(k):
                resp[i] += post[i] / z
        pi = [max(FLOOR, r / len(lls)) for r in resp]
        z = sum(pi)
        pi = [p / z for p in pi]
    nb = len(SESSION_BI_WEIGHTS)
    print(f"{len(lls)} users; prior, rows uni weight {SESSION_WEIGHTS}, columns bi weight {SESSION_BI_WEIGHTS}:")
    print("SESSION_PRIOR = (\n" + "".join("    (" + ", ".join(f"{p:.3f}" for p in pi[r * nb:(r + 1) * nb]) + "),\n"
                                          for r in range(len(SESSION_WEIGHTS))) + ")")
    best = [pairs[max(range(k), key=lambda i: ll[i])] for ll in lls]
    print("each user's likeliest (uni, bi):", sorted(best))


def cutter(d: Dictionary):
    cost = {w: d.cost(f) for w, f in d.word_freq.items()}

    def cut(text: str) -> list[str] | None:
        best = [0.0] + [math.inf] * len(text)
        back = [0] * (len(text) + 1)
        for j in range(1, len(text) + 1):
            for i in range(max(0, j - MAX_WORD), j):
                c = cost.get(text[i:j])
                if c is not None and best[i] + c < best[j]:
                    best[j], back[j] = best[i] + c, i
        if best[-1] == math.inf:
            return None
        out, j = [], len(text)
        while j:
            out.append(text[back[j] : j])
            j = back[j]
        return out[::-1]

    return cut, cost


def users(data: str, n_users: int, per_user: int) -> list[list[tuple[object, str]]]:
    """[[(session, piece), ...] per user]."""
    out = []
    if data == "forum":
        for tsv in sorted(FORUM.glob("*.tsv"))[:n_users]:
            lines = tsv.read_text(encoding="utf-8").splitlines()[:per_user]
            sess = tsv.with_suffix(".sessions").read_text(encoding="utf-8").split()
            out.append([(sess[i], line.split("\t", 2)[2]) for i, line in enumerate(lines)])
    else:
        arts: dict[str, list[tuple[object, str]]] = defaultdict(list)
        for line in WIKI.read_text(encoding="utf-8").splitlines():
            title, piece = line.split("\t", 1)
            arts[title].append((title, piece))
        out = [v[:per_user] for v in list(arts.values())[:n_users]]
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", choices=["forum", "wiki"], default="forum")
    ap.add_argument("--users", type=int, default=112)
    ap.add_argument("--per-user", type=int, default=1000)
    ap.add_argument("--any", action="store_true", help="the likelihood of the next word, not among its homophones")
    ap.add_argument("--prior", type=Path, help="fit learning.SESSION_PRIOR from eval_new_words.py --session-ll FILE")
    ap.add_argument("--completion", action="store_true", help="with --prior: completion.SESSION_PRIOR, from "
                    "eval_zh_completion.py --train --sittings --session-ll FILE")
    args = ap.parse_args()
    if args.prior:
        fit_prior(args.prior, args.completion)
        return
    cfg = LearnConfig()
    A, B = cfg.prior_words, cfg.prior_after
    d = Dictionary.load()
    cut, cost = cutter(d)
    general = {w: math.exp(-c) for w, c in cost.items()}
    total_general = sum(general.values())  # (the dictionary's costs are not normalized: normalize here)
    general = {w: p / total_general for w, p in general.items()}
    sound: dict[str, tuple] = {}  # word -> its most common reading
    homophones: dict[tuple, list[str]] = defaultdict(list)
    for w, rs in d.readings.items():
        sound[w] = (rs[0][0], rs[0][1])
    for w, r in sound.items():
        homophones[r].append(w)
    rest_general = {r: sum(general[v] for v in ws) for r, ws in homophones.items()}
    grid_u = [math.inf] + [10.0 ** e for e in (1, 1.5, 2, 2.5, 3, 3.5, 4, 4.5, 5)]
    grid_b = [math.inf] + [10.0 ** e for e in (0, 0.5, 1, 1.5, 2, 2.5, 3)]
    ll = defaultdict(float)  # (gamma_u, gamma_b) -> log likelihood
    tokens = 0
    for seq in users(args.data, args.users, args.per_user):
        n: dict[str, float] = defaultdict(float)
        nb: dict[tuple[str, str], float] = defaultdict(float)
        na: dict[str, float] = defaultdict(float)
        N = 0.0
        s_n = s_nb = s_na = None
        s_N, cur = 0.0, object()
        for sess, piece in seq:
            if sess != cur:
                cur, s_n, s_nb, s_na, s_N = sess, defaultdict(float), defaultdict(float), defaultdict(float), 0.0
            words = cut(piece)
            if not words:
                continue
            prev = None
            for w in words:
                if args.any:
                    for gu in grid_u:
                        base = general[w] + n[w] / A
                        total = 1.0 + N / A
                        if gu != math.inf:
                            base += s_n[w] / gu
                            total += s_N / gu
                        for gb in grid_b:
                            if prev is None:
                                p = base / total
                            else:
                                num = base + nb[(prev, w)] / B
                                den = total + na[prev] / B
                                if gb != math.inf:
                                    num += s_nb[(prev, w)] / gb
                                    den += s_na[prev] / gb
                                p = num / den
                            ll[(gu, gb)] += math.log(p)
                else:
                    r = sound[w]
                    seen = [v for v in homophones[r] if v in n]  # the others score their general probability
                    if seen or w not in n:
                        seen = seen if w in n else seen + [w]
                    if len(homophones[r]) > 1:
                        for gu in grid_u:
                            for gb in grid_b:
                                def score(v: str) -> float:
                                    x = general[v] + n[v] / A
                                    if gu != math.inf:
                                        x += s_n[v] / gu
                                    if prev is not None:
                                        x += nb[(prev, v)] / B
                                        if gb != math.inf:
                                            x += s_nb[(prev, v)] / gb
                                    return x

                                sc = {v: score(v) for v in seen}
                                total = rest_general[r] + sum(sc[v] - general[v] for v in seen)
                                ll[(gu, gb)] += math.log(sc[w] / total)
                tokens += 1
                n[w] += 1
                N += 1
                s_n[w] += 1
                s_N += 1
                if prev is not None:
                    nb[(prev, w)] += 1
                    na[prev] += 1
                    s_nb[(prev, w)] += 1
                    s_na[prev] += 1
                prev = w
    none = ll[(math.inf, math.inf)]
    print(f"{args.data}: {tokens} words; log likelihood per word, gain over no session layer (nats x 1000):")
    print("gamma_u \\ gamma_b " + " ".join(f"{gb:>8.3g}" for gb in grid_b))
    for gu in grid_u:
        print(f"{gu:>17.3g} " + " ".join(f"{1000 * (ll[(gu, gb)] - none) / tokens:>8.2f}" for gb in grid_b))
    best = max(ll, key=ll.get)
    print(f"best gamma_u {best[0]:.3g} gamma_b {best[1]:.3g}: {1000 * (ll[best] - none) / tokens:.2f} per 1000 words")


if __name__ == "__main__":
    main()
