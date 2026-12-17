"""The prior of a pair of neighbouring words being one word the dictionary lacks (LearnConfig.grow_prior), from data.

    uv run python scripts/fit_grow_prior.py [--users 112]

The forum's other users (not the evaluation's: train_users/, build_bahamut_corpus.py --train) are cut into words with the dictionary
without the forum word list (data/chinese/forum_words.tsv: spoken and gaming words the dictionary lacks, counted on those users).
Of the neighbouring pairs of Chinese words at most MAX_LEN characters long together, the share that is exactly one of those words is
the prior that a pair the user typed is a word to grow (learning.py, UserModel._grow): what the user types is cut by the same
dictionary, and the words to learn are of that kind. The forum list is not complete, so this is on the low side.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

from monkime.dictionary import DEFAULT_FORUM_WORDS, Dictionary  # noqa: E402
from monkime.learning import MAX_GROWN  # noqa: E402
from monkime.reverse import ReverseLookupError, sentence_to_words  # noqa: E402

HAN = re.compile(r"[\u4e00-\u9fff]+")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--users", type=int, default=0, help="at most this many users (0: all)")
    args = ap.parse_args()
    from eval_zh_completion import train_users, user_file

    forum = {line.split("\t")[0] for line in DEFAULT_FORUM_WORDS.read_text(encoding="utf-8").splitlines() if not line.startswith("#")}
    d = Dictionary.load(forum_words=None)
    forum -= set(d.word_freq)
    users = train_users()
    if args.users:
        users = users[: args.users]
    pairs = units = 0
    for user in users:
        for line in user_file(user).read_text(encoding="utf-8").splitlines():
            for run in HAN.findall(line.split("\t", 2)[-1]):
                try:
                    words = [w for w, _ in sentence_to_words(run, d)]
                except ReverseLookupError:
                    continue
                for a, b in zip(words, words[1:]):
                    if len(a) + len(b) <= MAX_GROWN:
                        pairs += 1
                        units += a + b in forum
    print(f"{len(users)} users: {pairs} neighbouring pairs, {units} of them a forum word: prior {units / max(pairs, 1):.5f}")


if __name__ == "__main__":
    main()
