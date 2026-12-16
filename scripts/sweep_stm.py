"""Measure short-term memory (LearnConfig.stm): words go first into a per-session table and move into long-term memory like an EMA.

Usage:
    uv run python scripts/sweep_stm.py [--split sim|holdout] [--users 12] [--per-user 250] [--jobs N]

In the simulation a session is one thread (the scope is (board, thread)). Every setting runs on the same users in one parallel pool;
the table shows first-choice sentence accuracy, actions per sentence and the learning curve's first and last tenth.
Rows:
- baseline: as now (straight into long-term memory; the thread is also a persistent context layer, ctx_weight 1)
- h / boost / keep: stm_half_life (commits), stm_boost (how much more it counts while short-term), stm_keep (share that reaches long-term)
- "no ctx": ctx_weight 0, i.e. short-term memory instead of the persistent thread layer
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from monkime.simulate import CORPUS, SimOptions, run_many  # noqa: E402


def settings() -> list[tuple[str, tuple]]:
    out: list[tuple[str, tuple]] = [("baseline", ()), ("baseline, no ctx", (("learn", "ctx_weight", 0.0),))]
    for h in (5.0, 20.0, 80.0):
        for boost in (2.0, 4.0):
            for keep in (1.0, 0.5):
                out.append((f"h {h:g} boost {boost:g} keep {keep:g}",
                            (("learn", "stm", True), ("learn", "stm_half_life", h), ("learn", "stm_boost", boost),
                             ("learn", "stm_keep", keep))))
    for h, boost in ((20.0, 4.0), (80.0, 4.0)):
        out.append((f"h {h:g} boost {boost:g} keep 1, no ctx",
                    (("learn", "stm", True), ("learn", "stm_half_life", h), ("learn", "stm_boost", boost),
                     ("learn", "ctx_weight", 0.0))))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=["sim", "holdout"], default="sim")
    ap.add_argument("--users", type=int, default=12)
    ap.add_argument("--per-user", type=int, default=250)
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    ap.add_argument("--only", help="run only the settings whose name contains this")
    args = ap.parse_args()

    manifest = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
    users = [x["user"] for x in sorted(manifest[args.split], key=lambda x: -x["chunks"])][: args.users]
    runs = [(n, o) for n, o in settings() if not args.only or args.only in n]
    opts = [SimOptions(per_user=args.per_user, overrides=o) for _, o in runs]
    print(f"{args.split}: {len(users)} users × {args.per_user or 'all'} sentences, {len(runs)} settings", flush=True)
    totals = run_many(users, opts, jobs=args.jobs, verbose=False)
    print(f"\n{'setting':34}{'top-1':>8}{'actions':>9}{'first 10%':>11}{'last 10%':>10}")
    for (name, _), t in zip(runs, totals):
        s, curve = t.summary(), t.curve_deciles()
        print(f"{name:34}{s['first_choice_sentence_acc']:>8.1%}{s['actions_per_sentence']:>9.3f}{curve[0]:>11.1%}{curve[-1]:>10.1%}")


if __name__ == "__main__":
    main()
