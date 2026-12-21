"""Whole-sentence conversion engine: keystrokes -> lattice -> k-best Viterbi.

The lattice uses keystroke positions as nodes (0..len(keys)); edges are:
- zh: a run of keystrokes -> one or more syllables -> words in the dictionary
- en: a whole run of consecutive English letters (not adjacent to other letters) -> English word; the capitalization the user typed is kept
- abbrev: abbreviated input, where each keystroke is the first Bopomofo symbol of a syllable (rw = ㄐㄊ -> 今天); only words of two or more characters are looked up
- code: code snippets (paths, URLs, identifiers, flags, ...; see code.py), output as-is
- space: a space that is not taken as tone 1; output as one space
- raw: a single keystroke output as-is; very costly, but it guarantees a path always exists
"""

from __future__ import annotations

import logging
import math
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import Protocol

from .bopomofo import KEY_TO_SYMBOL, KEY_TO_TONE, MAX_SYLLABLE_SYMBOLS, format_syllable, is_zhuyin_text
from .dictionary import Dictionary
from .code import code_spans
from .english import EnglishLexicon
from .typo import canonical_order

# Rust hot spot (core/, the monkime-core package); when it is not installed or MONKIME_PURE=1, the Python version is used (same results, slower)
try:
    import monkime_core as _core
except ImportError:  # pragma: no cover
    _core = None
if os.environ.get("MONKIME_PURE"):
    _core = None

log = logging.getLogger("monkime.engine")

# (end position, base, tone or None, correction cost, correction description or None, whether the typed result is a legal syllable)
SyllableEdge = tuple[int, str, int | None, float, tuple | None, bool]


@dataclass(frozen=True, slots=True)
class Segment:
    start: int  # keystroke position (inclusive)
    end: int  # keystroke position (exclusive)
    text: str
    kind: str  # "zh" | "abbrev" | "en" | "code" | "space" | "raw"
    reading: tuple[str, ...] = ()  # syllables the user actually typed (syllables typed without a tone carry no tone mark)
    cost: float = 0.0
    typo: tuple = ()  # the typo description that was corrected (see typo.py); empty means typed as intended
    typo_cost: float = 0.0  # correction penalty (already included in cost; the user model can offset up to this much)


@dataclass(slots=True)
class Candidate:
    text: str
    cost: float
    segments: list[Segment] = field(default_factory=list)
    rerank: float | None = None  # the reranker's score (before its weight) already taken off cost; None when not reranked


@dataclass(frozen=True, slots=True)
class Constraint:
    """Decoding constraint: [start, end) must be one segment; if text is not None, the text is fixed too.
    whole=False is a range constraint: it only requires start and end to be segment boundaries, and there may be several segments in between (for a Shift+direction range that is not one word)."""

    start: int
    end: int
    text: str | None = None
    whole: bool = True


class Scorer(Protocol):
    """Adjustment added on top of the dictionary cost (user model, context). The return value is added to the cost; negative values are bonuses.

    If there are also `words` (bases -> [Entry]) and `prefixes` attributes, they are looked up too as an extra dictionary (user new words).
    Tone 0 means any tone is fine.
    """

    def adjust(self, prev: str | None, seg: Segment) -> float: ...


# Sentence-final punctuation and the particles that often come right before it (built-in prior; the user model learns personal collocations separately).
# Punctuation only appears after a word, so putting the bonus on the punctuation segment amounts to "if ？ follows, look back and prefer 嗎"
_HAN_ONLY = re.compile(r"^[一-鿿]+$")
MAX_BEGUN = 4  # characters in the document that a word typed on may begin with
FIXED = 8  # characters in the document decoded with what is typed (joined)
_HAN_END = re.compile(r"[一-鿿]+$")
_LETTERS_END = re.compile(r"[A-Za-z]{1,24}$")  # the English letters right before the composition (part of a word)
_LETTERS_START = re.compile(r"^[A-Za-z]{1,24}")

PUNCT_FINALS = {
    "？": set("嗎呢麼么啥誰哪何"),
    "！": set("啊呀啦喔耶哇唷囉呦"),
}

# Smart punctuation: inside a Chinese sentence [ ] ' become 「 」、, and after English or code (arr[0], 'foo') they are used as half-width as-is.
# The whole sentence is converted at once, so the lattice decides by looking at the text before (see Engine._smart_punct)
FULL_PUNCT = {"[": "「", "]": "」", "'": "、"}
# ASCII punctuation that is also a Bopomofo key (ㄝ ㄡ ㄤ ㄥ ㄦ): it is treated as half-width punctuation only when it follows English or code and is followed by a space or the end
ASCII_PUNCT = frozenset(",.;/-")
# These three also have full-width forms (available in the candidate list). After English the default is half-width; if the user often picks full-width, that gets learned
ASCII_FULL = {",": "，", ".": "。", ";": "；"}
_CLOSE_OPEN = {"]": "[", "」": "「"}
# Punctuation keys typed in a row are one segment, like a word (.. ... // and the start of a path: ./ ../ ../../); see Engine._run_edges
PUNCT_RUN = re.compile(r"(?:\.{1,2}/)+|([./,;-])\1+")
FULL_RUN = {"...": "……", "--": "——"}
# Second half of English contraction apostrophes (don't, it's, we're, you'll, I'm, I'd, we've)
CONTRACTIONS = frozenset({"t", "s", "re", "ve", "ll", "d", "m"})


