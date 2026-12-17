"""Turn the scraped Bahamut threads into a "simulated user" corpus (used only for evaluation and parameter tuning).

Usage:
    uv run python scripts/build_bahamut_corpus.py [--sim-users 50] [--holdout-users 10] [--min-chunks 200]

Output (all in user_data/corpus/bahamut/, not in version control):
- users/<code>.tsv: the input segments of that user in time order, one segment per line: `board<TAB>thread<TAB>segment`
  (in simulation, the board stands for the "program" and the thread for the "context")
- manifest.json: the list and statistics of simulated users (learning and test) and held-out users (test only, no learning)
- with --train: train_users/<code>.tsv instead, the same for every other user with enough snippets (not the evaluation's,
  read from manifest.json, which is left as it is): for fitting parameters (eval_zh_completion.train_users)

Segmenting: split at punctuation, digits, emoticons and any character other than "Chinese characters / English letters / spaces" — this is the unit
a user types in full before converting. Keep only segments with at least --min-han Chinese characters where every Chinese character can be looked up in the dictionary.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from monkime.dictionary import Dictionary  # noqa: E402
from monkime.reverse import ReverseLookupError, sentence_to_keys  # noqa: E402

CORPUS = ROOT / "user_data" / "corpus" / "bahamut"

_HAN = re.compile(r"[一-鿿]")
# anything other than Chinese characters, English letters, and spaces is a separator
_SPLIT = re.compile(r"[^一-鿿A-Za-z ]+")


def chunks(text: str, min_han: int) -> list[str]:
    text = unicodedata.normalize("NFKC", text)  # full-width letters and digits -> half-width
    out = []
    for piece in _SPLIT.split(text):
        piece = re.sub(r" {2,}", " ", piece).strip()
        if len(_HAN.findall(piece)) >= min_han:
            out.append(piece)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sim-users", type=int, default=50)
    ap.add_argument("--holdout-users", type=int, default=10)
    ap.add_argument("--min-chunks", type=int, default=200, help="minimum number of usable snippets for a user to be included")
    ap.add_argument("--min-han", type=int, default=2)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--train", action="store_true", help="write the other users to train_users/ (users/ and manifest.json stay)")
    args = ap.parse_args()

    d = Dictionary.load()
    posts_by_user: dict[str, list[tuple[str, int, int, int, str]]] = defaultdict(list)
    seen: set[tuple[int, int, int]] = set()
    for f in sorted((CORPUS / "threads").glob("*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            key = (r["bsn"], r["snA"], r["floor"])
            if key in seen:
                continue
            seen.add(key)
            posts_by_user[r["user"]].append((r["time"] or "", r["bsn"], r["snA"], r["floor"], r["text"]))

    total = kept = 0
    user_chunks: dict[str, list[tuple[int, int, str]]] = {}
    user_boards: dict[str, set[int]] = {}
    for user, posts in posts_by_user.items():
        posts.sort()
        good, prev = [], None
        for _, bsn, sna, _, text in posts:
            for c in chunks(text, args.min_han):
                total += 1
                if c == prev:  # consecutive repeats (spam, copy-paste)
                    continue
                try:
                    sentence_to_keys(c, d)
                except ReverseLookupError:
                    continue
                good.append((bsn, sna, c))
                prev = c
        kept += len(good)
        if len(good) >= args.min_chunks:
            user_chunks[user] = good
            user_boards[user] = {p[1] for p in posts}

    eligible = sorted(user_chunks, key=lambda u: -len(user_chunks[u]))
    if args.train:
        manifest = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
        evaluation = {x["user"] for split in ("sim", "holdout") for x in manifest[split]}
        train_dir = CORPUS / "train_users"
        train_dir.mkdir(parents=True, exist_ok=True)
        others = [u for u in eligible if u not in evaluation]
        for u in others:
            rows = (f"{b}\t{t}\t{c}" for b, t, c in user_chunks[u])
            (train_dir / f"{u}.tsv").write_text("\n".join(rows) + "\n", encoding="utf-8")
        print(f"wrote {len(others)} other users to {train_dir.relative_to(ROOT)}")
        return
    rng = random.Random(args.seed)
    pool = eligible[: args.sim_users + args.holdout_users]
    rng.shuffle(pool)
    holdout, sim = pool[: args.holdout_users], pool[args.holdout_users :]

    users_dir = CORPUS / "users"
    users_dir.mkdir(parents=True, exist_ok=True)
    for old in users_dir.glob("*.tsv"):
        old.unlink()
    for u in pool:
        rows = (f"{b}\t{t}\t{c}" for b, t, c in user_chunks[u])
        (users_dir / f"{u}.tsv").write_text("\n".join(rows) + "\n", encoding="utf-8")

    def info(u: str) -> dict:
        return {"user": u, "chunks": len(user_chunks[u]), "boards": sorted(user_boards[u])}

    manifest = {
        "note": "巴哈姆特哈啦區，原文僅供評測與調參數，不進產品；產品只用從其他人的文章統計出的詞與次數（scripts/build_forum_words.py）；使用者為匿名代號",
        "posts": len(seen),
        "authors": len(posts_by_user),
        "chunks_total": total,
        "chunks_usable": kept,
        "eligible_users": len(eligible),
        "sim": [info(u) for u in sim],
        "holdout": [info(u) for u in holdout],
    }
    (CORPUS / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"floors {len(seen)}, authors {len(posts_by_user)}")
    print(f"snippets {total}, usable (dictionary lookup succeeds) {kept} ({kept / max(total, 1):.1%})")
    print(f"users with >= {args.min_chunks} snippets: {len(eligible)}; simulated {len(sim)}, held out {len(holdout)} users")
    if pool:
        sizes = sorted(len(user_chunks[u]) for u in pool)
        print(f"snippet counts of selected users: min {sizes[0]}, median {sizes[len(sizes) // 2]}, max {sizes[-1]}")


if __name__ == "__main__":
    main()
