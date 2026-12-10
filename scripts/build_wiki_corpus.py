# /// script
# requires-python = ">=3.13"
# dependencies = ["opencc==1.4.2", "pyarrow>=17"]
# ///
"""中文維基百科 -> 台灣繁體句子（一行一句）。

兩種來源：
- hf（預設）：HuggingFace wikimedia/wikipedia 20231101.zh，Wikimedia 官方已清成純文字（parquet，約 1.7 GB），
  自動下載到 user_data/wiki/hf/
      uv run scripts/build_wiki_corpus.py [--jobs N]
- dump：官方最新 XML dump（3.5 GB，需自行下載），用本腳本的 regex 去 wiki 語法（會留少量殘渣）
      curl -L -o user_data/wiki/zhwiki-latest-pages-articles.xml.bz2 \\
          https://dumps.wikimedia.org/zhwiki/latest/zhwiki-latest-pages-articles.xml.bz2
      uv run scripts/build_wiki_corpus.py --source dump [--max-pages N] [--jobs N]

輸出 user_data/wiki/sentences.txt（不進版控）。
維基內容 CC-BY-SA 4.0：由它統計出的模型資料（bigram 等）散布時同樣要標示來源、以 CC-BY-SA 提供。

處理：只取條目（namespace 0、非重新導向）；粗略去掉 wiki 語法（模板、表格、參考資料、檔案連結）；
地區轉換語法 -{...}- 取台灣／繁體版本；OpenCC s2twp 轉成台灣繁體用詞（软件 -> 軟體）；
依句末標點切句，只留 5–200 字、漢字佔一半以上的句子。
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
    for _ in range(6):  # 巢狀模板由內而外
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
    """串流讀 dump，產生條目的 wikitext。"""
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
    """HuggingFace parquet：每列一個條目的純文字（必要時先下載）。"""
    import urllib.request

    import pyarrow.parquet as pq

    HF_DIR.mkdir(parents=True, exist_ok=True)
    n = 0
    for i in range(HF_FILES):
        path = HF_DIR / f"train-{i:05d}-of-00006.parquet"
        if not path.exists():
            print(f"下載 {path.name}", flush=True)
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
    ap.add_argument("--max-pages", type=int, default=0, help="只處理前 N 個條目（0 = 全部）")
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
                    print(f"{n_pages} 條目，{n_sent} 句，{time.perf_counter() - t0:.0f} 秒", flush=True)
        if batch:
            pending.append(pool.submit(process, batch, raw))
        drain(0)
    print(f"完成：{n_pages} 條目，{n_sent} 句，{n_chars / 1e6:.0f}M 字，{time.perf_counter() - t0:.0f} 秒 -> {args.out}")


if __name__ == "__main__":
    main()
