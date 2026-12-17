"""Fit the calibration of completion hints (completion.CALIBRATION, CALIBRATION_N) on the forum's other users.

The model's P(right) is not the share of hints that come true (low p especially: p 0.2 came true 5% of the time; long ones;
the word list's prior alone). For each row (completion.CompletionModel.kind_of: kind and length) and bin of p, the share that came true, over every hint the simulated users were shown with the
threshold at 0 (every hint worth anything is shown, so every p is seen): CALIBRATION[row][bin] = (came true + 2 x the bin's p) /
(shown + 2): with no data, the model's p.
CALIBRATION_N, how many hints the prior weighs against a user's own: the Beta-binomial marginal likelihood of every user's counts
in every bin, best over a grid (how much users differ from each other).

Usage:
    uv run --extra rerank python scripts/eval_zh_completion.py --train --sittings --users 32 --per-user 300 --hint-cost 0 \\
        --calib-out FILE
    uv run python scripts/eval_en_completion.py --train --hint-cost 0 --calib-out FILE2
    uv run python scripts/fit_hint_calibration.py FILE FILE2
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from monkime.completion import BINS  # noqa: E402

GRID_N = (1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 100.0, 200.0, 500.0, 1000.0)  # computation grid of CALIBRATION_N


def betaln(a: float, b: float) -> float:
    return math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b)


def main() -> None:
    merged: dict[str, dict[str, list[float]]] = {}  # several files (Chinese, English): each user's rows together
    for path in sys.argv[1:]:
        for user, rows in json.loads(Path(path).read_text(encoding="utf-8")).items():
            merged.setdefault(user, {}).update(rows)
    users = list(merged.values())
    total: dict[str, list[float]] = {}
    for u in users:
        for k, (n, r) in u.items():
            t = total.setdefault(k, [0.0, 0.0])
            t[0] += n
            t[1] += r
    # (spelling fixes: text without typos makes every one wrong; not fitted, the model's p: completion.CALIBRATION)
    rows = sorted({k.rsplit(" ", 1)[0] for k in total if not k.startswith("en_fix")})
    q: dict[str, list[float]] = {}
    print(f"{'row':10}" + "".join(f"{b / BINS:>13.1f}" for b in range(BINS)))
    for row in rows:
        q[row], shown = [], []
        for b in range(BINS):
            n, r = total.get(f"{row} {b}", (0.0, 0.0))
            q[row].append(round((r + 2.0 * (b + 0.5) / BINS) / (n + 2.0), 3))  # (two hints of the model's p: a bin without data)
            shown.append(f"{q[row][-1]:6.3f} ({int(n):4})")
        print(f"{row:10}" + "".join(f"{x:>13}" for x in shown))
    best = None
    for n0 in GRID_N:
        ll = 0.0
        for u in users:
            for k, (n, r) in u.items():
                row, b = k.rsplit(" ", 1)
                if row not in q:
                    continue
                a, bb = n0 * q[row][int(b)], n0 * (1 - q[row][int(b)])
                ll += betaln(r + a, n - r + bb) - betaln(a, bb)
        print(f"CALIBRATION_N {n0:6g}: log likelihood {ll:.1f}")
        if best is None or ll > best[1]:
            best = (n0, ll)
    print("CALIBRATION = {")
    for row in rows:
        print(f'    "{row}": (' + ", ".join(f"{x:.3f}" for x in q[row]) + "),")
    print("}")
    print(f"CALIBRATION_N = {best[0]:g}")


if __name__ == "__main__":
    main()
