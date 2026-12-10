"""抓巴哈姆特哈啦區討論串，作為評測／調參數用語料（不進產品，見 DESIGN.md「評測」）。

用法：
    uv run python scripts/crawl_bahamut.py --boards 7506 60030 ... [--list-pages 20] [--threads 40]

流程：
1. 每個看板掃前 N 頁文章列表，記下每串的樓層數（tnum），略過置頂
2. 依樓層數由高到低（討論度高的先抓），各板輪流抓討論串的每一頁
3. 每樓存成一行 JSON：看板、串、樓層、作者代號、時間、內文

規矩：
- 每次請求間隔 --delay 秒（預設 3）；遵守 robots.txt（只用 B.php／C.php）
- 作者 ID 在抓取當下就以本機隨機鹽值雜湊成代號，硬碟上不存真實 ID
- 輸出在 user_data/（不進版控），可中斷後續抓（已抓完的串會略過）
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
                print(f"  連線錯誤（{e}）：{url}", file=sys.stderr)
            time.sleep(self.delay * (2 ** (attempt + 1)))  # 退避
        return None


# ---- 解析 ----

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
    s = _DROP_BLOCKS.sub("\n", fragment)  # 引言、程式碼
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


# ---- 匿名化 ----


class Pseudonymizer:
    def __init__(self, out: Path):
        salt_file = out / ".salt"
        if not salt_file.exists():
            salt_file.write_text(secrets.token_hex(16), encoding="utf-8")
        self.salt = salt_file.read_text(encoding="utf-8").strip().encode()

    def __call__(self, user_id: str) -> str:
        return "u_" + hashlib.sha256(self.salt + user_id.lower().encode()).hexdigest()[:12]


# ---- 主流程 ----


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
            print(f"看板 {bsn} 需要登入（兒少保護），略過", file=sys.stderr)
            return []
        rows = parse_board_page(page)
        if not rows:
            break
        for t in rows:
            threads.setdefault(t["snA"], t)
        print(f"看板 {bsn} 列表第 {p} 頁：累計 {len(threads)} 串")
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
    tmp.replace(target)  # 寫完才改名，中斷時不會留下半個檔
    return len(rows)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--boards", type=int, nargs="+", required=True)
    ap.add_argument("--list-pages", type=int, default=20, help="每板掃幾頁文章列表（每頁約 30 串）")
    ap.add_argument("--threads", type=int, default=40, help="每板抓樓層數最多的幾串")
    ap.add_argument("--max-thread-pages", type=int, default=10, help="每串最多抓幾頁（每頁 20 樓）")
    ap.add_argument("--delay", type=float, default=3.0, help="請求間隔秒數")
    ap.add_argument("--max-requests", type=int, default=0, help="總請求上限（0 = 不限）")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    fetcher = Fetcher(args.delay)
    anon = Pseudonymizer(args.out)

    queues = {}
    for bsn in args.boards:
        queues[bsn] = scan_board(fetcher, bsn, args.list_pages, args.out)[: args.threads]

    # 各板輪流，每板依樓層數由高到低
    total_posts = 0
    for i in range(max((len(q) for q in queues.values()), default=0)):
        for bsn, q in queues.items():
            if i >= len(q):
                continue
            if args.max_requests and fetcher.requests >= args.max_requests:
                print(f"達到請求上限 {args.max_requests}，停止")
                return
            n = crawl_thread(fetcher, bsn, q[i], args.max_thread_pages, args.out, anon)
            if n:
                total_posts += n
                print(f"[{fetcher.requests} 次請求] 看板 {bsn} 第 {i + 1} 串（{q[i]['tnum']} 樓）：{n} 樓，累計 {total_posts}")
    print(f"完成：{fetcher.requests} 次請求，{total_posts} 樓")


if __name__ == "__main__":
    main()
