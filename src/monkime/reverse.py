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


def sentence_to_words(sentence: str, d: Dictionary) -> list[tuple[str, list[tuple[str, int]]]]:
    """最佳斷詞，每個詞附上讀音 [(base, tone)]。"""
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

    out = []
    for word in words:
        bases, tones, _ = d.readings[word][0]
        out.append((word, list(zip(bases, tones))))
    return out


def sentence_to_syllables(sentence: str, d: Dictionary) -> list[tuple[str, int]]:
    return [syl for _, syls in sentence_to_words(sentence, d) for syl in syls]


# 連續的 ASCII 非空白串，只要含程式碼常見符號（路徑、網址、旗標、版本號、識別字、反引號……）
# 就整段照打；不然 `/` 之類詞庫查不到的符號會讓整句反查失敗。純字母、純數字標點仍走原本的切法
_CODE_RUN = re.compile(
    r"(?=[!-~]*(?:[/_@~`\\]|--|[A-Za-z0-9][.:-][A-Za-z0-9]|\.[A-Za-z]))[!-~]+"
)
_TOKEN = re.compile(_CODE_RUN.pattern + r"|[A-Za-z]+| |(?:(?!" + _CODE_RUN.pattern + r")[^A-Za-z ])+")


def sentence_to_units(
    sentence: str, d: Dictionary, with_tones: bool = True, separators: bool = True, abbrev: bool = False,
    typist=None,
) -> list[tuple[str, str]]:
    """句子 -> [(文字單位, 按鍵)]。單位是一個中文字、一個英文詞或一個空白。

    separators：英文後直接接「字母鍵開頭的中文」時，是否補打分隔空白。
    abbrev：簡拼，2 字以上的詞每個字只打第一個注音符號（不打聲調）。
    typist：模擬打錯，(base, tone) -> 打出來的按鍵，或 None 表示這個音節打對（見 typo.Typist）。
    """
    out: list[tuple[str, str]] = []
    for tok in _TOKEN.findall(sentence):
        if tok == " " or tok.isascii():  # 含程式碼片段（整段 ASCII 非空白串）
            out.append((tok, tok))
        else:
            for word, syls in sentence_to_words(tok, d):
                for ch, (base, tone) in zip(word, syls):
                    if abbrev and len(word) >= 2:
                        out.append((ch, syllable_to_keys(base[0], None)))
                    else:
                        t = tone if with_tones else None
                        typed = typist(base, t) if typist is not None else None
                        out.append((ch, typed if typed is not None else syllable_to_keys(base, t)))
    # 英文詞後面直接接「字母鍵開頭的中文」時，補打一個空白分隔（模擬謹慎的使用者；
    # 引擎也能在字母段內自動切開，見 engine.english_edges）
    if not separators:
        return out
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


def sentence_to_keys(
    sentence: str, d: Dictionary, with_tones: bool = True, separators: bool = True, abbrev: bool = False
) -> str:
    """中文部分反查成注音按鍵；英文字母與空白照打。"""
    return "".join(k for _, k in sentence_to_units(sentence, d, with_tones, separators, abbrev))