def _one_edit(a: str, b: str) -> bool:
    """One Bopomofo symbol apart: one dropped, one extra, one replaced, or two neighbors swapped."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1 :] == short for i in range(len(long_)))


@dataclass(slots=True)
class EngineConfig:
    toneless_penalty: float = 2.0  # penalty for each syllable typed without a tone (a value tuned by evaluation)
    raw_cost: float = 25.0  # cost of a raw keystroke edge
    join_weight: float = 0.5  # a last segment that forms a word with the text after the composition area (see _join_neighbours)
    join_rival_floor: float = -4.0  # see _unlikely_after
    en_join_weight: float = 0.5  # the same for English letters typed into a word in the document (see _join_english)
    beam: int = 16  # how many paths to keep at each node (8 -> 16 with max_words_per_span, see there)
    # At most how many homophone words for the same keystrokes enter decoding. With 4 the right character was often never a candidate
    # (docs/evaluation.md, 2026-12-18); 8 needs the wider beam and reranker.top_k = 12 to pay off
    max_words_per_span: int = 8
    # English
    en_penalty: float = 2.0  # extra cost per English word (the price of switching language)
    en_oov_base: float = 14.0  # lowercase English fragments that are not in the word list
    en_oov_per_char: float = 2.0
    en_dict_cost: float = 20.0  # English words that the frequency list lacks but the dictionary has
    en_project_cost: float = 10.0  # user / project English words (added words; file and function names scanned from projects via MCP; see set_project_words)
    en_compound: float = 3.0  # extra cost for two common words stuck together (overfit)
    en_upper_base: float = 4.0  # fragments containing capital letters (Shift was pressed) are almost always English
    space_cost: float = 1.0  # a space is output as-is
    space_after_toneless: float = 2.0  # extra cost when a space directly follows a Bopomofo symbol with no tone typed
    literal_cost: float = 1.0  # non-ASCII characters (full-width punctuation etc.) output as-is: never Bopomofo or English
    punct_final_bonus: float = 1.5  # sentence-final punctuation preceded by the matching particle (嗎？, 啊！)
    # Smart punctuation (see FULL_PUNCT)
    smart_punct: bool = True
    punct_half_cost: float = 3.0  # base cost of [ ] ' output as-is (half-width); full-width is literal_cost
    punct_half_bonus: float = 3.0  # directly after English or code, half-width gets this much off
    punct_pair_cost: float = 6.0  # brackets that do not pair up (「…] or […」)
    punct_space_cost: float = 4.0  # extra cost for half-width , . ; followed by a space (which may also be tone 1)
    # Punctuation typed in a row (see PUNCT_RUN)
    run_cost: float = 4.0
    run_full_extra: float = 2.0  # …… for ... (flips when the user picks it: punctuation habit)
    run_before_zh: float = 10.0  # ./ ../ -- followed by keys that are not an English word: Chinese first (爾而言 without tones is --u0)
    en_apostrophe_cost: float = 0.5  # apostrophe in English contractions (don't)
    en_hyphen_cost: float = 0.5  # each hyphen in an English compound (top-down)
    # Penalty for splitting a run of letters when English is directly followed by Chinese without a space (see english_edges)
    en_split_case: float = 0.5  # uppercase to lowercase (YT｜g)
    en_split_known: float = 3.0  # the first part is a known English word
    en_split_upper_oov: float = 5.0  # the first part contains uppercase but is not in the word list
    # Code snippets (costs per pattern are in code.py)
    code: bool = True
    numbers: bool = True  # number.py
    code_split: float = 2.0  # penalty for splitting here when a snippet is directly followed by alphanumerics (could be Bopomofo after Chinese)
    code_unknown_tail: float = 6.0  # the English word at the end of a snippet is not in the word list (tokensdk in --tokensdk)
    # Abbreviated input
    abbrev: bool = True
    abbrev_penalty: float = 3.0  # penalty per abbreviated syllable
    # Bopomofo order does not matter (as in ordinary Bopomofo input methods: with one each of initial, medial and final, the typing order does not change the result)
    order_free: bool = True
    order_cost: float = 0.5  # small cost: "ㄨㄓˇ" could also be "ㄨ" + "ㄓˇ"; let the surrounding context decide
    order_split_cost: float = 4.0  # extra cost when the typing order alone can be cut into two legal syllables
    # Typo correction (costs in typo.TypoConfig)
    typo: bool = True
    typo_max_per_word: int = 1  # max syllables corrected per word (controls wrong edits and speed)
    neutral_tone_single: bool = True  # even single characters may correct between the neutral tone and other tones (的／得)
    neutral_tone_cost: float = 2.5  # forum simulation: slightly worse when 2 is not a typo; fewer 的／得 rescued by 3
    typo_scale: float = 1.0  # multiplier on correction costs; when typo_rate is set, it is adjusted automatically from the recent typo rate (see typo.TypoRate)
    # A syllable typed without a tone that is treated as "one extra key" or "overwrite" (one key deleted): without a tone, syllable boundaries are inherently unclear,
    # and the deleted key is usually another character (ㄕㄅㄨ is 「是不」, not 「不」); dropping a syllable also saves one toneless_penalty, which has to be paid back
    typo_untoned_drop: float = 8.0
    typo_valid_extra: float = 4.0  # extra penalty when the typed result is a legal syllable but treated as a typo (fuzzy sound, neighboring key, tone)
    avoid_cost: float = 6.0  # text that was just deleted in the document and is typed again the same (see convert, avoid)


class Engine:
    def __init__(
        self,
        dictionary: Dictionary,
        english: EnglishLexicon | None = None,
        config: EngineConfig | None = None,
        lm: Scorer | None = None,
        reranker: object | None = None,
        zh_words=None,
    ):
        """zh_words: the dictionary's completion list when it is there already (snapshot.py); otherwise it is made here."""
        self.dict = dictionary
        self._composed: dict[tuple[str, tuple[str, ...]], float] = {}  # composed_freq cache
        self.lm = lm  # general language model (lm.BigramLM), adds or subtracts on top of the user model
        self.reranker = reranker  # candidate reranking (rerank.Reranker), reorders the top whole-sentence candidates by context
        self.english = english if english is not None else EnglishLexicon({})
        self.config = config or EngineConfig()
        from .typo import TypoTable

        popularity: dict[str, float] = {}  # how common a syllable is: frequency of the most used character with this reading (「我」 puts ㄨㄛ first)
        for bases, entries in dictionary.by_bases.items():
            if len(bases) == 1:
                popularity[bases[0]] = max(popularity.get(bases[0], 0.0), max(e.freq for e in entries))
        self._popularity = popularity
        self.typos = TypoTable(dictionary.syllables, popularity=popularity)
        from .symbols import SymbolTable

        self.symbols = SymbolTable.load()  # special symbols (for the candidate list; the server replaces it with a version that includes the user's table)
        from .spell import Speller

        from .number import Numbers

        self.numbers = Numbers(dictionary.by_bases)
        self.speller = Speller(self.english)  # English spelling correction (candidate list, English mode)
        from .completion import Lexicon

        self.en_words = Lexicon.from_english(self.english, self.speller)  # English completion and correction (completion.py)
        self.zh_words = zh_words if zh_words is not None else Lexicon.from_dictionary(dictionary)  # Chinese completion by reading (completion.py; about 0.8 s)
        # Cache: when the same keystrokes are decoded again (correction, candidate lookup), the lattice is not rebuilt. Cleared when the keystrokes change;
        # keyed by the user model's version, so it is invalidated automatically after learning
        self._memo_keys: str | None = None
        self._memo: dict = {}
        self.quiet_words: frozenset[str] = frozenset()  # more words that are English, but not suggested anywhere
        self.project_words: frozenset[str] = frozenset()  # user / project English words (lowercase; UserModel.en_words)
        self.triggers: frozenset[str] = frozenset()  # triggers of quick phrases in letters, digits and symbols (pime/phrases.py); also in project_words
        self._words_set: frozenset[str] = frozenset()  # project_words as given to set_project_words
        self._by_first: dict[str, list[str]] | None = None  # first character -> dictionary words (_rests)
        self._rests_memo: tuple | None = None
        self.core = None  # Rust version of the dictionary (monkime_core.Lexicon)
        if _core is not None:
            cost = dictionary.cost
            self.core = _core.Lexicon([
                (bases, [(e.word, e.tones, cost(e.freq)) for e in entries])
                for bases, entries in dictionary.by_bases.items()
            ])
        self._core_user: tuple | None = None  # ((id(words), version), UserLexicon)
        self.typo_rate = None  # typo.TypoRate: recent typo rate -> correction cost multiplier; None uses the fixed config.typo_scale

    def set_project_words(self, words, quiet=()) -> None:
        """English words in the project (pime, monkime, typinglog): even if they are not in the word list they count as English, so typing them in Chinese text does not convert them to Bopomofo."""
        self._words_set = frozenset(w.lower() for w in words)
        words = self._words_set | self.triggers
        if words != self.project_words:
            self.project_words = words
            self.speller.set_extra(words)
            self._memo_keys = None
        quiet = frozenset(quiet)
        if quiet != self.quiet_words:
            self.quiet_words = quiet
            self._memo_keys = None

    def set_triggers(self, words) -> None:
        """Triggers of quick phrases (email1) are words of this user's: not converted to Bopomofo, and completed. Any ASCII string."""
        words = frozenset(w.lower() for w in words)
        if words != self.triggers:
            self.triggers = words
            self.set_project_words(self._words_set, self.quiet_words)
            self._memo_keys = None

    def set_typo_options(self, off=(), fuzzy_off=()) -> None:
        """Fine-grained settings switches: turn off some error kinds and fuzzy-sound combinations (rebuilds the correction table, takes a fraction of a second; if nothing changed, nothing is done)."""
        from dataclasses import replace

        from .typo import TypoTable

        off, fuzzy_off = frozenset(off), frozenset(fuzzy_off)
        cfg = self.typos.config
        if cfg.off == off and cfg.fuzzy_off == fuzzy_off:
            return
        self.typos = TypoTable(self.dict.syllables, replace(cfg, off=off, fuzzy_off=fuzzy_off), self._popularity)
        self._memo_keys = None

    @property
    def typo_scale(self) -> float:
        return self.typo_rate.scale if self.typo_rate is not None else self.config.typo_scale

    def _cached(self, keys: str, name: str, extra: object | None, args: tuple, compute):
        if keys != self._memo_keys:
            self._memo_keys = keys
            self._memo = {}
        k = (name, args, id(extra) if extra is not None else None, getattr(extra, "version", None))
        v = self._memo.get(k)
        if v is None:
            v = compute()
            self._memo[k] = v
        return v

    # ---- lattice ----

    def syllable_edges(self, keys: str) -> list[list[SyllableEdge]]:
        return self._cached(keys, "syl", None, (), lambda: self._compute_syllable_edges(keys))

    def _compute_syllable_edges(self, keys: str) -> list[list[SyllableEdge]]:
        """Which legal syllables can be cut from each start position."""
        n = len(keys)
        valid = self.dict.syllables
        edges: list[list[SyllableEdge]] = [[] for _ in range(n)]
        for i in range(n):
            symbols = []
            for j in range(i, min(n, i + max(MAX_SYLLABLE_SYMBOLS, self.typos.max_typed_len))):
                sym = KEY_TO_SYMBOL.get(keys[j])
                if sym is None:
                    break
                symbols.append(sym)
                typed = "".join(symbols)
                end = j + 1
                is_valid = typed in valid
                options: list[tuple[str, float, tuple | None]] = []
                if is_valid:
                    options.append((typed, 0.0, None))
                elif self.config.order_free and len(symbols) >= 2 and end < n and keys[end] in KEY_TO_TONE:
                    # As in ordinary Bopomofo: when a tone key ends a syllable, the order before it does not matter. Not reordered without a tone (too many ways to cut; leaving the tone out gets worse)
                    canon = canonical_order(typed)
                    if canon is not None and canon in valid:
                        # When the syllables on each side are legal (ㄨㄟ|ㄓ with the unknown tone omitted), they are more likely two characters: reordering costs much more
                        split = any(typed[:k] in valid and typed[k:] in valid for k in range(1, len(typed)))
                        cost = self.config.order_cost + (self.config.order_split_cost if split else 0.0)
                        options.append((canon, cost, None))
                if self.config.typo:
                    options.extend(self.typos.corrections(typed))
                for base, ecost, desc in options:
                    if end < n and keys[end] in KEY_TO_TONE:
                        edges[i].append((end + 1, base, KEY_TO_TONE[keys[end]], ecost, desc, is_valid))
                        # A space may be tone 1, or just a separator (e.g. a space typed before an English word when tones are omitted)
                        if keys[end] == " ":
                            edges[i].append((end, base, None, ecost, desc, is_valid))
                    else:
                        edges[i].append((end, base, None, ecost, desc, is_valid))
        return edges

    def word_edges(self, keys: str, cap: int | None = -1, extra: object | None = None) -> list[list[Segment]]:
        """Which words can start at each start position (within the same span, each character keeps only its cheapest reading).

        cap: at most how many homophone words to keep for the same span; -1 uses the configured value, None means no limit.
        """
        syl = self.syllable_edges(keys)
        if cap == -1:
            cap = self.config.max_words_per_span
        if self.core is not None:
            return self._cached(
                keys, "words", extra, (cap, self.typo_scale),
                lambda: _core.word_edges(self.core, self._core_edges(keys), cap, self._core_params(), *self._core_extra(extra), Segment),
            )
        return self._cached(
            keys, "words", extra, (cap, self.typo_scale),
            lambda: [self._words_from(keys, syl, start, cap, extra) for start in range(len(keys))],
        )

    # ---- Rust version (monkime_core) ----

    def _core_edges(self, keys: str):
        def build():
            return self.core.edges([
                [(*e, format_syllable(e[1], e[2])) for e in row] for row in self.syllable_edges(keys)
            ])
        return self._cached(keys, "core_syl", None, (), build)

    def _core_params(self):
        cfg, tc = self.config, self.typos.config
        return _core.Params(
            cfg.toneless_penalty, cfg.typo_untoned_drop, cfg.typo, cfg.typo_max_per_word, tc.tone, "tone" not in tc.off,
            self.typo_scale, cfg.typo_valid_extra, cfg.neutral_tone_single, cfg.neutral_tone_cost,
            max(self.dict.max_word_len, 12),
        )

    def _core_extra(self, extra: object | None) -> tuple:
        """(user new words UserLexicon or None, knows or None): new words are cached by the user model's version."""
        words = getattr(extra, "words", None)
        knows = getattr(extra, "knows", None)
        if not words:
            return None, knows
        version = getattr(extra, "version", None)
        key = (id(words), version)
        if version is None or self._core_user is None or self._core_user[0] != key:
            cost = self.dict.cost
            groups = []
            for bases, entries in words.items():
                if entries:
                    groups.append((bases, [(e.word, e.tones, cost(e.freq)) for e in entries]))
            self._core_user = (key, self.core.user(groups))
        return self._core_user[1], knows

    def _words_from(
        self, keys: str, syl: list[list[SyllableEdge]], start: int, cap: int | None,
        extra: object | None = None,
    ) -> list[Segment]:
        return self._cached(
            keys, "from", extra, (start, cap, self.typo_scale), lambda: self._compute_words_from(keys, syl, start, cap, extra)
        )

    def _compute_words_from(
        self, keys: str, syl: list[list[SyllableEdge]], start: int, cap: int | None,
        extra: object | None = None,
    ) -> list[Segment]:
        if self.core is not None:
            return _core.words_from(
                self.core, self._core_edges(keys), start, cap, self._core_params(), *self._core_extra(extra), Segment
            )
        d = self.dict
        extra_words = getattr(extra, "words", None) or {}
        extra_prefixes = getattr(extra, "prefixes", None) or set()
        penalty = self.config.toneless_penalty
        drop_extra = self.config.typo_untoned_drop
        typo_on = self.config.typo
        max_err = self.config.typo_max_per_word
        tone_cost = self.typos.config.tone
        tone_on = "tone" not in self.typos.config.off
        scale = self.typo_scale
        knows = getattr(extra, "knows", None)
        best: dict[tuple[int, str], Segment] = {}
        # DFS: (position, syllables collected so far, number of syllables corrected so far)
        stack: list[tuple[int, tuple[SyllableEdge, ...], int]] = [(start, (), 0)]
        while stack:
            pos, path, errs = stack.pop()
            if pos >= len(keys):
                continue
            for edge in syl[pos]:
                e_errs = errs + (edge[4] is not None)
                if e_errs > max_err:
                    continue
                new_path = path + (edge,)
                bases = tuple(e[1] for e in new_path)
                if bases not in d.prefixes and bases not in extra_prefixes:
                    continue
                entries = d.by_bases.get(bases, [])  # sorted by cost, low to high
                user_entries = extra_words.get(bases, ()) if extra_words else ()
                if user_entries:
                    entries = [*user_entries, *entries]  # user words are always kept, placed first
                # A typed result that is a legal syllable but treated as a typo (fuzzy sound, neighboring key): only trusted for words of two or more characters
                if entries and len(new_path) == 1 and edge[4] is not None and edge[5]:
                    entries = []
                if entries:
                    tones_in = [e[2] for e in new_path]
                    toneless = sum(t is None for t in tones_in)
                    ecost = sum(
                        (e[3] + (self.config.typo_valid_extra if e[5] else 0.0)) * scale
                        + (drop_extra if e[2] is None and e[4][0] in ("over", "ins") else 0.0)
                        if e[4] is not None else e[3]
                        for e in new_path
                    )
                    descs = tuple(e[4] for e in new_path if e[4] is not None)
                    end = edge[0]
                    reading = tuple(format_syllable(e[1], e[2]) for e in new_path)
                    # With a cap: words are already sorted by cost, so keeping the first cap of the correctly typed and tone-typo groups (plus the user-learned ones) is enough;
                    # all paths share the same fixed cost, so this is the first cap of this path
                    n_exact = n_wrong = 0
                    # Tone-typo correction: only for words of two or more characters, and only while there is correction budget left
                    wrong_ok = typo_on and tone_on and len(new_path) >= 2 and e_errs < max_err
                    # A single character may only be corrected between the neutral tone and another tone (的ˊ -> 的˙, 得˙ -> 得ˊ): function words are most often typed this way, so context decides
                    neutral_ok = (typo_on and tone_on and len(new_path) == 1 and e_errs < max_err
                                  and self.config.neutral_tone_single)
                    n_user = len(user_entries)
                    for idx, entry in enumerate(entries):
                        if cap is not None and idx >= n_user and n_exact >= cap and (n_wrong >= cap or not (wrong_ok or neutral_ok)):
                            if knows is None:
                                break
                            if not knows(entry.word):
                                continue
                        wrong = [
                            (et, t) for t, et in zip(tones_in, entry.tones) if t is not None and et and t != et
                        ]
                        typo = descs
                        extra_cost = 0.0
                        if wrong:
                            neutral = neutral_ok and all(5 in pair for pair in wrong)
                            if not (wrong_ok or neutral) or e_errs + len(wrong) > max_err:
                                continue
                            typo = descs + tuple(("tone", str(a), str(b)) for a, b in wrong)
                            if all(5 in pair for pair in wrong) and self.config.neutral_tone_single:
                                # Neutral-tone typo (我的ˊ, 跑得˙): common and hard to notice, so cheaper than an ordinary tone typo
                                extra_cost = self.config.neutral_tone_cost * len(wrong)
                            else:
                                extra_cost = (tone_cost + self.config.typo_valid_extra) * len(wrong)
                            extra_cost *= scale
                            n_wrong += 1
                        else:
                            n_exact += 1
                        cost = d.cost(entry.freq) + penalty * toneless + ecost + extra_cost
                        key = (end, entry.word)
                        old = best.get(key)
                        if old is None or cost < old.cost:
                            best[key] = Segment(start, end, entry.word, "zh", reading, cost, typo, ecost + extra_cost)
                if len(new_path) < max(d.max_word_len, 12):
                    stack.append((edge[0], new_path, e_errs))
        # For the same (start, end), keep only the best few homophone words; the rest would only appear far down the candidates
        by_end: dict[int, list[Segment]] = defaultdict(list)
        for seg in best.values():
            by_end[seg.end].append(seg)
        out: list[Segment] = []
        for segs in by_end.values():
            segs.sort(key=lambda s: s.cost)
            out.extend(_cap(segs, cap, extra))
        return out

    def _en_cost(self, word: str) -> float:
        cfg = self.config
        known = self.english.cost(word)
        if any(c.isupper() for c in word):
            # Capital letters are not Bopomofo keys, so no Chinese competes with them; they only need to be cheaper than raw
            return cfg.en_upper_base if known is None else min(known, cfg.en_upper_base)
        if word in self.project_words or word in self.quiet_words:  # used in a project: treated as common even if rare in the word list (dll)
            return min(known if known is not None else 99.0, cfg.en_project_cost)
        if known is not None:
            return known
        oov = cfg.en_oov_base + cfg.en_oov_per_char * len(word)
        # Not in the frequency list but a real English word: in the dictionary (tokenizer), or two common words stuck together (overfit = over + fit)
        if self.speller.has_dict and word in self.speller.words:
            return min(oov, cfg.en_dict_cost)
        if len(word) >= 5:
            best = None
            for i in range(2, len(word) - 1):
                a, b = self.english.cost(word[:i]), self.english.cost(word[i:])
                if a is not None and b is not None and min(i, len(word) - i) >= 3:
                    c = a + b + cfg.en_compound
                    best = c if best is None else min(best, c)
            if best is not None:
                return min(oov, best)
        return oov

    def abbrev_edges(self, keys: str, cap: int | None = -1, extra: object | None = None) -> list[list[Segment]]:
        return self._cached(keys, "abbrev", extra, (cap,), lambda: self._compute_abbrev_edges(keys, cap, extra))

    def _compute_abbrev_edges(
        self, keys: str, cap: int | None = -1, extra: object | None = None
    ) -> list[list[Segment]]:
        """Abbreviated input: 2-6 consecutive Bopomofo symbol keys, each taken as the first symbol of one syllable; look up words. cap is the same as in word_edges."""
        from .dictionary import MAX_ABBREV_LEN

        out: list[list[Segment]] = [[] for _ in range(len(keys))]
        if not self.config.abbrev:
            return out
        d = self.dict
        if cap == -1:
            cap = self.config.max_words_per_span
        penalty = self.config.abbrev_penalty
        n = len(keys)
        for i in range(n):
            symbols = []
            for j in range(i, min(n, i + MAX_ABBREV_LEN)):
                sym = KEY_TO_SYMBOL.get(keys[j])
                if sym is None:
                    break
                symbols.append(sym)
                if len(symbols) < 2:
                    continue
                segs = [
                    Segment(i, j + 1, word, "abbrev", bases, d.cost(freq) + penalty * len(bases))
                    for word, bases, freq in d.by_initials.get(tuple(symbols), ())
                ]
                out[i].extend(_cap(segs, cap, extra))
        return out

    def english_edges(self, keys: str) -> list[list[Segment]]:
        return self._cached(keys, "en", None, (), lambda: self._compute_english_edges(keys))

    def _compute_english_edges(self, keys: str) -> list[list[Segment]]:
        """English edge: a whole run of consecutive letters (not preceded by a letter), plus the first part that can connect to Chinese.

        When English is directly followed by Chinese without a space (YT上 = YTg;4), the letters stick together, so splitting inside the run is allowed:
        - uppercase to lowercase, first part all uppercase (YT｜g): almost certain, very small penalty
        - first part is a known English word (YouTube｜g): medium penalty
        - first part contains uppercase but is not in the word list (Gsync｜u): larger penalty
        A first part that is all lowercase and not in the word list is not split (it would be confused with Chinese with tones omitted). Whether the second part can become Chinese is decided by the lattice.
        """
        cfg = self.config
        out: list[list[Segment]] = [[] for _ in range(len(keys))]
        n = len(keys)
        i = 0
        while i < n:
            if not _is_letter(keys[i]):
                i += 1
                continue
            j = i
            while j < n and _is_letter(keys[j]):
                j += 1
            word = keys[i:j]
            out[i].append(Segment(i, j, word, "en", (), self._en_cost(word) + cfg.en_penalty))
            for k in range(i + 1, j):
                prefix = keys[i:k]
                if keys[k - 1].isupper() and keys[k].islower() and prefix.isupper():
                    split = cfg.en_split_case
                elif prefix in self.english:
                    split = cfg.en_split_known
                elif any(c.isupper() for c in prefix):
                    split = cfg.en_split_upper_oov
                else:
                    continue
                out[i].append(Segment(i, k, prefix, "en", (), self._en_cost(prefix) + cfg.en_penalty + split))
            # Hyphenated compounds (Software-defined, top-down): - is the ㄦ key, but between two letter runs it is usually English
            cost = self._en_cost(word)
            end = j
            while end + 1 < n and keys[end] == "-" and _is_letter(keys[end + 1]):
                k = end + 1
                while k < n and _is_letter(keys[k]):
                    k += 1
                cost += self._en_cost(keys[end + 1 : k]) + cfg.en_hyphen_cost
                end = k
                out[i].append(Segment(i, end, keys[i:end], "en", (), cost + cfg.en_penalty))
            # Contractions (don't, it's): ' is 「、」 in Chinese, but between an English letter and the second half of a contraction it is an apostrophe
            if cfg.smart_punct and j + 1 < n and keys[j] == "'" and _is_letter(keys[j + 1]):
                k = j + 1
                while k < n and _is_letter(keys[k]):
                    k += 1
                tail = keys[j + 1 : k]
                if tail.lower() in CONTRACTIONS:
                    c = self._en_cost(word) + cfg.en_apostrophe_cost
                    out[i].append(Segment(i, k, keys[i:k], "en", (), c + cfg.en_penalty))
            i = j
        # A code snippet directly followed by English letters (origin/mainTZ): the end of the snippet is also the start of an English word
        seen: set[int] = set()
        for edges in self.code_edges(keys):
            for seg in edges:
                e = seg.end
                if e in seen or e >= n or not _is_letter(keys[e]) or not _is_letter(keys[e - 1]):
                    continue
                seen.add(e)
                j = e
                while j < n and _is_letter(keys[j]):
                    j += 1
                word = keys[e:j]
                out[e].append(Segment(e, j, word, "en", (), self._en_cost(word) + cfg.en_penalty))
        return out

    def code_edges(self, keys: str) -> list[list[Segment]]:
        return self._cached(keys, "code", None, (), lambda: self._compute_code_edges(keys))

    def _compute_code_edges(self, keys: str) -> list[list[Segment]]:
        """Code-snippet edge: strongly evidenced paths, URLs, identifiers, etc. (code.code_spans), output as-is."""
        out: list[list[Segment]] = [[] for _ in range(len(keys))]
        if self.config.numbers:
            for i in range(len(keys)):
                out[i] += [Segment(i, end, keys[i:end], "code", (), cost) for end, cost in self.numbers.spans(keys, i)]
        if not self.config.code:
            return out
        for i in range(len(keys)):
            for end, cost, glued, tail in code_spans(keys, i, self.english.__contains__):
                cost += self.config.code_split if glued else 0.0
                if tail and (len(tail) < 3 or tail not in self.english):  # the ending is not an English word: it may have swallowed the Bopomofo that follows
                    cost += self.config.code_unknown_tail
                out[i].append(Segment(i, end, keys[i:end], "code", (), cost))
        return out

    def _english_after(self, keys: str, pos: int) -> bool:
        """Whether the run of consecutive English letters starting at pos is an English word (has a capital letter or is a known word, and is not followed by a tone key)."""
        j = pos
        while j < len(keys) and keys[j].isascii() and keys[j].isalpha():
            j += 1
        word = keys[pos:j]
        if not word:
            return False
        if any(c.isupper() for c in word):
            return True
        if j < len(keys) and keys[j] in KEY_TO_TONE and keys[j] != " ":
            return False
        return len(word) >= 2 and self._en_cost(word) < self.config.en_oov_base

    def _english_before(self, keys: str, pos: int) -> bool:
        """Whether the run of consecutive English letters ending before pos is one English word."""
        i = pos
        while i > 0 and keys[i - 1].isascii() and keys[i - 1].isalpha():
            i -= 1
        word = keys[i:pos]
        return len(word) >= 2 and self._en_cost(word.lower()) < self.config.en_oov_base

    def own_edges(self, keys: str, scorer: Scorer | None) -> list[list[Segment]]:
        """Strings the user has kept as typed (UserModel.typed_runs: uni/bi), wherever the keys spell them: an edge priced as an
        English word not in the list (the prior), which the user's counts then make cheap (UserModel._gain), as their words."""
        out: list[list[Segment]] = [[] for _ in range(len(keys))]
        runs = getattr(scorer, "typed_runs", None)
        cfg = self.config
        low = keys.lower() if self.triggers else keys
        for w in self.triggers:
            if not w.isalpha():  # (letters are English edges already)
                i = low.find(w)
                while i >= 0:
                    typed = keys[i : i + len(w)]
                    out[i].append(Segment(i, i + len(w), typed, "en", (), self._en_cost(w) + cfg.en_penalty))
                    i = low.find(w, i + 1)
        if runs is None:
            return out
        for w in runs():
            i = keys.find(w)
            while i >= 0:
                out[i].append(Segment(i, i + len(w), w, "en", (), self._en_cost(w) + cfg.en_penalty))
                i = keys.find(w, i + 1)
        return out

    def _extra_edges(self, keys: str, pos: int) -> list[Segment]:
        ch = keys[pos]
        if ch in FULL_PUNCT:  # full-width or half-width, decided by the preceding text (_smart_punct)
            full = Segment(pos, pos + 1, FULL_PUNCT[ch], "raw", (), self.config.literal_cost)
            if not self.config.smart_punct:
                return [full]
            return [full, Segment(pos, pos + 1, ch, "raw", (), self._half_punct_cost(keys, pos))]
        cost = self.config.literal_cost if ord(ch) > 127 else self.config.raw_cost
        extra = [Segment(pos, pos + 1, ch, "raw", (), cost)]
        if ch in ASCII_FULL and self.config.smart_punct:
            extra.append(Segment(pos, pos + 1, ASCII_FULL[ch], "raw", (), self.config.raw_cost))
        if ch in ASCII_PUNCT and self.config.smart_punct:
            extra += self._run_edges(keys, pos)
        if keys[pos] == " ":
            cost = self.config.space_cost
            if (
                pos > 0 and keys[pos - 1] in KEY_TO_SYMBOL
                and not self._english_before(keys, pos) and not self._english_after(keys, pos + 1)
            ):
                # Directly after a Bopomofo syllable with no tone: more likely tone 1 (ㄓ␣ is 「知」).
                # If an English word comes before it (ok␣), or after it (tones omitted, "在␣Notion"), it is a separator, as usual
                cost += self.config.space_after_toneless
            extra.append(Segment(pos, pos + 1, " ", "space", (), cost))
        return extra

    def _run_edges(self, keys: str, pos: int) -> list[Segment]:
        """Punctuation keys typed in a row, as typed. These keys are Bopomofo too (ㄡ ㄥ ㄝ ㄤ ㄦ), so Chinese goes first when the first one
        can end the syllable before it (走.. is ㄗㄡˇ or ㄗㄡ + ..): then only the rest of the run is punctuation."""
        cfg = self.config
        start = pos
        while start > 0 and keys[start - 1] in ASCII_PUNCT:
            start -= 1
        run = next((m for m in PUNCT_RUN.finditer(keys, start) if m.start() <= pos < m.end()), None)
        if run is None or pos > run.start() + 1:
            return []
        end, same = run.end(), run.group(1) is not None
        used = self._ends_syllable(keys, run.start(), run.start() + 1)
        if pos == run.start():
            if used and not (keys[max(0, pos - 3) : pos].isalpha() and pos >= 3 and self._english_before(keys, pos)):  # main..dev
                return []
        elif not used or not same or end - pos < 2:
            return []
        after = keys[end] if end < len(keys) else ""
        if after and after in KEY_TO_TONE and after != " ":  # a tone: the last key is Bopomofo
            return []
        cost = cfg.run_cost
        text = keys[pos:end]
        if (not same or text[0] == "-") and after not in ("", " ") and not self._english_after(keys, end):
            cost += cfg.run_before_zh
        out = [Segment(pos, end, text, "raw", (), cost)]
        if text in FULL_RUN:
            out.append(Segment(pos, end, FULL_RUN[text], "raw", (), cost + cfg.run_full_extra))
        return out

    def span_candidates(
        self,
        keys: str,
        start: int,
        end: int | None = None,
        scorer: Scorer | None = None,
        prev: str | None = None,
        before: str = "",
    ) -> list[Segment]:
        """Candidate list: candidates starting at start. If end is given, only those that exactly cover [start, end) are listed.

        Sorted first by length (longest first), then by cost (including the user model's adjustments), lowest first.
        before: the text before the composition, as in convert: the rest of a word begun there comes first (joined).
        """
        syl = self.syllable_edges(keys)
        segs = list(self._words_from(keys, syl, start, None, scorer))
        if before and start == 0:
            segs += self.joined(keys, before, scorer, prev).values()
        segs += [s for s in self.english_edges(keys)[start]]
        segs += self.abbrev_edges(keys, cap=None, extra=scorer)[start]
        segs += self.code_edges(keys)[start]
        segs += self.own_edges(keys, scorer)[start]
        segs += self._extra_edges(keys, start)
        if end is not None:
            segs = [s for s in segs if s.end == end]

        def score(s: Segment) -> float:
            return (
                s.cost + (scorer.adjust(prev, s) if scorer else 0.0) + (self.lm.adjust(prev, s) if self.lm else 0.0)
            )

        seen: set[tuple[int, str]] = set()
        out = []
        for s in sorted(segs, key=lambda s: (-s.end, score(s))):
            if (s.end, s.text) not in seen:
                seen.add((s.end, s.text))
                out.append(s)
        return out

    def true_reading(self, seg: Segment) -> tuple[str, ...]:
        """The correct reading (with tone) of a corrected segment in the dictionary; returns seg.reading if it is not found."""
        bases = tuple(r.rstrip("ˊˇˋ˙") for r in seg.reading)
        for entry in self.dict.by_bases.get(bases, []):
            if entry.word == seg.text:
                return tuple(format_syllable(b, t or None) for b, t in zip(bases, entry.tones))
        return seg.reading

    def single_typo_candidates(self, keys: str, start: int, end: int, limit: int = 2) -> list[Segment]:
        """Correction candidates for single characters (only for the candidate list, not for decoding): the typed result is a legal syllable but may be a typo (ㄨˇ 「五」 -> ㄨㄛˇ 「我」),
        or a tone typo (during decoding a single character only allows the neutral tone). Single-character corrections of these two kinds are too easily wrong, so they are only offered in the candidate list for the user to pick.
        reading is the corrected reading (with the correct tone)."""
        if not self.config.typo:
            return []
        d = self.dict
        scale = self.typo_scale
        tone_cost = (self.typos.config.tone + self.config.typo_valid_extra) * scale
        out: dict[str, Segment] = {}
        for edge in self.syllable_edges(keys)[start]:
            e_end, base, tone, ecost, desc, is_valid = edge
            if e_end != end:
                continue
            if desc is not None:
                if not is_valid:
                    continue  # typed result is not a legal syllable: decoding already corrects this
                cost0 = (ecost + self.config.typo_valid_extra) * scale
            else:
                cost0 = ecost
            for entry in d.by_bases.get((base,), [])[:12]:
                et = entry.tones[0]
                wrong_tone = tone is not None and et and tone != et
                if desc is None and not wrong_tone:
                    continue  # typed correctly: the ordinary candidates already have it
                if wrong_tone and "tone" in self.typos.config.off:
                    continue
                if desc is not None and wrong_tone:
                    continue  # only one kind of error is corrected per syllable
                typo = (desc,) if desc is not None else (("tone", str(et), str(tone)),)
                cost = d.cost(entry.freq) + cost0 + (tone_cost if wrong_tone else 0.0)
                if tone is None:
                    cost += self.config.toneless_penalty
                old = out.get(entry.word)
                if old is None or cost < old.cost:
                    out[entry.word] = Segment(start, end, entry.word, "zh", (format_syllable(base, et or tone),),
                                              cost, typo, cost0)
        return sorted(out.values(), key=lambda s: s.cost)[:limit]

    NEAR_EDIT_COST = 4.0  # added to a word's cost for the one edit (only orders these after each other; they always go after the usual candidates)

    def near_candidates(self, keys: str, start: int, end: int, limit: int = 18) -> list[Segment]:
        """Wide correction for the candidate list only (not for decoding): dictionary words covering exactly [start, end) whose syllables
        are all as typed except one, which differs by one Bopomofo symbol (dropped, extra, another one, two swapped) or only by its
        tone. Decoding keeps a few likely corrections per typed syllable, so a dropped symbol that leaves another legal syllable
        (面 ㄇㄧㄢˋ typed as ㄇㄧˋ) is often missing from the list: here every word one edit away is found, cheaply, because all the
        other syllables must match. Sorted by word frequency."""
        if not self.config.typo:
            return []
        d = self.dict
        # typed syllables: every span a syllable edge (as typed or corrected) cuts, read as the symbols actually typed
        spans: dict[int, set[int]] = defaultdict(set)
        syl = self.syllable_edges(keys)
        for i in range(start, end):
            for edge in syl[i]:
                if edge[0] <= end:
                    spans[i].add(edge[0])
            # also a run of symbols ended by a tone key, even when no legal syllable or known correction reads it (ㄌˇ for ㄌㄩˇ)
            for j in range(i, min(end, i + MAX_SYLLABLE_SYMBOLS + 1)):
                if keys[j] in KEY_TO_TONE and j > i:
                    spans[i].add(j + 1)
                    break
                if keys[j] not in KEY_TO_SYMBOL:
                    break
        out: dict[str, Segment] = {}

        def typed_at(a: int, b: int) -> tuple[str, int | None] | None:
            body, tone = keys[a:b], None
            if body and body[-1] in KEY_TO_TONE and (len(body) > 1 or body != " "):
                body, tone = body[:-1], KEY_TO_TONE[body[-1]]
            syms = [KEY_TO_SYMBOL.get(c) for c in body]
            if not syms or None in syms:
                return None
            return "".join(syms), tone

        def walk(pos: int, path: list[tuple[str, int | None]]) -> None:
            if pos == end:
                if len(path) >= 2:  # single characters: single_typo_candidates
                    self._near_words(path, start, end, out)
                return
            if len(path) >= max(d.max_word_len, 1):
                return
            for b in sorted(spans.get(pos, ())):
                t = typed_at(pos, b)
                if t is not None:
                    walk(b, path + [t])

        walk(start, [])
        return sorted(out.values(), key=lambda s: s.cost)[:limit]

    def _near_bases(self, typed: str) -> list[str]:
        """Legal syllables one Bopomofo symbol away from what was typed (cached)."""
        cache = self.__dict__.setdefault("_near_cache", {})
        if typed not in cache:
            cache[typed] = [b for b in self.dict.syllables if b != typed and _one_edit(typed, b)]
        return cache[typed]

    def _near_words(self, path: list[tuple[str, int | None]], start: int, end: int, out: dict[str, Segment]) -> None:
        d = self.dict
        bases = [b for b, _ in path]
        tones = [t for _, t in path]
        options: list[tuple[int | None, tuple[str, ...]]] = []
        if all(b in d.syllables for b in bases):
            options.append((None, tuple(bases)))  # all as typed: only the tone may differ
        for i, b in enumerate(bases):
            if any(x not in d.syllables for j, x in enumerate(bases) if j != i):
                continue
            for nb in self._near_bases(b):
                options.append((i, tuple(bases[:i]) + (nb,) + tuple(bases[i + 1 :])))
        for edited, key in options:
            for entry in d.by_bases.get(key, ()):
                wrong = [j for j, (t, et) in enumerate(zip(tones, entry.tones)) if t is not None and et and t != et]
                if edited is None:
                    if len(wrong) != 1:
                        continue  # nothing differs (the usual candidates have it) or more than one edit
                elif wrong and wrong != [edited]:
                    continue  # the edited syllable may also have its tone wrong; the others must match
                cost = d.cost(entry.freq) + self.NEAR_EDIT_COST + self.config.toneless_penalty * sum(t is None for t in tones)
                old = out.get(entry.word)
                if old is None or cost < old.cost:
                    reading = tuple(format_syllable(b, et or t) for b, t, et in zip(key, tones, entry.tones))
                    out[entry.word] = Segment(start, end, entry.word, "zh", reading, cost, (("near", "", ""),), self.NEAR_EDIT_COST)

    # ---- Decoding ----

    def _half_punct_cost(self, keys: str, pos: int) -> float:
        """[ ] ' as-is (half-width) cost. When the text between this ' and the next ' is English letters or code ('foo', 'src/a.py'), it is a quote mark.
        The ' at the start is usually preceded by a space or Chinese, so that cannot be told; look at what follows instead."""
        cfg = self.config
        if keys[pos] == "'":
            q = keys.find("'", pos + 1)
            inner = keys[pos + 1 : q] if q > pos + 1 else ""
            if inner and inner.isascii() and " " not in inner and (
                any(c.isupper() or c in "_./()" for c in inner)
                or (inner.isalpha() and self._en_cost(inner) < cfg.en_oov_base)
            ):
                return cfg.literal_cost - 0.5
        return cfg.punct_half_cost

    def _smart_punct(self, keys: str, prev: Segment | None, seg: Segment, text: str) -> float:
        """Smart punctuation cost adjustment: text is the output of this path so far, prev is the previous segment.
        - brackets follow the unmatched opening bracket: [ pairs with ], 「 pairs with 」; a mismatch is expensive
        - [ ] directly after English or code (arr[, list[str]): half-width; a half-width [ followed by digits is as-is (arr[0])
        - ' with an unmatched half-width quote before it ('foo'): closing quote; otherwise 「、」 (a.py, b.py)
        - , . ; / - (also Bopomofo keys) directly after English or code, followed by a space or the end: half-width punctuation (hello, world)"""
        cfg = self.config
        t = seg.text
        if t.isdigit():
            return cfg.literal_cost - cfg.raw_cost if _open_bracket(text) == "[" else 0.0
        if t in _CLOSE_OPEN:
            opener = _open_bracket(text)
            if opener is not None:
                if opener != _CLOSE_OPEN[t]:
                    return cfg.punct_pair_cost
                return -cfg.punct_half_bonus if t == "]" else 0.0
        if t == "'":
            return -cfg.punct_half_bonus if _glued_ascii(prev) and _open_quote(text) else 0.0
        if t in FULL_PUNCT:
            return -cfg.punct_half_bonus if _glued_ascii(prev) else 0.0
        if keys[seg.start] in ASCII_PUNCT and prev is not None and prev.kind in ("en", "code"):
            after = keys[seg.end] if seg.end < len(keys) else ""
            if after not in ("", " ", "\n", "\t"):
                return 0.0
            # A code snippet may have swallowed the initial of the next syllable (main2; = main ㄉㄤ), and a following space (tone 1) is also often Bopomofo:
            # only treated as punctuation at the end, and only when the preceding keys cannot form a syllable. English words (test.) are not restricted by this
            if prev.kind == "code" and (after or self._ends_syllable(keys, seg.start, seg.end)):
                return 0.0
            # Full-width costs a bit more than half-width: the default is half-width, but if the user often picks full-width (learned punctuation habits), it flips
            adj = cfg.literal_cost - cfg.raw_cost + (1.0 if t in _ASCII_FULL_TEXTS else 0.0)
            # A following space may also be tone 1 (. ␣ = ㄡ 歐): a smaller discount; leave it to the context
            return adj + (cfg.punct_space_cost if after else 0.0)
        return 0.0

    def _ends_syllable(self, keys: str, start: int, end: int) -> bool:
        """If the keys before it and keys[start:end] can form one syllable (main2; = main ㄉㄤ), then it is not punctuation."""
        syl = self.syllable_edges(keys)
        for p in range(max(0, start - 4), start):
            for e in syl[p]:
                if e[4] is None and e[5] and e[0] in (end, end + 1):
                    return True
        return False

    def _punct_bonus(self, prev: str | None, seg: Segment) -> float:
        finals = PUNCT_FINALS.get(seg.text)
        if finals is None or not prev or prev[-1] not in finals:
            return 0.0
        return self.config.punct_final_bonus

    def general_cost(self, word: str) -> float | None:
        """-log P of a dictionary word in general text."""
        freq = self.dict.word_freq.get(word)
        return None if freq is None else self.dict.cost(freq)

    def composed_cost(self, word: str, bases: tuple[str, ...]) -> float:
        """-log P of composing this text from dictionary words with these sounds: the cheapest way to cut it, the sum of the
        words' costs (Dictionary.cost). inf when it cannot be composed."""
        key = (word, bases)
        hit = self._composed.get(key)
        if hit is not None:
            return hit
        d, n = self.dict, len(word)
        best = [0.0] + [math.inf] * n
        for i in range(n):
            if best[i] == math.inf:
                continue
            for j in range(i + 1, n + 1):
                part = word[i:j]
                f = max((e.freq for e in d.by_bases.get(bases[i:j], ()) if e.word == part), default=None)
                if f is not None:
                    best[j] = min(best[j], best[i] + d.cost(f))
        if len(self._composed) > 10_000:
            self._composed.clear()
        self._composed[key] = best[n]
        return best[n]

    def candidates(self) -> dict[tuple[str, tuple[str, ...]], tuple[float, str]]:
        """Candidate words grown from everyday text (dictionary.load_candidates): (word, sounds) -> (-log P as a dictionary word of
        their frequency, first unit). Loaded once."""
        cached = getattr(self, "_candidates", None)
        if cached is None:
            from .dictionary import load_candidates

            cached = self._candidates = {k: (self.dict.cost(f), first) for k, (f, _, first) in load_candidates().items()}
        return cached

    def composed_freq(self, word: str, bases: tuple[str, ...]) -> float:
        """The prior of a word the dictionary lacks: as likely as composing it (composed_cost), as a frequency on the dictionary's
        scale. 0 when it cannot be composed. A word added with this frequency changes no conversion by itself: what the user does
        with it does. (Below the dictionary's smoothing it is still kept positive: the word exists, only as unlikely as its parts.)"""
        cost = self.composed_cost(word, bases)
        if cost == math.inf:
            return 0.0
        f = math.exp(self.dict.log_total - cost)
        return max(f - self.dict.smoothing, f / 2)

    def follow_ratio(self, prev: str, word: str) -> float:
        """log P(word | prev) / P(word) in general text (the language model; 0 without one or without data)."""
        return self.lm.log_ratio(prev, word) if self.lm is not None else 0.0

    def has_word(self, word: str, bases: tuple[str, ...]) -> bool:
        """The dictionary has this word with these sounds."""
        return any(e.word == word for e in self.dict.by_bases.get(bases, ()))

    def prior_cost(self, word: str, bases: tuple[str, ...]) -> float:
        """-log P of a text before the user: the dictionary's own word, else composing it."""
        f = max((e.freq for e in self.dict.by_bases.get(bases, ()) if e.word == word), default=None)
        return self.dict.cost(f) if f is not None else self.composed_cost(word, bases)

    def _join_gain(self, a: str, b: str, scorer: Scorer | None = None) -> float:
        """What a + b as one known word saves over a and b as words of their own (0: not all known)."""
        freq, d = self.dict.word_freq, self.dict
        f = freq.get(a + b)
        if f is None:
            f = next((e.freq for es in getattr(scorer, "words", {}).values() for e in es if e.word == a + b), None)
        if f is None or a not in freq or b not in freq:
            return 0.0
        return max(0.0, d.cost(freq[a]) + d.cost(freq[b]) - d.cost(f))

    def _rests(self, tail: str, scorer: Scorer | None) -> tuple[dict, set]:
        """The words begun by the end of tail (1 to MAX_BEGUN characters): the sounds of the rest -> [(rest, its tones, how many
        characters are there, -log P of the word)], and the beginnings of those sounds. Kept for the last tail: it is the same at
        every key."""
        key = (tail, id(scorer), getattr(scorer, "version", None))
        if self._rests_memo is not None and self._rests_memo[0] == key:
            return self._rests_memo[1]
        if self._by_first is None:
            self._by_first = defaultdict(list)
            for w in self.dict.readings:
                if len(w) > 1:
                    self._by_first[w[0]].append(w)
        best: dict[tuple, float] = {}
        mine = getattr(scorer, "words", None) or {}
        for k in range(1, min(MAX_BEGUN, len(tail)) + 1):
            a = tail[-k:]
            found = [(w, *r) for w in self._by_first.get(a[0], ()) if len(w) > k and w.startswith(a) for r in self.dict.readings[w]]
            found += [(e.word, b, e.tones, e.freq) for b, es in mine.items() if len(b) > k for e in es if e.word.startswith(a)]
            for w, bases, tones, f in found:
                rest = (bases[k:], w[k:], tuple(tones[k:]), k)
                best[rest] = min(best.get(rest, math.inf), self.dict.cost(f))
        rests: dict[tuple, list] = defaultdict(list)
        starts: set = set()
        for (bases, text, tones, k), cost in best.items():
            rests[bases].append((text, tones, k, cost))
            starts.update(bases[:n] for n in range(1, len(bases) + 1))
        self._rests_memo = (key, (rests, starts))
        return rests, starts

    def _adjusted(self, prev: str | None, seg: Segment, scorer: Scorer | None) -> float:
        """What decoding adds to a segment after prev: the user's counts and the bigram."""
        return (scorer.adjust(prev, seg) if scorer is not None else 0.0) + (self.lm.adjust(prev, seg) if self.lm is not None else 0.0)

    def _decode_fixed(self, text: str, scorer: Scorer | None) -> list[dict[str | None, float]]:
        """The characters in the document, as decoding sees them (the dictionary's words, the user's counts, the bigram), only that
        the text is given: at each position, the last word -> the lowest cost up to there."""
        freq, d = self.dict.word_freq, self.dict
        at: list[dict[str | None, float]] = [{None: 0.0}] + [{} for _ in text]
        for i in range(len(text)):
            for j in range(i + 1, min(len(text), i + d.max_word_len) + 1):
                w = text[i:j]
                f = freq.get(w, 0 if j == i + 1 else None)
                if f is None:
                    continue
                seg = Segment(i, j, w, "zh", (), d.cost(f))
                cost = min(c + self._adjusted(p, seg, scorer) for p, c in at[i].items()) + seg.cost
                at[j][w] = min(at[j].get(w, math.inf), cost)
        return at

    def joined(self, keys: str, before: str, scorer: Scorer | None = None, prev: str | None = None) -> dict[tuple[int, str], Segment]:
        """Words typed in two parts: the end of before is in the document, the keys spell the rest (有 + 事, 迫不 + 及待). What the
        document has is fixed text decoded together with the keys: (end, rest) -> the segment, at what the whole word costs more
        than the document's own best reading, so typed in two parts a word costs what it costs typed at once."""
        m = _HAN_END.search(before[-FIXED:])
        out: dict[tuple[int, str], Segment] = {}
        if m is None:
            return out
        rests, starts = self._rests(m.group()[-MAX_BEGUN:], scorer)
        if not rests:
            return out
        gone = getattr(scorer, "dissolved", ())  # candidates that went for this user: not words
        syl, cfg = self.syllable_edges(keys), self.config
        at: list[dict[str | None, float]] | None = None
        stack: list[tuple[int, tuple]] = [(0, ())]
        while stack:
            pos, path = stack.pop()
            for edge in syl[pos] if pos < len(keys) else ():
                if edge[4] is not None:
                    continue
                new = (*path, edge)
                bases = tuple(e[1] for e in new)
                if bases not in starts:
                    continue
                stack.append((edge[0], new))
                for rest, tones, k, cost in rests.get(bases, ()):
                    if any(e[2] is not None and t and e[2] != t for e, t in zip(new, tones)):
                        continue
                    text = m.group()
                    if text[-k:] + rest in gone:
                        continue
                    if at is None:
                        at = self._decode_fixed(text, scorer)
                    word = Segment(0, edge[0], text[-k:] + rest, "zh", (), cost)
                    cost += min(c + self._adjusted(p, word, scorer) for p, c in at[-1 - k].items()) - min(at[-1].values())
                    cost += sum(e[3] + cfg.toneless_penalty * (e[2] is None) for e in new)
                    seg = Segment(0, edge[0], rest, "zh", tuple(format_syllable(e[1], e[2]) for e in new), 0.0)
                    seg = replace(seg, cost=cost - self._adjusted(prev, seg, scorer))  # (decoding adds it: the rest is no word after prev)
                    old = out.get((edge[0], rest))
                    if old is None or seg.cost < old.cost:
                        out[edge[0], rest] = seg
        return out

    def _join_neighbours(self, outs: list, keys: str, before: str, after: str, scorer: Scorer | None, prev: str | None = None,
                         free: bool = True) -> None:
        """Words typed in two parts. With the text before: joined(). free: the first segment is not fixed, so rests the lattice left
        out (too many homophones more common than 樂 in 音樂, or no word of their own: 及待) are added. With the text after: the last
        segment costs join_weight of what one word saves over two. Measured: docs/learning.md, 「接上前後文」."""
        if not before and not after:
            return
        size = len(outs)
        found = self.joined(keys, before, scorer, prev) if before and outs[0] is not None else {}
        if found:
            rivals = {end for end, _ in found} if prev else ()
            have, new = set(), []
            for s in outs[0]:
                whole = found.get((s.end, s.text)) if s.kind == "zh" else None
                if whole is not None:
                    have.add((s.end, s.text))
                    if whole.cost < s.cost:
                        s = replace(s, cost=whole.cost, typo=(), typo_cost=0.0)
                elif s.kind == "zh" and s.end in rivals:
                    s = replace(s, cost=s.cost + self._unlikely_after(prev, s.text))
                new.append(s)
            if free:
                new += [s for k, s in found.items() if k not in have and (s.end == size or outs[s.end] is not None)]
            outs[0] = new
        parts = [after[:k] for k in range(1, min(3, len(after)) + 1)]
        parts = [p for p in parts if _HAN_ONLY.match(p)]
        memo: dict[str, float] = {}
        for pos in range(size) if parts else ():
            for i, s in enumerate(outs[pos] or ()):
                if s.kind != "zh" or s.end != size:
                    continue
                if s.text not in memo:
                    memo[s.text] = max(self._join_gain(s.text, p, scorer) for p in parts)
                if memo[s.text]:
                    if not isinstance(outs[pos], list):
                        outs[pos] = list(outs[pos])
                    outs[pos][i] = replace(s, cost=s.cost - self.config.join_weight * memo[s.text])
        self._join_english(outs, before, after)

    def _unlikely_after(self, prev: str, word: str) -> float:
        """What a first segment that forms no word with the text before costs more, when another reading of its keys does (有 + 是
        against 有事): how much rarer it is after prev than in general. Without such a rival rare pairs cost nothing (LMConfig.floor)."""
        lm = self.lm
        if lm is None:
            return 0.0
        return -lm.config.weight * lm.log_ratio(prev, word, self.config.join_rival_floor, 0.0)

    def _join_english(self, outs: list, before: str, after: str) -> None:
        """An English word typed in parts (#12): the letters right before the composition (appl) plus an English segment at its start
        (e), or the segment at its end plus the letters right after it, form a known word (apple) -> the segment costs
        en_join_weight of what one word saves over the parts, so a single letter typed into a word stays English. When the
        joined letters are not a word nothing changes (Chinese typed right after English: like + ㄆ…)."""
        m, n = _LETTERS_END.search(before), _LETTERS_START.match(after)
        left, right = (m.group() if m else ""), (n.group() if n else "")
        if not left and not right:
            return
        size = len(outs)
        for pos in range(size):
            for i, s in enumerate(outs[pos] or ()):
                if s.kind != "en":
                    continue
                a = left if s.start == 0 else ""
                b = right if s.end == size else ""
                if not a and not b:
                    continue
                gain = self._en_join_gain(a, s.text, b)
                if gain:
                    if not isinstance(outs[pos], list):
                        outs[pos] = list(outs[pos])
                    outs[pos][i] = replace(s, cost=s.cost - self.config.en_join_weight * gain)

    def _en_join_gain(self, a: str, text: str, b: str) -> float:
        """What a + text + b as one known word saves over its parts (each part priced as a word of its own, unknown ones as such)."""
        word = a + text + b
        if not (word.lower() in self.english or word in self.project_words or word in self.quiet_words):
            return 0.0
        parts = sum(self._en_cost(p) for p in (a, text, b) if p)
        return max(0.0, parts - self._en_cost(word))

    def convert(
        self,
        keys: str,
        n: int = 5,
        constraints: list[Constraint] | tuple[Constraint, ...] = (),
        scorer: Scorer | None = None,
        prev: str | None = None,
        context: str | None = None,
        before: str = "",
        after: str = "",
        avoid: tuple[tuple[int, str], ...] = (),
    ) -> list[Candidate]:
        """Return at most n whole-sentence candidates (lowest cost first, no duplicate text).
        constraints: confirmed segments; scorer: user-model and other adjustments; prev: the last word before the composition area (context).
        context: text already committed before the composition area; when there is a reranking model, it reranks the top candidates using this.
        before / after: the characters directly next to the composition area in the document: a first (last) segment that forms a word with them gets cheaper (改 + ㄨㄢˊ).
        avoid: (keystroke position, text[, share of avoid_cost]): results with this text there get more expensive (it was just deleted
        and is typed again).
        Only whole words count: after 汽 was deleted, 汽車 is fine.
        """
        if not keys:
            return [Candidate("", 0.0, [])]
        edges = self.word_edges(keys, extra=scorer)
        en_edges = self.english_edges(keys)
        ab_edges = self.abbrev_edges(keys, extra=scorer)
        code_edges = self.code_edges(keys)
        own_edges = self.own_edges(keys, scorer)
        beam = max(self.config.beam, n)
        size = len(keys)

        # Constraints: a start can only take the specified edge; positions inside a constraint cannot be nodes.
        # A range constraint (whole=False) only requires both ends to be segment boundaries; how it is cut inside is decided by the lattice
        forced: dict[int, Constraint] = {}
        blocked: set[int] = set()
        cuts: set[int] = set()
        for c in constraints:
            if not c.whole:
                cuts.update((c.start, c.end))
                continue
            forced[c.start] = c
            blocked.update(range(c.start + 1, c.end))
        constraints = [c for c in constraints if c.whole]
        uncapped: dict[int, list[Segment]] = {}
        if forced:
            syl = self.syllable_edges(keys)
            for c in forced.values():
                # A user-specified word may be cut by the homophone cap; no cap is applied here
                uncapped[c.start] = self._words_from(keys, syl, c.start, None, scorer)

        # hyps[pos]: text -> (cost, segment linked list)
        # The segments each position can take (None where blocked)
        outs: list[list[Segment] | None] = [None] * size
        for pos in range(size):
            if pos in blocked:
                continue
            if pos in forced:
                c = forced[pos]
                pool = (*uncapped[pos], *en_edges[pos], *ab_edges[pos], *code_edges[pos], *own_edges[pos], *self._extra_edges(keys, pos))
                out = [s for s in pool if s.end == c.end and (c.text is None or s.text == c.text)]
                if not out or (c.text is not None and all(s.kind != "zh" for s in out)):
                    # Single-character corrections (only shown in the candidate list): if picked, or the segment is changed to just its length
                    fixes = self.single_typo_candidates(keys, c.start, c.end, limit=50)
                    out += [s for s in fixes if c.text is None or s.text == c.text][: 1 if c.text is None else None]
                if not out and c.text is not None and pos == 0 and before:  # the rest of a word begun in the document (及待)
                    out = [s for k, s in self.joined(keys, before, scorer, prev).items() if k == (c.end, c.text)]
                if not out and c.text is not None:
                    kind = (
                        "sym" if c.text in self.symbols.all_symbols
                        else "zhuyin" if is_zhuyin_text(c.text)
                        else "raw" if PUNCT_RUN.fullmatch(c.text) else "en" if c.text.isascii() else "user"
                    )
                    out = [Segment(c.start, c.end, c.text, kind, (), 0.0)]
                if not out:  # no word at all for this span (should not happen): output the keys as typed so the whole sentence can still be converted
                    out = [Segment(c.start, c.end, keys[c.start : c.end], "raw", (), self.config.raw_cost)]
            else:
                out = [s for s in (*edges[pos], *en_edges[pos], *ab_edges[pos], *code_edges[pos], *own_edges[pos], *self._extra_edges(keys, pos))
                       if not any(c.start < s.end < c.end for c in constraints)
                       and not any(s.start < c.start < s.end for c in constraints)
                       and not any(s.start < p < s.end for p in cuts)]
            outs[pos] = out

        self._join_neighbours(outs, keys, before, after, scorer, prev, 0 not in forced and not cuts)
        less = avoid_shares(avoid)
        for pos in {p for p, _ in less if p < size}:  # already here, so that other results get into the beam
            if pos not in forced and outs[pos]:
                outs[pos] = [replace(s, cost=s.cost + self.config.avoid_cost * less[pos, s.text]) if (pos, s.text) in less else s for s in outs[pos]]  # type: ignore[union-attr]

        rr = self.reranker if context is not None else None
        k = max(n, rr.top_k) if rr is not None else max(n, 4) if avoid else n  # type: ignore[attr-defined]
        lm = self.lm
        smart = self.config.smart_punct
        if self.core is not None:
            core_lm = getattr(lm, "core", None)
            lm_args = (core_lm, lm.config.weight, lm.config.beta, lm.config.floor, lm.config.ceil) if core_lm else None
            found = _core.beam_search(
                outs, beam, k, prev, scorer.adjust if scorer is not None else None, lm_args,
                lm.adjust if lm is not None and core_lm is None else None,
                PUNCT_FINALS, self.config.punct_final_bonus, _SMART_TEXTS,
                (lambda head, seg, text: self._smart_punct(keys, head, seg, text)) if smart else None,
            )
            results = self._avoided([Candidate(text, cost, segs) for text, cost, segs in found], less)
            if rr is not None:
                results = self._reranked(context, results)
            return results[:n]

        hyps: list[dict[str, tuple[float, tuple | None]]] = [{} for _ in range(size + 1)]
        hyps[0][""] = (0.0, None)
        adjust_memo: dict[tuple, float] = {}
        for pos in range(size):
            out = outs[pos]
            if not hyps[pos] or out is None:
                continue
            current = sorted(hyps[pos].items(), key=lambda kv: kv[1][0])[:beam]
            for seg in out:
                target = hyps[seg.end]
                for text, (cost, chain) in current:
                    new_cost = cost + seg.cost
                    if scorer is not None or lm is not None or seg.text in PUNCT_FINALS:
                        p = chain[0].text if chain else prev
                        ak = (p, seg.text, seg.kind, seg.typo, seg.cost - seg.typo_cost, seg.typo_cost)  # see Seg.group in core/src/beam.rs
                        adj = adjust_memo.get(ak)
                        if adj is None:
                            adj = (scorer.adjust(p, seg) if scorer is not None else 0.0) + (
                                lm.adjust(p, seg) if lm is not None else 0.0
                            ) - self._punct_bonus(p, seg)
                            adjust_memo[ak] = adj
                        new_cost += adj
                    if smart and seg.kind == "raw" and seg.text in _SMART_TEXTS:
                        new_cost += self._smart_punct(keys, chain[0] if chain else None, seg, text)
                    new_text = text + seg.text
                    old = target.get(new_text)
                    if old is None or new_cost < old[0]:
                        target[new_text] = (new_cost, (seg, chain))

        final = sorted(hyps[size].items(), key=lambda kv: kv[1][0])[:k]
        results = []
        for text, (cost, chain) in final:
            segs: list[Segment] = []
            while chain is not None:
                segs.append(chain[0])
                chain = chain[1]
            segs.reverse()
            results.append(Candidate(text, cost, segs))
        results = self._avoided(results, less)
        if rr is not None:
            results = self._reranked(context, results)
        return results[:n]

    def _reranked(self, context: str, results: list[Candidate]) -> list[Candidate]:
        """Without the model the order is still usable, so a model that fails is turned off until the next start."""
        try:
            return self.reranker.rerank(context, results)  # type: ignore[union-attr]
        except Exception:
            log.exception("Reranking failed; it is off until the next start")
            self.reranker = None
            return results

    def _avoided(self, results: list[Candidate], avoid: dict[tuple[int, str], float]) -> list[Candidate]:
        """The same for text made of several segments (in one segment it already costs more)."""
        if not avoid:
            return results

        again = [(r, repeated_share(r.segments, avoid)) for r in results]
        out = [replace(r, cost=r.cost + self.config.avoid_cost * x) if x else r for r, x in again]
        return sorted(out, key=lambda r: r.cost)


