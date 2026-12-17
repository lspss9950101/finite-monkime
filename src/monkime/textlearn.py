"""Learning from text the user supplies (their notes, articles, an exported chat): the words they use, what follows what, and words the
dictionary lacks, so the input method does not start from zero.

Runs in the settings window's process (the backend keeps answering keys meanwhile). Only the result (words and counts) goes to the
backend, the text itself is never stored or sent anywhere. Everything that is not Chinese is dropped except plain English words, so numbers,
addresses and links are not learned.

analyse() -> a JSON-compatible dict: {"uni": [[word, n]], "bi": [[a, b, n]], "tri": [[a, b, c, n]], "words": [[word, [syllables], n]], "english": [[word, n]], ...}
apply() adds it to a UserModel with the weight of automatic results accepted as-is (SCALE times that, at most MAX_COUNT per entry):
corrections made while typing still win. The decay clock does not advance.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict

from .bopomofo import format_syllable
from .dictionary import Dictionary
from .reverse import ReverseLookupError, sentence_to_words

# function words and pronouns: next to anything they form a phrase, not a word
FUNCTION_CHARS = frozenset("的了我你您他她它是在也都就不很太更最還又再嗎吧呢啊喔哦和與跟或把被給讓要會能可有沒這那哪個一")

MAX_CHARS = 5_000_000
MIN_WORD = 3  # a new word must appear this many times
MIN_VARIETY = 2  # ... with this many different characters on each side (start and end of a run count every time)
MAX_SHARE = 0.6  # ... and no single one this often
MIN_PMI = 3.0
MIN_TOGETHER = 0.6
MIN_PAIR = 2  # pairs and triples seen once say little
MIN_EN = 3
MAX_REPEATS = 3  # the same line (signature, template) counts at most this many times
MAX_ROWS = 60_000  # per table
SCALE = 1.0
MAX_COUNT = 20

_HAN = re.compile(r"[一-鿿]+")
_NOISE = re.compile(r"https?://\S+|www\.\S+|\S+@\S+\.\S+|\S*[\\/_]\S*[\\/_]\S*")
_EN = re.compile(r"(?<![A-Za-z0-9_.\-])[A-Za-z]{3,24}(?![A-Za-z0-9_\-])")
# LINE chat export: 「上午09:12<TAB>name<TAB>message」 (or 09:12); a message with several lines continues without the prefix
_CHAT = re.compile(r"^(?:(?:上午|下午|[AaPp][Mm])\s*)?\d{1,2}:\d{2}(?:\s*[AaPp][Mm])?\t([^\t]+)\t(.*)$")
_CHAT_DATE = re.compile(r"^\d{4}[./-]\d{1,2}[./-]\d{1,2}\b.{0,8}$")


def decode(data: bytes) -> str:
    """Text files come in UTF-8, UTF-16 (Notepad) or Big5."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp950", "replace")


def speakers(text: str) -> list[tuple[str, int]]:
    """If the text is a chat export: who speaks and how many messages; otherwise empty."""
    lines = text.splitlines()
    found = Counter(m.group(1).strip() for m in map(_CHAT.match, lines) if m)
    return found.most_common(50) if sum(found.values()) >= max(3, len(lines) * 0.2) else []


def messages_of(text: str, speaker: str) -> str:
    out, mine = [], False
    for line in text.splitlines():
        m = _CHAT.match(line)
        if m:
            mine = m.group(1).strip() == speaker
            line = m.group(2)
        elif not line.strip() or _CHAT_DATE.match(line):
            mine = False
        if mine:
            out.append(line)
    return "\n".join(out)


def _clean(text: str) -> list[str]:
    seen: Counter = Counter()
    out = []
    for line in text[:MAX_CHARS].splitlines():
        line = line.strip()
        seen[line] += 1
        if line and seen[line] <= MAX_REPEATS:
            out.append(_NOISE.sub(" ", line))
    return out


def _piece_reading(word: str, d: Dictionary) -> tuple[str, ...] | None:
    """Syllables of a dictionary word; None for a character with several common readings (行, 重)."""
    rs = d.readings[word]
    if len(word) == 1 and len(rs) > 1:
        by_base: Counter = Counter()
        for bases, _, f in rs:
            by_base[bases] += f
        if by_base.most_common(1)[0][1] < 0.8 * sum(by_base.values()):
            return None
    bases, tones, _ = rs[0]
    return tuple(format_syllable(b, t) for b, t in zip(bases, tones))


