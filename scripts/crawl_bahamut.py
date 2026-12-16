"""Fetch Bahamut forum threads (the Lounge board etc.) as corpus for evaluation and parameter tuning (not part of the product; see docs/evaluation.md).

Usage:
    uv run python scripts/crawl_bahamut.py --boards 7506 60030 ... [--list-pages 20] [--threads 40]

Procedure:
1. For each board, scan the article lists of the first N pages and note each thread's floor count (tnum), skipping pinned threads
2. Order by floor count from high to low (more discussed first); the boards take turns fetching each page of their threads
3. Each floor is saved as one JSON line: board, thread, floor, author code, time, body

Rules:
- wait --delay seconds between requests (default 3); obey robots.txt (only B.php / C.php are used)
- the author ID is hashed into a code with a random local salt at fetch time, so real IDs are not stored on disk
- output goes to user_data/ (not in version control); an interrupted fetch can be resumed (threads already fetched are skipped)
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import secrets
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "https://forum.gamer.com.tw/"
USER_AGENT = "Mozilla/5.0 (compatible; finite-monkime-eval/0.1; research, non-commercial)"
FLOORS_PER_PAGE = 20
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "user_data" / "corpus" / "bahamut"


class Fetcher:
    def __init__(self, delay: float):
        self.delay = delay
        self.last = 0.0
        self.requests = 0

    def get(self, url: str) -> str | None:
        for attempt in range(3):
            wait = self.last + self.delay - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self.last = time.monotonic()
            self.requests += 1
            try:
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return resp.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as e:
                print(f"  HTTP {e.code}：{url}", file=sys.stderr)
                if e.code in (403, 404, 410):
                    return None
            except (urllib.error.URLError, TimeoutError) as e:
                print(f"  connection error ({e}): {url}", file=sys.stderr)
            time.sleep(self.delay * (2 ** (attempt + 1)))  # back off
        return None


# ---- Parsing ----

_ROW = re.compile(r'<tr class="b-list__row(?P<cls>[^"]*)".*?</tr>', re.S)
_THREAD = re.compile(r'href="C\.php\?bsn=(\d+)&(?:amp;)?snA=(\d+)&(?:amp;)?tnum=(\d+)[^"]*"[^>]*class="b-list__main__title[^"]*">([^<]*)<')


def parse_board_page(page: str) -> list[dict]:
    threads = []
    for m in _ROW.finditer(page):
        if "sticky" in m.group("cls"):
            continue
        t = _THREAD.search(m.group(0))
        if t:
            threads.append({"snA": int(t.group(2)), "tnum": int(t.group(3)), "title": html.unescape(t.group(4))})
    return threads


_POST_SPLIT = re.compile(r'<div class="c-post__header__author">')
_FLOOR = re.compile(r'data-floor="(\d+)"')
_USERID = re.compile(r'class="userid"[^>]*>([^<]+)<')
_MTIME = re.compile(r'data-mtime="([^"]+)"')
_CONTENT = re.compile(r'<div class="c-article__content">(.*?)</article>', re.S)
_DROP_BLOCKS = re.compile(r"<(blockquote|script|style)\b.*?</\1>", re.S | re.I)
_BREAKS = re.compile(r"<br\s*/?>|</(div|p|li|h\d)>", re.I)
_TAGS = re.compile(r"<[^>]+>")
_URL = re.compile(r"https?://\S+")


def extract_text(fragment: str) -> str:
    s = _DROP_BLOCKS.sub("\n", fragment)  # quotes, code blocks
    s = _BREAKS.sub("\n", s)
    s = _TAGS.sub("", s)
    s = html.unescape(s)
    s = _URL.sub("", s)
    lines = [ln.strip() for ln in s.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def parse_thread_page(page: str) -> list[dict]:
    posts = []
    for block in _POST_SPLIT.split(page)[1:]:
        floor, uid, mtime, content = (
            _FLOOR.search(block), _USERID.search(block), _MTIME.search(block), _CONTENT.search(block)
        )
        if not (floor and uid and content):
            continue
        posts.append({
            "floor": int(floor.group(1)),
            "user": uid.group(1).strip(),
            "time": mtime.group(1) if mtime else None,
            "text": extract_text(content.group(1)),
        })
    return posts


# ---- Anonymization ----


class Pseudonymizer:
    def __init__(self, out: Path):
        salt_file = out / ".salt"
        if not salt_file.exists():
            salt_file.write_text(secrets.token_hex(16), encoding="utf-8")
        self.salt = salt_file.read_text(encoding="utf-8").strip().encode()

    def __call__(self, user_id: str) -> str:
        return "u_" + hashlib.sha256(self.salt + user_id.lower().encode()).hexdigest()[:12]


# ---- Main flow ----


def scan_board(fetcher: Fetcher, bsn: int, pages: int, out: Path) -> list[dict]:
    index_file = out / "index" / f"{bsn}.json"
    if index_file.exists():
        return json.loads(index_file.read_text(encoding="utf-8"))
    threads: dict[int, dict] = {}
    for p in range(1, pages + 1):
        page = fetcher.get(f"{BASE}B.php?bsn={bsn}&page={p}")
        if page is None:
            break
        if "兒少保護" in page[:5000] and "b-list__row" not in page:
            print(f"board {bsn} requires login (minors protection), skipped", file=sys.stderr)
            return []
        rows = parse_board_page(page)
        if not rows:
            break
        for t in rows:
            threads.setdefault(t["snA"], t)
        print(f"board {bsn} list page {p}: {len(threads)} threads so far")
    result = sorted(threads.values(), key=lambda t: -t["tnum"])
    index_file.parent.mkdir(parents=True, exist_ok=True)
    index_file.write_text(json.dumps(result, ensure_ascii=False, indent=0), encoding="utf-8")
    return result


def crawl_thread(fetcher: Fetcher, bsn: int, thread: dict, max_pages: int, out: Path, anon: Pseudonymizer) -> int:
    target = out / "threads" / f"{bsn}_{thread['snA']}.jsonl"
    if target.exists():
        return 0
    n_pages = min(max_pages, -(-thread["tnum"] // FLOORS_PER_PAGE))
    rows = []
    for p in range(1, n_pages + 1):
        page = fetcher.get(f"{BASE}C.php?bsn={bsn}&snA={thread['snA']}&page={p}")
        if page is None:
            break
        for post in parse_thread_page(page):
            post["user"] = anon(post["user"])
            rows.append({"bsn": bsn, "snA": thread["snA"], **post})
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    tmp.replace(target)  # rename only after writing completes, so an interruption does not leave a half-written file
    return len(rows)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--boards", type=int, nargs="+", required=True)
    ap.add_argument("--list-pages", type=int, default=20, help="how many pages of article lists to scan per board (about 30 threads per page)")
    ap.add_argument("--threads", type=int, default=40, help="fetch the threads with the most floors on each board")
    ap.add_argument("--max-thread-pages", type=int, default=10, help="fetch at most this many pages per thread (20 floors per page)")
    ap.add_argument("--delay", type=float, default=3.0, help="seconds between requests")
    ap.add_argument("--max-requests", type=int, default=0, help="upper limit of total requests (0 = no limit)")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    fetcher = Fetcher(args.delay)
    anon = Pseudonymizer(args.out)

    queues = {}
    for bsn in args.boards:
        queues[bsn] = scan_board(fetcher, bsn, args.list_pages, args.out)[: args.threads]

    # boards take turns; within each board, ordered by floor count from high to low
    total_posts = 0
    for i in range(max((len(q) for q in queues.values()), default=0)):
        for bsn, q in queues.items():
            if i >= len(q):
                continue
            if args.max_requests and fetcher.requests >= args.max_requests:
                print(f"reached the request limit {args.max_requests}, stopping")
                return
            n = crawl_thread(fetcher, bsn, q[i], args.max_thread_pages, args.out, anon)
            if n:
                total_posts += n
                print(f"[{fetcher.requests} requests] board {bsn} thread {i + 1} ({q[i]['tnum']} floors): {n} floors, total {total_posts}")
    print(f"done: {fetcher.requests} requests, {total_posts} floors")


if __name__ == "__main__":
    main()
