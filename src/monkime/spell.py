"""英文拼字修正：打錯的英文字給修正建議（teh → the、recieve → receive、dont → don't）。

兩份資料分工：
- 字典（data/english/spell.txt，SCOWL）判斷拼得對不對：在字典裡的字英數模式不修；修正只修成字典裡的字
- 詞頻表（EnglishLexicon）排序：從網路文字統計，也收了常見錯字，所以不拿來判斷對錯
只看差一個字母的修正（替換、多打、少打、相鄰對調；少打撇號的另外優先），依「修正後的詞頻 + 打錯的成本」排序，
而且要比打的那個字常見很多（成本差 margin 以上）才建議。

不修正：太短、有數字或大寫在中間（camelCase、識別字）、使用者自己常打的字、使用者連續不接受的建議。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .english import DATA_DIR, EnglishLexicon

DICT_FILE = DATA_DIR / "spell.txt"
SEED_FILE = DATA_DIR / "seed.txt"  # 中英混打常見詞：也當拼對的字
TECH_FILE = DATA_DIR / "tech.txt"  # 程式與科技用語（config、repo、json）：也當拼對的字

ALPHABET = "abcdefghijklmnopqrstuvwxyz"
_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")
_POS = {c: (r, i + 0.5 * r) for r, row in enumerate(_ROWS) for i, c in enumerate(row)}
UNKNOWN_COST = 17.0  # 不在詞表的字：當成很少見
WORD_COST = 13.0  # 在字典、不在詞頻表的字


def _adjacent(a: str, b: str) -> bool:
    pa, pb = _POS.get(a), _POS.get(b)
    return bool(pa and pb) and abs(pa[0] - pb[0]) <= 1 and abs(pa[1] - pb[1]) <= 1.0


@dataclass
class SpellConfig:
    min_len: int = 3
    adjacent_sub: float = 1.0  # 打到隔壁鍵
    vowel_sub: float = 1.0  # 母音互換（definately、seperate：拼字常錯）
    other_sub: float = 2.5
    transpose: float = 1.0
    insert: float = 2.0  # 多打一個字母
    delete: float = 2.0  # 少打一個字母
    double: float = 1.0  # 重複字母多打或少打一個（occured、untill）
    first_letter: float = 2.5  # 動到第一個字母（很少打錯；避免 json → son、async → sync）
    unknown_min_len: int = 5  # 不在詞表的字太短：只收兩個字母對調（hte、adn），其他不修（cfg、ctx 多半是縮寫）
    margin: float = 2.5  # 英數模式（Tab 直接替換）：修正後要比打的常見這麼多（-log）才建議
    candidate_margin: float = 1.5  # 注音模式的選字清單：寬一點，反正要使用者自己選
    apostrophe: float = 0.3  # 一個錯再加少打撇號（dnot → don't）
    two_edits: float = 4.5  # 差兩個字母的成本（兩個錯，比一個錯貴；選字清單裡一律排在差一個的後面）
    tech_cost: float = 10.0  # 程式用語的詞頻（詞頻表低估了：json 和少見字一樣）
    two_edit_min_len: int = 5
    known_margin: float = 2.5  # 拼對的字（選字清單才看）：鄰居要常見這麼多（form → from；monkey 不給 money）


def load_dictionary(paths=(DICT_FILE, SEED_FILE, TECH_FILE)) -> set[str]:
    words: set[str] = set()
    for path in paths:
        if Path(path).exists():
            for line in Path(path).read_text(encoding="utf-8").splitlines():
                line = line.split("\t")[0].strip().lower()
                if line and not line.startswith("#"):
                    words.update(line.split())  # tech.txt 一行好幾個
    return words


class Speller:
    def __init__(self, lexicon: EnglishLexicon, config: SpellConfig | None = None, words: set[str] | None = None):
        self.lex = lexicon
        self.config = config or SpellConfig()
        # 字典沒有（還沒產生 spell.txt）時退回用詞頻表當字典
        self.words = words if words is not None else load_dictionary()
        self.has_dict = len(self.words) > 10000
        self.tech = load_dictionary((TECH_FILE,))
        self.extra: frozenset[str] = frozenset()  # 專案用詞、使用者的英文詞（monkime、typinglog）：也當拼對的字

    def set_extra(self, words) -> None:
        self.extra = frozenset(w.lower() for w in words if len(w) >= 3 and w.isalpha())

    def _within_two(self, w: str):
        """字典裡和 w 差兩個以內（含相鄰對調）的字；依開頭兩個字母與長度分組，只比附近的。"""
        if not hasattr(self, "_buckets"):
            buckets: dict[tuple[str, int], list[tuple[str, int]]] = {}
            for x in self.words:
                if len(x) >= 3 and x.isalpha():
                    buckets.setdefault((x[:2], len(x)), []).append((x, _mask(x)))
            self._buckets = buckets
        mw = _mask(w)
        for L in range(len(w) - 2, len(w) + 3):
            for x, mx in self._buckets.get((w[:2], L), ()):
                if (mw ^ mx).bit_count() > 4:  # 兩個錯最多改變四個字母的有無：先用位元篩掉
                    continue
                d = _dl2(w, x)
                if d <= 2:
                    yield x, d
        for x in self.extra:
            if abs(len(x) - len(w)) <= 2 and x[:1] == w[:1] and x not in self.words:
                d = _dl2(w, x)
                if d <= 2:
                    yield x, d

    def known(self, w: str) -> bool:
        return w in self.extra or (w in self.words if self.has_dict else w in self.lex)

    def _cost(self, w: str) -> float:
        c = self.lex.cost(w.replace("'", ""))
        if w in self.tech or w in self.extra:
            return min(c, self.config.tech_cost) if c is not None else self.config.tech_cost
        return WORD_COST if c is None else c

    def _edits(self, w: str):
        c = self.config
        vowels = set("aeiou")
        for i in range(len(w) + 1):
            left, right = w[:i], w[i:]
            first = c.first_letter if i == 0 else 0.0
            if right:  # 多打的刪掉
                dup = (left and left[-1] == right[0]) or (len(right) > 1 and right[1] == right[0])
                yield left + right[1:], (c.double if dup else c.insert) + first
                for ch in ALPHABET:
                    if ch != right[0]:
                        if _adjacent(ch, right[0]):
                            pen = c.adjacent_sub
                        elif ch in vowels and right[0] in vowels:
                            pen = c.vowel_sub
                        else:
                            pen = c.other_sub
                        yield left + ch + right[1:], pen + first
            if len(right) > 1 and right[0] != right[1]:
                yield left + right[1] + right[0] + right[2:], c.transpose + first
            for ch in ALPHABET:  # 少打的補上
                dup = (left and left[-1] == ch) or (right and right[0] == ch)
                yield left + ch + right, (c.double if dup else c.delete) + first

    def suggestions(self, word: str, margin: float | None = None, n: int = 3) -> list[str]:
        """由好到壞的修正建議（保留大小寫樣式）；不像打錯就回傳空的。"""
        c = self.config
        if not word.isascii() or not word.isalpha():
            return []
        w = word.lower()
        loose = margin is not None and margin < c.margin
        # 少打撇號（dont、im、thats）：字典有加撇號的寫法就是它。拼對的字（cant、its）只在選字清單給
        if len(w) >= 2 and (loose or not self.known(w)):
            fixes = [x for x in (w[:i] + "'" + w[i:] for i in range(1, len(w))) if self.known(x)]
            if fixes:
                return [_match_case(word, x) for x in fixes[:n]]
        if len(word) < c.min_len:
            return []
        if any(ch.isupper() for ch in word[1:]) and not word.isupper():  # camelCase、GitHub 之類
            return []
        margin = c.margin if margin is None else margin
        known = self.known(w)
        if known:
            if margin >= c.margin:
                return []  # 拼對的字：英數模式不修（選字清單才看有沒有更常見的鄰居，form → from）
            margin = c.known_margin
        typed = self.lex.cost(w)
        # 三個字母以下（env、tsx 多半是縮寫）、不在詞表的短字：只收對調與補撇號（teh、adn、im）
        swaps_only = len(w) <= 3
        if typed is None:
            swaps_only = swaps_only or len(w) < c.unknown_min_len
            typed = UNKNOWN_COST
        elif not known:
            typed = max(typed, WORD_COST)  # 字典沒有：詞頻表裡的多半是常見錯字
        best: dict[str, float] = {}
        def consider(cand: str, penalty: float, edits: int = 1) -> None:
            if swaps_only and sorted(cand.replace("'", "")) != sorted(w):
                return
            if cand == w or not self.known(cand):
                return
            score = self._cost(cand) + penalty
            if score + margin <= typed and (edits, score) < best.get(cand, (9, 1e9)):
                best[cand] = (edits, score)

        for cand, penalty in self._edits(w):
            consider(cand, penalty)
            if "'" not in cand and len(cand) >= 2 and not self.known(cand):  # 再補撇號：dnot → dont → don't
                for i in range(1, len(cand)):
                    consider(cand[:i] + "'" + cand[i:], penalty + c.apostrophe)
        tab_mode = margin >= c.margin
        if not swaps_only and len(w) >= c.two_edit_min_len and not known and not (tab_mode and best):
            # 差兩個字母（tommorow、recieev、definatly → definitely）：只比開頭兩個字母相同、長度差不多的字。
            # 英數模式只在差一個的都對不到時才試（Tab 直接換，要保守）
            for cand, d in self._within_two(w):
                if d == 2:
                    consider(cand, c.two_edits, edits=2)
        out = sorted(best, key=best.get)[:n]
        return [_match_case(word, x) for x in out]

    def correction(self, word: str) -> str | None:
        """有把握的修正（英數模式 Tab 直接替換用）。"""
        s = self.suggestions(word, n=1)
        return s[0] if s else None

    def candidates(self, word: str) -> list[str]:
        """注音模式選字清單用（寬一點）。"""
        return self.suggestions(word, margin=self.config.candidate_margin)


def _match_case(typed: str, word: str) -> str:
    if typed.isupper() and len(typed) > 1:
        return word.upper()
    if typed[0].isupper() or word.startswith("i'"):  # I'm、I'll 一定大寫
        return word[0].upper() + word[1:]
    return word


def _dl2(a: str, b: str) -> int:
    """Damerau-Levenshtein 距離（相鄰對調算一次），超過 2 就回傳 3（提早結束）。"""
    la, lb = len(a), len(b)
    if abs(la - lb) > 2:
        return 3
    prev2: list[int] | None = None
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        ai = a[i - 1]
        low = 3
        for j in range(1, lb + 1):
            v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ai != b[j - 1]))
            if prev2 is not None and j > 1 and ai == b[j - 2] and a[i - 2] == b[j - 1]:
                v = min(v, prev2[j - 2] + 1)
            cur[j] = v
            low = min(low, v)
        if low > 2:
            return 3
        prev2, prev = prev, cur
    return prev[lb]


def _mask(w: str) -> int:
    m = 0
    for ch in w:
        m |= 1 << (ord(ch) - 97)
    return m
