# /// script
# requires-python = ">=3.13"
# dependencies = ["wordfreq==3.1.1"]  # pinned version, so everyone generates the same data
# ///
"""Generate data/chinese/char_freq.tsv: the frequency of single characters standing alone as a word (occurrences per billion words).

Usage: uv run scripts/build_zh_freq.py

libchewing's character frequencies are hand-set ranking numbers, and many homophones have exactly the same value (尤／油／游／由／遊 are all 8963),
so at decoding time one of them can only be picked at random. This data is used to redistribute frequency among homophones of the same tone (see dictionary.py).

Data source: wordfreq (program: Apache-2.0; word frequency data: CC-BY-SA 4.0); the generated file is distributed under CC-BY-SA 4.0.
wordfreq's Chinese counts are simplified-character frequencies counted after word segmentation (jieba), so:
- 「尤」 rarely stands alone (mostly inside 「尤其」), which is exactly what single-character edges need
- Traditional characters are converted to simplified before lookup; characters that merge (後／后) get the same value, and the frequency in the original dictionary decides between them
- simplified-only characters (却、从) get no frequency
- nor do characters outside Big5 (dictionary.taiwan_char): variants wordfreq maps onto a common character (着 for 著, 爲 for 為)
  would otherwise get its frequency
"""

from __future__ import annotations

import gzip
import sys
from pathlib import Path

import msgpack
import wordfreq
from wordfreq import get_frequency_dict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from monkime.dictionary import taiwan_char  # noqa: E402

TSI = ROOT / "data" / "chewing" / "tsi.csv"
OUT = ROOT / "data" / "chinese" / "char_freq.tsv"


def main() -> None:
    data = Path(wordfreq.__file__).parent / "data"
    with gzip.open(data / "_chinese_mapping.msgpack.gz") as f:
        trad_to_simp: dict[int, str] = msgpack.load(f, raw=False, strict_map_key=False)
    freqs = get_frequency_dict("zh")

    chars: set[str] = set()
    for line in TSI.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            continue
        word = line.split(",", 1)[0]
        if len(word) == 1:
            chars.add(word)

    # simplified-only characters (a character that is the simplified form of another, e.g. 却、从、发) get no frequency: the dictionary is for Traditional characters,
    # and wordfreq gives simplified frequencies, so without this exclusion simplified characters would be inflated to the top
    simplified_only = {s for t, s in trad_to_simp.items() if chr(t) != s}

    OUT.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with OUT.open("w", encoding="utf-8", newline="\n") as f:
        f.write("# 單字單獨成詞的頻率（每十億詞），由 scripts/build_zh_freq.py 從 wordfreq 3.1.1 產生；CC-BY-SA 4.0\n")
        for ch in sorted(chars):
            if ch in simplified_only or not taiwan_char(ch):
                continue
            simp = trad_to_simp.get(ord(ch), ch)
            per_billion = freqs.get(simp, 0.0) * 1e9
            if per_billion > 0:
                f.write(f"{ch}\t{per_billion:.1f}\n")
                n += 1
    print(f"wrote {OUT.relative_to(ROOT)}: {n} characters (single characters in the dictionary: {len(chars)})")


if __name__ == "__main__":
    main()
