"""特殊符號與 emoji：打名稱（中文或英文），選字清單裡就會出現符號。

三張表依序讀（同一個符號以先出現的為準）：
1. 使用者的 symbols.txt（資料夾裡；存檔就重新讀）
2. 內建手寫的 symbols.txt（常用符號、台灣慣用說法）
3. symbols_unicode.txt：Unicode CLDR 的名稱與關鍵字（scripts/build_symbols.py 產生）

格式：符號<Tab>主要名稱<Tab>關鍵字（名稱之間逗號；關鍵字欄可省略）。

比對算一個分數（0～1 多一點，越大越前面），見 SymbolTable.lookup：
- 名稱怎麼對到：完全相同 1.0；連續包含（「右箭頭」在「朝右箭頭」裡、thumb 是 thumbs up 的開頭）0.55～0.9、
  照順序包含（「約等於」→「約略等於」）0.45～0.8，都依打的佔名稱多少；英文開頭佔不到一半的算弱（lol → lollipop）；
  英文差一個字母（arow）0.8
- 對到哪一欄：主要名稱 ×1、關鍵字 ×0.65（「哈哈」→ 😂），關鍵字對到越多符號（「臉」上百個）分數越低
- 名稱多了否定字（「開心」對「不開心」）減半；同一個符號對到好幾個名稱，另外加一點
選字清單裡，分數到 EARLY 的排在首選後面，其他排最後；使用者選過的符號另外加分（session 處理）。
名稱不分大小寫，也接受加了「符號／號」或英文複數的說法。符號只出現在選字清單，不會被自動選成首選。
"""

from __future__ import annotations

import math
from bisect import bisect_left
from pathlib import Path

HERE = Path(__file__).parent
BUILTIN = (HERE / "symbols.txt", HERE / "symbols_unicode.txt")
_ZH_SUFFIXES = ("符號", "記號", "號", "標記", "標誌", "表情", "圖案")
# 類別（設定裡可以個別關掉）：id -> (名稱, 例子)
CATEGORIES = {
    "arrows": ("箭頭", "→ ⇒ ↑"),
    "math": ("數學", "± ≈ ∑"),
    "greek": ("希臘字母", "α β π"),
    "units": ("單位與貨幣", "° ℃ €"),
    "punct": ("標點與括號", "「」 … 【】"),
    "shapes": ("形狀與記號", "★ ✓ ■"),
    "numbers": ("編號數字", "① Ⅱ ⑶"),
    "emoji_people": ("表情與人物", "😀 👍 🙏"),
    "emoji_nature": ("動物與自然", "🐒 🌸 🌧️"),
    "emoji_food": ("食物與飲料", "☕ 🍜 🍰"),
    "emoji_travel": ("旅行與地點", "🚀 🏠 🌏"),
    "emoji_activity": ("活動", "🎉 ⚽ 🎮"),
    "emoji_objects": ("物品", "💻 📱 📌"),
    "emoji_symbols": ("emoji 符號", "❤️ ✅ ⚠️"),
    "flags": ("旗幟", "🏁 🚩 🏳️"),
    "other": ("其他符號", "♪ ☯ ⌘"),
}

EARLY = 0.7  # 分數到這裡：排在首選後面
EXACT = 0.95  # 主要名稱完全相同（單字首選時放第一頁最後的門檻）
KEYWORD_WEIGHT = 0.65
_NEGATIONS = set("不沒非無未")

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
    def __init__(self, rows: list[tuple[str, list[str], list[str], str]] | None = None):
        self.primary: dict[str, list[str]] = {}
        self.keywords: dict[str, list[str]] = {}
        self.all_symbols: set[str] = set()
        self._order: dict[str, int] = {}  # 表內順序（同分時，手寫表、常用的在前）
        self.category: dict[str, str] = {}  # 符號 -> 類別（先出現的表為準）
        for sym, names, kws, cat in rows or []:
            self.all_symbols.add(sym)
            self._order.setdefault(sym, len(self._order))
            self.category.setdefault(sym, cat)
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
    def parse(text: str) -> list[tuple[str, list[str], list[str], str]]:
        """一行：符號<Tab>名稱<Tab>關鍵字<Tab>類別（後兩欄可省略）；「@類別」那行之後的預設是這個類別。"""
        out = []
        current = "other"
        for line in text.splitlines():
            if line.startswith("@"):
                current = line[1:].split()[0] if line[1:].split() else "other"
                continue
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            cols = line.split("\t")
            sym = cols[0].strip()
            if len(cols) < 2 or not sym:
                continue
            split = lambda s: [n.strip() for n in s.split(",") if n.strip()]  # noqa: E731
            cat = cols[3].strip() if len(cols) > 3 and cols[3].strip() else current
            out.append((sym, split(cols[1]), split(cols[2]) if len(cols) > 2 else [], cat if cat in CATEGORIES else "other"))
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

    def _fuzzy(self, q: str) -> list[tuple[str, float]]:
        """[(名稱, 比對品質)]：不含完全相同（另外算）。"""
        out = []
        if q.isascii():
            if len(q) < 3:
                return out
            i = bisect_left(self._ascii, q)
            while i < len(self._ascii) and self._ascii[i].startswith(q):
                n = self._ascii[i]
                if n != q:  # 開頭：打的佔不到一半（lol → lollipop）算弱
                    cover = len(q) / len(n)
                    out.append((n, (0.4 if cover >= 0.5 else 0.25) + 0.5 * cover))
                i += 1
            if len(q) >= 4:
                for L in (len(q) - 1, len(q), len(q) + 1):
                    out += [(n, 0.8) for n in self._by_len.get(L, ()) if _edit1(q, n)]
            return out
        if len(q) < 2:
            return out
        pools = [self._by_char.get(c) for c in set(q)]
        if not all(pools):
            return out
        for n in set.intersection(*pools):
            if n == q:
                continue
            cover = len(q) / len(n)
            if q in n:
                quality = 0.55 + 0.35 * cover
            elif _is_subseq(q, n):
                quality = 0.45 + 0.35 * cover
            else:
                continue
            if (set(n) - set(q)) & _NEGATIONS:
                quality *= 0.5
            out.append((n, quality))
        return out

    def _specific(self, name: str) -> float:
        k = len(self.keywords.get(name, ()))
        return 1.0 / (1.0 + 0.1 * math.log(max(k, 1)))

    def lookup(self, name: str) -> list[tuple[str, float]]:
        """[(符號, 分數)]，分數由大到小（同分照表內順序）。"""
        n = _norm(name)
        if not n:
            return []
        if n in self._memo:
            return self._memo[n]
        matches = [(v, 1.0 if v == n else 0.97) for v in self._variants(n)] + self._fuzzy(n)
        per_sym: dict[str, list[float]] = {}
        for fname, quality in matches:
            # 專一程度只算在關鍵字（主要名稱本來就是在講這個符號）
            for table, weight in ((self.primary, 1.0), (self.keywords, KEYWORD_WEIGHT * self._specific(fname))):
                for sym in table.get(fname, ()):
                    per_sym.setdefault(sym, []).append(quality * weight)
        scored = []
        for sym, xs in per_sym.items():
            xs.sort(reverse=True)
            scored.append((sym, xs[0] + min(0.1, 0.05 * sum(xs[1:]))))
        order = self._order
        scored.sort(key=lambda t: (-round(t[1], 6), order.get(t[0], 1 << 30)))
        if len(self._memo) > 512:
            self._memo.clear()
        self._memo[n] = scored
        return scored

    def symbols(self, name: str, min_score: float = 0.0) -> list[str]:
        return [s for s, sc in self.lookup(name) if sc >= min_score]
