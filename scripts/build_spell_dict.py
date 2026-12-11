"""產生 data/english/spell.txt：拼字修正用的英文字典（SCOWL，Hunspell／LibreOffice 的字表來源）。

    uv run python scripts/build_spell_dict.py [--size 70] [--cache user_data/scowl]

詞頻表（words.tsv）是從網路文字統計的，裡面也有常見的錯字（teh、recieve），不能拿來判斷拼得對不對；
這份字典只收拼對的字：在字典裡就不修，修正也只會修成字典裡的字。

收 SCOWL 到 size（預設 70，一般大型字典的大小）的：一般字、美式與英式拼法、大寫開頭的字（Monday）、縮寫、縮約形（don't）。
授權：SCOWL 可以自由使用與散布，保留版權聲明（一起放在 data/english/SCOWL-LICENSE）。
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
        print("下載", URL)
        req = urllib.request.Request(URL, headers={"User-Agent": "finite-monkime-build"})
        with urllib.request.urlopen(req, timeout=120) as r:
            zpath.write_bytes(r.read())
    words: set[str] = set()
    with zipfile.ZipFile(zpath) as z:
        names = set(z.namelist())
        marker = "final/english-words.10"
        root = next(n[: -len(marker)] for n in names if n.endswith(marker))  # 壓縮檔裡的前綴（可能是空的）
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
    print(f"{OUT.relative_to(ROOT)}：{len(lower)} 個字")


if __name__ == "__main__":
    main()
