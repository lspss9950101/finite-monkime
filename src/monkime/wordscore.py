"""Which pieces of a corrected sentence are words: an online score for every 2-4 character fragment.

When the user corrects a character, the correct text is known but not where the word begins and ends (我改完了: 改完? 我改? 改完了?).
So every fragment that contains a corrected character is kept as a guess, and later commits move its score (naive Bayes style: each
kind of evidence adds its weight; the counts decay with time):
- seen again: up; with different characters around it: up a lot (a word combines freely, a cut-off piece does not)
- the same character on one side nearly every time (是不是可 + 以): it is part of something longer, never a word (MAX_SHARE)
- the user ends up with other characters for the same sounds: down
- function characters at its edges, longer fragments, fragments that contain known words: start lower

A fragment reaching LEARN becomes an automatic user word (UserModel._promote). From SHOW on it is offered in the candidate list.
A fragment never cuts a known word in two. Weights were tuned on simulated users and checked on others (docs/learning.md, 「詞的分數」);
cohesion in Wikipedia was tried as a starting score and made things worse (the words to learn are exactly those Wikipedia lacks).

Stored with the learning data: fragments of at most 4 characters and their neighbouring characters, at most LIMIT of them.
"""

from __future__ import annotations

import math
from collections import Counter

# function words and pronouns: next to anything they form a phrase, not a word
FUNCTION_CHARS = frozenset("的了我你您他她它是在也都就不很太更最還又再嗎吧呢啊喔哦和與跟或把被給讓要會能可有沒這那哪個一")
MAX_LEN = 4
LEARN = 3.5
SHOW = 1.0
MAX_SHARE = 0.6  # one neighbour on this share of the sightings: the fragment is cut off
MIN_SHARE_N = 3  # ... judged from this many sightings on
LIMIT = 5000
NEIGHBOURS = 12  # how many different neighbours are kept per side
HALF_LIFE = 3000.0  # in commits
EDGE = ""  # neighbour: start or end of the text; every time counts as a different neighbour

W_COUNT, W_VARIETY, W_FUNCTION, W_OTHER, W_LONGER, W_LENGTH, W_HAS_WORD, W_ALL_PICKED = 1.5, 1.5, 4.0, 1.0, 1.5, 0.7, 0.7, 1.0

Key = tuple[str, tuple[str, ...]]  # (text, syllables without tones)


def _base(syllable: str) -> str:
    return syllable.rstrip("ˉˊˇˋ˙")


class Fragment:
    __slots__ = ("n", "t", "other", "left", "right", "has_word", "all_picked")

    def __init__(self, n=0.0, t=0.0, other=0.0, left=None, right=None, has_word=False, all_picked=False):
        self.n, self.t, self.other = n, t, other
        self.left, self.right = Counter(left or {}), Counter(right or {})
        self.has_word, self.all_picked = has_word, all_picked

    def count(self, clock: float) -> float:
        return self.n * 0.5 ** ((clock - self.t) / HALF_LIFE)


def _variety(c: Counter) -> int:
    return len(c) - (EDGE in c) + c.get(EDGE, 0)


def _share(c: Counter) -> float:
    total = sum(c.values())
    return max((v for k, v in c.items() if k != EDGE), default=0) / total if total else 0.0


