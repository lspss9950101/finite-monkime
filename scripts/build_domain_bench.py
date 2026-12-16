"""Extract the domain benchmark's words from Wiktionary (kaikki.org's Chinese JSON, downloaded beforehand).

Usage: uv run --with wordfreq==3.1.1 --with msgpack python scripts/build_domain_bench.py DIR    (DIR holds kaikki.org-dictionary-Chinese.jsonl; see build_completion.py)

Writes user_data/eval/wiktionary_words.tsv (evaluation material, not in version control, not shipped):
word, reading (Bopomofo syllables separated by spaces), domains (Wiktionary sense topics, comma separated; empty = none), split,
occurrences per billion words (wordfreq, by the simplified form like build_completion; 0 = wordfreq does not know it).
- Traditional headwords of 2+ Han characters with a Mandarin Bopomofo reading; entries only used in Cantonese, Hokkien, ... are left out
  (same filters as build_completion.zh_row, without the frequency requirement).
- Reading: one tagged Taiwan if there is one (星期 ㄒㄧ ㄑㄧˊ), otherwise the first Mandarin one. Erhua and readings that do not parse are skipped.
- split: "held" for a fixed 20% of the words (by hash of the word): never to be added to the dictionary from Wiktionary, so they keep
  measuring how words the dictionary does not have come out; "add" for the rest.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from build_completion import _HAN, _OTHER, _SKIP_POS  # noqa: E402

from monkime.bopomofo import parse_syllable  # noqa: E402

OUT = ROOT / "user_data" / "eval" / "wiktionary_words.tsv"


def split_of(word: str) -> str:
    return "held" if hashlib.md5(word.encode("utf-8")).digest()[0] % 5 == 0 else "add"


def reading(e: dict) -> str | None:
    found = []
    for s in e.get("sounds", []):
        tags = s.get("tags", [])
        if "Mandarin" in tags and "Bopomofo" in tags and s.get("zh_pron"):
            found.append(("Taiwan" in tags, s["zh_pron"]))
    found.sort(key=lambda x: not x[0])  # Taiwan first, otherwise in order
    word = e["word"]
    for _, r in found:
        syls = r.split()
        if len(syls) == len(word) and all(parse_syllable(x) for x in syls):
            return " ".join(syls)
    return None


def row(e: dict) -> tuple[str, str, list[str], str] | None:
    word = e.get("word", "")
    if e.get("lang_code") != "zh" or e.get("pos") in _SKIP_POS or len(word) < 2 or not _HAN.match(word):
        return None
    if any("Traditional-Chinese" in f.get("tags", []) for f in e.get("forms", [])):
        return None  # a simplified headword
    senses = e.get("senses", [])
    if senses and all(_OTHER & set(s.get("tags", [])) for s in senses):
        return None
    r = reading(e)
    if r is None:
        return None
    topics = sorted({t for s in senses if not (_OTHER & set(s.get("tags", []))) for t in s.get("topics", [])})
    simp = next((f["form"] for f in e.get("forms", []) if "Simplified-Chinese" in f.get("tags", []) and f.get("form")), word)
    return word, r, topics, simp


def main() -> None:
    src = Path(sys.argv[1]) / "kaikki.org-dictionary-Chinese.jsonl"
    from wordfreq import get_frequency_dict

    freqs = get_frequency_dict("zh")
    words: dict[str, tuple[str, set[str], float]] = {}
    with src.open("rb") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            r = row(e)
            if r is None:
                continue
            word, rd, topics, simp = r
            if word in words:  # several entries (parts of speech): keep the first reading, all topics
                words[word][1].update(topics)
            else:
                words[word] = (rd, set(topics), freqs.get(simp, 0.0) * 1e9)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8", newline="\n") as f:
        f.write("# 領域評測詞：Wiktionary（kaikki.org，CC BY-SA 4.0），由 scripts/build_domain_bench.py 產生；只用於評測\n")
        for word, (rd, topics, per_billion) in sorted(words.items()):
            f.write(f"{word}\t{rd}\t{','.join(sorted(topics))}\t{split_of(word)}\t{per_billion:.1f}\n")
    n_topic = sum(1 for _, t, _ in words.values() if t)
    print(f"wrote {OUT.relative_to(ROOT)}: {len(words)} words, {n_topic} with a domain")


if __name__ == "__main__":
    main()
