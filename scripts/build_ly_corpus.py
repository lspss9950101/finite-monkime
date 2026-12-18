"""Legislative Yuan Gazette turns (scripts/fetch_ly_gazette.py) -> per-speaker corpus in the forum corpus's format.

Usage: uv run python scripts/build_ly_corpus.py [--eval 20] [--late 0.25]

Split by time and by person: the latest --late share of the records is for evaluation, the earlier ones for training, and an
evaluation speaker's earlier turns are used for neither. Splitting by person alone left nearly every meeting on both sides
(499 of 503), so its bill names and agencies leaked into the evaluation.

Each speaker (a member or an official) is one simulated user, their spoken turns in meeting order. The turns are cut at
punctuation into pieces like the forum corpus (2-30 characters, at least 2 Chinese characters).
Not speakers: the chair (a role several people take; mostly reads the procedure), attendance lists, written questions.
Speaker names are replaced by codes; as with the forum data, only aggregate results are reported, never per person.

Output user_data/corpus/ly/ (not in version control):
    users/<code>.tsv        evaluation users: the --eval speakers with the most pieces in the late records; lines "ly<TAB>record<TAB>piece"
    train_users/<code>.tsv  everyone else's turns in the early records: training text
    sentences.txt           the same training turns whole, a sentence a line with its punctuation (build_rerank_data.py --sentences)
    sentences_val.txt       every tenth training speaker instead: validation of the reranker
    manifest.json           {"sim": [...], "holdout": [], "train": [...]} in simulate.py's format
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "user_data" / "ly"
OUT = ROOT / "user_data" / "corpus" / "ly"
ROLE = re.compile(r"(委員|部長|署長|院長|局長|主委|主任委員|處長|司長|總長|執行長|秘書長|總裁|董事長|總經理|校長|市長|縣長|主計長|審計長|主任|次長|首長)")
NOT_SPEAKER = ("主席", "出席", "列席", "書面", "請假", "記錄", "紀錄", "時間", "地點", "說明", "附註", "決定", "決議")
SENTENCE = re.compile(r"[^。！？]+[。！？]?")
CUT = re.compile(r"[，。！？；：、,.!?;:…「」『』（）()〔〕【】《》〈〉—\-～~\s]+")
HAN = re.compile(r"[\u4e00-\u9fff]")
OK = re.compile(r"^[\u4e00-\u9fffA-Za-z0-9 ]+$")


def speaker(name: str) -> bool:
    return bool(ROLE.search(name)) and not any(x in name for x in NOT_SPEAKER) and len(name) <= 12


def pieces(text: str) -> list[str]:
    out = []
    for p in CUT.split(text):
        p = p.strip()
        if 2 <= len(p) <= 30 and len(HAN.findall(p)) >= 2 and OK.match(p) and not re.search(r"\d{3,}", p):
            out.append(p)
    return out


def order(stem: str) -> tuple[int, int, int, int]:
    """Record id, volume (3 digits) issue (2-3) book (2) _ item -> publication order (issue 100 comes after 99)."""
    head, _, item = stem.partition("_")
    return int(head[:3]), int(head[3:-2]), int(head[-2:]), int(item or 0)


def code(name: str) -> str:
    return "ly_" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:10]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", type=Path, default=SRC)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--eval", type=int, default=20, help="number of evaluation users (the speakers with the most pieces)")
    ap.add_argument("--late", type=float, default=0.25, help="share of the records (the latest) kept for evaluation")
    ap.add_argument("--max-turn", type=int, default=3000, help="skip turns longer than this (prepared statements read aloud)")
    args = ap.parse_args()
    files = sorted(args.src.glob("*.tsv"), key=lambda f: order(f.stem))
    issues = sorted({order(f.stem)[:2] for f in files})
    first_late = issues[round(len(issues) * (1 - args.late))]  # whole issues: one meeting's items stay on one side
    early: dict[str, list[tuple[str, str]]] = defaultdict(list)
    whole: dict[str, list[str]] = defaultdict(list)
    late: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for f in files:
        by = late if order(f.stem)[:2] >= first_late else early
        for line in f.read_text(encoding="utf-8").splitlines():
            name, _, text = line.partition("\t")
            if speaker(name) and len(text) <= args.max_turn:
                by[name] += [(f.stem, p) for p in pieces(text)]
                if by is early:
                    whole[name] += [x for x in SENTENCE.findall(text) if HAN.search(x)]
    evals = sorted(late, key=lambda n: -len(late[n]))[: args.eval]
    train = sorted((n for n in early if n not in evals and early[n]), key=lambda n: -len(early[n]))
    for sub in ("users", "train_users"):
        (args.out / sub).mkdir(parents=True, exist_ok=True)
        for old in (args.out / sub).glob("ly_*.tsv"):  # this script's own output of an earlier split
            old.unlink()
    manifest = {"note": "Legislative Yuan Gazette committee records (立法院公報, via LYAPI), one user per speaker",
                "sim": [], "holdout": [], "train": []}
    for names, by, sub, key in ((evals, late, "users", "sim"), (train, early, "train_users", "train")):
        for n in names:
            rows = by[n]
            (args.out / sub / f"{code(n)}.tsv").write_text("".join(f"ly\t{r}\t{p}\n" for r, p in rows), encoding="utf-8")
            manifest[key].append({"user": code(n), "chunks": len(rows), "boards": ["ly"]})
    (args.out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    by_code = sorted(train, key=code)
    for names, dest in ((set(by_code[::10]), "sentences_val.txt"), (set(by_code) - set(by_code[::10]), "sentences.txt")):
        (args.out / dest).write_text("".join(x.strip() + "\n" for n in by_code if n in names for x in whole[n]), encoding="utf-8")
    n_eval = sum(len(late[n]) for n in evals)
    n_train = sum(len(early[n]) for n in train)
    print(f"evaluation from volume {first_late[0]} issue {first_late[1]} on: {len(evals)} speakers, {n_eval} pieces "
          f"(smallest {len(late[evals[-1]]) if evals else 0}); training {len(train)} speakers, {n_train} pieces -> {args.out}")


if __name__ == "__main__":
    main()