def find_words(runs: list[str], cut: dict[str, list[str]], d: Dictionary) -> dict[str, tuple[tuple[str, ...], int]]:
    """Words the dictionary lacks: runs of 2-4 characters that appear again and again in different surroundings, whose parts belong together,
    and that do not cut a dictionary word in two."""
    grams: Counter = Counter()
    for r in runs:
        for n in (1, 2, 3, 4):
            grams.update(r[i : i + n] for i in range(len(r) - n + 1))
    total = sum(map(len, runs))
    left: dict[str, Counter] = defaultdict(Counter)
    right: dict[str, Counter] = defaultdict(Counter)
    pieces: dict[str, Counter] = defaultdict(Counter)
    for k, r in enumerate(runs):
        ws = cut.get(r)
        if ws is None:
            continue
        pos = 0
        for i in range(len(ws)):
            t = ws[i]
            for j in range(i + 1, min(len(ws), i + 4)):
                t += ws[j]
                if len(t) > 4:
                    break
                if t in d.word_freq or grams[t] < MIN_WORD or t[0] in FUNCTION_CHARS or t[-1] in FUNCTION_CHARS:
                    continue
                end = pos + len(t)
                left[t][r[pos - 1] if pos else f"^{k}"] += 1
                right[t][r[end] if end < len(r) else f"${k}"] += 1
                pieces[t][tuple(ws[i : j + 1])] += 1
            pos += len(ws[i])
    good: dict[str, tuple[tuple[str, ...], int]] = {}
    for t, cuts in pieces.items():
        n = sum(cuts.values())
        if n < MIN_WORD or any(len(s) < MIN_VARIETY or max(s.values()) > MAX_SHARE * n for s in (left[t], right[t])):
            continue
        # the parts belong together: far more often than by chance, or (chance says little in a short text) they hardly appear apart
        if not all(
            math.log(grams[t] * total / (grams[t[:i]] * grams[t[i:]])) >= MIN_PMI
            or grams[t] >= MIN_TOGETHER * max(grams[t[:i]], grams[t[i:]])
            for i in range(1, len(t))
        ):
            continue
        reading: list[str] = []
        for p in cuts.most_common(1)[0][0]:
            r = _piece_reading(p, d)
            if r is None:
                break
            reading += r
        else:
            good[t] = (tuple(reading), n)
    # part of a longer new word nearly every time it appears: only the longer one
    return {t: v for t, v in good.items() if not any(t != u and t in u and good[u][1] >= 0.7 * v[1] for u in good)}


def analyse(text: str, d: Dictionary, progress=lambda share: None) -> dict:
    lines = _clean(text)
    runs = [r for line in lines for r in _HAN.findall(line)]
    english = Counter(w for line in lines for w in _EN.findall(line))

    def segment(r: str) -> list[str] | None:
        try:
            return [w for w, _ in sentence_to_words(r, d)]
        except ReverseLookupError:  # a character the dictionary cannot type
            return None

    cut: dict[str, list[str]] = {}
    for i, r in enumerate(runs):
        if r not in cut and (ws := segment(r)):
            cut[r] = ws
        if i % 2000 == 0:
            progress(i / len(runs))
    new = find_words(runs, cut, d)
    uni: Counter = Counter()
    bi: Counter = Counter()
    tri: Counter = Counter()
    for r in runs:
        ws = cut.get(r)
        if ws is None:
            continue
        ws = _merge(ws, new)
        uni.update(ws)
        bi.update(zip(ws, ws[1:]))
        tri.update(zip(ws, ws[1:], [*ws[2:], ""]))
    top = lambda c, least: [[*(k if isinstance(k, tuple) else (k,)), n] for k, n in c.most_common(MAX_ROWS) if n >= least]  # noqa: E731
    return {
        "chars": sum(map(len, runs)), "uni": top(uni, 1), "bi": top(bi, MIN_PAIR), "tri": top(tri, MIN_PAIR),
        "words": [[w, list(r), n] for w, (r, n) in sorted(new.items(), key=lambda x: -x[1][1])],
        "english": top(english, MIN_EN),
    }


def _merge(ws: list[str], new) -> list[str]:
    """Put the pieces of new words back together."""
    out: list[str] = []
    i = 0
    while i < len(ws):
        for j in range(min(len(ws), i + 4), i + 1, -1):
            t = "".join(ws[i:j])
            if t in new:
                out.append(t)
                i = j
                break
        else:
            out.append(ws[i])
            i += 1
    return out


def check(result: dict) -> dict:
    """The analysis arrived over the pipe: make sure every row has the right shape before anything is added."""
    out: dict = {"chars": max(0, int(result["chars"]))}
    for name, size in (("uni", 1), ("bi", 2), ("tri", 3), ("english", 1)):
        rows = result[name][:MAX_ROWS]
        if not all(len(r) == size + 1 and all(isinstance(w, str) and len(w) <= 24 for w in r[:-1]) and r[-1] > 0 for r in rows):
            raise ValueError(name)
        out[name] = rows
    words = result["words"][:MAX_ROWS]
    if not all(2 <= len(w) <= 4 and isinstance(w, str) and len(r) == len(w) for w, r, _ in words):
        raise ValueError("words")
    out["words"] = words
    return out


def apply(m, result: dict, unknown_english=lambda word: True, skip=frozenset()) -> dict:
    """Add an analysis to the user model. skip: new words the user unticked in the preview."""
    once = m.config.accept_weight * SCALE
    scope = ("", "")
    words = english = 0
    for w, reading, _ in result["words"]:
        if w not in skip and m.add_word(w, tuple(reading)):
            words += 1
    for name, size in (("uni", 1), ("bi", 2), ("tri", 3)):
        table = getattr(m, name)
        for *key, n in result[name]:
            if skip.isdisjoint(key):
                table.add(tuple(key) if size > 1 else key[0], scope, once * min(n, MAX_COUNT), m.clock, m.decay)
    for w, _ in result["english"]:
        if not m.has_word(w) and unknown_english(w):
            m.add_en_word(w)
            english += 1
    m.volume.add("", scope, float(min(result["chars"], 20_000)), m.clock, m.decay)
    m.version += 1
    return {"words": words, "english": english, "pairs": len(result["bi"])}
