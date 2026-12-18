"""Fit the completion model's prior and forgetting (completion.K, STOP_PRIOR, STOP_SHRINK, MAX_N) on text the evaluation does
not use.

What each user's completion learned is replayed in order (key, what it turned out to be, how much: recorded by
eval_zh_completion.py / eval_en_completion.py --steps-out): before each outcome is counted, its probability is what the model
would have given it (CompletionModel._p_user: the user's counts so far and the word list's prior; what the hints are scored with).
The sum of the log of those, over every user, is the likelihood of a setting; coordinate ascent over the grids below finds the
likeliest (each parameter in turn, the others held, until none moves).

Data (neither the evaluation's):
  zh  the forum's other users (eval_zh_completion.py --train --sittings --no-session --steps-out DIR)
  en  WikiText-2's training articles, each a user (eval_en_completion.py --wikitext train --steps-out DIR)

Not fitted here:
  DECLINED  a hint left alone counts as more STOP: simulated users never say no to a right hint (needs real use)
  TONE_SLIP, TYPO, TOTAL_*  slips: text has none (needs what users really mistype)

Usage: uv run python scripts/fit_completion_prior.py --zh DIR [--en DIR] [--jobs 16]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from monkime import completion as C  # noqa: E402

GRIDS = {
    "K": (0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0, 16.0, 32.0),
    # (per language: what the lists lack differs)
    "STOP_PRIOR.en": (0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.15, 0.25),
    "STOP_SHRINK.en": (0.05, 0.1, 0.2, 0.3, 0.5, 0.7, 1.0),
    "STOP_PRIOR.zh": (0.01, 0.02, 0.05, 0.1, 0.15, 0.25, 0.4),
    "STOP_SHRINK.zh": (0.7, 1.0, 1.2, 1.5, 2.0, 3.0),
    "MAX_N": (5.0, 7.0, 10.0, 15.0, 20.0, 30.0, 60.0, 1e9),
}
FLOOR = 1e-9  # least probability of an outcome (one neither the list nor the user's counts have: the same for every setting)

_LEX: dict = {}
_STEPS: dict[str, list[list]] = {}


def _init(files: dict[str, list[str]]) -> None:
    from monkime.dictionary import Dictionary
    from monkime.engine import Engine
    from monkime.english import EnglishLexicon

    engine = Engine(Dictionary.load(), EnglishLexicon.load())
    _LEX.update(zh=engine.zh_words, en=engine.en_words)
    for lang, paths in files.items():
        for p in paths:
            _STEPS[f"{lang}|{p}"] = json.loads(Path(p).read_text(encoding="utf-8"))


def _get(k: str) -> float:
    name, _, lang = k.partition(".")
    return float(getattr(C, name)[lang] if lang else getattr(C, name))


def _set(params: dict[str, float]) -> None:
    changed = any(_get(k) != v for k, v in params.items() if k.startswith("STOP_"))
    for k, v in params.items():
        name, _, lang = k.partition(".")
        if lang:
            getattr(C, name)[lang] = v
        else:
            setattr(C, name, v)
    if changed:  # the word lists' priors are cached
        for lex in _LEX.values():
            for f in ("prior", "_multi"):
                getattr(lex, f).cache_clear()


def log_likelihood(args: tuple[str, dict[str, float]]) -> tuple[float, int]:
    """One user's: the sum of log P(outcome) before each is counted, and how many outcomes."""
    name, params = args
    _set(params)
    lex = _LEX[name.split("|", 1)[0]]
    m = C.CompletionModel()
    m.session_layer = False
    ll, n = 0.0, 0
    for batch in _STEPS[name]:
        for key, outcome, amount, listed in batch:
            ll += amount * math.log(max(m._p_user(lex if listed else None, key, outcome), FLOOR))
            n += 1
            m._add(key, outcome, amount)
    return ll, n


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--zh", type=Path, help="folder of eval_zh_completion.py --steps-out")
    ap.add_argument("--en", type=Path, help="folder of eval_en_completion.py --steps-out")
    ap.add_argument("--jobs", type=int, default=16)
    ap.add_argument("--fix", nargs="*", default=[], help="parameters held at the code's value")
    args = ap.parse_args()
    files = {lang: sorted(str(p) for p in d.glob("*.json")) for lang, d in (("zh", args.zh), ("en", args.en)) if d}
    names = [f"{lang}|{p}" for lang, ps in files.items() for p in ps]
    params = {k: _get(k) for k in GRIDS}
    seen: dict[tuple, dict[str, float]] = {}
    with ProcessPoolExecutor(args.jobs, initializer=_init, initargs=(files,)) as ex:

        def score(p: dict[str, float]) -> dict[str, float]:
            key = tuple(sorted(p.items()))
            if key not in seen:
                out = {"zh": 0.0, "en": 0.0, "zh_n": 0, "en_n": 0}
                for name, (ll, n) in zip(names, ex.map(log_likelihood, [(nm, p) for nm in names])):
                    lang = name.split("|", 1)[0]
                    out[lang] += ll
                    out[lang + "_n"] += n
                out["all"] = out["zh"] + out["en"]
                seen[key] = out
            return seen[key]

        base = score(params)
        print(f"now {params}: zh {base['zh']:.0f} ({base['zh_n']} outcomes), en {base['en']:.0f} ({base['en_n']})", flush=True)
        moved = True
        while moved:
            moved = False
            for k, grid in GRIDS.items():
                if k in args.fix:
                    continue
                rows = []
                for v in grid:
                    s = score({**params, k: v})
                    rows.append((s["all"], v, s))
                    print(f"  {k:12} {v:<8g} zh {s['zh']:12.1f}  en {s['en']:12.1f}  all {s['all']:12.1f}", flush=True)
                best = max(rows)[1]
                if best != params[k]:
                    params[k], moved = best, True
                    print(f"{k} -> {best:g}", flush=True)
        s = score(params)
        print(f"fitted {params}: zh {s['zh']:.0f} (was {base['zh']:.0f}), en {s['en']:.0f} (was {base['en']:.0f})")
        for lang in ("zh", "en"):  # each language's own best, the others held at the joint fit
            if not files.get(lang):
                continue
            for k, grid in GRIDS.items():
                best = max(grid, key=lambda v: score({**params, k: v})[lang])
                print(f"  {lang} alone: {k} {best:g}")


if __name__ == "__main__":
    main()
