# /// script
# requires-python = ">=3.13"
# dependencies = ["wordfreq==3.1.1", "msgpack"]
# ///
"""Generate the built-in completion word lists (#7) from Wiktionary, with word frequencies from wordfreq.

Usage: uv run scripts/build_completion.py [zh|en ...] [--from DIR]   (zh by default)

The input method's English completion uses the frequency list instead (completion.Lexicon.from_english: words.tsv minus what
spell.txt does not have), so English needs no extra file; `en` is kept for comparison.

--from DIR reads kaikki.org-dictionary-Chinese.jsonl / -English.jsonl already downloaded into DIR (the server is slow per connection;
download them in parallel ranges with curl -r, join them, and pass the folder) instead of streaming them.

Wiktionary (through kaikki.org's extracted JSON) gives the words and set phrases a dictionary has, idioms included (迫不及待,
as well as); wordfreq gives how often each is used. Only these two columns are kept; nothing of the entries' text.
The downloads are large (Chinese about 1.2 GB, English about 3.4 GB): they are read as a stream, not saved.

- data/chinese/completion.tsv: word, occurrences per billion words, kind (idiom / word), source (chewing / moe / naer).
  The words are those the dictionary can type: libchewing's (data/chewing/tsi.csv) and the official words
  (data/chinese/official_words.tsv, scripts/build_official_words.py), 2 characters or more, minus data/chinese/excluded_words.txt
  (mainland usage, vulgar). Wiktionary only says which are idioms (Traditional entries with a Mandarin reading): words only
  Wiktionary has are not suggested (not reviewed for mainland usage). wordfreq's Chinese counts are keyed by simplified characters:
  words are converted character by character with wordfreq's own table.
- data/english/completion.tsv: word, occurrences per billion words, part of speech. Lower-case words of letters only, 4 letters or more.

Words wordfreq does not know get no frequency and are left out (a completion nobody uses is not worth a hint).
Wiktionary and wordfreq's data are CC-BY-SA: the generated files are distributed under CC-BY-SA 4.0 and are not in version control.
"""

from __future__ import annotations

import gzip
import json
import re
import sys
import urllib.request
from pathlib import Path

import msgpack
import wordfreq
from wordfreq import get_frequency_dict

ROOT = Path(__file__).resolve().parents[1]
URL = "https://kaikki.org/dictionary/{0}/kaikki.org-dictionary-{0}.jsonl"
TSI = ROOT / "data" / "chewing" / "tsi.csv"
OFFICIAL = ROOT / "data" / "chinese" / "official_words.tsv"
EXCLUDED = ROOT / "data" / "chinese" / "excluded_words.txt"
OUT = {"zh": ROOT / "data" / "chinese" / "completion.tsv", "en": ROOT / "data" / "english" / "completion.tsv"}

_HAN = re.compile(r"^[㐀-鿿豈-﫿]+$")
_EN = re.compile(r"^[a-z]{4,}$")
# sense tags of varieties other than Mandarin: an entry whose senses all carry one of these is not a Mandarin word
_OTHER = {"Cantonese", "Hokkien", "Min", "Min-Nan", "Min-Bei", "Min-Dong", "Hakka", "Wu", "Shanghainese", "Teochew", "Taishanese",
          "Gan", "Xiang", "Jin", "Southern", "Northern", "Eastern"}
_SKIP_POS = {"soft-redirect", "character", "punct", "symbol", "romanization", "prefix", "suffix", "affix", "infix", "circumfix"}
# English senses that should not be suggested
_EN_BAD = {"misspelling", "obsolete", "archaic", "rare", "nonstandard", "offensive", "vulgar", "slur", "derogatory"}


def entries(lang: str, local: Path | None = None):
    name = "Chinese" if lang == "zh" else "English"
    src = (local / f"kaikki.org-dictionary-{name}.jsonl").open("rb") if local else urllib.request.urlopen(URL.format(name))
    with src as r:
        for line in r:
            try:
                yield json.loads(line)
            except ValueError:
                continue


