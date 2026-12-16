"""Completion: completes what the user is typing, only when very confident (a hint next to the cursor, accepted with Tab; see pime/service.py).

Two kinds, each with its own switch (settings complete_en and complete_zh):
- English and identifiers: the word being typed is the start of a project word or a user English word (set_pro -> set_project_words): complete it to the shortest such word.
  It competes in the same pool as spelling correction: the one closer to what was typed (edit distance) wins, and when they are equally close, a word the user has typed before wins
  (composit: composite is 1 away, composition is 3 away -> corrected to composite; bop -> bopomofo, no correction).
- Chinese phrases: collocations the user has typed. After the current segment, if the user has typed the next word >= MIN_COUNT times and it makes up >= MIN_SHARE of all collocations after the previous word (天賦 -> 樹, 超分 -> 演算法), several words can be chained.

The thresholds were measured with the Bahamut simulation (docs/frontend.md, 「補完」): with 3 or more sightings and an 80% or higher share, the suggestions are almost always right, but they rarely appear (conservative: a wrong guess is more annoying than no hint).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

MIN_PREFIX = 3  # minimum number of letters typed before English completion is offered
MIN_EXTRA = 2  # minimum number of letters to add (adding just one is not worth a Tab)
MIN_COUNT = 2.9  # Chinese: the collocation must have been typed at least 3 times (counts decay over time, so 3 recent uses are slightly under 3)
MIN_SHARE = 0.8  # Chinese: share of all collocations that follow the previous word
MIN_PREV = 2  # Chinese: the previous word must be at least this many characters (what follows a single character is too varied: 吃 -> 舊, 多 -> 個)
MIN_ZH_EXTRA = 2  # Chinese: complete at least this many characters (adding one character saves nothing: 選 -> 字)
MAX_WORDS = 3  # Chinese: at most this many words chained
MAX_CHARS = 8
COMMON_SHARE = 0.8  # phrases everyone uses: how predictable the rest must be
DEFAULT_PHRASES = Path(__file__).resolve().parents[2] / "data" / "chinese" / "phrases.tsv"

_TOKEN = re.compile(r"[A-Za-z0-9_.\-]+$")  # the last segment of a code snippet (eng in src/monkime/eng)
_HAN = re.compile(r"^[一-鿿]+$")


def en_prefix(text: str) -> str:
    """The word being typed at the end of the segment text (for a path, the last part of the path)."""
    m = _TOKEN.search(text)
    return m.group() if m else ""


def complete_en(prefix: str, words: Iterable[str]) -> str | None:
    """The word that prefix completes to (returns the whole word, case as in the word list): the shortest matching word (fewest letters added). Returns None if there are two or more shortest matches, or if what was typed is already a remembered word."""
    if len(prefix) < MIN_PREFIX or not prefix[0].isalpha():
        return None
    low = prefix.lower()
    seen: dict[str, str] = {}
    for w in words:
        lw = w.lower()
        if lw == low:
            return None  # what was typed is already a remembered word: do not complete
        if lw.startswith(low) and len(w) >= len(prefix) + MIN_EXTRA:
            # the same word in different cases (project original vs. the user's lowercase): keep the original with capitals
            if lw not in seen or (seen[lw] == lw and w != lw):
                seen[lw] = w
    if not seen:
        return None
    shortest = min(len(lw) for lw in seen)
    best = [w for lw, w in seen.items() if len(lw) == shortest]
    return best[0] if len(best) == 1 else None


def edit_distance(a: str, b: str) -> int:
    """Case-insensitive edit distance (insertion, deletion and substitution each count as 1)."""
    a, b = a.lower(), b.lower()
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def prefer_completion(typed: str, completed: str | None, fixed: str | None) -> bool:
    """Compete with spelling correction in the same pool: the one closer to what was typed (edit distance) wins; when equally close, the remembered word (completion) wins."""
    if completed is None:
        return False
    if fixed is None:
        return True
    return edit_distance(typed, completed) <= edit_distance(typed, fixed)


def complete_zh(prev: str, next_words, before: str = "", after_two=None, common=None) -> str | None:
    """What follows prev (the text of the current segment); before is the word in front of it.
    next_words(word), after_two(word, word) -> [(next word, count)], sorted by count; a next word "" is the end.
    After two words the next one is far better known than after one, so that is tried first. common: see Phrases."""
    out, first, cur = "", before, prev
    for _ in range(MAX_WORDS):
        if not _HAN.match(cur):
            break
        nxt = after_two(first, cur) if first and after_two is not None else []
        if sum(c for _, c in nxt) < MIN_COUNT:
            nxt = next_words(cur) if out or len(cur) >= MIN_PREV else []
        if not nxt:
            break
        word, c = nxt[0]
        total = sum(x for _, x in nxt)
        if c < MIN_COUNT or c < MIN_SHARE * total or not _HAN.match(word) or len(out) + len(word) > MAX_CHARS:
            break
        out += word
        first, cur = cur, word
    if len(out) >= MIN_ZH_EXTRA:
        return out
    return common(before, prev, next_words) if common is not None else None


class Phrases:
    """Short phrases common in forum posts (data/chinese/phrases.tsv): for what the user has not typed often enough themselves.
    Shown when nearly everyone continues this way (COMMON_SHARE), or when the user has continued this way at least once."""

    def __init__(self, rows: Iterable[tuple[str, str, float]]):
        self.rest: dict[str, tuple[str, float]] = {}
        for head, rest, share in rows:
            if head not in self.rest or share > self.rest[head][1]:
                self.rest[head] = (rest, share)

    @classmethod
    def load(cls, path: Path = DEFAULT_PHRASES) -> Phrases:
        if not path.exists():
            return cls(())
        rows = (line.split("\t") for line in path.read_text(encoding="utf-8").splitlines() if not line.startswith("#"))
        return cls((r[0], r[1], float(r[2])) for r in rows)

    def __call__(self, before: str, prev: str, next_words) -> str | None:
        rest, share = self.rest.get(before + prev) or self.rest.get(prev) or ("", 0.0)
        if rest and (share >= COMMON_SHARE or any(w and rest.startswith(w) for w, _ in next_words(prev))):
            return rest
        return None
