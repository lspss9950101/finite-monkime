"""產生「中文句子夾程式碼片段」的合成評測語料（只用於評測，不進產品）。

目的：量引擎能不能把夾在中文裡的程式碼片段（路徑、識別字、旗標、網址……）原樣保留。

用法：
    uv run python scripts/build_code_eval.py [--n 1000] [--seed 0]

輸入：
- user_data/corpus/bahamut/users/*.tsv：每行 `看板<TAB>串<TAB>片段`，取第 3 欄當中文句子，
  只留至少 --min-han 個中文字的句子。
- 程式碼片段取自這個 repo 本身：`git ls-files` 的路徑、src/ 與 scripts/ 的 .py 裡
  `def`／`class` 名稱與 `add_argument("--xxx")` 的旗標，另加固定的網址、斜線指令、
  版本號、git 參照；並加上反引號包住的版本（`caret_left`、`src/monkime/session.py`）。

輸出（都在 user_data/eval/，不進版控）：
- code_mixed.txt：一行一句（第一行是 # 開頭的註解，評測程式會略過）
- code_tokens.txt：這次用到的每個片段（去重），一行一個，之後算「片段保留率」用

產生規則：
- 每句插入 1 個片段（20% 機率插 2 個），插入位置在字元之間，不切在英文字母中間。
- 片段前後空白：50% 前後各加一個空白、50% 不加；句首／句尾那一側不加。
- 片段類別先均勻抽、再從該類別抽片段，避免路徑、識別字把其他類別淹沒。
- 片段直接黏在中文旁邊（不加空白）的句子也保留；反查會把連續的 ASCII 非空白串整段照打。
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

# 固定片段（每類各自成一個類別）
FIXED: dict[str, list[str]] = {
    "網址": ["https://github.com/EasyIME/PIME", "https://huggingface.co/datasets/wikimedia/wikipedia"],
    "斜線指令": ["/review", "/init", "/compact", "/ship"],
    "版本號": ["v2.0.0-beta6", "3.13"],
    "git": ["origin/main", "HEAD~1"],
}


def printable_token(t: str) -> bool:
    """純 ASCII 可列印、不含空白與 tab。"""
    return bool(t) and all(33 <= ord(c) <= 126 for c in t)


def git_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True
    ).stdout
    return sorted(p for p in out.splitlines() if printable_token(p))


def build_pool() -> dict[str, list[str]]:
    """類別名 -> 片段清單。"""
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
    """可插入的位置：字元之間，但不切在英文字母中間。"""
    return [
        i for i in range(len(s) + 1)
        if not (0 < i < len(s) and _ASCII_LETTER.match(s[i - 1]) and _ASCII_LETTER.match(s[i]))
    ]


def make_one(sentence: str, rng: random.Random, pool: dict[str, list[str]], cats: list[str]):
    """回傳 (混合句, [(類別, 片段), ...])。"""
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
    ap = argparse.ArgumentParser(description="產生中文句子夾程式碼片段的評測語料")
    ap.add_argument("--n", type=int, default=1000, help="要產生的句數")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--min-han", type=int, default=4, help="句子至少要有幾個中文字")
    args = ap.parse_args()

    rng = random.Random(args.seed)
    pool = build_pool()
    cats = sorted(pool)
    sentences = load_sentences(args.min_han)
    rng.shuffle(sentences)
    print(f"候選句子 {len(sentences)} 句；片段類別 {len(cats)} 類，共 {sum(len(v) for v in pool.values())} 個")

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
        print(f"警告：候選句子不足，只產生 {len(picked)} 句")

    OUT.mkdir(parents=True, exist_ok=True)
    header = (
        f"# 來源：user_data/corpus/bahamut/users/*.tsv 第 3 欄 + 本 repo 程式碼片段；"
        f"種子 {args.seed}；{len(picked)} 句"
    )
    (OUT / "code_mixed.txt").write_text("\n".join([header, *picked]) + "\n", encoding="utf-8")
    (OUT / "code_tokens.txt").write_text("\n".join(tokens) + "\n", encoding="utf-8")

    print(f"句數：{len(picked)}")
    print(f"片段實例數（共 {sum(stats.values())} 個）：")
    for cat in cats:
        print(f"  {cat}：{stats[cat]}")
    print(f"不重複片段：{len(tokens)}")
    print(f"輸出：{OUT / 'code_mixed.txt'}")
    print(f"輸出：{OUT / 'code_tokens.txt'}")


if __name__ == "__main__":
    main()
