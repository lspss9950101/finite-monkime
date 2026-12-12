# /// script
# requires-python = ">=3.13"
# dependencies = ["opencc==1.4.2", "pyarrow>=17"]
# ///
"""Chinese Wikipedia -> Taiwanese Traditional sentences (one sentence per line).

Two sources:
- hf (default): HuggingFace wikimedia/wikipedia 20231101.zh; Wikimedia has already cleaned it to plain text (parquet, about 1.7 GB),
  downloaded automatically to user_data/wiki/hf/
      uv run scripts/build_wiki_corpus.py [--jobs N]
- dump: the latest official XML dump (3.5 GB, must be downloaded by hand); this script's regex strips the wiki markup (a few leftovers remain)
      curl -L -o user_data/wiki/zhwiki-latest-pages-articles.xml.bz2 \\
          https://dumps.wikimedia.org/zhwiki/latest/zhwiki-latest-pages-articles.xml.bz2
      uv run scripts/build_wiki_corpus.py --source dump [--max-pages N] [--jobs N]

Output user_data/wiki/sentences.txt (not in version control).
Wikipedia content is CC-BY-SA 4.0: model data computed from it (bigram etc.) must likewise credit the source and be distributed under CC-BY-SA.

Processing: keep only articles (namespace 0, not redirects); roughly strip wiki markup (templates, tables, references, file links);
the regional conversion syntax -{...}- takes the Taiwan / Traditional version; OpenCC s2twp converts to Taiwanese Traditional wording (软件 -> 軟體);
split sentences at the final punctuation, keeping only sentences of 5–200 characters where more than half are Chinese characters.
"""

from __future__ import annotations

import argparse
import bz2
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DUMP = ROOT / "user_data" / "wiki" / "zhwiki-latest-pages-articles.xml.bz2"
HF_DIR = ROOT / "user_data" / "wiki" / "hf"
HF_URL = "https://huggingface.co/datasets/wikimedia/wikipedia/resolve/main/20231101.zh/train-{:05d}-of-00006.parquet"
HF_FILES = 6
OUT = ROOT / "user_data" / "wiki" / "sentences.txt"

