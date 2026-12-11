"""特殊符號與 emoji：打名稱（中文或英文），選字清單裡就會出現符號。

三張表依序讀（同一個符號以先出現的為準）：
1. 使用者的 symbols.txt（資料夾裡；存檔就重新讀）
2. 內建手寫的 symbols.txt（常用符號、台灣慣用說法）
3. symbols_unicode.txt：Unicode CLDR 的名稱與關鍵字（scripts/build_symbols.py 產生）

格式：符號<Tab>主要名稱<Tab>關鍵字（名稱之間逗號；關鍵字欄可省略）。

比對分等級（數字小的排前面）：
- EXACT：主要名稱完全相同（「箭頭」「讚」「thumbsup」）
- CLOSE：模糊比對且很接近：中文照順序包含在名稱裡、蓋過大半（「右箭頭」→「朝右箭頭」、「約等於」→「約略等於」）；
  英文是開頭（thumb → thumbs up）或差一個字母（arow → arrow）
- KEYWORD：關鍵字完全相同（「哈哈」→ 😂、「臉」→ 上百個表情）
- LOOSE：模糊比對但差比較多
名稱不分大小寫，也接受加了「符號／號」或英文複數的說法。符號只出現在選字清單，不會被自動選成首選。
"""

from __future__ import annotations

from bisect import bisect_left
from pathlib import Path

HERE = Path(__file__).parent
BUILTIN = (HERE / "symbols.txt", HERE / "symbols_unicode.txt")
_ZH_SUFFIXES = ("符號", "記號", "號", "標記", "標誌", "表情", "圖案")
EXACT, CLOSE, KEYWORD, LOOSE = 0, 1, 2, 3
CLOSE_COVER = 0.6  # 中文模糊比對：打的字數 / 名稱字數 到這個比例算 CLOSE
_NEGATIONS = set("不沒非無未")  # 名稱多了否定字（「開心」對「不開心」）只算 LOOSE


def _norm(name: str) -> str:
    return " ".join(name.lower().split())


def _is_subseq(q: str, name: str) -> bool:
    it = iter(name)
    return all(c in it for c in q)


def _edit1(a: str, b: str) -> bool:
    """差一個字母（替換、多、少、相鄰對調）。"""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1
                                  and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    if len(a) > len(b):
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    return a[i:] == b[i + 1:]


