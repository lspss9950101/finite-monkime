"""Chinese completion on the forum corpus (evaluation only): how often a hint is shown, how often it is right, and how many syllables
accepting the right ones would save. Old (complete.py: collocations the user has typed) against new (completion.py: the word being
typed, by reading) and both as the input method uses them (new first).

    uv run --extra rerank python scripts/eval_zh_completion.py --users 14 --per-user 300 --jobs 14

Each sentence is typed one syllable at a time; after each one the hints are looked at. A hint is right when the sentence goes on
with it from where it starts. The simulated user accepts a right hint at once (Tab) and sees no more hints until the word is
typed; every hint shown while wrong counts as wrong (it was in the way). Then the sentence is typed again as simulate.py does
(fixed and committed), and the words are learned as the input method learns them.
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from monkime import simulate  # noqa: E402
from monkime.bopomofo import parse_syllable  # noqa: E402
from monkime.completion import reading  # noqa: E402
from monkime.learning import UserModel  # noqa: E402
from monkime.reverse import ReverseLookupError, _TOKEN, sentence_to_units, sentence_to_words  # noqa: E402
from monkime.session import Session  # noqa: E402

METHODS = ("old", "new", "both")


def run_user(args: tuple[str, int]) -> dict:
    user, per_user = args
    engine, d = simulate._WORKER
    lines = (simulate.CORPUS / "users" / f"{user}.tsv").read_text(encoding="utf-8").splitlines()[:per_user]
    model = UserModel()
    session = Session(engine, model)
    out = {m: {"shown": 0, "right": 0, "saved": 0} for m in METHODS}
    detail: dict[str, list[int]] = {}  # new hints by kind (adds / changes what is shown) and P(right): [shown, right]
    syllables = 0
    for line in lines:
        board, thread, text = line.split("\t", 2)
        try:
            units = sentence_to_units(text, d)
        except ReverseLookupError:
            continue
        model.set_scope(board, thread)
        model.set_window(board)
        session.left_position()
        session.reset()
        unit_at: dict[int, int] = {}
        k = 0
        for i, (_, keys) in enumerate(units):
            unit_at[k] = i
            k += len(keys)
        target = [t for t, _ in units]
        skip = {m: -1 for m in METHODS}
        for i, (t, keys) in enumerate(units):
            for ch in keys:
                session.type(ch)
            if t.isascii():
                continue
            syllables += 1
            typed = i + 1
            new = old = None
            h = session.chinese_hint()
            if h is not None:
                start, _, word = h[:3]
                u0 = unit_at.get(start)
                right = u0 is not None and "".join(target[u0:]).startswith(word)
                new = (right, len(word) - (typed - u0) if right else 0, (u0 + len(word)) if right else 0)
                p = h[5]
                kind = "adds" if word.startswith(h[1]) else "changes"
                for key in (kind, f"p>={min(int(p * 10), 9) / 10:.1f}", f"{kind} p>={min(int(p * 10), 9) / 10:.1f}"):
                    c = detail.setdefault(key, [0, 0])
                    c[0] += 1
                    c[1] += right
            extra = session.completion(en=False, zh=True)
            if extra:
                right = "".join(target[typed:]).startswith(extra)
                old = (right, len(extra) if right else 0, typed + len(extra))
            for m, hint in (("old", old), ("new", new), ("both", new or old)):
                if hint is None or i < skip[m]:
                    continue
                out[m]["shown"] += 1
                if hint[0]:
                    out[m]["right"] += 1
                    out[m]["saved"] += hint[1]
                    skip[m] = hint[2]
        # typed again, fixed and committed as simulate.py does (the old completion learns from the commit) ...
        session.reset()
        simulate.simulate_sentence(session, text, units)
        # ... and the words learned by reading, as pime/service.py does after a commit
        for tok in _TOKEN.findall(text):
            if tok == " " or tok.isascii():
                continue
            for word, syls in sentence_to_words(tok, d):
                if len(syls) >= 2:
                    model.completion.observe_word(engine.zh_words, reading(b for b, _ in syls))
    return {"user": user, "syllables": syllables, "detail": detail, **out}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--users", type=int, default=14)
    ap.add_argument("--per-user", type=int, default=300)
    ap.add_argument("--jobs", type=int, default=14)
    ap.add_argument("--json", type=Path)
    args = ap.parse_args()
    manifest = json.loads((simulate.CORPUS / "manifest.json").read_text(encoding="utf-8"))
    users = [x["user"] for x in sorted(manifest["sim"], key=lambda x: -x["chunks"])][: args.users]
    total = {m: {"shown": 0, "right": 0, "saved": 0} for m in METHODS}
    syllables = 0
    detail: dict[str, list[int]] = {}
    with ProcessPoolExecutor(args.jobs, initializer=simulate._worker_init) as ex:
        for fut in as_completed([ex.submit(run_user, (u, args.per_user)) for u in users]):
            r = fut.result()
            syllables += r["syllables"]
            for k, (a, b) in r["detail"].items():
                c = detail.setdefault(k, [0, 0])
                c[0] += a
                c[1] += b
            for m in METHODS:
                for k in total[m]:
                    total[m][k] += r[m][k]
    print(f"{len(users)} users, {syllables} syllables")
    print(f"{'':6}{'shown':>8}{'right':>8}{'right%':>8}{'wrong/100':>11}{'saved/100':>11}")
    for m in METHODS:
        t = total[m]
        wrong = t["shown"] - t["right"]
        print(f"{m:6}{t['shown']:8}{t['right']:8}{100 * t['right'] / max(t['shown'], 1):7.1f}%"
              f"{100 * wrong / max(syllables, 1):11.2f}{100 * t['saved'] / max(syllables, 1):11.2f}")
    print("new, each hint as it is shown (also after a wrong one):")
    for k in sorted(detail):
        a, b = detail[k]
        print(f"  {k:16}{a:7}{100 * b / max(a, 1):7.1f}%")
    if args.json:
        args.json.write_text(json.dumps({"syllables": syllables, **total}, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