_COMMENT = re.compile(r"<!--.*?-->", re.S)
_REF = re.compile(r"<ref[^>/]*/>|<ref[^>]*>.*?</ref>", re.S | re.I)
_BLOCK_TAGS = re.compile(r"<(math|code|pre|gallery|timeline|syntaxhighlight|score|chem)[^>]*>.*?</\1>", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")
_TEMPLATE = re.compile(r"\{\{[^{}]*\}\}")
_TABLE = re.compile(r"\{\|[^{}]*?\|\}", re.S)
_FILE_LINK = re.compile(r"\[\[(?:File|Image|檔案|文件|档案|图像|圖像|Category|分類|分类)[:：][^\[\]]*(?:\[\[[^\]]*\]\][^\[\]]*)*\]\]", re.I)
_LINK = re.compile(r"\[\[([^\[\]|]*\|)?([^\[\]]*)\]\]")
_EXT_LINK = re.compile(r"\[https?://\S+\s*([^\]]*)\]")
_CONV = re.compile(r"-\{(.*?)\}-", re.S)
_SENT_END = re.compile(r"(?<=[。！？；!?])|\n")
_HAN = re.compile(r"[一-鿿]")

_converter = None


def _pick_variant(m: re.Match) -> str:
    body = m.group(1)
    if ":" not in body and "：" not in body:
        return body
    variants = {}
    for part in body.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            variants[k.strip()] = v.strip()
    for k in ("zh-tw", "zh-hant", "zh-hk", "zh-mo", "zh", "zh-hans", "zh-cn"):
        if k in variants:
            return variants[k]
    return next(iter(variants.values()), "")


def clean(text: str) -> str:
    text = _COMMENT.sub("", text)
    text = _REF.sub("", text)
    text = _BLOCK_TAGS.sub("", text)
    text = _CONV.sub(_pick_variant, text)
    for _ in range(6):  # nested templates, from the inside out
        text, n = _TEMPLATE.subn("", text)
        if not n:
            break
    for _ in range(3):
        text, n = _TABLE.subn("", text)
        if not n:
            break
    text = _FILE_LINK.sub("", text)
    text = _LINK.sub(lambda m: m.group(2), text)
    text = _EXT_LINK.sub(lambda m: m.group(1), text)
    text = _TAG.sub("", text)
    text = text.replace("'''", "").replace("''", "")
    lines = []
    for line in text.split("\n"):
        line = line.strip()
        if not line or line[0] in "=|!{}" or line.startswith("__"):
            continue
        lines.append(line.lstrip("*#:; ").strip())
    return "\n".join(lines)


def _init() -> None:
    global _converter
    import opencc

    _converter = opencc.OpenCC("s2twp")


def process(texts: list[str], raw_wikitext: bool = True) -> list[str]:
    assert _converter is not None
    out = []
    for raw in texts:
        body = _converter.convert(clean(raw) if raw_wikitext else raw)
        for s in _SENT_END.split(body):
            s = s.strip()
            if 5 <= len(s) <= 200 and len(_HAN.findall(s)) * 2 >= len(s):
                out.append(s)
    return out


def pages(path: Path, max_pages: int):
    """Stream the dump and produce the wikitext of each article."""
    n = 0
    with bz2.open(path, "rb") as f:
        ns = title_ns = None
        for event, elem in ET.iterparse(f, events=("start", "end")):
            tag = elem.tag.rsplit("}", 1)[-1]
            if event == "start":
                if tag == "page":
                    title_ns = None
                continue
            if tag == "ns":
                title_ns = elem.text
            elif tag == "text":
                if title_ns == "0" and elem.text and not elem.text.lstrip().lower().startswith(("#redirect", "#重定向")):
                    yield elem.text
                    n += 1
                    if max_pages and n >= max_pages:
                        return
            elif tag == "page":
                elem.clear()
        del ns


def hf_pages(max_pages: int):
    """HuggingFace parquet: plain text of one article per row (downloaded first if needed)."""
    import urllib.request

    import pyarrow.parquet as pq

    HF_DIR.mkdir(parents=True, exist_ok=True)
    n = 0
    for i in range(HF_FILES):
        path = HF_DIR / f"train-{i:05d}-of-00006.parquet"
        if not path.exists():
            print(f"downloading {path.name}", flush=True)
            tmp = path.with_suffix(".part")
            urllib.request.urlretrieve(HF_URL.format(i), tmp)
            tmp.replace(path)
        pf = pq.ParquetFile(path)
        for batch in pf.iter_batches(columns=["text"], batch_size=1000):
            for text in batch.column(0).to_pylist():
                yield text
                n += 1
                if max_pages and n >= max_pages:
                    return


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", choices=["hf", "dump"], default="hf")
    ap.add_argument("--dump", type=Path, default=DUMP)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--max-pages", type=int, default=0, help="only process the first N articles (0 = all)")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--batch", type=int, default=200)
    args = ap.parse_args()

    t0 = time.perf_counter()
    n_pages = n_sent = n_chars = 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8", newline="\n") as out, ProcessPoolExecutor(args.jobs, initializer=_init) as pool:
        pending = []
        batch: list[str] = []

        def drain(limit: int) -> None:
            nonlocal n_sent, n_chars
            while len(pending) > limit:
                for s in pending.pop(0).result():
                    out.write(s + "\n")
                    n_sent += 1
                    n_chars += len(s)

        raw = args.source == "dump"
        source = pages(args.dump, args.max_pages) if raw else hf_pages(args.max_pages)
        for text in source:
            batch.append(text)
            n_pages += 1
            if len(batch) >= args.batch:
                pending.append(pool.submit(process, batch, raw))
                batch = []
                drain(args.jobs * 4)
                if n_pages % 20000 == 0:
                    print(f"{n_pages} articles, {n_sent} sentences, {time.perf_counter() - t0:.0f} s", flush=True)
        if batch:
            pending.append(pool.submit(process, batch, raw))
        drain(0)
    print(f"done: {n_pages} articles, {n_sent} sentences, {n_chars / 1e6:.0f}M characters, {time.perf_counter() - t0:.0f} s -> {args.out}")


if __name__ == "__main__":
    main()
