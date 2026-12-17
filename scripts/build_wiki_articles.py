# /// script
# requires-python = ">=3.13"
# dependencies = ["opencc==1.4.2", "pyarrow>=17"]
# ///
"""Wikipedia articles for the long-window evaluation: one article typed from start to end is one window used for a long time
(writing a report or a document: its names and terms come back again and again), which the forum posts cannot show
(a sitting there is a few dozen short posts on changing topics).

Usage: uv run scripts/build_wiki_articles.py [--articles 28] [--min 80] [--max 300]

The articles come from the last HuggingFace parquet file (train-00005), which data/chinese/bigram.tsv and the word lists were
not counted from (user_data/wiki/sentences.txt holds the first 300 000 articles, the first file). Sentences are cleaned and
converted as scripts/build_wiki_corpus.py does; articles with --min to --max sentences are kept, evenly spread over the file.
Each sentence is then cut at punctuation and digits into what is typed in one go, as the forum corpus is
(scripts/build_bahamut_corpus.py: chunks).

With --fit: articles from train-00004 instead (not the evaluation's), into user_data/eval/wiki_articles_fit.tsv, for fitting
(scripts/fit_session_layer.py).

Output user_data/eval/wiki_articles.tsv (not in version control; Wikipedia, CC-BY-SA 4.0): title<TAB>piece, in order.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_wiki_corpus as W  # noqa: E402
from build_bahamut_corpus import chunks  # noqa: E402

SOURCE = W.HF_DIR / "train-00005-of-00006.parquet"
OUT = ROOT / "user_data" / "eval" / "wiki_articles.tsv"
MIN_HAN = 2  # pieces with fewer Chinese characters are left out (as the forum corpus's --min-han)


def main() -> None:
    import pyarrow.parquet as pq

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--articles", type=int, default=28)
    ap.add_argument("--min", type=int, default=80, help="fewest sentences in an article")
    ap.add_argument("--max", type=int, default=300, help="most sentences in an article")
    ap.add_argument("--fit", action="store_true", help="fitting articles from train-00004 (wiki_articles_fit.tsv)")
    args = ap.parse_args()
    source, out = SOURCE, OUT
    if args.fit:
        source, out = W.HF_DIR / "train-00004-of-00006.parquet", OUT.with_name("wiki_articles_fit.tsv")
    W._init()
    pf = pq.ParquetFile(source)
    step = 10  # every 10th article is looked at (the cleaning is slow); of those that fit, --articles evenly spread are kept
    fit: list[tuple[str, list[str]]] = []
    seen = 0
    for batch in pf.iter_batches(columns=["title", "text"], batch_size=2000):
        for title, text in zip(batch.column(0).to_pylist(), batch.column(1).to_pylist()):
            seen += 1
            if seen % step or "\t" in title or "列表" in title:  # (a list is not prose)
                continue
            sents = W.process([text], raw_wikitext=False)
            if args.min <= len(sents) <= args.max:
                fit.append((title, sents))
    kept = [fit[i * len(fit) // args.articles] for i in range(min(args.articles, len(fit)))]
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="\n") as f:
        for title, sents in kept:
            for s in sents:
                for piece in chunks(s, MIN_HAN):
                    f.write(f"{title}\t{piece}\n")
    n = sum(len(s) for _, s in kept)
    print(f"wrote {out.relative_to(ROOT)}: {len(kept)} articles, {n} sentences ({len(fit)} fit, of {seen // step} looked at)")


if __name__ == "__main__":
    main()
