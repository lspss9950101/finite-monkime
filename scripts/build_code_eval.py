"""Generate a synthetic evaluation corpus of "Chinese sentences with code snippets inside" (for evaluation only, not part of the product).

Purpose: measure whether the engine keeps code snippets (paths, identifiers, flags, URLs…) that are embedded in Chinese exactly as typed.

Usage:
    uv run python scripts/build_code_eval.py [--n 1000] [--seed 0]

Input:
- user_data/corpus/bahamut/users/*.tsv: each line `board<TAB>thread<TAB>segment`; the 3rd column is used as the Chinese sentence,
  keeping only sentences with at least --min-han Chinese characters.
- Code snippets come from this repo itself: paths from `git ls-files`, `def`/`class` names and `add_argument("--xxx")` flags from the .py files in src/ and scripts/,
  plus fixed URLs, slash commands,
  version numbers, git references; and versions wrapped in backticks (`caret_left`, `src/monkime/session.py`).

Output (all in user_data/eval/, not in version control):
- code_mixed.txt: one sentence per line (the first line is a # comment, which the evaluation program skips)
- code_tokens.txt: each snippet used this time (deduplicated), one per line, used later to compute the "snippet retention rate"

Generation rules:
- Each sentence gets 1 snippet inserted (20% chance of 2), at a position between characters, never in the middle of an English word.
- Spaces around a snippet: 50% add one space on each side, 50% none; the side at the start or end of the sentence gets none.
- Pick the snippet category uniformly first, then a snippet from that category, so paths and identifiers do not drown out the other categories.
- Sentences where the snippet sticks directly to Chinese (no space) are also kept; lookup passes a continuous run of non-space ASCII through as typed.
"""

from __future__ import annotations

import argparse
import random
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


CORPUS = ROOT / "user_data" / "corpus" / "bahamut" / "users"
OUT = ROOT / "user_data" / "eval"

_HAN = re.compile(r"[一-鿿]")
_ASCII_LETTER = re.compile(r"[A-Za-z]")
_DEF_OR_CLASS = re.compile(r"^\s*(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)", re.M)
_FLAG = re.compile(r"add_argument\(\s*\"(--[A-Za-z][A-Za-z0-9-]*)\"")

    # fixed snippets (each is its own category)
FIXED: dict[str, list[str]] = {
    "網址": ["https://github.com/EasyIME/PIME", "https://huggingface.co/datasets/wikimedia/wikipedia"],
    "斜線指令": ["/review", "/init", "/compact", "/ship"],
    "版本號": ["v2.0.0-beta6", "3.13"],
    "git": ["origin/main", "HEAD~1"],
}


def printable_token(t: str) -> bool:
    """Printable ASCII only, without spaces or tabs."""
    return bool(t) and all(33 <= ord(c) <= 126 for c in t)


def git_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True
    ).stdout
    return sorted(p for p in out.splitlines() if printable_token(p))


def build_pool() -> dict[str, list[str]]:
    """Category name -> list of snippets."""
    paths = git_files()
    idents: set[str] = set()
    flags: set[str] = set()
    for sub in ("src", "scripts"):
        for f in sorted((ROOT / sub).rglob("*.py")):
            text = f.read_text(encoding="utf-8")
            idents.update(_DEF_OR_CLASS.findall(text))
            flags.update(_FLAG.findall(text))
    idents_list = sorted(i for i in idents if printable_token(i))
    pool: dict[str, list[str]] = {
        "路徑": paths,
        "識別字": idents_list,
        "旗標": sorted(flags),
        "@檔案": ["@" + p for p in paths],
        "反引號": [f"`{x}`" for x in idents_list + paths],
    }
    pool.update({k: list(v) for k, v in FIXED.items()})
    return {k: v for k, v in pool.items() if v}


def load_sentences(min_han: int) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for f in sorted(CORPUS.glob("*.tsv")):
        for line in f.read_text(encoding="utf-8").splitlines():
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            s = parts[2].strip()
            if s and s not in seen and len(_HAN.findall(s)) >= min_han:
                seen.add(s)
                out.append(s)
    return out


def boundaries(s: str) -> list[int]:
    """Positions where one can be inserted: between characters, but not in the middle of an English word."""
    return [
        i for i in range(len(s) + 1)
        if not (0 < i < len(s) and _ASCII_LETTER.match(s[i - 1]) and _ASCII_LETTER.match(s[i]))
    ]


def make_one(sentence: str, rng: random.Random, pool: dict[str, list[str]], cats: list[str]):
    """Returns (mixed sentence, [(category, snippet), ...])."""
    n_frag = 2 if rng.random() < 0.2 else 1
    positions = sorted(rng.sample(boundaries(sentence), n_frag))
    chosen = []
    for _ in positions:
        cat = rng.choice(cats)
        chosen.append((cat, rng.choice(pool[cat])))
    out: list[str] = []
    prev = 0
    for pos, (_, frag) in zip(positions, chosen):
        out.append(sentence[prev:pos])
        spaced = rng.random() < 0.5
        if spaced and pos > 0:
            out.append(" ")
        out.append(frag)
        if spaced and pos < len(sentence):
            out.append(" ")
        prev = pos
    out.append(sentence[prev:])
    return "".join(out), chosen


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate the evaluation corpus of Chinese sentences with code snippets inside")
    ap.add_argument("--n", type=int, default=1000, help="number of sentences to generate")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--min-han", type=int, default=4, help="minimum number of Chinese characters per sentence")
    args = ap.parse_args()

    rng = random.Random(args.seed)
    pool = build_pool()
    cats = sorted(pool)
    sentences = load_sentences(args.min_han)
    rng.shuffle(sentences)
    print(f"candidate sentences {len(sentences)}; {len(cats)} snippet categories, {sum(len(v) for v in pool.values())} in total")

    picked: list[str] = []
    stats: Counter[str] = Counter()
    tokens: list[str] = []
    seen_tok: set[str] = set()
    for base in sentences:
        if len(picked) >= args.n:
            break
        mixed, chosen = make_one(base, rng, pool, cats)
        picked.append(mixed)
        for cat, frag in chosen:
            stats[cat] += 1
            if frag not in seen_tok:
                seen_tok.add(frag)
                tokens.append(frag)
    if len(picked) < args.n:
        print(f"Warning: not enough candidate sentences; only {len(picked)} generated")

    OUT.mkdir(parents=True, exist_ok=True)
    header = (
        f"# 來源：user_data/corpus/bahamut/users/*.tsv 第 3 欄 + 本 repo 程式碼片段；"
        f"種子 {args.seed}；{len(picked)} 句"
    )
    (OUT / "code_mixed.txt").write_text("\n".join([header, *picked]) + "\n", encoding="utf-8")
    (OUT / "code_tokens.txt").write_text("\n".join(tokens) + "\n", encoding="utf-8")

    print(f"sentences: {len(picked)}")
    print(f"snippet instances (total {sum(stats.values())}):")
    for cat in cats:
        print(f"  {cat}: {stats[cat]}")
    print(f"unique snippets: {len(tokens)}")
    print(f"output: {OUT / 'code_mixed.txt'}")
    print(f"output: {OUT / 'code_tokens.txt'}")


if __name__ == "__main__":
    main()