class WordScore:
    def __init__(self) -> None:
        self.table: dict[Key, Fragment] = {}
        self._by_sound: dict[tuple[str, ...], set[str]] = {}
        self._last: dict[Key, Fragment | None] = {}  # what the last commit changed, as it was before (for undo)

    # ---- Score ----

    def score(self, key: Key, clock: float) -> float:
        f = self.table.get(key)
        if f is None:
            return -math.inf
        text, n = key[0], f.count(clock)
        if n <= 0.1:
            return -math.inf
        share = max(_share(f.left), _share(f.right))
        if sum(f.left.values()) >= MIN_SHARE_N and share >= MAX_SHARE:
            return -math.inf
        return (
            W_COUNT * math.log2(n)
            + W_VARIETY * math.log2(max(1, min(_variety(f.left), _variety(f.right))))
            - W_FUNCTION * ((text[0] in FUNCTION_CHARS) + (text[-1] in FUNCTION_CHARS))
            - W_OTHER * math.log2(1 + f.other)
            - (W_LONGER * share if n > 1.5 else 0.0)
            - W_LENGTH * (len(text) - 2)
            - W_HAS_WORD * f.has_word
            + W_ALL_PICKED * f.all_picked
        )

    def suggestions(self, reading, clock: float) -> list[str]:
        """Fragments with these sounds that are worth showing in the candidate list (best first)."""
        sound = tuple(_base(r) for r in reading)
        scored = [(self.score((t, sound), clock), t) for t in self._by_sound.get(sound, ())]
        return [t for s, t in sorted(scored, reverse=True) if s >= SHOW]

    # ---- Learning ----

    def observe(self, segments: list, manual, clock: float) -> list[tuple[str, tuple[str, ...]]]:
        """One commit. Returns the (word, reading) that are good enough to learn now."""
        self._last = {}
        ready: list[tuple[float, str, tuple[str, ...]]] = []
        run: list = []
        for i, seg in enumerate([*segments, None]):
            if seg is not None and seg.kind == "zh" and len(seg.reading) == len(seg.text):
                run.append((i, seg))
                continue
            if run:
                ready += self._observe_run(run, manual, clock)
            run = []
        if len(self.table) > LIMIT:
            self._trim(clock)
        # fragments overlapping at one place: only the best one (改完, not also 改完了)
        ready.sort(key=lambda r: (-r[0], -len(r[1])))
        keep: list[tuple[str, tuple[str, ...]]] = []
        for _, text, reading in ready:
            if not any(_overlap(text, k) for k, _ in keep):
                keep.append((text, reading))
        return keep

    def _observe_run(self, run: list, manual, clock: float) -> list:
        chars: list[str] = []
        sounds: list[str] = []
        readings: list[str] = []
        picked: list[bool] = []
        in_word: list[bool] = []
        bounds = {0}
        for i, seg in run:
            for c, r in zip(seg.text, seg.reading):
                chars.append(c)
                readings.append(r)
                sounds.append(_base(r))
                picked.append(i in manual)
                in_word.append(len(seg.text) > 1)
            bounds.add(len(chars))
        text, n, ready = "".join(chars), len(chars), []
        for a in range(n - 1):
            for b in range(a + 2, min(n, a + MAX_LEN) + 1):
                sound = tuple(sounds[a:b])
                word = text[a:b]
                same = self._by_sound.get(sound)
                for other in same or ():
                    if other != word:
                        self._remember((other, sound))
                        self.table[(other, sound)].other += 1
                key = (word, sound)
                f = self.table.get(key)
                if f is not None:
                    self._remember(key)
                else:
                    if (a not in bounds or b not in bounds or not any(picked[a:b])
                            or not any(a < x < b for x in bounds)):  # cuts a word, nothing corrected, or already one word
                        continue
                    self._last[key] = None
                    f = self.table[key] = Fragment(t=clock, has_word=any(in_word[a:b]))
                    self._by_sound.setdefault(sound, set()).add(word)
                f.n, f.t = f.count(clock) + 1, clock
                f.all_picked = f.all_picked or (all(picked[a:b]) and not f.has_word)
                left, right = text[a - 1] if a else EDGE, text[b] if b < n else EDGE
                for side, c in ((f.left, left), (f.right, right)):
                    if c in side or len(side) < NEIGHBOURS:
                        side[c] += 1
                s = self.score(key, clock)
                if s >= LEARN:
                    ready.append((s, word, tuple(readings[a:b])))
        return ready

    def _remember(self, key: Key) -> None:
        if key not in self._last:
            f = self.table[key]
            self._last[key] = Fragment(f.n, f.t, f.other, f.left, f.right, f.has_word, f.all_picked)

    def undo(self) -> None:
        """Take back the last commit."""
        for key, before in self._last.items():
            if before is None:
                self._drop(key)
            else:
                self.table[key] = before
                self._by_sound.setdefault(key[1], set()).add(key[0])
        self._last = {}

    def forget(self, word: str) -> None:
        for key in [k for k in self.table if k[0] == word]:
            self._drop(key)
        self._last = {k: f for k, f in self._last.items() if k[0] != word}

    def _drop(self, key: Key) -> None:
        self.table.pop(key, None)
        same = self._by_sound.get(key[1])
        if same is not None:
            same.discard(key[0])
            if not same:
                del self._by_sound[key[1]]

    def _trim(self, clock: float) -> None:
        """Too many: drop the least seen (then the oldest) tenth."""
        order = sorted(self.table, key=lambda k: (round(self.table[k].count(clock), 1), self.table[k].t))
        for key in order[: len(self.table) - LIMIT * 9 // 10]:
            self._drop(key)

    # ---- Saving ----

    def dump(self) -> list:
        return [[w, list(s), f.n, f.t, f.other, f.left, f.right, f.has_word, f.all_picked] for (w, s), f in self.table.items()]

    @classmethod
    def from_dump(cls, rows: list) -> WordScore:
        out = cls()
        for w, s, *rest in rows:
            out.table[(w, tuple(s))] = Fragment(*rest)
            out._by_sound.setdefault(tuple(s), set()).add(w)
        return out


def _overlap(a: str, b: str) -> bool:
    return a in b or b in a or any(a[-k:] == b[:k] or b[-k:] == a[:k] for k in range(1, MAX_LEN))
