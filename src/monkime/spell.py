"""English spelling correction: suggests fixes for mistyped English words (teh -> the, recieve -> receive, dont -> don't).

The two data sources have separate jobs:
- the dictionary (data/english/spell.txt, SCOWL) decides whether a word is spelled correctly: a word in the dictionary is not corrected in English mode, and corrections only go to dictionary words
- the frequency list (EnglishLexicon) is used for ranking: it is counted from web text and also contains common misspellings, so it is not used to judge right or wrong
Only one-letter corrections are considered (substitution, extra letter, missing letter, swapping adjacent letters; a missing apostrophe is handled separately and first). Results are ranked by "corrected word's frequency + cost of the typo", and a suggestion is made only when the corrected word is much more common than the typed one (cost difference of at least margin).

Not corrected: words that are too short, words with digits or capitals in the middle (camelCase, identifiers), words the user types often on purpose, and suggestions the user keeps rejecting.
"""

from __future__ import annotations

import bisect
import itertools
from dataclasses import dataclass
from pathlib import Path

from .english import DATA_DIR, EnglishLexicon

DICT_FILE = DATA_DIR / "spell.txt"
SEED_FILE = DATA_DIR / "seed.txt"  # common words for mixed Chinese-English typing: also treated as correctly spelled
TECH_FILE = DATA_DIR / "tech.txt"  # programming and tech terms (config, repo, json): also treated as correctly spelled

ALPHABET = "abcdefghijklmnopqrstuvwxyz"
_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")
_POS = {c: (r, i + 0.5 * r) for r, row in enumerate(_ROWS) for i, c in enumerate(row)}
UNKNOWN_COST = 17.0  # word not in the list: treated as very rare
WORD_COST = 13.0  # word in the dictionary but not in the frequency list


def _adjacent(a: str, b: str) -> bool:
    pa, pb = _POS.get(a), _POS.get(b)
    return bool(pa and pb) and abs(pa[0] - pb[0]) <= 1 and abs(pa[1] - pb[1]) <= 1.0


@dataclass
class SpellConfig:
    min_len: int = 3
    adjacent_sub: float = 1.0  # typed a neighboring key
    vowel_sub: float = 1.0  # vowel swap (definately, seperate: commonly misspelled)
    other_sub: float = 2.5
    transpose: float = 1.0
    insert: float = 2.0  # an extra letter was typed
    delete: float = 2.0  # a letter was missed
    double: float = 1.0  # a repeated letter typed extra or missed (occured, untill)
    first_letter: float = 2.5  # touches the first letter (rarely mistyped; avoids json -> son, async -> sync)
    unknown_min_len: int = 5  # word not in the list and too short: only accept two adjacent letters swapped (hte, adn); other fixes are skipped (cfg, ctx are usually abbreviations)
    margin: float = 2.5  # English mode (Tab replaces directly): the correction must be this much more common (-log) than the typed word to be suggested
    candidate_margin: float = 1.5  # Bopomofo-mode candidate list: a bit looser, since the user picks from it anyway
    apostrophe: float = 0.3  # one error plus a missing apostrophe (dnot -> don't)
    two_edits: float = 4.5  # cost of two letter errors (more expensive than one; always ranked after one-error fixes in the candidate list)
    tech_cost: float = 10.0  # frequency of programming terms (underestimated by the frequency list: json is as rare as an uncommon word)
    two_edit_min_len: int = 5
    known_margin: float = 2.5  # correctly spelled word (only checked in the candidate list): a neighbor must be this much more common (form -> from; monkey does not give money)


