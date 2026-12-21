"""Completion model (#7): what the word being typed will be, from the built-in word lists and what the user has typed.

For every start of a word (key: language and what has been typed, `addi`; Chinese by its reading, ㄆㄛ ㄅㄨ for 迫不) the
outcomes are the words it can complete to, plus STOP: the word ends here (addi itself, or a word the list does not have).
Chinese is keyed by the syllables typed (without tones), each followed by a space (reading()): a start of a reading is a start of
the string, the conversion does not matter (迫不 shown as 破布 still completes to 迫不及待), and lengths count syllables (units()).
Each key is a Dirichlet distribution over its outcomes:
- prior: the word list's frequencies under the key (Lexicon.prior), times the strength K: P0(w | key)
- counts: n(key, w) = how often the user's word at this key turned out to be w (observe_word, called with every finished word);
  Chinese: what was typed on from there, whole segments up to MAX_RUN syllables (observe_run: after 林鄭 came 月娥, so the
  outcome at 林鄭 is 林鄭月娥; a collocation is learned as a word is, and how sure it is grows with how often it came)
- posterior: P(w | key) = (n(key, w) + K * P0(w | key)) / (N(key) + K)

A suggestion is right when the word typed starts with it: after addi, "addition" is right for addition, additional, additions
(accepting it and typing on still saves keys). So its probability is the mass of every word under it, which grows the more is typed
(addi -> additi). Of the candidates, the one with the most keys saved on average is suggested (Guess.score), and only when that
is worth it: shown when P(right) x P(Tab is pressed when right) x (keys it saves - the Tab) is more than P(wrong) x what a wrong
hint costs (hint_cost, in keys: the setting hint_keys, the user's choice). P(right) is the model's p calibrated: how often hints
of that kind with about that p came true (CALIBRATION, pretrained on the forum's other users, then each user's own: Beta per
bin); P(Tab | right) is how often this user took a right hint (Usefulness, per language, Bayes).

Spelling correction is the same question (what word is being typed?) and the same model: for English the prior P0 is a noisy
channel over what was meant so far. Routes from what was typed (t) to what was meant (u), each weighted by how likely the slip is:
- u = t: the words starting with t (completion; addi -> addition)
- u = t with one slip (spell.py's costs, plus TYPO for having slipped at all): the words starting with u (tomor -> tomorrow,
  recie -> receive) and u itself (teh -> the)
- the corrections spell.py finds beyond one slip (dont -> don't, two letters off): those words
- STOP: t is meant as it is (a listed word, a word the list does not have)
The user's counts at the key t are what t turned into in the end, corrections included (teh -> the; cfg stays cfg: STOP).

The three signals all come down to which word was finally typed at that key:
- Tab accepted the suggestion: that word +1
- kept typing into another word: the word typed +1, the suggestion gets nothing
- ended right away (Enter, space, punctuation): STOP +1
Whether a suggestion was useful (accepted, ignored but right, wrong) is counted apart (Usefulness): how often the user takes a right
one and how often they come true, which decide when one is shown (Guess.score). Seeing the suggestion and typing it out by hand
counts as right, not as accepted.

K, STOP_PRIOR, STOP_SHRINK and MAX_N are the likeliest on text the evaluation does not use (scripts/fit_completion_prior.py: each
outcome's probability before it is counted, the forum's other users for Chinese, WikiText-2's training articles for English). A
STOP count once shrunk whenever a word came after it (REENABLE, so that hints came back quicker than they went away): the
likeliest shrink was none, and it is gone.
"""

from __future__ import annotations

import bisect
import math
import re
from itertools import accumulate
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LISTS = {"en": ROOT / "data" / "english" / "completion.tsv"}  # scripts/build_completion.py, for comparison
DEFAULT_COUNTS = ROOT / "data" / "chinese" / "bigram.tsv"  # Chinese word counts (word_counts)
DEFAULT_PAIRS = ROOT / "data" / "chinese" / "pairs.tsv"  # word pairs, the prior of what is typed on (scripts/build_zh_pairs.py)
# (the input method uses Lexicon.from_english and, for Chinese, Lexicon.from_dictionary)

STOP = ""
K = 1.5  # prior strength: how many of the user's own words weigh as much as the word list (fit_completion_prior.py)
STOP_PRIOR = {"en": 0.005, "zh": 0.05}  # prior share of STOP beyond the words in the list that end here (words the list does not have), at MIN_PREFIX ...
STOP_SHRINK = {"en": 0.7, "zh": 1.2}  # ... times this for each letter / character more (English: the longer the start that matches the
# list, the likelier a listed word; Chinese: the longer what was typed, the likelier a run the dictionary does not have)
UNKNOWN_MAX = 0.9  # computation cap: the share of unlisted words never takes all the prior (STOP_SHRINK above 1)
# The session layer (a hierarchical Dirichlet over the user's counts): in a typing session P_s(w | key) = (n_s(key, w) + gamma P(w | key))
# / (n_s(key) + gamma), n_s what this session turned out to type at the key. Its weight 1 / gamma is learned per user
# (CompletionModel.session_ll): over SESSION_WEIGHTS (a computation grid), from SESSION_PRIOR (pretrained on the forum's other users:
# scripts/fit_session_layer.py --prior), with the likelihood of each outcome before it is counted
SESSION_WEIGHTS = (0.0, 0.03, 0.1, 0.3, 1.0, 3.0)
SESSION_PRIOR = (0.682, 0.310, 0.002, 0.002, 0.002, 0.002)
SESSION_LIMIT = 64  # sessions kept in memory
DECLINED = 1.0  # a hint seen and the word kept as typed: this much more STOP than just typing the word (the user said no to it)
MAX_N = 15.0  # a key's counts are scaled down to this total: old habits fade, new ones can take over (fit_completion_prior.py)
TOP = 8  # prior words kept per key (the rest still have their prior when the user types them)
MIN_PREFIX = {"en": 3, "zh": 2}  # letters / characters typed before a completion is offered
MIN_EXTRA = {"en": 1, "zh": 1}  # letters / characters a completion must add (whether one is worth a Tab is the threshold's business)
TONE_SLIP = 3.0  # Chinese: -log P of a tone typed that is not the word's (as the engine's typo.py: tone)
TYPO = 2.5  # extra cost of having slipped at all (spell.py's margin: a word typed as it is is preferred)
TOTAL_UNKNOWN = 17.0  # -log P of a word in neither list (spell.py: UNKNOWN_COST)
TOTAL_KNOWN = 13.0  # at most this likely: a word in the frequency list that is not spelled right (spell.py: WORD_COST)
ROUTE_TOP = 3  # words looked at under each slip
OWN_COST = 6.0  # -log P of a project word or the user's English word (about a top-500 word): the user's own vocabulary comes first
# Calibration of P(right): kinds of hint (Chinese, by reading / a chain, nothing typed / English completion / English spelling fix;
# _own: the user has typed at that start, otherwise the word list's prior alone, which is far surer than it should be) and their
# length (Chinese: syllables of the completion, 2 to 5 or more: long ones come true far less often at the same p), BINS bins of p
# each. English completions are calibrated on WikiText-2 (the forum's English is mostly names and IDs); spelling fixes on nothing
# yet (text to fit on has no typos, so every fix in it is wrong): the model's p, then the user's own counts.
# CALIBRATION["kind length"][bin]: the share of such hints that came true for the forum's other users
# (scripts/fit_hint_calibration.py; a row it has no data for: the model's p); CALIBRATION_N: how many hints that prior weighs
# against a user's own in a bin (empirical Bayes, the same script)
KINDS = ("zh", "zh_own", "chain", "en", "en_own", "en_fix")
BINS = 10
CALIBRATION: dict[str, tuple[float, ...]] = {
    "chain 2": (0.003, 0.075, 0.023, 0.058, 0.101, 0.436, 0.460, 0.625, 0.850, 0.950),
    "chain 3": (0.033, 0.001, 0.017, 0.047, 0.033, 0.243, 0.217, 0.750, 0.850, 0.950),
    "chain 4": (0.011, 0.004, 0.003, 0.039, 0.032, 0.339, 0.329, 0.500, 0.850, 0.950),
    "chain 5": (0.050, 0.037, 0.071, 0.350, 0.043, 0.550, 0.650, 0.750, 0.850, 0.950),
    "en 0": (0.026, 0.152, 0.185, 0.255, 0.308, 0.408, 0.484, 0.599, 0.724, 0.802),
    "en_own 0": (0.004, 0.093, 0.156, 0.194, 0.301, 0.392, 0.482, 0.601, 0.738, 0.904),
    "zh 3": (0.028, 0.112, 0.163, 0.241, 0.299, 0.386, 0.506, 0.564, 0.618, 0.886),
    "zh 4": (0.010, 0.070, 0.111, 0.136, 0.235, 0.335, 0.388, 0.534, 0.620, 0.708),
    "zh 5": (0.005, 0.003, 0.020, 0.016, 0.037, 0.068, 0.070, 0.135, 0.133, 0.217),
    "zh_own 3": (0.017, 0.068, 0.156, 0.238, 0.426, 0.676, 0.726, 0.872, 0.881, 0.968),
    "zh_own 4": (0.004, 0.034, 0.089, 0.207, 0.315, 0.642, 0.715, 0.766, 0.893, 0.840),
    "zh_own 5": (0.002, 0.012, 0.042, 0.121, 0.150, 0.220, 0.575, 0.312, 0.425, 0.613),
}
CALIBRATION_N = 100.0
HINT_COST = 2.0  # default of the setting hint_keys: what a wrong hint costs, in keys (the user's choice: higher, fewer and surer hints)
MAX_KEYS = 50000  # keys kept when saving (the least used go first)
MAX_RUN = 4  # Chinese: syllables of what was typed on from a start that are learned as one outcome (a computation cap)
CHAIN = "→"  # Chinese: key prefix of what came after a run (CompletionModel.suggest_chain), in the same counts


