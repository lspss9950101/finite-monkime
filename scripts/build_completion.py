# /// script
# requires-python = ">=3.13"
# dependencies = ["wordfreq==3.1.1"]
# ///
"""Generate an English completion word list (#7) from Wiktionary, with word frequencies from wordfreq, for comparison.

Usage: uv run scripts/build_completion.py [--from DIR]

The input method does not use this list: English completion uses the frequency list (completion.Lexicon.from_english: words.tsv
minus what spell.txt does not have), and Chinese completion the input method's own dictionary by reading
(completion.Lexicon.from_dictionary). The Chinese list this script used to build (data/chinese/completion.tsv) was dropped once
Chinese completion moved to the dictionary.

--from DIR reads kaikki.org-dictionary-English.jsonl already downloaded into DIR (the server is slow per connection;
download it in parallel ranges with curl -r, join them, and pass the folder) instead of streaming it.

Wiktionary (through kaikki.org's extracted JSON) gives the words and set phrases a dictionary has (as well as); wordfreq gives
how often each is used. Only these columns are kept; nothing of the entries' text.
The download is large (about 3.4 GB): it is read as a stream, not saved.

- data/english/completion.tsv: word, occurrences per billion words, part of speech. Lower-case words of letters only, 4 letters or more.

Words wordfreq does not know get no frequency and are left out (a completion nobody uses is not worth a hint).
Wiktionary and wordfreq's data are CC-BY-SA: the generated file is distributed under CC-BY-SA 4.0 and is not in version control.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request
from pathlib import Path

from wordfreq import get_frequency_dict

ROOT = Path(__file__).resolve().parents[1]
URL = "https://kaikki.org/dictionary/{0}/kaikki.org-dictionary-{0}.jsonl"
OUT = ROOT / "data" / "english" / "completion.tsv"

_HAN = re.compile(r"^[㐀-鿿豈-﫿]+$")
_EN = re.compile(r"^[a-z]{4,}$")
_SKIP_POS = {"soft-redirect", "character", "punct", "symbol", "romanization", "prefix", "suffix", "affix", "infix", "circumfix"}
# English senses that should not be suggested
_EN_BAD = {"misspelling", "obsolete", "archaic", "rare", "nonstandard", "offensive", "vulgar", "slur", "derogatory"}


def entries(local: Path | None = None):
    name = "English"
    src = (local / f"kaikki.org-dictionary-{name}.jsonl").open("rb") if local else urllib.request.urlopen(URL.format(name))
    with src as r:
        for line in r:
            try:
                yield json.loads(line)
            except ValueError:
                continue


def en_row(e: dict, freqs: dict[str, float]) -> tuple[str, float, str] | None:
    word = e.get("word", "")
    if e.get("lang_code") != "en" or e.get("pos") in _SKIP_POS or not _EN.match(word):
        return None
    senses = e.get("senses", [])
    if senses and all(_EN_BAD & set(s.get("tags", [])) for s in senses):
        return None
    per_billion = freqs.get(word, 0.0) * 1e9
    if per_billion <= 0:
        return None
    return word, per_billion, e.get("pos", "")


def build(local: Path | None = None) -> None:
    freqs = get_frequency_dict("en")
    best: dict[str, tuple[float, str]] = {}
    n = 0
    for e in entries(local):
        n += 1
        r = en_row(e, freqs)
        if r is not None:
            word, f, kind = r
            if word not in best:
                best[word] = (f, kind)
        if n % 200000 == 0:
            print(f"en: {n} entries read, {len(best)} kept", flush=True)
    out = OUT
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="\n") as f:
        f.write("# 補完詞表：詞、頻率（每十億詞，wordfreq 3.1.1）、詞性。由 scripts/build_completion.py 產生\n")
        f.write("# 來源 wiktionary：Wiktionary（kaikki.org），CC-BY-SA 4.0；頻率 wordfreq CC-BY-SA 4.0\n")
        for word, (freq, kind) in sorted(best.items(), key=lambda kv: -kv[1][0]):
            f.write(f"{word}\t{freq:.2f}\t{kind}\n")
    print(f"wrote {out.relative_to(ROOT)}: {len(best)} words ({n} entries read)")


def main() -> None:
    args = sys.argv[1:]
    local = None
    if "--from" in args:
        i = args.index("--from")
        local = Path(args[i + 1])
        del args[i : i + 2]
    build(local)


if __name__ == "__main__":
    main()