def _read_words(path: Path) -> list[str]:
    if not Path(path).exists():
        return []
    return [line.split("\t")[0].strip().lower() for line in Path(path).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")]


def load_dictionary(paths=(DICT_FILE, SEED_FILE, TECH_FILE)) -> set[str]:
    words: set[str] = set()
    for path in paths:
        if Path(path).exists():
            for line in Path(path).read_text(encoding="utf-8").splitlines():
                line = line.split("\t")[0].strip().lower()
                if line and not line.startswith("#"):
                    words.update(line.split())  # several per line in tech.txt
    return words


class Speller:
    def __init__(self, lexicon: EnglishLexicon, config: SpellConfig | None = None, words: set[str] | None = None):
        self.lex = lexicon
        self.config = config or SpellConfig()
        # If the dictionary is missing (spell.txt not generated yet), fall back to the frequency list as the dictionary
        # spell.txt is kept sorted (scripts/build_spell_dict.py): the words sharing the first two letters are one range of it, so the
        # index of two-letter corrections is built per range when first needed (about 2 ms), not for every word at start (70 ms)
        self._sorted: list[str] | None = None
        self._others: list[str] = []  # dictionary words not in the sorted list (seed.txt, tech.txt)
        if words is None:
            base = [w for w in _read_words(DICT_FILE) if w]
            if base == sorted(base):
                self._sorted = base
                words = set(base)
                rest = load_dictionary((SEED_FILE, TECH_FILE))
                self._others = sorted(rest - words)
                words |= rest
            else:
                words = load_dictionary()
        self.words = words
        self.has_dict = len(self.words) > 10000
        self._buckets: dict[str, dict[int, list[tuple[str, int]]]] = {}
        self.tech = load_dictionary((TECH_FILE,))
        self.extra: frozenset[str] = frozenset()  # project words and the user's English words (monkime, typinglog): also treated as correctly spelled

    def set_extra(self, words) -> None:
        self.extra = frozenset(w.lower() for w in words if len(w) >= 3 and w.isalpha())

    def _bucket(self, head: str) -> dict[int, list[tuple[str, int]]]:
        """Dictionary words starting with head (two letters) by length, with their letter masks; built on first use."""
        b = self._buckets.get(head)
        if b is None:
            if self._sorted is None:
                self._sorted = sorted(self.words)
            lo = bisect.bisect_left(self._sorted, head)
            hi = bisect.bisect_left(self._sorted, head + "\U0010ffff", lo)
            b = {}
            for x in itertools.chain(self._sorted[lo:hi], (o for o in self._others if o.startswith(head))):
                if len(x) >= 3 and x.isalpha():
                    b.setdefault(len(x), []).append((x, _mask(x)))
            self._buckets[head] = b
        return b

    def _within_two(self, w: str):
        """Dictionary words within two edits of w (including adjacent swaps). Grouped by the first two letters and length, so only nearby ones are compared."""
        bucket = self._bucket(w[:2])
        mw = _mask(w)
        for L in range(len(w) - 2, len(w) + 3):
            for x, mx in bucket.get(L, ()):
                if (mw ^ mx).bit_count() > 4:  # two edits can change at most four letter-presence bits: filter by bits first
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
            if right:  # delete the extra one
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
            for ch in ALPHABET:  # insert the missing one
                dup = (left and left[-1] == ch) or (right and right[0] == ch)
                yield left + ch + right, (c.double if dup else c.delete) + first

    def suggestions(self, word: str, margin: float | None = None, n: int = 3) -> list[str]:
        """Corrections from best to worst (case pattern kept); returns an empty list if the word does not look mistyped."""
        return [_match_case(word, x) for x, _, _ in self.ranked(word, margin, n)]

    def ranked(self, word: str, margin: float | None = None, n: int = 3) -> list[tuple[str, float, int]]:
        """Corrections from best to worst (lowercase) with the typo's cost (-log of how likely the slip is) and the letters off, or []."""
        c = self.config
        if not word.isascii() or not word.isalpha():
            return []
        w = word.lower()
        loose = margin is not None and margin < c.margin
        # Missing apostrophe (dont, im, thats): if the dictionary has the apostrophe form, that is the fix. Correctly spelled words (cant, its) are only offered in the candidate list
        if len(w) >= 2 and (loose or not self.known(w)):
            fixes = [x for x in (w[:i] + "'" + w[i:] for i in range(1, len(w))) if self.known(x)]
            if fixes:
                return [(x, c.apostrophe, 1) for x in fixes[:n]]
        if len(word) < c.min_len:
            return []
        if any(ch.isupper() for ch in word[1:]) and not word.isupper():  # camelCase, GitHub, and the like
            return []
        margin = c.margin if margin is None else margin
        known = self.known(w)
        if known:
            if margin >= c.margin:
                return []  # correctly spelled: English mode does not correct it (the candidate list checks for a more common neighbor, form -> from)
            margin = c.known_margin
        typed = self.lex.cost(w)
        # Up to three letters (env, tsx are usually abbreviations), and short words not in the list: only swaps and a missing apostrophe are accepted (teh, adn, im)
        swaps_only = len(w) <= 3
        if typed is None:
            swaps_only = swaps_only or len(w) < c.unknown_min_len
            typed = UNKNOWN_COST
        elif not known:
            typed = max(typed, WORD_COST)  # not in the dictionary: frequency-list words are often common misspellings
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
            if "'" not in cand and len(cand) >= 2 and not self.known(cand):  # add an apostrophe: dnot -> dont -> don't
                for i in range(1, len(cand)):
                    consider(cand[:i] + "'" + cand[i:], penalty + c.apostrophe)
        tab_mode = margin >= c.margin
        if not swaps_only and len(w) >= c.two_edit_min_len and not known and not (tab_mode and best):
            # Two letters off (tommorow, recieev, definatly -> definitely): only words with the same first two letters and a similar length are tried.
            # English mode tries this only when no one-letter fix matched (Tab replaces directly, so be conservative)
            for cand, d in self._within_two(w):
                if d == 2:
                    consider(cand, c.two_edits, edits=2)
        out = sorted(best, key=best.get)[:n]
        return [(x, best[x][1] - self._cost(x), best[x][0]) for x in out]

    def correction(self, word: str) -> str | None:
        """A confident correction (used for direct Tab replacement in English mode)."""
        s = self.suggestions(word, n=1)
        return s[0] if s else None

    def candidates(self, word: str) -> list[str]:
        """Candidates for the Bopomofo-mode candidate list (looser)."""
        return self.suggestions(word, margin=self.config.candidate_margin)


def _match_case(typed: str, word: str) -> str:
    if typed.isupper() and len(typed) > 1:
        return word.upper()
    if typed[0].isupper() or word.startswith("i'"):  # I'm and I'll are always capitalized
        return word[0].upper() + word[1:]
    return word


def _dl2(a: str, b: str) -> int:
    """Damerau-Levenshtein distance (an adjacent swap counts as one edit); returns 3 when it exceeds 2 (exits early)."""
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
