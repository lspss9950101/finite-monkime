"""Generate data/english/spell.txt: the English dictionary for spelling correction (SCOWL, the word-list source of Hunspell / LibreOffice).

    uv run python scripts/build_spell_dict.py [--size 70] [--cache user_data/scowl]

The frequency table (words.tsv) is computed from web text and also contains common misspellings (teh, recieve), so it cannot be used to judge whether a spelling is right;
this dictionary keeps only correct spellings: a word in the dictionary is not corrected, and a correction only ever becomes a word in the dictionary.

Takes SCOWL up to size (default 70, the size of a typical large dictionary): common words, American and British spellings, capitalized words (Monday), abbreviations, and contractions (don't).
License: SCOWL may be used and distributed freely; keep the copyright notice (placed together in data/english/SCOWL-LICENSE).
"""

from __future__ import annotations

import argparse
import io
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "english" / "spell.txt"
LICENSE_OUT = ROOT / "data" / "english" / "SCOWL-LICENSE"
URL = "https://sourceforge.net/projects/wordlist/files/SCOWL/2020.12.07/scowl-2020.12.07.zip/download"
SIZES = (10, 20, 35, 40, 50, 55, 60, 70, 80, 95)
SPELLINGS = ("english", "american", "british", "british_z", "canadian", "australian")
KINDS = ("words", "upper", "abbreviations", "contractions")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", type=int, default=70, choices=SIZES)
    ap.add_argument("--cache", type=Path, default=ROOT / "user_data" / "scowl")
    args = ap.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    zpath = args.cache / "scowl.zip"
    if not zpath.exists():
        print("downloading", URL)
        req = urllib.request.Request(URL, headers={"User-Agent": "finite-monkime-build"})
        with urllib.request.urlopen(req, timeout=120) as r:
            zpath.write_bytes(r.read())
    words: set[str] = set()
    with zipfile.ZipFile(zpath) as z:
        names = set(z.namelist())
        marker = "final/english-words.10"
        root = next(n[: -len(marker)] for n in names if n.endswith(marker))  # prefix inside the archive (may be empty)
        for spelling in SPELLINGS:
            for kind in KINDS:
                for size in SIZES:
                    if size > args.size:
                        break
                    name = f"{root}final/{spelling}-{kind}.{size}"
                    if name not in names:
                        continue
                    for w in io.TextIOWrapper(z.open(name), encoding="latin-1"):
                        w = w.strip()
                        if w and w.isascii():
                            words.add(w)
        license_text = z.read(f"{root}Copyright").decode("latin-1")
    lower = sorted({w.lower() for w in words})
    OUT.write_text(
        f"# SCOWL size {args.size}（美式、英式等拼法），由 scripts/build_spell_dict.py 產生；授權見 SCOWL-LICENSE\n"
        + "\n".join(lower) + "\n",
        encoding="utf-8",
    )
    LICENSE_OUT.write_text(license_text, encoding="utf-8")
    print(f"{OUT.relative_to(ROOT)}: {len(lower)} words")


if __name__ == "__main__":
    main()
