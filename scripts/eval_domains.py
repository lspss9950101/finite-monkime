"""Domain benchmark, word level: type each Wiktionary word by its reading and see whether it comes out right, per domain.

Usage: uv run --extra rerank python scripts/eval_domains.py [--jobs 14] [--limit N] [--json out.json]
Input: user_data/eval/wiktionary_words.tsv (scripts/build_domain_bench.py).

Mainland terms are left out of the scores (Wiktionary has 位圖 加載 源代碼 in traditional characters too, and rarely tags them):
the keys of OpenCC's TWPhrases.txt (Apache-2.0; mainland term -> Taiwan term, e.g. 源代碼 -> 原始碼), copied to
user_data/eval/opencc_TWPhrases.txt, unless the Taiwan side includes the same word (實例). They are counted on their own line.

Each word is converted on its own, with no user model (what a new user gets), with the general language model and reranking like the
simulation: once with every tone typed, once with no tones. Reported per domain (Wiktionary sense topics; a word can have several),
for words without a domain ("一般"), and for all: how many words, how many the dictionary has, how many come out first, and how many
are among the first 9 candidates (the first page). A word on its own competes with its homophones (刑事 / 形式, 案件 / 按件) that the
sentence would settle: "first 9" is the dictionary's coverage, "first" is what a domain prior could still improve.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

IN = ROOT / "user_data" / "eval" / "wiktionary_words.tsv"
TW_PHRASES = ROOT / "user_data" / "eval" / "opencc_TWPhrases.txt"


EXCLUDED = ROOT / "data" / "chinese" / "excluded_words.txt"  # scripts/build_official_words.py: mainland-only and vulgar words


def mainland_terms() -> set[str]:
    out = set()
    if EXCLUDED.exists():
        out |= {w for w in EXCLUDED.read_text(encoding="utf-8").splitlines() if w and not w.startswith("#")}
    if TW_PHRASES.exists():
        for line in TW_PHRASES.read_text(encoding="utf-8").splitlines():
            if "\t" in line:
                cn, tw = line.split("\t", 1)
                if cn not in tw.split():
                    out.add(cn)
    return out
NAMES = {  # the most frequent Wiktionary topics
    "computing": "資訊", "software": "軟體", "internet": "網路", "programming": "程式", "mathematics": "數學", "statistics": "統計",
    "engineering": "工程", "electrical-engineering": "電機", "physics": "物理", "chemistry": "化學", "biology": "生物",
    "medicine": "醫學", "pharmacology": "藥學", "anatomy": "解剖", "pathology": "病理", "business": "商業", "finance": "金融",
    "economics": "經濟", "law": "法律", "government": "政府", "politics": "政治", "military": "軍事", "religion": "宗教",
    "Buddhism": "佛教", "Christianity": "基督教", "philosophy": "哲學", "linguistics": "語言學", "music": "音樂", "sports": "運動",
    "games": "遊戲", "video-games": "電玩", "food": "飲食", "cooking": "烹飪", "astronomy": "天文", "geography": "地理",
    "history": "歷史", "media": "媒體", "entertainment": "娛樂", "lifestyle": "生活", "transport": "交通", "education": "教育",
}

_ENGINE = None


def _init() -> None:
    global _ENGINE
    from monkime import Dictionary, Engine, EnglishLexicon
    from monkime.lm import BigramLM
    from monkime.rerank import Reranker

    d = Dictionary.load()
    _ENGINE = Engine(d, EnglishLexicon.load())
    _ENGINE.lm = BigramLM.load()
    _ENGINE.reranker = Reranker.load()


def _known(word: str) -> bool:
    from monkime.bopomofo import parse_syllable

    return any(e.word == word for e in _ENGINE.dict.by_bases.get(tuple(parse_syllable(s)[0] for s in _READ[word].split()), ()))


_READ: dict[str, str] = {}


PAGE = 9


def _run(batch: list[tuple[str, str]]) -> list[tuple[str, bool, bool, bool, bool, bool]]:
    from monkime.bopomofo import parse_syllable, syllable_to_keys

    out = []
    for word, rd in batch:
        syls = [parse_syllable(s) for s in rd.split()]
        _READ[word] = rd
        toned = "".join(syllable_to_keys(b, t) for b, t in syls)
        bare = "".join(syllable_to_keys(b, None) for b, _ in syls)
        ct = [c.text for c in _ENGINE.convert(toned)[:PAGE]]
        cb = [c.text for c in _ENGINE.convert(bare)[:PAGE]]
        out.append((word, _known(word), ct[:1] == [word], word in ct, cb[:1] == [word], word in cb))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=14)
    ap.add_argument("--limit", type=int, default=0, help="only the first N words (development)")
    ap.add_argument("--json", type=Path)
    ap.add_argument("--top", type=int, default=25, help="how many domains to list")
    ap.add_argument("--min-freq", type=float, default=0.0, help="only words at least this frequent (per billion, wordfreq): 0 = all, 1 = words wordfreq knows")
    args = ap.parse_args()
    rows = []
    for line in IN.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            continue
        word, rd, topics, split, per_billion = line.split("\t")
        if float(per_billion) < args.min_freq:
            continue
        rows.append((word, rd, [t for t in topics.split(",") if t], split))
    if args.limit:
        rows = rows[: args.limit]
    batches = [[(w, r) for w, r, _, _ in rows[i : i + 500]] for i in range(0, len(rows), 500)]
    res: dict[str, tuple[bool, ...]] = {}
    with ProcessPoolExecutor(args.jobs, initializer=_init) as ex:
        for out in ex.map(_run, batches):
            for word, *r in out:
                res[word] = tuple(r)
    mainland = mainland_terms()
    groups: dict[str, list] = defaultdict(list)
    for word, _, topics, split in rows:
        r = res[word]
        if word in mainland:
            groups["排除的詞（不計）"].append(r)
            continue
        groups["全部"].append(r)
        groups[f"全部（{'留出' if split == 'held' else '可補'}）"].append(r)
        for t in topics or ["一般"]:
            groups[t].append(r)
    misses: dict[str, list[str]] = defaultdict(list)
    for word, _, topics, _ in rows:
        known, _, page_t, _, _ = res[word]
        if not page_t and word not in mainland:
            for t in topics or ["一般"]:
                misses[t].append(word)

    def line(name: str, rs: list) -> str:
        n = len(rs)
        k, t1, t9, b1, b9 = (sum(r[i] for r in rs) / n for i in range(5))
        return f"| {NAMES.get(name, name)} | {n} | {k:.0%} | {t1:.1%} | {t9:.1%} | {b1:.1%} | {b9:.1%} |"

    print("| 領域 | 詞數 | 詞庫有 | 聲調完整：首選 | 前 9 名 | 不打聲調：首選 | 前 9 名 |\n|---|---|---|---|---|---|---|")
    for name in ("全部", "全部（可補）", "全部（留出）", "一般", "排除的詞（不計）"):
        if groups.get(name):
            print(line(name, groups[name]))
    for name, rs in sorted(((k, v) for k, v in groups.items() if not k.startswith("全部") and k != "一般"), key=lambda kv: -len(kv[1]))[: args.top]:
        print(line(name, rs))
    print()
    for name in ("computing", "software", "mathematics", "medicine", "law", "business"):
        if misses.get(name):
            print(f"- {NAMES.get(name, name)} 聲調完整、前 9 名也沒有的例子：{' '.join(misses[name][:25])}")
    if args.json:
        args.json.write_text(json.dumps({w: res[w] for w, *_ in rows}, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
