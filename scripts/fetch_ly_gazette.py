"""Download the committee records of the Legislative Yuan Gazette (立法院公報) as spoken turns, for the reranker's training text.

Usage: uv run python scripts/fetch_ly_gazette.py [--terms 10 11] [--every 7] [--delay 2]

Source: LYAPI (https://v2.ly.govapi.tw/, by OpenFun, dataset collection CC BY 4.0), which converts the gazette
(立法院公報, https://ppg.ly.gov.tw/) into text. The verbatim committee records hold the members' and officials'
spoken questions and answers (Copyright Act article 62: public statements of central government bodies may be used by anyone;
the Legislative Yuan's site allows reuse with attribution). Attribute as: 立法院公報（經 LYAPI 整理）.

Only agenda items of category 3 (委員會紀錄) are fetched. Each item is saved as user_data/ly/<agenda id>.tsv, one turn per
line: speaker<TAB>text. Turns are split at lines like 「范委員雲：」; written questions and tables are left in the
turn before them and are filtered when building sentences. Not in version control. Interrupted runs resume where they stopped.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "user_data" / "ly"
API = "https://v2.ly.govapi.tw"
AGENT = "finite-monkime-corpus/0.1"
COMMITTEE = 3
SPEAKER = re.compile(r"^([^：:\s]{2,14})：$")


def get(url: str, tries: int = 4) -> bytes:
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": AGENT})
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except Exception as e:  # network errors: back off and retry
            if k == tries - 1:
                raise
            print(f"  retry {url}: {e}", file=sys.stderr, flush=True)
            time.sleep(30 * (k + 1))
    raise AssertionError


def agendas(term: int, delay: float):
    page = 1
    while True:
        q = urllib.parse.urlencode({"屆": term, "limit": 500, "page": page})
        d = json.loads(get(f"{API}/gazette_agendas?{q}"))
        for a in d["gazetteagendas"]:
            yield a
        if page >= d["total_page"]:
            return
        page += 1
        time.sleep(delay)


def turns(page: str) -> list[tuple[str, str]]:
    text = html.unescape(re.sub(r"<[^>]+>", "\n", page))
    out: list[tuple[str, str]] = []
    who, buf = None, []
    for line in (ln.strip() for ln in text.split("\n")):
        if not line:
            continue
        m = SPEAKER.match(line)
        if m:
            if who and buf:
                out.append((who, "".join(buf)))
            who, buf = m.group(1), []
        elif who:
            buf.append(line)
    if who and buf:
        out.append((who, "".join(buf)))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--terms", type=int, nargs="+", default=[10, 11])
    ap.add_argument("--delay", type=float, default=2.0, help="seconds between requests")
    ap.add_argument("--every", type=int, default=7, help="take every k-th committee record, spread over the terms (about 45,000 characters each)")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    n = n_turns = 0
    for term in args.terms:
        items = [a for a in agendas(term, args.delay) if a.get("類別代碼") == COMMITTEE][:: args.every]
        print(f"term {term}: {len(items)} committee records", flush=True)
        for a in items:
            dest = args.out / f"{a['公報議程編號']}.tsv"
            if dest.exists():
                continue
            urls = [u["url"] for u in a.get("處理後公報網址") or [] if u.get("type") == "html"]
            if not urls:
                dest.write_text("", encoding="utf-8")
                continue
            ts = []
            for u in urls:
                time.sleep(args.delay)
                try:
                    ts += turns(get(u).decode("utf-8", "replace"))
                except Exception as e:
                    print(f"  skipped {u}: {e}", file=sys.stderr, flush=True)
            tmp = dest.with_suffix(".part")
            tmp.write_text("".join(f"{w}\t{t}\n" for w, t in ts if "\t" not in t), encoding="utf-8")
            tmp.rename(dest)
            n += 1
            n_turns += len(ts)
            if n % 20 == 0:
                print(f"{n} records, {n_turns} turns, {time.perf_counter() - t0:.0f} s", flush=True)
    print(f"done: {n} new records, {n_turns} turns -> {args.out}")


if __name__ == "__main__":
    main()
