"""Measure short-term memory (LearnConfig.stm): words go first into a per-session table and move into long-term memory like an EMA.

Usage:
    uv run python scripts/sweep_stm.py [--split sim|holdout] [--per-user 1000] [--min-sessions 5] [--threads] [--jobs N]

A session is a sitting (no post for 30 minutes ends it; scripts/build_bahamut_sessions.py), or with --threads one thread.
Only users with at least --min-sessions sittings in the sentences used are run (a session layer cannot matter with one sitting). Every setting runs on the same users in one parallel pool;
the table shows first-choice sentence accuracy, actions per sentence, and the difference to the first row paired by user:
sentences right first time (and its 95% interval over users) and actions, plus how many users got better / worse.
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

from monkime.simulate import CORPUS, SimOptions, _worker_init, _worker_run  # noqa: E402


def settings() -> list[tuple[str, tuple]]:
    out: list[tuple[str, tuple]] = [("baseline", ()), ("baseline, no ctx", (("learn", "ctx_weight", 0.0),))]
    for h in (10.0, 40.0):
        for boost in (2.0, 4.0):
            for keep in (1.0, 0.5):
                out.append((f"h {h:g} boost {boost:g} keep {keep:g}",
                            (("learn", "stm", True), ("learn", "stm_half_life", h), ("learn", "stm_boost", boost),
                             ("learn", "stm_keep", keep))))
    for h, boost in ((10.0, 4.0), (40.0, 4.0)):
        out.append((f"h {h:g} boost {boost:g} keep 1, no ctx",
                    (("learn", "stm", True), ("learn", "stm_half_life", h), ("learn", "stm_boost", boost),
                     ("learn", "ctx_weight", 0.0))))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=["sim", "holdout"], default="sim")
    ap.add_argument("--users", type=int, default=0, help="at most this many users (0 = all that qualify)")
    ap.add_argument("--per-user", type=int, default=1000)
    ap.add_argument("--min-sessions", type=int, default=5)
    ap.add_argument("--threads", action="store_true", help="a session is a thread, not a sitting")
    ap.add_argument("--jobs", type=int, default=min(14, max(1, (os.cpu_count() or 2) - 2)))
    ap.add_argument("--only", help="run only the settings whose name contains this")
    args = ap.parse_args()

    manifest = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
    users = [x["user"] for x in sorted(manifest[args.split], key=lambda x: -x["chunks"])]

    def sittings(u: str) -> int:
        f = CORPUS / "users" / f"{u}.sessions"
        return len(set(f.read_text(encoding="utf-8").split()[: args.per_user or None])) if f.exists() else 0

    if not args.threads:
        users = [u for u in users if sittings(u) >= args.min_sessions]
    users = users[: args.users] if args.users else users
    runs = [(n, o) for n, o in settings() if not args.only or args.only in n]
    opts = [SimOptions(per_user=args.per_user, overrides=o, sittings=not args.threads) for _, o in runs]
    print(f"{args.split}: {len(users)} users × {args.per_user or 'all'} sentences, {len(runs)} settings", flush=True)
    import statistics
    import time
    from concurrent.futures import ProcessPoolExecutor

    t0 = time.time()
    per: list[dict[str, tuple[int, int, int]]] = [{} for _ in runs]  # setting -> user -> (right first time, sentences, actions)
    with ProcessPoolExecutor(max_workers=args.jobs, initializer=_worker_init) as pool:
        futs = {pool.submit(_worker_run, (u, o)): (i, u) for i, o in enumerate(opts) for u in users}
        for fut, (i, u) in futs.items():
            _, t, _, _ = fut.result()
            per[i][u] = (t.first_correct, t.sentences, t.actions)
    print(f"({time.time() - t0:.0f} s)")
    n = sum(per[0][u][1] for u in users)
    print(f"\n{'setting':34}{'top-1':>8}{'actions':>9}   vs first row: right first time      actions  users +/-")
    for (name, _), res in zip(runs, per):
        right = sum(r[0] for r in res.values())
        acts = sum(r[2] for r in res.values())
        d = [res[u][0] - per[0][u][0] for u in users]
        da = sum(res[u][2] - per[0][u][2] for u in users)
        ci = 1.96 * statistics.stdev(d) * len(d) ** 0.5 if len(d) > 1 else 0.0
        better, worse = sum(x > 0 for x in d), sum(x < 0 for x in d)
        print(f"{name:34}{right / n:>8.1%}{acts / n:>9.3f}   {sum(d):>+8d} (±{ci:.0f}){'':>12}{da:>+7d}  {better:>3}/{worse}")


if __name__ == "__main__":
    main()
