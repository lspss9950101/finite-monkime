"""English completion and spelling hints, as the user types the English words of their forum posts (the words in Chinese text:
game names, terms, IDs: many are not in the word list, which is where a wrong correction shows).

Each user's English words (3 letters or more) in order, letter by letter, as the hint in English mode does (pime/spellhint.py):
after each letter the model is asked for a hint (completion or correction, completion.CompletionModel.suggest); a right one
(the word starts with it) is taken with Tab, the rest of the word not typed; at the end of the word a correction of the finished
word is asked for (finished=True). The model then learns the word, a wrong hint as shown and not taken (as spellhint.py).

Counted per 100 letters: hints shown, right, wrong, keys saved (letters not typed, less the Tab).
--calib-out: each user's calibration counts (completion.CompletionModel.calib) for scripts/fit_hint_calibration.py.

--wikitext train|test: English prose instead, each article of WikiText-2 (Salesforce/wikitext, wikitext-2-raw-v1; CC-BY-SA, not in
version control: user_data/wikitext/{train,test}.parquet from Hugging Face) one user. The forum's English is mostly names and IDs
the word list does not have: as a calibration of English typing it turns even teh -> the off. train: for fitting, test: to measure.

Usage: uv run python scripts/eval_en_completion.py [--train] [--users 112] [--per-user 3000] [--hint-cost 2]
       uv run --with pyarrow python scripts/eval_en_completion.py --wikitext train --users 300
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from monkime.completion import CompletionModel  # noqa: E402

WORD = re.compile(r"[A-Za-z]{3,}")
WIKITEXT = ROOT / "user_data" / "wikitext"
TITLE = re.compile(r"^ = [^=].* = $")


def wikitext_articles(split: str) -> dict[str, list[str]]:
    """WikiText-2's articles: title -> its English words, in order."""
    import pyarrow.parquet as pq

    out: dict[str, list[str]] = {}
    title = None
    for line in pq.read_table(WIKITEXT / f"{split}.parquet").column("text").to_pylist():
        if TITLE.match(line.rstrip("\n")):
            title = line.strip(" =\n")
            out[title] = []
        elif title is not None:
            out[title] += WORD.findall(line)
    return {t: w for t, w in out.items() if len(w) >= 200}  # (stubs left out)


def run(model: CompletionModel, lex, speller, words: list[str]) -> dict:
    out = {"letters": 0, "shown": 0, "right": 0, "keys": 0}
    for word in words:
        typed, done = "", False
        out["letters"] += len(word)
        for ch in word:
            typed += ch
            g = model.suggest(lex, typed, speller) if len(typed) >= 2 else None
            if g is None:
                continue
            out["shown"] += 1
            if word.lower().startswith(g.word.lower()) and not g.fix or g.fix and g.word.lower() == word.lower():
                out["right"] += 1
                out["keys"] += len(word) - len(typed) - 1
                model.shown(g.word, True, g.word)
                done = True
                break
            model.shown(g.word, False, word)  # (not taken: learned when the word ends, as spellhint.py)
        if not done:
            g = model.suggest(lex, word, speller, finished=True)
            if g is not None:
                out["shown"] += 1
                right = g.word.lower() == word.lower()
                out["right"] += right
                model.shown(g.word, right, word)
        model.observe_word(lex, word)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--train", action="store_true", help="the forum's other users (for fitting), not the evaluation's")
    ap.add_argument("--users", type=int, default=112)
    ap.add_argument("--per-user", type=int, default=3000, help="lines of each user")
    ap.add_argument("--hint-cost", type=float)
    ap.add_argument("--calib-out", type=Path)
    ap.add_argument("--steps-out", type=Path, help="write what each user's completion learns into this folder (fit_completion_prior.py)")
    ap.add_argument("--wikitext", choices=["train", "test"], help="WikiText-2 articles instead of the forum's users")
    args = ap.parse_args()
    from eval_zh_completion import record_steps, train_users, user_file
    from monkime import simulate
    from monkime.dictionary import Dictionary
    from monkime.engine import Engine
    from monkime.english import EnglishLexicon

    texts = None
    if args.wikitext:
        texts = dict(list(wikitext_articles(args.wikitext).items())[: args.users])
        users = list(texts)
    elif args.train:
        users = train_users()[: args.users]
    else:
        manifest = json.loads((simulate.CORPUS / "manifest.json").read_text(encoding="utf-8"))
        users = [x["user"] for x in sorted(manifest["sim"], key=lambda x: -x["chunks"])][: args.users]
    engine = Engine(Dictionary.load(), EnglishLexicon.load())
    total = {"letters": 0, "shown": 0, "right": 0, "keys": 0}
    calibs = {}
    for u in users:
        if texts is not None:
            words = texts[u][: args.per_user]
        else:
            lines = user_file(u).read_text(encoding="utf-8").splitlines()[: args.per_user]
            words = [w for line in lines for w in WORD.findall(line.split("\t", 2)[2])]
        m = CompletionModel()
        if args.hint_cost is not None:
            m.hint_cost = args.hint_cost
        steps = record_steps(m, engine.en_words) if args.steps_out else None
        r = run(m, engine.en_words, engine.speller, words)
        if steps is not None:
            args.steps_out.mkdir(parents=True, exist_ok=True)
            (args.steps_out / f"{u}.json").write_text(json.dumps(steps), encoding="utf-8")
        for k in total:
            total[k] += r[k]
        calibs[u] = getattr(m, "calib", {})
    n = max(total["letters"], 1)
    wrong = total["shown"] - total["right"]
    print(f"{len(users)} users, {total['letters']} letters: shown {total['shown']}, right {100 * total['right'] / max(total['shown'], 1):.1f}%; "
          f"per 100 letters wrong {100 * wrong / n:.2f}, keys saved {100 * total['keys'] / n:.2f}")
    if args.calib_out:
        args.calib_out.write_text(json.dumps(calibs, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