_TOKEN = re.compile(r"[A-Za-z0-9_.\-]+$")  # the last part of a code snippet (eng in src/monkime/eng)


def en_prefix(text: str) -> str:
    """The word being typed at the end of a segment's text (for a path, its last part)."""
    m = _TOKEN.search(text)
    return m.group() if m else ""


def word_counts(path: Path | None = None) -> dict[str, float]:
    """How often each Chinese word is used: the unigram rows of data/chinese/bigram.tsv (Wikipedia, segmented with this
    dictionary: scripts/build_bigram.py). They come first in the file, so reading stops at the first bigram. {} without the file."""
    path = path or DEFAULT_COUNTS
    out: dict[str, float] = {}
    if not path.exists():
        return out
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.startswith("#"):
                continue
            w, b, c = line.rstrip("\n").split("\t")
            if b:
                break
            out[w] = float(c)
    return out


def word_pairs(path: Path | None = None) -> list[tuple[str, str, float]]:
    """(word 1, word 2, how often word 2 came right after word 1) from data/chinese/pairs.tsv; [] without the file."""
    path = path or DEFAULT_PAIRS
    if not path.exists():
        return []
    out = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.startswith("#"):
                continue
            a, b, c = line.rstrip("\n").split("\t")
            out.append((a, b, float(c)))
    return out


