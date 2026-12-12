"""For evaluation: reverse-look up a sentence in the dictionary to get a Dachen keystroke sequence.

Method: best word segmentation of the sentence by unigram cost; each word takes its most frequent reading.
Polyphonic characters may get the wrong reading; when precision matters, write the keystrokes directly in the corpus.
"""

from __future__ import annotations

import re

from .bopomofo import syllable_to_keys
from .dictionary import Dictionary


class ReverseLookupError(ValueError):
    pass


def sentence_to_words(sentence: str, d: Dictionary) -> list[tuple[str, list[tuple[str, int]]]]:
    """Best segmentation; each word carries its readings [(base, tone)]."""
    n = len(sentence)
    best: list[tuple[float, int, str] | None] = [None] * (n + 1)  # (cost, start, word)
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


# A run of consecutive non-space ASCII characters is typed as a whole if it contains common code symbols (paths, URLs, flags,
# version numbers, identifiers, backticks, ...); otherwise symbols such as `/` that the dictionary cannot look up would make the
# whole sentence fail. Pure letters and pure digit/punctuation runs still use the original splitting.
_CODE_RUN = re.compile(
    r"(?=[!-~]*(?:[/_@~`\\]|--|[A-Za-z0-9][.:-][A-Za-z0-9]|\.[A-Za-z]))[!-~]+"
)
_TOKEN = re.compile(_CODE_RUN.pattern + r"|[A-Za-z]+| |(?:(?!" + _CODE_RUN.pattern + r")[^A-Za-z ])+")


def sentence_to_units(
    sentence: str, d: Dictionary, with_tones: bool = True, separators: bool = True, abbrev: bool = False,
    typist=None,
) -> list[tuple[str, str]]:
    """sentence -> [(text unit, keys)]. A unit is one Chinese character, one English word, or one space.

    separators: whether to type a separating space when an English word is directly followed by Chinese that starts with a letter key.
    abbrev: abbreviated input: for words of 2+ characters, each character types only its first Bopomofo symbol (no tone).
    typist: simulated typos, (base, tone) -> the keys typed, or None if this syllable is typed correctly (see typo.Typist).
    """
    out: list[tuple[str, str]] = []
    for tok in _TOKEN.findall(sentence):
        if tok == " " or tok.isascii():  # includes code snippets (a whole run of ASCII non-space characters)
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
    # When an English word is directly followed by Chinese that starts with a letter key, type one separating space
    # (simulating a careful user; the engine can also split inside a letter run on its own, see engine.english_edges)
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
    """Chinese part reverse-looked-up to Bopomofo keystrokes; English letters and spaces are typed as they are."""
    return "".join(k for _, k in sentence_to_units(sentence, d, with_tones, separators, abbrev))
