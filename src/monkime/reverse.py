"""評測用：把句子用詞庫反查成大千按鍵序列。

做法：以 unigram 成本對句子做最佳斷詞，每個詞取頻率最高的讀音。
多音字可能選錯讀音；需要精確時，可在語料裡直接寫出按鍵。
"""

from __future__ import annotations

import re

from .bopomofo import syllable_to_keys
from .dictionary import Dictionary


class ReverseLookupError(ValueError):
    pass


def sentence_to_syllables(sentence: str, d: Dictionary) -> list[tuple[str, int]]:
    n = len(sentence)
    best: list[tuple[float, int, str] | None] = [None] * (n + 1)  # (成本, 起點, 詞)
    best[0] = (0.0, 0, "")
    for i in range(n):
        if best[i] is None:
            continue
        base_cost = best[i][0]
        for j in range(i + 1, min(n, i + d.max_word_len) + 1):
            word = sentence[i:j]
            freq = d.word_freq.get(word)
            if freq is None:
                continue
            cost = base_cost + d.cost(freq)
            if best[j] is None or cost < best[j][0]:
                best[j] = (cost, i, word)
    if best[n] is None:
        missing = [ch for ch in sentence if ch not in d.word_freq]
        raise ReverseLookupError(f"詞庫查不到：{''.join(missing) or sentence}")

    words = []
    pos = n
    while pos > 0:
        _, start, word = best[pos]  # type: ignore[misc]
        words.append(word)
        pos = start
    words.reverse()

    syllables: list[tuple[str, int]] = []
    for word in words:
        bases, tones, _ = d.readings[word][0]
        syllables.extend(zip(bases, tones))
    return syllables


_TOKEN = re.compile(r"[A-Za-z]+| |[^A-Za-z ]+")


def sentence_to_units(sentence: str, d: Dictionary, with_tones: bool = True) -> list[tuple[str, str]]:
    """句子 -> [(文字單位, 按鍵)]。單位是一個中文字、一個英文詞或一個空白。"""
    out: list[tuple[str, str]] = []
    for tok in _TOKEN.findall(sentence):
        if tok == " " or tok.isascii():
            out.append((tok, tok))
        else:
            syls = sentence_to_syllables(tok, d)
            out.extend(
                (ch, syllable_to_keys(base, tone if with_tones else None))
                for ch, (base, tone) in zip(tok, syls)
            )
    # 英文詞後面直接接「字母鍵開頭的中文」時，使用者必須打一個空白分隔
    # （英文邊要求整段連續字母，否則 YT上 = YTg;4 會黏成一個英文片段）
    fixed: list[tuple[str, str]] = []
    for i, (text, keys) in enumerate(out):
        fixed.append((text, keys))
        nxt = out[i + 1] if i + 1 < len(out) else None
        if (
            nxt is not None
            and text.isascii() and text.isalpha()
            and not (nxt[0].isascii()) and nxt[1][:1].isascii() and nxt[1][:1].isalpha()
        ):
            fixed.append((" ", " "))
    return fixed


def sentence_to_keys(sentence: str, d: Dictionary, with_tones: bool = True) -> str:
    """中文部分反查成注音按鍵；英文字母與空白照打。"""
    return "".join(k for _, k in sentence_to_units(sentence, d, with_tones))