def fallback_scale(dictionary, counts: dict[str, float]) -> dict[int, float]:
    """For each word length: the median of count / libchewing frequency over the words both have (the scale a word Wikipedia does
    not count is put on). Measured on the data, so libchewing's leaning towards long words is taken out per length too."""
    ratios: dict[int, list[float]] = {}
    for entries in dictionary.by_bases.values():
        for e in entries:
            c = counts.get(e.word)
            if c and e.freq > 0:
                ratios.setdefault(len(e.word), []).append(c / e.freq)
    out = {n: sorted(r)[len(r) // 2] for n, r in ratios.items()}
    if not out:  # no counts: libchewing's frequencies as they are
        return dict.fromkeys(range(1, 16), 1.0)
    longest = max(out)
    for n in range(longest + 1, 16):  # longer than any word both have: as the longest
        out[n] = out[longest]
    return out


def key_of(lang: str, typed: str) -> str:
    return lang + ":" + (typed.lower() if lang == "en" else typed)


def reading(bases: Iterable[str]) -> str:
    """Chinese key: the syllables (without tones), each followed by a space."""
    return "".join(b + " " for b in bases)


def units(lang: str, s: str) -> int:
    """Length in letters (English) or syllables (Chinese)."""
    return s.count(" ") if lang == "zh" else len(s)


def starts(lang: str, s: str) -> list[str]:
    """Every start of s, one unit longer each, from the shortest that can be completed (MIN_PREFIX) to s itself."""
    if lang == "zh":
        cuts = [i + 1 for i, ch in enumerate(s) if ch == " "]
    else:
        cuts = list(range(1, len(s) + 1))
    return [s[:i] for n, i in enumerate(cuts, 1) if n >= MIN_PREFIX[lang]]


@dataclass(frozen=True)
class Prior:
    total: float  # frequency of every word under the key
    stop: float  # P0(STOP)
    top: tuple[tuple[str, float], ...]  # (word, P0) of the most frequent words that can be suggested


class Lexicon:
    """A completion word list (scripts/build_completion.py): words sorted, so the words under a key are one range."""

    def __init__(self, lang: str, rows: Iterable[tuple[str, float]]):
        self.lang = lang
        best: dict[str, float] = {}
        for w, f in rows:
            w = w.lower() if lang == "en" else w
            if f > best.get(w, 0.0):
                best[w] = f
        self.words = sorted(best)
        self.freq = best
        self.cum = [0.0]
        for w in self.words:
            self.cum.append(self.cum[-1] + best[w])
        self.total = self.cum[-1]
        self.prior = lru_cache(maxsize=65536)(self._prior)
        self._multi = lru_cache(maxsize=65536)(self._multi_raw)  # (per list: a class-level cache would keep every list alive)

    @classmethod
    def load(cls, lang: str, path: Path | None = None) -> Lexicon:
        path = path or DEFAULT_LISTS[lang]
        if not path.exists():
            return cls(lang, ())
        rows = (line.split("\t") for line in path.read_text(encoding="utf-8").splitlines() if line and not line.startswith("#"))
        return cls(lang, ((r[0], float(r[1])) for r in rows))

    @classmethod
    def from_dictionary(cls, dictionary, counts: dict[str, float] | None = None,
                        pairs: list[tuple[str, str, float]] | None = None) -> Lexicon:
        """Chinese: the input method's own dictionary (libchewing and the official words), by reading: what the user can type.
        Homophones add up (which characters are shown is the dictionary's business). Single syllables are kept too: they are not
        suggested (MIN_EXTRA), but they weigh in on whether the syllables typed are several words (multi).

        How often each word is used comes from counts (word_counts: Wikipedia), not from libchewing's frequencies: those rank
        homophones and make long words far too common next to their start (交通大學 66412, 交通 8992; Wikipedia 3830 and
        44692), so 交通 was completed to 交通大學 seven times in ten. A word Wikipedia does not count gets libchewing's
        frequency times the ratio of the two for words of its length (fallback_scale).

        What is typed on after a word is learned as one outcome (observe_run: 林鄭月娥 at 林鄭), so the list holds what Wikipedia
        typed on as well: each pair (word_pairs: 林鄭 then 月娥) is an entry of its own with the pair's count, taken out of its
        first word's (the times 林鄭 was followed by 月娥 are not times it ended there). texts: the characters of each pair."""
        if counts is None:
            counts = word_counts()
        if pairs is None:
            pairs = word_pairs()
        scale = fallback_scale(dictionary, counts)

        def freq(e) -> float:
            c = counts.get(e.word)
            if c:
                return c
            return e.freq * scale.get(len(e.word), 0.0)

        rows: dict[str, float] = {}
        tones: dict[str, list[tuple[tuple[int, ...], float]]] = {}
        for bases, entries in dictionary.by_bases.items():
            r = reading(bases)
            rows[r] = float(sum(freq(e) for e in entries))
            by: dict[tuple[int, ...], float] = {}
            for e in entries:
                by[e.tones] = by.get(e.tones, 0.0) + freq(e)
            tones[r] = list(by.items())
        texts: dict[str, str] = {}
        best: dict[str, float] = {}
        taken: dict[str, float] = {}  # first word's reading -> its count followed by a pair's second word
        shared: dict[tuple[int, ...], tuple[int, ...]] = {}  # one tuple per tone pattern (memory)
        readings = dictionary.readings
        for a, b, c in pairs:
            ra, rb = readings.get(a), readings.get(b)
            if not ra or not rb:
                continue
            (ba, ta, _), (bb, tb, _) = ra[0], rb[0]  # (the most frequent reading of each)
            first, r = reading(ba), reading(ba + bb)
            if first not in rows:
                continue
            taken[first] = taken.get(first, 0.0) + c
            rows[r] = rows.get(r, 0.0) + c
            t = tuple(ta) + tuple(tb)
            tones.setdefault(r, []).append((shared.setdefault(t, t), c))
            if c > best.get(r, 0.0):
                best[r] = c
                texts[r] = a + b
        for first, c in taken.items():
            keep = max(0.0, 1.0 - c / rows[first]) if rows[first] > 0 else 0.0
            rows[first] *= keep
            tones[first] = [(t, f * keep) for t, f in tones[first]]
        lex = cls("zh", ((r, f) for r, f in rows.items() if f > 0))
        lex.tones = tones
        lex.scale = scale
        lex.texts = texts
        return lex

    def state(self) -> dict:
        """Everything but the caches, in plain containers, for snapshot.py."""
        return {k: v for k, v in self.__dict__.items() if k not in ("prior", "_multi")}

    @classmethod
    def from_state(cls, state: dict) -> Lexicon:
        lex = object.__new__(cls)
        lex.__dict__.update(state)
        lex.prior = lru_cache(maxsize=65536)(lex._prior)
        lex._multi = lru_cache(maxsize=65536)(lex._multi_raw)
        return lex

    def with_words(self, words: Iterable[tuple[tuple[str, ...], str, tuple[int, ...], float]]) -> Lexicon:
        """Chinese: this list and the user's words (UserModel.words: (syllables, word, tones, frequency on libchewing's scale)),
        one word list for completion as for conversion. Their frequencies are put on this list's scale as a word Wikipedia does not
        count is (fallback_scale). Tone 0 (the user's words allow any tone) is no evidence against the tones typed (_Toned).
        A new list: the engine's is shared by every user."""
        scale = getattr(self, "scale", None) or {}
        freq = dict(self.freq)
        tones = dict(getattr(self, "tones", {}))
        added: list[str] = []
        for bases, word, t, f in words:
            r = reading(bases)
            f = f * scale.get(len(word), 1.0)
            if f <= 0:
                continue
            if r not in freq:
                added.append(r)
                freq[r] = 0.0
            freq[r] += f
            tones[r] = [*tones.get(r, ()), (tuple(t), f)]
        lex = object.__new__(Lexicon)
        lex.lang, lex.freq, lex.tones, lex.scale = self.lang, freq, tones, scale
        lex.texts = getattr(self, "texts", {})
        words_sorted = list(self.words)
        for r in sorted(added):
            bisect.insort(words_sorted, r)
        lex.words = words_sorted
        lex.cum = [0.0, *accumulate(freq[w] for w in words_sorted)]
        lex.total = lex.cum[-1]
        lex.prior = lru_cache(maxsize=65536)(lex._prior)
        lex._multi = lru_cache(maxsize=65536)(lex._multi_raw)
        return lex

    def text_of(self, r: str) -> str | None:
        """Chinese: the characters of a pair of words (from_dictionary), or None."""
        return getattr(self, "texts", {}).get(r)

    def toned(self, tones: tuple[int | None, ...]) -> Lexicon:
        """Chinese: this list as seen through the tones typed (None: no tone typed, no evidence): a word whose tones differ is
        TONE_SLIP less likely for each one (背景大 typed with its tones is not the start of 北京大學). Without tones, the list itself."""
        if self.lang != "zh" or not getattr(self, "tones", None) or all(t is None for t in tones):
            return self
        return _Toned(self, tuple(tones))

    def multi(self, typed: str) -> float:
        """Chinese: probability that the syllables typed are several words, the last of them still being typed (的故 is 的 + 故事,
        not the start of 德古西加巴): every way to cut them into whole words and a start, by the words' frequencies. This goes to
        STOP: typed is not the start of one word."""
        if self.lang != "zh":
            return 0.0
        return self._multi(typed)

    def _multi_raw(self, typed: str) -> float:
        syl = [s + " " for s in typed.split()]
        n = len(syl)
        # going on from syllable i: a word starts with the rest, or a whole word, then going on
        on = [0.0] * (n + 1)
        for i in range(n - 1, -1, -1):
            rest = "".join(syl[i:])
            on[i] = self.mass(rest) + sum(self.p("".join(syl[i:k])) * on[k] for k in range(i + 1, n))
        return on[0] - self.mass(typed)

    @classmethod
    def from_english(cls, english, speller) -> Lexicon:
        """English: the frequency list (data/english/words.tsv, already shipped) minus what is not spelled right (spell.py's
        dictionary): no other file is needed."""
        rows = ((w, math.exp(-c)) for w, c in english.costs.items()
                if c is not None and w.isascii() and w.isalpha() and speller.known(w))
        return cls("en", rows)

    def _range(self, typed: str) -> tuple[int, int]:
        lo = bisect.bisect_left(self.words, typed)
        hi = bisect.bisect_left(self.words, typed + "\U0010ffff", lo)
        return lo, hi

    def _prior(self, typed: str) -> Prior:
        lo, hi = self._range(typed)
        total = self.cum[hi] - self.cum[lo]
        if total <= 0:
            return Prior(0.0, 1.0, ())
        ending = self.freq.get(typed, 0.0)
        top: list[tuple[float, str]] = []
        for i in range(lo, hi):
            w = self.words[i]
            f = self.freq[w]
            if w == typed:
                continue
            if len(top) < TOP or f > top[0][0]:
                bisect.insort(top, (f, w))
                if len(top) > TOP:
                    top.pop(0)
        unknown = self.unknown(typed)
        scale = (1.0 - unknown) / total
        return Prior(total, unknown + ending * scale, tuple((w, f * scale) for f, w in reversed(top)))

    def under(self, typed: str, word: str) -> float:
        """P0(the word typed after `typed` starts with `word`)."""
        pr = self.prior(typed)
        if pr.total <= 0 or not word.startswith(typed) or word == typed:
            return 0.0
        lo, hi = self._range(word)
        return (self.cum[hi] - self.cum[lo]) * (1.0 - self.unknown(typed)) / pr.total

    def mass(self, word: str) -> float:
        """Probability that a word starts with `word` (words of the list only)."""
        if self.total <= 0:
            return 0.0
        lo, hi = self._range(word)
        return (self.cum[hi] - self.cum[lo]) / self.total

    def p(self, word: str) -> float:
        return self.freq.get(word, 0.0) / self.total if self.total > 0 else 0.0

    def unknown(self, typed: str) -> float:
        """Prior share of a word the list does not have."""
        return min(UNKNOWN_MAX, STOP_PRIOR[self.lang] * STOP_SHRINK[self.lang] ** max(0, units(self.lang, typed) - MIN_PREFIX[self.lang]))


class _Toned(Lexicon):
    """Lexicon.toned: the same words, each reading's frequency weighed by how well its words' tones match the tones typed."""

    def __init__(self, lex: Lexicon, tones: tuple[int | None, ...]):
        self.lang, self.words, self.base, self.typed_tones = lex.lang, lex.words, lex, tones
        self.total = lex.total
        self.prior = lru_cache(maxsize=4096)(self._prior)
        self._weights: dict[str, float] = {}
        self._masses: dict[str, float] = {}

    def _weight(self, r: str, offset: int = 0) -> float:
        """Frequency of the reading r (starting at syllable `offset` of what was typed), weighed by the tones typed."""
        key = f"{offset}|{r}"
        w = self._weights.get(key)
        if w is None:
            typed = self.typed_tones[offset:]
            slip = math.exp(-TONE_SLIP)
            w = 0.0
            for tones, f in self.base.tones.get(r, ()):
                for a, b in zip(typed, tones):
                    if a is not None and b and a != b:  # (tone 0: a user word, any tone)
                        f *= slip
                w += f
            self._weights[key] = w
        return w

    def _mass_at(self, word: str, offset: int) -> float:
        key = f"{offset}|{word}"
        m = self._masses.get(key)
        if m is None:
            lo, hi = self._range(word)
            m = sum(self._weight(self.words[i], offset) for i in range(lo, hi)) / self.total if self.total > 0 else 0.0
            self._masses[key] = m
        return m

    def _prior(self, typed: str) -> Prior:
        lo, hi = self._range(typed)
        weights = [(self._weight(self.words[i]), self.words[i]) for i in range(lo, hi)]
        total = sum(w for w, _ in weights)
        if total <= 0:
            return Prior(0.0, 1.0, ())
        ending = self._weight(typed)
        top = sorted(((w, x) for w, x in weights if x != typed), reverse=True)[:TOP]
        unknown = self.unknown(typed)
        scale = (1.0 - unknown) / total
        return Prior(total, unknown + ending * scale, tuple((x, w * scale) for w, x in top))

    def mass(self, word: str) -> float:
        return self._mass_at(word, 0)

    def p(self, word: str) -> float:
        return self._weight(word) / self.total if self.total > 0 else 0.0

    def multi(self, typed: str) -> float:
        syl = [s + " " for s in typed.split()]
        n = len(syl)
        on = [0.0] * (n + 1)
        for i in range(n - 1, -1, -1):
            rest = "".join(syl[i:])
            on[i] = self._mass_at(rest, i) + sum(self._weight("".join(syl[i:k]), i) / self.total * on[k] for k in range(i + 1, n))
        return on[0] - self.mass(typed)

    def under(self, typed: str, word: str) -> float:
        pr = self.prior(typed)
        if pr.total <= 0 or not word.startswith(typed) or word == typed:
            return 0.0
        return self.mass(word) * self.total * (1.0 - self.unknown(typed)) / pr.total


class AfterText(_Toned):
    """Chinese: the list for a word whose first characters (`before`) are already in the document and the rest is being typed (迫不 was
    sent, now 及): every reading counts only as far as its words have those characters there. `words_of`: syllables -> [(word,
    frequency)]; `texts`: the characters the user typed for a reading of several segments (CompletionModel.texts)."""

    def __init__(self, lex: Lexicon, tones: tuple[int | None, ...], before: str, words_of, texts: dict[str, dict[str, float]]):
        super().__init__(lex, tones)
        self.before, self.words_of, self.texts_typed = before, words_of, texts
        self._shares: dict[str, float] = {}

    def _share(self, r: str, offset: int) -> float:
        """Of the uses of the reading r, starting at syllable `offset`: the share written with the characters that are there."""
        want = self.before[offset:]
        if not want:
            return 1.0
        key = f"{offset}|{r}"
        s = self._shares.get(key)
        if s is None:
            fits = lambda w: all(a == b for a, b in zip(want, w))  # noqa: E731
            entries = [(w, f + 0.5) for w, f in self.words_of(tuple(r.split()))]
            if entries:
                s = sum(f for w, f in entries if fits(w)) / sum(f for _, f in entries)
            else:
                text = self.base.text_of(r)
                s = 1.0 if text is not None and fits(text) else 0.0
            self._shares[key] = s
        return s

    def _weight(self, r: str, offset: int = 0) -> float:
        share = self._share(r, offset)
        if not share:
            return 0.0
        if all(t is None for t in self.typed_tones[offset:]):
            return share * self.base.freq.get(r, 0.0)
        return share * super()._weight(r, offset)

    def _mass_at(self, word: str, offset: int) -> float:
        if offset >= len(self.before) and all(t is None for t in self.typed_tones[offset:]):
            return self.base.mass(word)
        return super()._mass_at(word, offset)

    def fits(self, r: str) -> bool:
        """Can the outcome r be written with the characters that are there?"""
        return self._share(r, 0) > 0 or any(t.startswith(self.before) for t in self.texts_typed.get(r, ()))

    def one_word(self, typed: str) -> bool:
        """Is what was typed likelier one word (or its start) than several?"""
        return self.mass(typed) > self.multi(typed)


@dataclass
class Guess:
    word: str  # the completion (whole word), "" when nothing can be suggested
    p: float  # posterior probability that the word typed starts with it
    stop: float  # posterior probability of STOP
    seen: float  # N(key): how much the user's own typing weighs here
    score: float = 0.0  # keys saved on average, wrong hints' cost taken off (CompletionModel.worth): shown when > 0
    fix: bool = False  # the suggestion changes what was typed (not only adds to it)


ONCE_LIMIT = 500  # words seen once that are remembered (CompletionModel.once)
_IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9_.\-]*$")


def _match_case(typed: str, word: str) -> str:
    if typed.isupper() and len(typed) > 1:
        return word.upper()
    if typed[:1].isupper():
        return word[:1].upper() + word[1:]
    return word


def _shared(a: str, b: str) -> int:
    n = 0
    while n < len(a) and n < len(b) and a[n] == b[n]:
        n += 1
    return n


def saved(typed: str, word: str, lang: str = "en") -> int:
    """Keys a suggestion saves: deleting the wrong letters and typing the rest. Chinese: a syllable is its Bopomofo symbols and
    the tone key (or the space of the first tone), as many Backspaces to delete."""
    n = _shared(typed, word)
    if lang == "zh":
        n = typed[:n].count(" ")
        return sum(len(b) + 1 for b in typed.split()[n:]) + sum(len(b) + 1 for b in word.split()[n:])
    return (len(typed) - n) + (len(word) - n)


@dataclass
class Channel:
    """P0 for one typed string, unnormalized: routes (u, weight) covering every listed word starting with u (the first is u = typed,
    weight 1), finished words (w, weight), and the weight of a word the list does not have."""
    routes: list[tuple[str, float]]
    words: list[tuple[str, float]]
    unknown: float
    own: float = 0.0  # weight of what was typed as a finished word (STOP), in place of the list's frequency in the route u = typed
    listed: float = 0.0  # the list's frequency of it, inside the route u = typed

    def total(self, lex: Lexicon) -> float:
        return (sum(w * lex.mass(u) for u, w in self.routes) - self.listed + self.own + sum(w for _, w in self.words)
                + self.unknown)

    def under(self, lex: Lexicon, c: str) -> float:
        """Unnormalized P0(the word meant starts with c)."""
        # only routes c extends: a word shorter than what was meant (the for their) is not a suggestion for it
        out = sum(w * lex.mass(c) for u, w in self.routes if c.startswith(u))
        return out + sum(w for x, w in self.words if x.startswith(c))


class Usefulness:
    """How suggestions shown were received: [accepted, right but typed by hand (or typed on past it), wrong, ended before it,
    the sum of their predicted P(right)]."""

    def __init__(self, counts: list[float] | None = None):
        self.counts = (list(counts) + [0.0] * 5)[:5] if counts else [0.0] * 5

    def add(self, i: int, amount: float = 1.0, p: float = 0.0) -> None:
        self.counts[i] += amount
        self.counts[4] += amount * p

    def take(self) -> float:
        """P(Tab is pressed | the hint is right), accepted against typed by hand. Prior: one hint taken (Beta(1, 0)): a hint is
        there to be taken until the user shows otherwise (with an even prior a new user would hardly see any, and could never
        show they want them); the first right one typed by hand brings it to 1/2."""
        a, r = self.counts[0], self.counts[1]
        return (a + 1.0) / (a + r + 1.0)




class CompletionModel:
    """The user's side of completion: counts per key. Stored in the user model; the word lists are passed in."""

    def __init__(self):
        self.counts: dict[str, dict[str, float]] = {}
        self.useful = {"en": Usefulness(), "zh": Usefulness()}  # per language (English: completions and spelling fixes)
        self.hint_cost = HINT_COST  # the setting hint_keys
        self._predicted: dict[str, tuple[str, float]] = {}  # suggestions shown lately -> (kind, P(right)), for shown()
        self.calib: dict[str, list[float]] = {}  # "kind bin" -> [shown, came true]: this user's calibration (calibrated)
        # Chinese outcomes of several segments (not one word of the lists): the characters typed, reading -> {text: count}
        self.texts: dict[str, dict[str, float]] = {}
        # the session layer: session -> key -> outcome -> count (memory only); session_of: the session now (the user model's)
        self.sessions: dict[object, dict[str, dict[str, float]]] = {}
        self.session_of: Callable[[], object] = lambda: None
        self.session_layer = True
        self.once: dict[str, None] = {}  # English words not in the list but the start of one there, finished once so far (observe_word); the oldest first
        self.session_ll: list[float] = [0.0] * len(SESSION_WEIGHTS)
        self._weight: float | None = None

    # ---- Guessing ----

    @staticmethod
    def kind_of(kind: str, word: str) -> str:
        """The calibration row of a hint: its kind and length (Chinese: syllables, 2 to 5 or more; English: one row)."""
        return f"{kind} 0" if kind.startswith("en") else f"{kind} {min(5, max(2, units('zh', word)))}"

    def calibrated(self, row: str, p: float) -> float:
        """P(right) of a hint of this row (kind_of) the model gives p: the bin's Beta posterior, CALIBRATION_N hints of the prior
        (CALIBRATION; the model's p where it has none) and this user's own."""
        b = min(BINS - 1, max(0, int(p * BINS)))
        prior = CALIBRATION.get(row)
        q = prior[b] if prior is not None else (b + 0.5) / BINS
        shown, right = self.calib.get(f"{row} {b}", (0.0, 0.0))
        return (right + CALIBRATION_N * q) / (shown + CALIBRATION_N)

    def worth(self, kind: str, word: str, p: float, keys: float) -> float:
        """Keys a hint saves on average: P(right) calibrated x P(Tab | right) x (keys - the Tab) - P(wrong) x hint_cost."""
        p = self.calibrated(self.kind_of(kind, word), p)
        return p * self.useful["en" if kind.startswith("en") else "zh"].take() * (keys - 1.0) - (1.0 - p) * self.hint_cost

    def _remember(self, g: Guess | None, kind: str) -> Guess | None:
        if g is not None:
            if len(self._predicted) > 256:
                self._predicted.clear()
            self._predicted[g.word.lower()] = (self.kind_of(kind, g.word), g.p)
        return g



    def channel(self, lex: Lexicon, typed: str, speller=None, own: Iterable[str] = ()) -> Channel:
        """P0 over what is being typed (see the module's docstring); without a speller only the route u = typed."""
        known = speller is not None and speller.known(typed)
        if lex.mass(typed) > 0:
            u = lex.unknown(typed)
            unknown = (lex.mass(typed) - lex.p(typed)) * u / (1.0 - u)
        else:
            unknown = math.exp(-TOTAL_UNKNOWN)
        if known and lex.p(typed) <= 0:  # spelled right but not in the completion list (json, tech words): as common as spell.py says
            unknown += math.exp(-speller._cost(typed))
        routes = [(typed, 1.0)]
        words: list[tuple[str, float]] = []
        short = units(lex.lang, typed) < MIN_PREFIX[lex.lang]
        if short:
            routes = []  # too short to complete: only corrections (im -> i'm)
            unknown = math.exp(-TOTAL_UNKNOWN)
        if speller is not None and typed.isascii() and typed.isalpha() and len(typed) >= 2:
            cfg = speller.config
            swaps_only = len(typed) <= 3 or (not known and lex.mass(typed) <= 0 and len(typed) < cfg.unknown_min_len)
            ranked = speller.ranked(typed, margin=0.0, n=5)
            if known:  # a word spelled right is not given an apostrophe (id, its, cant: only in the candidate list)
                ranked = [r for r in ranked if "'" not in r[0]]
            # two letters off only when no word is one letter off (as spell.py does: tomor is tumor, not too)
            fewest = min((e for _, _, e in ranked), default=1)
            fixed = [(w, pen) for w, pen, e in ranked if e == fewest]
            apostrophe = any("'" in w and w.replace("'", "") == typed for w, _ in fixed)
            slips: dict[str, float] = {}
            for u, pen in [] if short or apostrophe else speller._edits(typed):
                if u == typed or (swaps_only and sorted(u) != sorted(typed)) or lex.mass(u) <= 0:
                    continue
                if pen < slips.get(u, 1e9):
                    slips[u] = pen
            routes += [(u, math.exp(-(pen + TYPO))) for u, pen in slips.items()]
            for w, pen in fixed:
                if w not in slips and w != typed:
                    pw = lex.p(w) or math.exp(-speller._cost(w))
                    slip = 0.0 if "'" in w and w.replace("'", "") == typed else TYPO  # leaving out the apostrophe is on purpose
                    words.append((w, pw * math.exp(-(pen + slip))))
        listed = lex.p(typed) if routes else 0.0
        mine = lex.p(typed) + lex.multi(typed)  # Chinese: several words typed is STOP too
        if speller is not None and not known:
            mine = min(mine, math.exp(-TOTAL_KNOWN))  # in the frequency list but not spelled right (im, thats): a common misspelling
        if not short:
            have = {w for w, _ in words}
            for w in own:
                if w.startswith(typed) and w != typed and w not in have:
                    words.append((w, math.exp(-OWN_COST)))
        return Channel(routes, words, unknown, mine, listed)

    def guess(self, lex: Lexicon, typed: str, speller=None, own: Iterable[str] = ()) -> Guess:
        lang = lex.lang
        typed = typed.lower() if lang == "en" else typed
        if units(lang, typed) < MIN_PREFIX[lang] and speller is None:
            return Guess("", 0.0, 1.0, 0.0)
        ch = self.channel(lex, typed, speller, own)
        z = ch.total(lex)
        if z <= 0:
            return Guess("", 0.0, 1.0, 0.0)
        mine = self.mine(key_of(lang, typed))
        here, w = self._here(key_of(lang, typed))
        if isinstance(lex, AfterText):  # the first characters are there: outcomes written otherwise are out
            mine, here = ({o: x for o, x in c.items() if o == STOP or lex.fits(o)} for c in (mine, here))
        n = sum(mine.values())
        s_n = w * sum(here.values())
        # STOP: typed is meant as it is (the route u = typed covers it as a finished word, or the list does not have it)
        stop = (mine.get(STOP, 0.0) + K * (ch.own + ch.unknown) / z) / (n + K)
        stop = (w * here.get(STOP, 0.0) + stop) / (s_n + 1.0)
        cand: set[str] = {w for w in mine if w != STOP}
        for u, _ in ch.routes:
            cand |= {w for w, _ in lex.prior(u).top[: TOP if u == typed else ROUTE_TOP]}
            if u != typed:
                cand.add(u)
        cand |= {w for w, _ in ch.words}
        fixes = {u for u, _ in ch.routes[1:]} | {w for w, _ in ch.words}
        best = Guess("", 0.0, stop, n, float("-inf"))
        for c in sorted(cand):
            if c == typed or (c.startswith(typed) and units(lang, c) < units(lang, typed) + MIN_EXTRA[lang]):
                continue
            if typed.startswith(c) and c not in fixes:
                continue  # shorter than what was typed: only as a correction (untill -> until)
            mass = ch.under(lex, c)
            p = (sum(x for o, x in mine.items() if o.startswith(c)) + K * mass / z) / (n + K)
            if s_n:
                p = (w * sum(x for o, x in here.items() if o.startswith(c)) + p) / (s_n + 1.0)
            kind = "en_fix" if lang == "en" and not c.startswith(typed) else lang + "_own" if n > 0 else lang
            score = self.worth(kind, c, p, saved(typed, c, lang))
            if score > best.score:
                best = Guess(c, p, stop, n, score, not c.startswith(typed))
        return best

    def guess_finished(self, lex: Lexicon, typed: str, speller) -> Guess:
        """The word has ended (space, punctuation): it is no longer the start of something longer, so only the word as typed and
        its corrections are left (tomor: tomorrow while typing, tumor once it has ended)."""
        lang = lex.lang
        typed = typed.lower() if lang == "en" else typed
        ch = self.channel(lex, typed, speller)
        known = speller.known(typed)
        as_is = ch.own + math.exp(-TOTAL_UNKNOWN)
        if known and lex.p(typed) <= 0:
            as_is += math.exp(-speller._cost(typed))
        weights: dict[str, float] = {}
        for u, w in ch.routes:
            if u != typed:
                weights[u] = weights.get(u, 0.0) + w * lex.p(u)
        for u, w in ch.words:
            weights[u] = weights.get(u, 0.0) + w
        z = as_is + sum(weights.values())
        mine = {o: c for o, c in self.mine(key_of(lang, typed)).items() if o == STOP or not o.startswith(typed)}
        n = sum(mine.values())
        stop = (mine.get(STOP, 0.0) + K * as_is / z) / (n + K)
        best = Guess("", 0.0, stop, n, float("-inf"), True)
        for c in sorted(set(weights) | {o for o in mine if o != STOP}):
            p = (mine.get(c, 0.0) + K * weights.get(c, 0.0) / z) / (n + K)
            score = self.worth("en_fix", c, p, saved(typed, c))
            if score > best.score:
                best = Guess(c, p, stop, n, score, True)
        return best

    def suggest(self, lex: Lexicon, typed: str, speller=None, own: Iterable[str] = (), fix: bool = True,
                complete: bool = True, finished: bool = False) -> Guess | None:
        """The suggestion to show for what is typed (the part typed keeps its case), or None. fix / complete: the settings
        spell_tab / complete_en. finished: the word has ended (guess_finished)."""
        if not typed or not typed.isascii():
            return None
        spelled: dict[str, str] = {}  # project words keep their case (setProjectWords; the user's lowercase copy does not win)
        for w in own:
            if w.lower() not in spelled or spelled[w.lower()] == w.lower():
                spelled[w.lower()] = w
        own = spelled.keys()
        if finished:
            if not fix or speller is None or not typed.replace("'", "").isalpha():
                return None
            g = self.guess_finished(lex, typed, speller)
        elif not typed.replace("'", "").isalpha():  # an identifier (set_pro, v2_): only project words and the user's words
            if not complete or not _IDENT.match(typed):
                return None
            g = self.guess(Lexicon(lex.lang, ()), typed, None, [w for w in own if w.startswith(typed.lower())])
        else:
            g = self.guess(lex, typed, speller, own)
        if not g.word or g.score <= 0 or not (fix if g.fix else complete):
            return None
        word = spelled.get(g.word, g.word)
        if g.fix:
            g.word = word if word != g.word else _match_case(typed, g.word)
        else:
            g.word = typed + word[len(typed):]
        return self._remember(g, "en_fix" if g.fix else "en_own" if g.seen > 0 else "en")

    def suggest_zh(self, lex: Lexicon, typed: str, tones: tuple[int | None, ...] = ()) -> Guess | None:
        """Chinese: the reading the word being typed will most likely have (typed: reading(); tones: those typed, None where
        none was, see Lexicon.toned), or None."""
        g = self.guess(lex.toned(tones) if tones else lex, typed)
        if not g.word or g.score <= 0:
            return None
        return self._remember(g, "zh_own" if g.seen > 0 else "zh")

    def suggest_chain(self, run: str) -> Guess | None:
        """Chinese, nothing of the next word typed yet: what the user typed after the run just finished (a reading), from their
        own counts only: P(next) = n(next) / (n + K), the prior all on STOP (no corpus prior, as collocations). Long phrases
        the user types often come one run after another (感謝各位 → 的協助), whatever their length. Same rule to show."""
        mine = self.mine(CHAIN + run)
        n = sum(mine.values())
        if n <= 0:
            return None
        here, w = self._here(CHAIN + run)
        s_n = w * sum(here.values())
        stop = ((mine.get(STOP, 0.0) + K) / (n + K) + w * here.get(STOP, 0.0)) / (s_n + 1.0)
        best = None
        for c, x in mine.items():
            if c == STOP:
                continue
            p = (x / (n + K) + w * here.get(c, 0.0)) / (s_n + 1.0)
            score = self.worth("chain", c, p, saved("", c, "zh"))
            if best is None or score > best.score:
                best = Guess(c, p, stop, n, score)
        if best is None or best.score <= 0:
            return None
        return self._remember(best, "chain")

    # ---- Learning ----

    def observe_chain(self, run: str, after: str) -> Callable[[], None]:
        """Chinese: after the run (a reading), the user typed the run after (STOP: nothing Chinese)."""
        return self._learn([(CHAIN + run, after, 1.0)], None)

    def observe_word(self, lex: Lexicon, word: str, sure: bool = False) -> Callable[[], None]:
        """A finished word: at each of its starts, the outcome was this word (STOP at the word itself).
        Returns a function that takes it back (undo of the commit)."""
        lang = lex.lang
        word = word.lower() if lang == "en" else word
        if not sure and lang == "en" and lex.p(word) <= 0 < lex.mass(word) and word not in self.once and not self.mine(key_of(lang, word)).get(STOP):
            # not in the list, but words there start with it: maybe an unfinished one (environ, then ment). The first time it is only noted;
            # other new words (names) count at once: waiting costs a sixth of the keys saved (scripts/eval_en_completion.py)
            # (sure: a correction of it was shown and not taken, so it is meant as it is)
            self.once[word] = None
            while len(self.once) > ONCE_LIMIT:
                del self.once[next(iter(self.once))]
            return lambda: self.once.pop(word, None)
        self.once.pop(word, None)
        return self._learn([(key_of(lang, start), word if start != word else STOP, 1.0) for start in starts(lang, word)], lex)

    def observe_run(self, lex: Lexicon, run: str, stop: bool, text: str | None = None) -> Callable[[], None]:
        """Chinese: what was typed on from a segment start (run, a reading): the outcome at each of its starts. STOP at run itself
        when nothing Chinese came after it (stop). text: the characters, when run is several segments (texts)."""
        steps = [(key_of("zh", start), run, 1.0) for start in starts("zh", run) if start != run]
        if stop:
            steps.append((key_of("zh", run), STOP, 1.0))
        take_back = self._learn(steps, lex)
        if text is None:
            return take_back
        c = self.texts.setdefault(run, {})
        c[text] = c.get(text, 0.0) + 1.0

        def undo() -> None:
            take_back()
            c[text] -= 1.0
            if c[text] <= 0:
                del c[text]
                if not c:
                    self.texts.pop(run, None)

        return undo

    def text_of(self, run: str) -> str | None:
        """The characters most often typed for a reading of several segments, or None."""
        c = self.texts.get(run)
        return max(c, key=c.__getitem__) if c else None

    def observe_typed(self, lex: Lexicon, typed: str, final: str) -> Callable[[], None]:
        """What was typed turned into another word (a correction was accepted or picked: tomor -> tumor). Learned at every start of
        what was typed too, so the habit shows while typing (tom, tomo -> tumor); the starts it shares with the word are already
        learned by observe_word."""
        lang = lex.lang
        typed, final = (typed.lower(), final.lower()) if lang == "en" else (typed, final)
        return self._learn([(key_of(lang, start), STOP if final == start else final, 1.0) for start in starts(lang, typed)
                            if not (final.startswith(start) and start != typed)], lex)

    def observe_declined(self, lex: Lexicon, typed: str) -> Callable[[], None]:
        """A hint was shown for typed and the word was kept as typed: extra evidence for STOP there (on top of observe_word)."""
        if lex.lang == "en" and typed.lower() in self.once:  # (not counted yet)
            return lambda: None
        return self._learn([(key_of(lex.lang, typed.lower() if lex.lang == "en" else typed), STOP, DECLINED)], lex)

    def observe_outcome(self, lex: Lexicon, typed: str, outcome: str) -> Callable[[], None]:
        """At the key typed, the word turned out to be outcome (STOP: it ended there). For a key no finished word covers:
        Chinese typed as several segments (亞特 as 亞 + 特), which observe_word does not see."""
        return self._learn([(key_of(lex.lang, typed), outcome, 1.0)], lex)

    # ---- The counts: the user's (mine) and this session's (_here) ----
    # Every read goes through mine() / _here() and every write through _learn() / _add(); a per-program layer can plug in the same way.

    def weight(self) -> float:
        """The session layer's weight 1 / gamma: the posterior mean over SESSION_WEIGHTS."""
        if not self.session_layer:
            return 0.0
        if self._weight is None:
            logs = [math.log(p) + ll for p, ll in zip(SESSION_PRIOR, self.session_ll)]
            top = max(logs)
            post = [math.exp(x - top) for x in logs]
            self._weight = sum(p * v for p, v in zip(post, SESSION_WEIGHTS)) / sum(post)
        return self._weight

    def _here(self, key: str) -> tuple[dict[str, float], float]:
        """This session's counts at a key and the weight they get ({} and 0 without any)."""
        w = self.weight()
        if w <= 0:
            return {}, 0.0
        here = self.sessions.get(self.session_of(), {}).get(key)
        return (here, w) if here else ({}, 0.0)

    def _p_user(self, lex: Lexicon | None, key: str, outcome: str) -> float:
        """P(the word at key turns out to start with outcome) from the user's counts and the list (guess's, without corrections)."""
        mine = self.mine(key)
        n = sum(mine.values())
        if lex is None:  # a chain: the user's counts only, the prior on STOP
            return ((mine.get(STOP, 0.0) + K) if outcome == STOP else mine.get(outcome, 0.0)) / (n + K)
        typed = key.split(":", 1)[1]
        ch = self.channel(lex, typed)
        z = ch.total(lex)
        if z <= 0:
            return 0.0
        if outcome == STOP:
            return (mine.get(STOP, 0.0) + K * (ch.own + ch.unknown) / z) / (n + K)
        return (sum(x for o, x in mine.items() if o.startswith(outcome)) + K * ch.under(lex, outcome) / z) / (n + K)

    def _evidence(self, lex: Lexicon | None, key: str, outcome: str, amount: float, here: dict[str, float]) -> None:
        """What turned out at a key this session has counts at: its likelihood under each session weight (before it is counted)."""
        s_n = sum(here.values())
        s_o = here.get(STOP, 0.0) if outcome == STOP else sum(x for o, x in here.items() if o.startswith(outcome))
        p = max(self._p_user(lex, key, outcome), 1e-9)
        for k, w in enumerate(SESSION_WEIGHTS):
            self.session_ll[k] += amount * math.log(min(1.0, (w * s_o + p) / (w * s_n + 1.0)))
        self._weight = None

    def mine(self, key: str, scope: str = "") -> dict[str, float]:
        """The user's counts at a key (as seen from scope)."""
        return self.counts.get(key, {})

    def _learn(self, steps: list[tuple[str, str, float]], lex: Lexicon | None, scope: str = "") -> Callable[[], None]:
        """Add each (key, outcome, amount), to the user's counts and this session's; lex: the word list of the keys (None for a
        chain). Returns a function that takes them all back."""
        if not steps:
            return lambda: None
        before: list[tuple[str, dict[str, float] | None]] = []
        ll = list(self.session_ll)
        sess = self.session_of()
        mine = self.sessions.pop(sess, None) or {}
        self.sessions[sess] = mine  # most recently used goes last
        while len(self.sessions) > SESSION_LIMIT:
            del self.sessions[next(iter(self.sessions))]
        session_before: list[tuple[str, dict[str, float] | None]] = []
        for key, outcome, amount in steps:
            here = mine.get(key)
            if here and self.session_layer:
                self._evidence(lex, key, outcome, amount, here)
            old = self.counts.get(key)
            before.append((key, dict(old) if old is not None else None))
            self._add(key, outcome, amount, scope)
            session_before.append((key, dict(here) if here is not None else None))
            here = mine.setdefault(key, {})
            here[outcome] = here.get(outcome, 0.0) + amount

        def take_back() -> None:
            for key, old in reversed(before):
                if old is None:
                    self.counts.pop(key, None)
                else:
                    self.counts[key] = old
            for key, old in reversed(session_before):
                if old is None:
                    mine.pop(key, None)
                else:
                    mine[key] = old
            self.session_ll = ll
            self._weight = None

        return take_back

    def _add(self, key: str, outcome: str, amount: float = 1.0, scope: str = "") -> None:
        c = self.counts.setdefault(key, {})
        c[outcome] = c.get(outcome, 0.0) + amount
        n = sum(c.values())
        if n > MAX_N:
            for w in list(c):
                c[w] *= MAX_N / n
                if c[w] < 0.05:
                    del c[w]

    def shown(self, suggestion: str, accepted: bool, final: str) -> Callable[[], None]:
        """A suggestion was shown and the word is finished: how it was received (Usefulness, with the P(right) it was shown with).
        final is the word typed in the end."""
        lang = "en" if suggestion.isascii() else "zh"
        kind, p = self._predicted.get(suggestion.lower(), (None, 0.0))
        if accepted:
            i = 0
        elif final.lower().startswith(suggestion.lower()):
            i = 1
        elif len(final) < len(suggestion) and suggestion.lower().startswith(final.lower()):
            i = 3
        else:
            i = 2
        self.useful[lang].add(i, 1.0, p)
        cell = None
        if kind is not None:  # this user's calibration of hints of this kind and p
            cell = self.calib.setdefault(f"{kind} {min(BINS - 1, max(0, int(p * BINS)))}", [0.0, 0.0])
            cell[0] += 1.0
            cell[1] += i < 2

        def undo() -> None:
            self.useful[lang].add(i, -1.0, p)
            if cell is not None:
                cell[0] -= 1.0
                cell[1] -= i < 2

        return undo

    # ---- Saving ----

    def dump(self) -> dict:
        keys = self.counts
        if len(keys) > MAX_KEYS:
            keep = sorted(keys, key=lambda k: -sum(keys[k].values()))[:MAX_KEYS]
            keys = {k: keys[k] for k in keep}
        outcomes = {w for c in keys.values() for w in c}
        texts = {r: c for r, c in self.texts.items() if r in outcomes}  # characters of outcomes still kept
        return {"counts": {k: {w: round(v, 3) for w, v in c.items()} for k, c in keys.items()}, "useful": {k: u.counts for k, u in self.useful.items()},
                "calib": self.calib,
                "once": list(self.once), "texts": texts, "session_ll": list(self.session_ll)}

    @classmethod
    def from_dump(cls, data: dict | None) -> CompletionModel:
        m = cls()
        if data:
            m.counts = {k: dict(c) for k, c in data.get("counts", {}).items()}
            useful = data.get("useful")
            if isinstance(useful, dict):
                m.useful = {k: Usefulness(useful.get(k)) for k in ("en", "zh")}
            m.calib = {k: list(v) for k, v in data.get("calib", {}).items()}
            m.texts = {r: dict(c) for r, c in data.get("texts", {}).items()}
            m.once = dict.fromkeys(data.get("once", ()))
            ll = data.get("session_ll")
            if ll and len(ll) == len(SESSION_WEIGHTS):
                m.session_ll = list(ll)
        return m


def zh_segments(segments) -> list[tuple[int, list[str] | None, str]]:
    """learn_chinese's segments from a session's (Session.segments()): the syllables without tones of each Chinese one, and its text."""
    from .bopomofo import parse_syllable

    out: list[tuple[int, list[str] | None, str]] = []
    for seg in segments:
        b = [parse_syllable(r) for r in seg.reading] if seg.kind == "zh" and seg.reading else None
        ok = b is not None and len(b) == len(seg.text) and all(x is not None for x in b)
        out.append((seg.start, [x[0] for x in b] if ok else None, seg.text))  # type: ignore[index,union-attr]
    return out


def learn_chinese(model: CompletionModel, lex: Lexicon, segments: list[tuple], hints: Iterable[tuple[int, str, str]] = (),
                  before: Iterable[str] = ()) -> list[Callable[[], None]]:
    """After a commit (pime/service.py, and the evaluation the same way): what the Chinese completion learns. Returns the undos.

    segments: every segment committed, in order: (its first keystroke, its syllables without tones (None for one that is not
    Chinese), its text (optional)). hints: the completions shown and not taken, (first keystroke of the word, reading typed,
    reading completed); the first keystroke is -n for a word that starts n syllables before the composition, in the text already in
    the document (before: its last syllables).
    - from each Chinese segment: what was typed on from there, whole segments up to MAX_RUN syllables (or the one segment when it
      is longer): observe_run. STOP at its end when nothing Chinese came after it, or when it is one segment (a word ended)
    - after each such run: the run learned from where it ended (observe_chain), or STOP when nothing Chinese came after it
    - a hint: counted as right or wrong (shown). Wrong and kept as typed (STOP there): also declined, as English. A key the runs
      do not reach (typed longer than MAX_RUN) learns what it turned out to be (observe_outcome). Without this a wrong hint came
      back every time (亞特 → 亞特蘭大 five times in a row)."""
    undo: list[Callable[[], None]] = []
    segs = [(s[0], s[1], s[2] if len(s) > 2 else None) for s in segments]
    runs: dict[int, str] = {}  # segment index -> the run learned from there
    ends: dict[int, int] = {}  # segment index -> where its run ended
    for i, (_, b, _) in enumerate(segs):
        if b is None:
            continue
        run, text, j = list(b), [segs[i][2]], i + 1
        while j < len(segs) and segs[j][1] is not None and len(run) + len(segs[j][1]) <= MAX_RUN:  # type: ignore[arg-type]
            run += segs[j][1]  # type: ignore[operator]
            text.append(segs[j][2])
            j += 1
        if len(run) < 2:
            continue
        ended = j == len(segs) or segs[j][1] is None
        several = j - i > 1 and None not in text
        runs[i] = reading(run)
        ends[i] = j
        undo.append(model.observe_run(lex, runs[i], ended or j - i == 1, "".join(text) if several else None))  # type: ignore[arg-type]
    for i, j in ends.items():
        if j == len(segs) or segs[j][1] is None:
            undo.append(model.observe_chain(runs[i], STOP))
        elif j in runs:
            undo.append(model.observe_chain(runs[i], runs[j]))
    for start, typed, completed in hints:
        i = next((k for k, s in enumerate(segs) if s[0] == max(start, 0)), None)
        head = list(before)[start:] if start < 0 else []  # already in the document
        if not typed:  # a chain (nothing typed of it): what came after is learned by observe_chain above; how it was received here
            after = []
            for _, b, _ in segs[i:] if i is not None else ():
                if b is None:
                    break
                after += b
            undo.append(model.shown(completed, False, reading(after)))
            continue
        if i is None:
            continue  # what was typed from there was deleted
        n = units("zh", typed)
        after: list[str] = head  # the Chinese from there on
        outcome = None
        for _, b, _ in segs[i:]:
            if b is None:
                break
            if outcome is None and len(after) + len(b) >= n:
                outcome = STOP if len(after) + len(b) == n else reading(after + b)
            after += b
        right = reading(after).startswith(completed)
        undo.append(model.shown(completed, False, reading(after)))
        if right or outcome is None or reading(after[:n]) != typed:
            continue  # right (typed out by hand), or what was typed there changed
        if start < 0 or not runs.get(i, "").startswith(typed):  # no run covers this key
            undo.append(model.observe_outcome(lex, typed, outcome))
        if outcome == STOP:
            undo.append(model.observe_declined(lex, typed))
    return undo
