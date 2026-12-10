# /// script
# requires-python = ">=3.13"
# dependencies = ["wordfreq==3.1.1"]  # 鎖版本，讓每個人產生的資料相同
# ///
"""產生 data/chinese/char_freq.tsv：單字「單獨成詞」的頻率（每十億詞出現次數）。

用法：uv run scripts/build_zh_freq.py

libchewing 的單字頻率是人工排序用的數值，很多同音字完全相同（尤／油／游／由／遊 都是 8963），
解碼時只能隨便挑一個。這份資料用來在同音同調的單字之間重新分配頻率（見 dictionary.py）。

資料來源 wordfreq（程式 Apache-2.0；詞頻資料 CC-BY-SA 4.0），產生的檔案依 CC-BY-SA 4.0 散布。
wordfreq 的中文是先斷詞（jieba）再計數的簡體字頻率，所以：
- 「尤」單獨成詞很少（多半在「尤其」裡），正好是單字邊需要的
- 繁體字先轉成簡體再查，繁簡多對一的字（後／后）會拿到相同的值，由原詞庫的頻率決勝
- 簡體專用字（却、从）不給頻率
"""

from __future__ import annotations

import gzip
from pathlib import Path

import msgpack
import wordfreq
from wordfreq import get_frequency_dict

ROOT = Path(__file__).resolve().parents[1]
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

    # 簡體專用字（某個別的字轉簡體後是它，例如 却、从、发）不給頻率：詞庫是繁體用的，
    # 而 wordfreq 是簡體頻率，不排除的話簡體字會被灌到最高
    simplified_only = {s for t, s in trad_to_simp.items() if chr(t) != s}

    OUT.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with OUT.open("w", encoding="utf-8", newline="\n") as f:
        f.write("# 單字單獨成詞的頻率（每十億詞），由 scripts/build_zh_freq.py 從 wordfreq 3.1.1 產生；CC-BY-SA 4.0\n")
        for ch in sorted(chars):
            if ch in simplified_only:
                continue
            simp = trad_to_simp.get(ord(ch), ch)
            per_billion = freqs.get(simp, 0.0) * 1e9
            if per_billion > 0:
                f.write(f"{ch}\t{per_billion:.1f}\n")
                n += 1
    print(f"寫入 {OUT.relative_to(ROOT)}：{n} 字（詞庫單字 {len(chars)} 個）")


if __name__ == "__main__":
    main()
