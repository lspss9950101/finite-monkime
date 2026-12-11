"""英文拼字修正：打錯的英文字給修正建議（teh → the、recieve → receive）。

只看差一個字母的修正（替換、多打、少打、相鄰對調），依「修正後的詞頻 − 打錯的成本」排序。
詞表本身收了一些常見錯字（teh、recieve 都在，只是很少見），所以不是「不在詞表就是錯」，而是：
修正後的詞要比打的常見很多（成本差 margin 以上）才建議。

不修正：太短、有數字或大寫在中間（camelCase、識別字）、使用者自己常打的字、使用者連續不接受的建議。
"""

from __future__ import annotations

from dataclasses import dataclass

from .english import EnglishLexicon

ALPHABET = "abcdefghijklmnopqrstuvwxyz"
_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")
_POS = {c: (r, i + 0.5 * r) for r, row in enumerate(_ROWS) for i, c in enumerate(row)}
UNKNOWN_COST = 17.0  # 不在詞表的字：當成很少見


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


class Speller:
    def __init__(self, lexicon: EnglishLexicon, config: SpellConfig | None = None):
        self.lex = lexicon
        self.config = config or SpellConfig()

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
        if len(word) < c.min_len or not word.isascii() or not word.isalpha():
            return []
        if any(ch.isupper() for ch in word[1:]) and not word.isupper():  # camelCase、GitHub 之類
            return []
        w = word.lower()
        typed = self.lex.cost(w)
        # 三個字母以下（env、tsx 多半是縮寫）、不在詞表的短字：只收兩個字母對調（teh、hte、adn）
        swaps_only = len(w) <= 3
        if typed is None:
            swaps_only = swaps_only or len(w) < c.unknown_min_len
            typed = UNKNOWN_COST
        margin = c.margin if margin is None else margin
        best: dict[str, float] = {}
        for cand, penalty in self._edits(w):
            if swaps_only and (len(cand) != len(w) or sorted(cand) != sorted(w)):
                continue
            cost = self.lex.cost(cand)
            if cost is None or cand == w:
                continue
            score = cost + penalty
            if score + margin <= typed and score < best.get(cand, 1e9):
                best[cand] = score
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
    if typed[0].isupper():
        return word[0].upper() + word[1:]
    return word
