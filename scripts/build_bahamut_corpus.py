"""把爬下來的巴哈討論串整理成「模擬使用者」語料（只用於評測與調參數）。

用法：
    uv run python scripts/build_bahamut_corpus.py [--sim-users 50] [--holdout-users 10] [--min-chunks 200]

輸出（都在 user_data/corpus/bahamut/，不進版控）：
- users/<代號>.tsv：該使用者依時間排序的輸入片段，一行一段：`看板<TAB>串<TAB>片段`
  （模擬時看板當「程式」、串當「情境」）
- manifest.json：模擬使用者（學習＋測試）與保留使用者（只測試、不學習）的名單與統計

片段切法：以標點、數字、表情等非「中文／英文字母／空白」字元切開——這是使用者實際
一次打完再轉換的單位。只留含至少 --min-han 個中文字、且中文全部能在詞庫反查的片段。
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from monkime.dictionary import Dictionary  # noqa: E402
from monkime.reverse import ReverseLookupError, sentence_to_keys  # noqa: E402

CORPUS = ROOT / "user_data" / "corpus" / "bahamut"

_HAN = re.compile(r"[一-鿿]")
# 中文字、英文字母、空白以外都當分隔
_SPLIT = re.compile(r"[^一-鿿A-Za-z ]+")


def chunks(text: str, min_han: int) -> list[str]:
    text = unicodedata.normalize("NFKC", text)  # 全形英數 -> 半形
    out = []
    for piece in _SPLIT.split(text):
        piece = re.sub(r" {2,}", " ", piece).strip()
        if len(_HAN.findall(piece)) >= min_han:
            out.append(piece)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sim-users", type=int, default=50)
    ap.add_argument("--holdout-users", type=int, default=10)
    ap.add_argument("--min-chunks", type=int, default=200, help="使用者至少要有幾個可用片段才列入")
    ap.add_argument("--min-han", type=int, default=2)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    d = Dictionary.load()
    posts_by_user: dict[str, list[tuple[str, int, int, int, str]]] = defaultdict(list)
    seen: set[tuple[int, int, int]] = set()
    for f in sorted((CORPUS / "threads").glob("*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            key = (r["bsn"], r["snA"], r["floor"])
            if key in seen:
                continue
            seen.add(key)
            posts_by_user[r["user"]].append((r["time"] or "", r["bsn"], r["snA"], r["floor"], r["text"]))

    total = kept = 0
    user_chunks: dict[str, list[tuple[int, int, str]]] = {}
    user_boards: dict[str, set[int]] = {}
    for user, posts in posts_by_user.items():
        posts.sort()
        good, prev = [], None
        for _, bsn, sna, _, text in posts:
            for c in chunks(text, args.min_han):
                total += 1
                if c == prev:  # 連續重複（洗版、複製貼上）
                    continue
                try:
                    sentence_to_keys(c, d)
                except ReverseLookupError:
                    continue
                good.append((bsn, sna, c))
                prev = c
        kept += len(good)
        if len(good) >= args.min_chunks:
            user_chunks[user] = good
            user_boards[user] = {p[1] for p in posts}

    eligible = sorted(user_chunks, key=lambda u: -len(user_chunks[u]))
    rng = random.Random(args.seed)
    pool = eligible[: args.sim_users + args.holdout_users]
    rng.shuffle(pool)
    holdout, sim = pool[: args.holdout_users], pool[args.holdout_users :]

    users_dir = CORPUS / "users"
    users_dir.mkdir(parents=True, exist_ok=True)
    for old in users_dir.glob("*.tsv"):
        old.unlink()
    for u in pool:
        rows = (f"{b}\t{t}\t{c}" for b, t, c in user_chunks[u])
        (users_dir / f"{u}.tsv").write_text("\n".join(rows) + "\n", encoding="utf-8")

    def info(u: str) -> dict:
        return {"user": u, "chunks": len(user_chunks[u]), "boards": sorted(user_boards[u])}

    manifest = {
        "note": "巴哈姆特哈啦區，僅供評測與調參數，不進產品；使用者為匿名代號",
        "posts": len(seen),
        "authors": len(posts_by_user),
        "chunks_total": total,
        "chunks_usable": kept,
        "eligible_users": len(eligible),
        "sim": [info(u) for u in sim],
        "holdout": [info(u) for u in holdout],
    }
    (CORPUS / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"樓層 {len(seen)}，作者 {len(posts_by_user)}")
    print(f"片段 {total}，可用（詞庫可反查）{kept}（{kept / max(total, 1):.1%}）")
    print(f"片段數 >= {args.min_chunks} 的使用者 {len(eligible)} 人；模擬 {len(sim)} 人、保留 {len(holdout)} 人")
    if pool:
        sizes = sorted(len(user_chunks[u]) for u in pool)
        print(f"選入使用者的片段數：最少 {sizes[0]}、中位 {sizes[len(sizes) // 2]}、最多 {sizes[-1]}")


if __name__ == "__main__":
    main()