def avoid_shares(avoid: tuple) -> dict[tuple[int, str], float]:
    """(position, text) -> its share of avoid_cost."""
    out: dict[tuple[int, str], float] = {}
    for a in avoid:
        out[a[0], a[1]] = max(out.get((a[0], a[1]), 0.0), a[2] if len(a) > 2 else 1.0)
    return out


def repeated_share(segs: list[Segment], avoid: dict[tuple[int, str], float]) -> float:
    """The share of avoid_cost for an avoided text made of several segments (0: none; in one segment it already costs more)."""
    if any((s.start, s.text) in avoid for s in segs):
        return 0.0
    for (start, text), share in avoid.items():
        at = next((i for i, s in enumerate(segs) if s.start == start), len(segs))
        made = ""
        for s in segs[at:]:
            made += s.text
            if made == text:
                return share
            if len(made) >= len(text):
                break
    return 0.0


def _cap(segs: list[Segment], cap: int | None, extra: object | None) -> list[Segment]:
    """Keep only the cheapest cap per span (segs are already sorted by cost); learned user words are always kept,
    otherwise learned words ranked lower would never reach decoding, and learning them would be pointless."""
    if cap is None or len(segs) <= cap:
        return segs
    knows = getattr(extra, "knows", None)
    if knows is None:
        return segs[:cap]
    return segs[:cap] + [s for s in segs[cap:] if knows(s.text)]