def zh_row(e: dict, freqs: dict[str, float]) -> tuple[str, float, str] | None:
    word = e.get("word", "")
    if e.get("pos") in _SKIP_POS or len(word) < 2 or not _HAN.match(word):
        return None
    forms = e.get("forms", [])
    if any("Traditional-Chinese" in f.get("tags", []) for f in forms):
        return None  # a simplified headword: its traditional form has an entry of its own
    if not any("Mandarin" in s.get("tags", []) for s in e.get("sounds", [])):
        return None
    senses = e.get("senses", [])
    if senses and all(_OTHER & set(s.get("tags", [])) for s in senses):
        return None
    simp = next((f["form"] for f in forms if "Simplified-Chinese" in f.get("tags", []) and f.get("form")), word)
    per_billion = freqs.get(simp, 0.0) * 1e9
    if per_billion <= 0:
        return None
    idiom = e.get("pos") in ("phrase", "proverb") or any("idiomatic" in s.get("tags", []) for s in senses)
    return word, per_billion, "idiom" if idiom else "word"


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


def dictionary_words(freqs: dict[str, float]):
    """(word, per billion, source) for the dictionary's words of 2 characters or more that are not excluded."""
    with gzip.open(Path(wordfreq.__file__).parent / "data" / "_chinese_mapping.msgpack.gz") as f:
        trad_to_simp: dict[int, str] = msgpack.load(f, raw=False, strict_map_key=False)
    excluded = {w for w in EXCLUDED.read_text(encoding="utf-8").splitlines() if w and not w.startswith("#")}
    seen: set[str] = set()

    def lines():
        for line in TSI.read_text(encoding="utf-8").splitlines():
            if not line.startswith("#"):
                yield line.split(",", 1)[0], "chewing"
        for line in OFFICIAL.read_text(encoding="utf-8").splitlines():
            if not line.startswith("#"):
                cols = line.split("\t")
                yield cols[0], cols[4]

    for word, source in lines():
        if len(word) < 2 or word in seen or word in excluded or not _HAN.match(word):
            continue
        seen.add(word)
        per_billion = freqs.get("".join(trad_to_simp.get(ord(c), c) for c in word), 0.0) * 1e9
        if per_billion > 0:
            yield word, per_billion, source


def build(lang: str, local: Path | None = None) -> None:
    freqs = get_frequency_dict(lang)
    row = zh_row if lang == "zh" else en_row
    best: dict[str, tuple[float, str, str]] = {}
    n = 0
    for e in entries(lang, local):
        n += 1
        r = row(e, freqs)
        if r is not None:
            word, f, kind = r
            if word not in best or (kind == "idiom" and best[word][1] != "idiom"):
                best[word] = (f, kind, "wiktionary")
        if n % 200000 == 0:
            print(f"{lang}: {n} entries read, {len(best)} kept", flush=True)
    if lang == "zh":
        idioms = {w for w, (_, kind, _) in best.items() if kind == "idiom"}
        best = {w: (f, "idiom" if w in idioms else "word", source) for w, f, source in dictionary_words(freqs)}
        by = {s: sum(1 for v in best.values() if v[2] == s) for s in ("chewing", "moe", "naer")}
        print(f"zh: {by}, {sum(1 for v in best.values() if v[1] == 'idiom')} idioms (Wiktionary)")
    out = OUT[lang]
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="\n") as f:
        f.write("# 補完詞表：詞、頻率（每十億詞，wordfreq 3.1.1）、種類、來源。由 scripts/build_completion.py 產生\n")
        if lang == "zh":
            f.write("# 來源 chewing：libchewing 詞庫（LGPL-2.1-or-later）；moe／naer：見 official_words.tsv；成語標記 Wiktionary（kaikki.org）CC-BY-SA 4.0；"
                    "排除 excluded_words.txt；頻率 wordfreq CC-BY-SA 4.0\n")
        else:
            f.write("# 來源 wiktionary：Wiktionary（kaikki.org），CC-BY-SA 4.0；頻率 wordfreq CC-BY-SA 4.0\n")
        for word, (freq, kind, source) in sorted(best.items(), key=lambda kv: -kv[1][0]):
            f.write(f"{word}\t{freq:.2f}\t{kind}\t{source}\n")
    print(f"wrote {out.relative_to(ROOT)}: {len(best)} words ({n} entries read)")


def main() -> None:
    args = sys.argv[1:]
    local = None
    if "--from" in args:
        i = args.index("--from")
        local = Path(args[i + 1])
        del args[i : i + 2]
    for lang in args or ["zh"]:
        build(lang, local)


if __name__ == "__main__":
    main()
