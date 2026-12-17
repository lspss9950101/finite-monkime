"""Sessions for the simulated users: a new session starts when the user did not post for --gap minutes (a sitting).

Usage (after build_bahamut_corpus.py, with the same --min-han):
    uv run python scripts/build_bahamut_sessions.py [--gap 30]

With --train: the forum's other users (train_users/, build_bahamut_corpus.py --train), for fitting.

Output: user_data/corpus/bahamut/users/<code>.sessions (train_users/ with --train), one session number per line of <code>.tsv. The lines are rebuilt the same way as
build_bahamut_corpus.py does, and checked against the .tsv; a user whose lines do not match gets no file.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from build_bahamut_corpus import CORPUS, chunks  # noqa: E402
from monkime.dictionary import Dictionary  # noqa: E402
from monkime.reverse import ReverseLookupError, sentence_to_keys  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gap", type=float, default=30.0, help="minutes without posting that end a session")
    ap.add_argument("--min-han", type=int, default=2)
    ap.add_argument("--train", action="store_true", help="the users of train_users/ (not the evaluation's)")
    args = ap.parse_args()

    folder = CORPUS / ("train_users" if args.train else "users")
    if args.train:
        wanted = {p.stem for p in folder.glob("*.tsv")}
    else:
        manifest = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
        wanted = {x["user"] for x in manifest["sim"] + manifest["holdout"]}
    d = Dictionary.load()
    posts: dict[str, list[tuple[str, int, int, int, str]]] = defaultdict(list)
    seen: set[tuple[int, int, int]] = set()
    for f in sorted((CORPUS / "threads").glob("*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            key = (r["bsn"], r["snA"], r["floor"])
            if key in seen:
                continue
            seen.add(key)
            if r["user"] in wanted:
                posts[r["user"]].append((r["time"] or "", r["bsn"], r["snA"], r["floor"], r["text"]))

    for user in sorted(wanted):
        rows, prev, session, last = [], None, 0, None
        for when, bsn, sna, _, text in sorted(posts[user]):
            t = datetime.strptime(when, "%Y-%m-%d %H:%M:%S") if when else None
            if t is not None and last is not None and (t - last).total_seconds() > args.gap * 60:
                session += 1
            last = t or last
            for c in chunks(text, args.min_han):
                if c == prev:
                    continue
                try:
                    sentence_to_keys(c, d)
                except ReverseLookupError:
                    continue
                rows.append((f"{bsn}\t{sna}\t{c}", session))
                prev = c
        tsv = (folder / f"{user}.tsv").read_text(encoding="utf-8").splitlines()
        if [r for r, _ in rows] != tsv:
            print(f"{user}: lines do not match the .tsv, skipped")
            continue
        (folder / f"{user}.sessions").write_text("".join(f"{s}\n" for _, s in rows), encoding="utf-8")
        sizes = defaultdict(int)
        for _, s in rows:
            sizes[s] += 1
        n = sorted(sizes.values())
        print(f"{user}: {len(rows)} lines, {len(n)} sessions, lines per session median {n[len(n) // 2]}")


if __name__ == "__main__":
    main()
