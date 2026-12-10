# /// script
# requires-python = ">=3.13"
# dependencies = ["wordfreq==3.1.1"]  # 鎖版本，讓每個人產生的詞表相同
# ///
"""產生 data/english/words.tsv：英文常用詞與頻率（每十億字出現次數）。

用法：uv run scripts/build_english.py [--top 50000]

資料來源 wordfreq（程式 Apache-2.0；詞頻資料 CC-BY-SA 4.0），
產生的 words.tsv 依 CC-BY-SA 4.0 散布，見 data/english/README.md。
"""

from __future__ import annotations

import argparse
from pathlib import Path

from wordfreq import top_n_list, word_frequency

OUT = Path(__file__).resolve().parents[1] / "data" / "english" / "words.tsv"
# 單一字母大多是雜訊（縮寫的一部分），只留真正的單字母詞
SINGLE_LETTER_WORDS = {"a", "i"}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--top", type=int, default=50000)
    args = parser.parse_args()

    rows = []
    for w in top_n_list("en", args.top):
        if not (w.isascii() and w.isalpha()):
            continue
        if len(w) == 1 and w not in SINGLE_LETTER_WORDS:
            continue
        per_billion = word_frequency(w, "en") * 1e9
        if per_billion > 0:
            rows.append((w, per_billion))

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"# 英文詞頻：wordfreq top {args.top}（CC-BY-SA 4.0），每十億字出現次數\n")
        for w, n in rows:
            f.write(f"{w}\t{n:.0f}\n")
    print(f"寫入 {OUT}：{len(rows)} 詞")


if __name__ == "__main__":
    main()
