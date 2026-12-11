"""補完：只在很有把握時，把使用者正在打的東西補完（游標旁提示、Tab 採用；見 pime/service.py）。

兩種，各有開關（設定 complete_en、complete_zh）：
- 英文與識別字：正在打的字是專案用詞或使用者英文詞的開頭（set_pro → set_project_words）：補最短的那個。
  跟拼字修正放在同一個池子比：離打的字近的（編輯距離）優先，一樣近時記過的詞優先
  （composit：composite 差 1、composition 差 3 → 修正成 composite；bop → bopomofo，沒有修正）。
- 中文詞組：使用者自己打過的搭配。目前分段後面，使用者打過 ≥ MIN_COUNT 次、而且佔那個詞後面所有搭配的
  ≥ MIN_SHARE（天賦 → 樹、超分 → 演算法），可以連續接幾個詞。

門檻是巴哈模擬量出來的（DESIGN.md「補完」）：看過 3 次以上、佔八成以上時，推薦的幾乎都對，
但很少出現（保守：猜錯比沒提示煩）。
"""

from __future__ import annotations

import re
from collections.abc import Iterable

MIN_PREFIX = 3  # 英文至少打了幾個字才補
MIN_EXTRA = 2  # 至少要補幾個字（只差一個字不值得按 Tab）
MIN_COUNT = 2.9  # 中文：這個搭配至少打過 3 次（隨時間衰減，剛打過的 3 次略少於 3）
MIN_SHARE = 0.8  # 中文：佔前一個詞後面所有搭配的比例
MIN_PREV = 2  # 中文：前面的詞至少幾個字（單字後面接什麼太雜：吃 → 舊、多 → 個）
MIN_ZH_EXTRA = 2  # 中文：至少補幾個字（補一個字省不了什麼：選 → 字）
MAX_WORDS = 3  # 中文：最多連續補幾個詞
MAX_CHARS = 8

_TOKEN = re.compile(r"[A-Za-z0-9_.\-]+$")  # 程式碼片段的最後一段（src/monkime/eng 的 eng）
_HAN = re.compile(r"^[一-鿿]+$")


def en_prefix(text: str) -> str:
    """分段文字結尾正在打的字（路徑取最後一段）。"""
    m = _TOKEN.search(text)
    return m.group() if m else ""


def complete_en(prefix: str, words: Iterable[str]) -> str | None:
    """prefix 補完成哪個詞（回傳整個詞，大小寫照詞表）：對得上的詞裡最短的（補最少字）；
    最短的有兩個以上、或打的本身就是記過的詞時 None。"""
    if len(prefix) < MIN_PREFIX or not prefix[0].isalpha():
        return None
    low = prefix.lower()
    seen: dict[str, str] = {}
    for w in words:
        lw = w.lower()
        if lw == low:
            return None  # 打的就是記過的詞：不補
        if lw.startswith(low) and len(w) >= len(prefix) + MIN_EXTRA:
            # 同一個字不同大小寫（專案原文、使用者小寫）：留有大寫的原文
            if lw not in seen or (seen[lw] == lw and w != lw):
                seen[lw] = w
    if not seen:
        return None
    shortest = min(len(lw) for lw in seen)
    best = [w for lw, w in seen.items() if len(lw) == shortest]
    return best[0] if len(best) == 1 else None


def edit_distance(a: str, b: str) -> int:
    """不分大小寫的編輯距離（插入、刪除、替換各算 1）。"""
    a, b = a.lower(), b.lower()
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def prefer_completion(typed: str, completed: str | None, fixed: str | None) -> bool:
    """補完和拼字修正放在同一個池子比：離打的字近的（編輯距離）優先，一樣近時記過的詞（補完）優先。"""
    if completed is None:
        return False
    if fixed is None:
        return True
    return edit_distance(typed, completed) <= edit_distance(typed, fixed)


def complete_zh(prev: str, next_words) -> str | None:
    """prev（目前分段的文字）後面接什麼：next_words(詞) -> [(下一個詞, 次數)]，依次數排序。"""
    if len(prev) < MIN_PREV:
        return None
    out = ""
    cur = prev
    for _ in range(MAX_WORDS):
        if not _HAN.match(cur):
            break
        nxt = next_words(cur)
        if not nxt:
            break
        word, c = nxt[0]
        total = sum(x for _, x in nxt)
        if c < MIN_COUNT or c < MIN_SHARE * total or not _HAN.match(word) or len(out) + len(word) > MAX_CHARS:
            break
        out += word
        cur = word
    return out if len(out) >= MIN_ZH_EXTRA else None