class SymbolTable:
    def __init__(self, rows: list[tuple[str, list[str], list[str]]] | None = None):
        self.primary: dict[str, list[str]] = {}
        self.keywords: dict[str, list[str]] = {}
        self.all_symbols: set[str] = set()
        for sym, names, kws in rows or []:
            self.all_symbols.add(sym)
            for table, ns in ((self.primary, names), (self.keywords, kws)):
                for n in ns:
                    lst = table.setdefault(_norm(n), [])
                    if sym not in lst:
                        lst.append(sym)
        # 模糊比對用的索引：中文名稱依字；英文名稱排序（找開頭）與依長度（差一個字母）
        self._by_char: dict[str, set[str]] = {}
        self._ascii: list[str] = []
        names = set(self.primary) | set(self.keywords)
        for n in names:
            if n.isascii():
                self._ascii.append(n)
            else:
                for c in set(n):
                    self._by_char.setdefault(c, set()).add(n)
        self._ascii.sort()
        self._by_len: dict[int, list[str]] = {}
        for n in self._ascii:
            self._by_len.setdefault(len(n), []).append(n)
        self._memo: dict[str, list[tuple[str, int]]] = {}

    @staticmethod
    def parse(text: str) -> list[tuple[str, list[str], list[str]]]:
        out = []
        for line in text.splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            cols = line.split("\t")
            sym = cols[0].strip()
            if len(cols) < 2 or not sym:
                continue
            split = lambda s: [n.strip() for n in s.split(",") if n.strip()]  # noqa: E731
            out.append((sym, split(cols[1]), split(cols[2]) if len(cols) > 2 else []))
        return out

    @classmethod
    def load(cls, user_file: Path | None = None) -> SymbolTable:
        t = cls()
        t.user_file = user_file
        t._mtime = None
        t._loaded = False
        t.refresh()
        return t

    def refresh(self) -> None:
        """使用者的表改了就重新讀（每次開選字清單時呼叫，只看檔案時間）。"""
        path = getattr(self, "user_file", None)
        try:
            mtime = path.stat().st_mtime if path is not None else None
        except OSError:
            mtime = None
        if getattr(self, "_loaded", False) and mtime == self._mtime:
            return
        rows = []
        if mtime is not None:
            try:
                rows += self.parse(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                pass
        for f in BUILTIN:
            if f.exists():
                rows += self.parse(f.read_text(encoding="utf-8"))
        fresh = SymbolTable(rows)
        user_file = path
        self.__dict__.update(fresh.__dict__)
        self.user_file, self._mtime, self._loaded = user_file, mtime, True

    # ---- 查詢 ----

    def _variants(self, n: str) -> list[str]:
        out = [n]
        for suf in _ZH_SUFFIXES:  # 「箭頭符號」→「箭頭」
            if n.endswith(suf) and len(n) > len(suf):
                out.append(n[: -len(suf)])
        if n.isascii() and n.endswith("s") and len(n) > 3:  # arrows → arrow
            out.append(n[:-1])
        return out

    def _fuzzy(self, q: str) -> list[tuple[str, int, float]]:
        """[(名稱, 等級, 分數)]：分數越大越接近。"""
        out = []
        if q.isascii():
            if len(q) < 3:
                return out
            i = bisect_left(self._ascii, q)
            while i < len(self._ascii) and self._ascii[i].startswith(q):
                n = self._ascii[i]
                if n != q:
                    out.append((n, CLOSE if len(q) / len(n) >= 0.5 else LOOSE, len(q) / len(n)))
                i += 1
            if len(q) >= 4:
                for L in (len(q) - 1, len(q), len(q) + 1):
                    out += [(n, CLOSE, 0.9) for n in self._by_len.get(L, ()) if _edit1(q, n)]
            return out
        if len(q) < 2:
            return out
        pools = [self._by_char.get(c) for c in set(q)]
        if not all(pools):
            return out
        for n in set.intersection(*pools):
            if n != q and _is_subseq(q, n):
                cover = len(q) / len(n)
                close = cover >= CLOSE_COVER and not (set(n) - set(q)) & _NEGATIONS
                out.append((n, CLOSE if close else LOOSE, cover))
        return out

    def lookup(self, name: str) -> list[tuple[str, int]]:
        """[(符號, 等級)]，依等級、接近程度排好，同一個符號只留最好的等級。"""
        n = _norm(name)
        if not n:
            return []
        if n in self._memo:
            return self._memo[n]
        hits: list[tuple[int, float, int, str]] = []  # (等級, -分數, 表內順序, 符號)
        for v in self._variants(n):
            for i, s in enumerate(self.primary.get(v, ())):
                hits.append((EXACT, 0.0, i, s))
            for i, s in enumerate(self.keywords.get(v, ())):
                hits.append((KEYWORD, 0.0, i, s))
        for fname, level, score in self._fuzzy(n):
            for i, s in enumerate(self.primary.get(fname, ())):
                hits.append((level, -score, i, s))
            for i, s in enumerate(self.keywords.get(fname, ())):
                hits.append((max(level, KEYWORD) if level == CLOSE else LOOSE, -score, i, s))
        best: dict[str, int] = {}
        for level, _, _, s in sorted(hits):
            best.setdefault(s, level)
        out = list(best.items())
        if len(self._memo) > 512:
            self._memo.clear()
        self._memo[n] = out
        return out

    def symbols(self, name: str, max_level: int = LOOSE) -> list[str]:
        return [s for s, lv in self.lookup(name) if lv <= max_level]