def _is_letter(ch: str) -> bool:
    return ch.isascii() and ch.isalpha()


_ASCII_FULL_TEXTS = frozenset(ASCII_FULL.values())
_SMART_TEXTS = (
    frozenset(FULL_PUNCT) | frozenset(_CLOSE_OPEN) | ASCII_PUNCT | _ASCII_FULL_TEXTS | frozenset("0123456789")
)


def _open_quote(text: str) -> bool:
    """Whether text has an unmatched half-width single quote (apostrophes inside contractions do not count: alphanumerics on both sides)."""
    open_ = False
    for i, ch in enumerate(text):
        if ch == "'":
            before = text[i - 1] if i > 0 else ""
            after = text[i + 1] if i + 1 < len(text) else ""
            if not (before.isascii() and before.isalnum() and after.isascii() and after.isalpha()):
                open_ = not open_
    return open_


def _open_bracket(text: str) -> str | None:
    """The last unmatched opening bracket in text ([ or 「)."""
    stack: list[str] = []
    for ch in text:
        if ch in "[「":
            stack.append(ch)
        elif ch in "]」" and stack:
            stack.pop()
    return stack[-1] if stack else None


def _glued_ascii(prev: Segment | None) -> bool:
    """The previous segment directly followed by alphanumerics or a common code ending (arr[, foo', list[str]])."""
    if prev is None or prev.kind == "space" or not prev.text:
        return False
    ch = prev.text[-1]
    return ch.isascii() and (ch.isalnum() or ch in "_)]'\"")
