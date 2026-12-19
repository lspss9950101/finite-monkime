"""User learning: layered (global -> program -> context) unigram / bigram / negative feedback, and user new words.

Counts are all stored at the finest layer: (program, context). The global and program layers are sums, so each observation is written only once.

**Which layer a habit belongs to** is decided by the data: compare the distribution of a word across programs with the distribution of the user's typing volume across programs.
If a word is concentrated in program B (far above B's share of typing volume) and there is enough evidence, it is treated as specific to B:
in other programs only a discounted part of B's counts is used. A distribution close to the typing volume -> a global habit, counted in every program.

Time decay uses the number of commits as the clock, with an adjustable half-life; decay is computed at query time (lazily), so no periodic scan is needed.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .completion import CompletionModel
from .online import OnlineWeights
from .dictionary import Entry
from .engine import Segment
from .spacing import SpacingPolicy, find_boundaries
from .topics import ACTIVE, MIN_TERMS, Topics

# segment kinds that are not learned
MAX_GROWN = 4  # characters: the longest word grown from two words of the dictionary (UserModel._grow; a computation cap)
FIRST_RIGHT = 0.836  # sentences right without a change (the forum's fit users, 2026-12-19)
RETYPE_PRIOR = (1.0, 4.0)  # (kept, changed): weak, the user's own take over soon; the cost it gives (3.0) is where typing a wrong
# word again is nearly as often right as with more (30%) and a right one least often changed (docs/typo.md)
DISSOLVED = 1000.0  # cost added to a candidate word of the dictionary that went for the user: out of the lattice (a large number)
MAX_PHRASE = 12  # characters, when one of the two is a grown word already: phrases grow on learned words (the engine's longest path)
_SKIP_KINDS = {"space", "raw", "code", "sym", "zhuyin"}  # code snippets and special symbols are not learned as words



def is_punct(seg: Segment) -> bool:
    """Full-width punctuation (single non-ASCII symbols output as-is). Punctuation that also has a half-width form (，。；「」、) is not included: those follow the punctuation habit (punct_form)."""
    return (
        seg.kind == "raw" and len(seg.text) == 1 and ord(seg.text) > 127 and not seg.text.isalnum()
        and seg.text not in _FULL_TO_KEY
    )


# Full-width / half-width punctuation habits (smart punctuation, engine.FULL_PUNCT): two forms of the same key
PUNCT_FORMS = {"[": "「", "]": "」", "'": "、", ",": "，", ".": "。", ";": "；", "...": "……", "--": "——"}
_FULL_TO_KEY = {v: k for k, v in PUNCT_FORMS.items()}
# The session layer's weights 1 / gamma_u and 1 / gamma_b: the values their posterior is kept over (a computation grid, every pair),
# and P(pair) before the user's evidence, row by uni weight (pretrained: scripts/fit_session_layer.py --prior)
SESSION_WEIGHTS = (0.0, 1e-5, 3e-5, 1e-4, 3e-4, 1e-3)
SESSION_BI_WEIGHTS = (0.0, 1e-3, 3e-3, 1e-2, 3e-2, 1e-1)
SESSION_PRIOR = (
    (0.002, 0.002, 0.002, 0.002, 0.002, 0.002),
    (0.002, 0.002, 0.002, 0.002, 0.002, 0.002),
    (0.002, 0.002, 0.002, 0.002, 0.002, 0.002),
    (0.002, 0.002, 0.440, 0.002, 0.002, 0.002),
    (0.002, 0.002, 0.416, 0.011, 0.002, 0.002),
    (0.051, 0.021, 0.002, 0.002, 0.002, 0.002),
)
def session_pairs() -> list[tuple[float, float]]:
    """(uni, bi) weights of the session layer, in the order of UserModel.session_ll."""
    return [(u, b) for u in SESSION_WEIGHTS for b in SESSION_BI_WEIGHTS]


SESSION_NBEST = 8  # computation cap: the sentence candidates the user's choice is compared with
SESSION_LIMIT = 64  # how many sessions' punctuation habits to remember (memory only)


def punct_form(seg: Segment) -> tuple[str, str] | None:
    """(key, "half" | "full"); None if this punctuation has no two forms."""
    if seg.kind != "raw":
        return None
    if seg.text in PUNCT_FORMS:
        return seg.text, "half"
    key = _FULL_TO_KEY.get(seg.text)
    return (key, "full") if key is not None else None


def punct_context(prev: str | None) -> str:
    """What precedes the punctuation: "en" (alphanumerics, code), "zh", "space", or "start"."""
    if not prev:
        return "start"
    ch = prev[-1]
    if ch.isspace():
        return "space"
    if ch.isascii() and (ch.isalnum() or ch in "_)]'\""):
        return "en"
    return "zh"


@dataclass(slots=True)
class LearnConfig:
    half_life: float = 3000.0  # in commits
    manual_weight: float = 3.0  # picked by the user themselves
    accept_weight: float = 0.3  # an automatic result accepted as-is
    reject_weight: float = 2.0  # an automatic result that was changed
    # The user's counts and the general frequencies are combined as a Dirichlet prior (see UserModel._gain): how many words of typing the general
    # frequencies are worth. Flat around the best: 5000-40000 and 10-300 differ by less than 0.5 points of sentence accuracy
    # Words grown from counts (UserModel._grow): the prior that two neighbouring words are one word the dictionary lacks, fitted on the
    # forum's other users (scripts/fit_grow_prior.py: 5115 of 153302 pairs); grow_words off: only uni / bi, nothing grows
    grow_prior: float = 0.0334
    # log prior odds of a pair that is a candidate word grown from everyday text (corpus_words.tsv). Just below 0: short of a word by
    # a hair, typing it once is enough, and once what was typed of it has faded it goes. Just above 0 (with the candidates in the
    # dictionary, dictionary.CORPUS_WORD_SCALE > 0): a word from the start, until the user's typing says otherwise
    candidate_prior: float = 1e-6
    grow_words: bool = True
    prior_words: float = 10000.0
    prior_after: float = 100.0  # the same for "this word after that word"; its prior is the user's own frequency of the word
    bi_scale: float = 2.0  # punctuation after a word: bonus = scale * log(1 + effective count)
    neg_bi_scale: float = 2.5  # rejected under the same preceding text
    neg_uni_scale: float = 0.8  # regardless of preceding text; weaker
    ctx_weight: float = 1.0  # how many more times the counts in the same context (window title) count
    spec_evidence: float = 5.0  # amount of evidence needed to decide a program-specific habit (larger = more conservative)
    prune_every: int = 500  # clear what has not been used for a long time every this many commits
    # Cleared when the effective count falls below this, where it no longer changes any ranking. With the half-life above: something accepted
    # once (0.3) after about 7800 commits without it, something picked once (3.0) after about 17700
    prune_below: float = 0.05
    # Spacing habit at Chinese-English boundaries (see spacing.py)
    spacing_auto_evidence: float = 5.0  # how many free boundaries must be observed before a space is auto-inserted
    spacing_auto_ratio: float = 0.85  # auto-insert only when the share of free boundaries typed with a space exceeds this
    # Typo habits: an accepted correction lowers its penalty (it can offset up to the same cost as typing it correctly)
    typo_pattern_scale: float = 1.0  # error pattern (e.g. ㄣ->ㄥ), shared by all words
    typo_word_scale: float = 2.5  # one particular typing error of a particular word
    typo_neg_scale: float = 2.5  # a correction that was rejected
    typo_retype_weight: float = 1.0  # typo -> backspace -> correct (a real typo; no need for the correction to guess right first)
    # Punctuation full / half width: bonus = scale * (log(1 + this form) - log(1 + the other form)); the session's counts are multiplied again
    punct_scale: float = 2.0
    punct_session_weight: float = 2.0
    term_prior: float = 0.01  # where a project is relevant, this share of the words is expected to come from its terms (topics.py)
    # The session layer (a hierarchical Dirichlet over the user's): in a typing session P(w) = (n_s(w) + gamma_u P_user(w)) / (N_s + gamma_u)
    # and P(b | a) = (n_s(a, b) + gamma_b P_user(b | a)) / (n_s(a) + gamma_b), n_s what was typed in this session (counted in the user's
    # tables too, at once). gamma: how many tokens the user's own distribution weighs against the session's. Its weight 1 / gamma_u is
    # learned per user (SESSION_WEIGHTS, UserModel._observe_session): how much a word typed in this session says depends on what the
    # user writes (a long document: much; short posts on changing topics: little). session_gamma_uni > 0 fixes it instead (experiments)
    session_layer: bool = True
    session_gamma_uni: float = 0.0

    @classmethod
    def from_saved(cls, data: dict) -> LearnConfig:
        """Settings saved by another version: what is not known here is ignored."""
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


Scope = tuple[str, str]  # (program, context)

# Attribute names of all Decayed count tables in UserModel (for saving)
TABLE_NAMES = (
    "uni", "bi", "tri", "neg_uni", "neg_bi", "volume", "spacing", "typo_pat", "typo_word", "neg_typo_word", "punct",
)


class Decayed:
    """A count table that decays with the clock: key -> {scope -> (value, last-update clock)}."""

    def __init__(self) -> None:
        self.data: dict[object, dict[Scope, list[float]]] = defaultdict(dict)
        self.dirty: set[object] = set()  # keys changed since the last save (store.py writes only these)
        self._after: dict[tuple, set] | None = None  # for tuple keys: everything but the last part -> keys (built on first use; may keep deleted keys)

    def add(self, key: object, scope: Scope, amount: float, clock: float, decay: float) -> None:
        self.dirty.add(key)
        cell = self.data[key].get(scope)
        if cell is None:
            self.data[key][scope] = [amount, clock]
            if self._after is not None:
                self._after.setdefault(key[:-1], set()).add(key)  # type: ignore[index]
        else:
            cell[0] = cell[0] * decay ** (clock - cell[1]) + amount
            cell[1] = clock
            if cell[0] <= 1e-6:
                del self.data[key][scope]

    def after(self, before: tuple) -> set:
        if self._after is None:
            self._after = {}
            for key in self.data:
                self._after.setdefault(key[:-1], set()).add(key)  # type: ignore[index]
        return self._after.get(before, set())

    def by_app(self, key: object, clock: float, decay: float) -> tuple[dict[str, float], dict[Scope, float]]:
        apps: dict[str, float] = defaultdict(float)
        scopes: dict[Scope, float] = {}
        for scope, (v, t) in self.data.get(key, {}).items():
            val = v * decay ** (clock - t)
            apps[scope[0]] += val
            scopes[scope] = val
        return apps, scopes

    def subtract(self, key: object, scope: Scope, amount: float, clock: float, decay: float) -> float:
        """Subtract (undo old learning): only subtract from existing cells, down to 0 at most (what was forgotten or decayed away does not go negative).
        Returns how much was subtracted."""
        cell = self.data.get(key, {}).get(scope)
        if cell is None:
            return 0.0
        self.dirty.add(key)
        now = cell[0] * decay ** (clock - cell[1])
        v = now - amount
        if v <= 1e-6:
            del self.data[key][scope]
            if not self.data[key]:
                del self.data[key]
            return now
        cell[0], cell[1] = v, clock
        return amount

    def remove(self, predicate) -> None:
        for k in [k for k in self.data if predicate(k)]:
            self._drop(k)

    def _drop(self, key: object) -> None:
        del self.data[key]
        self.dirty.add(key)
        if self._after is not None and (keys := self._after.get(key[:-1])) is not None:  # type: ignore[index]
            keys.discard(key)
            if not keys:
                del self._after[key[:-1]]  # type: ignore[index]

    def fade(self, below: float, clock: float, decay: float) -> int:
        """Remove the keys whose count over all scopes has decayed below this; returns how many."""
        faint = [k for k, cells in self.data.items() if sum(v * decay ** (clock - t) for v, t in cells.values()) < below]
        for k in faint:
            self._drop(k)
        return len(faint)


def symbol_class(sym: str) -> str:
    """Kaomoji, emoji or other symbols (→, °): the habits are counted separately."""
    from .symbols import KAOMOJI

    if sym in KAOMOJI:
        return "kaomoji"
    return "emoji" if "\ufe0f" in sym or any(ord(c) >= 0x1F000 for c in sym) else "symbol"


class SessionCounts:
    """What was typed in each typing session (the session layer, LearnConfig.session_gamma_*): session -> {(table name, key): count}.
    Memory only; the oldest sessions go beyond SESSION_LIMIT."""

    def __init__(self) -> None:
        self.sessions: dict[object, dict[tuple[str, object], float]] = {}

    def mine(self, session: object) -> dict[tuple[str, object], float]:
        mine = self.sessions.pop(session, None) or {}
        self.sessions[session] = mine  # most recently used goes last
        while len(self.sessions) > SESSION_LIMIT:
            del self.sessions[next(iter(self.sessions))]
        return mine

    def get(self, session: object, name: str, key: object) -> float:
        mine = self.sessions.get(session)
        return mine.get((name, key), 0.0) if mine else 0.0


def _log_betainc(a: float, b: float, x: float) -> float:
    """log of the regularized incomplete beta function I_x(a, b) (continued fraction, Numerical Recipes betacf)."""
    if x <= 0.0:
        return -math.inf
    if x >= 1.0:
        return 0.0
    front = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
    if x > (a + 1.0) / (a + b + 2.0):  # converges faster on the other side: I_x(a, b) = 1 - I_{1-x}(b, a)
        return math.log1p(-math.exp(_log_betainc(b, a, 1.0 - x))) if _log_betainc(b, a, 1.0 - x) < 0 else -math.inf
    tiny = 1e-300
    c, d = 1.0, 1.0 - (a + b) * x / (a + 1.0)
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        for num in (m * (b - m) * x / ((a + m2 - 1.0) * (a + m2)), -(a + m) * (a + b + m) * x / ((a + m2) * (a + m2 + 1.0))):
            d = 1.0 + num * d
            d = 1.0 / (d if abs(d) > tiny else tiny)
            c = 1.0 + num / c
            c = c if abs(c) > tiny else tiny
            h *= d * c
        if abs(d * c - 1.0) < 1e-12:
            break
    return front + math.log(h) - math.log(a)


Unit = tuple[str, tuple[str, ...], tuple[int, ...]]  # a word as _grow sees it: text, syllables, tones typed (0: left out)


class UserModel:
    """Implements engine.Scorer; also provides user new words (lexicon)."""

    def __init__(self, config: LearnConfig | None = None):
        self.config = config or LearnConfig()
        self.general: Callable[[str], float | None] | None = None  # -log P of a word in general text, None if it is not listed (Engine.general_cost)
        self.clock = 0.0
        self.decay = 0.5 ** (1.0 / self.config.half_life)
        self.uni = Decayed()
        self.bi = Decayed()
        self.tri = Decayed()  # (word, word, what came next; "" = the end): the user's short phrases
        self.neg_uni = Decayed()
        self.neg_bi = Decayed()
        self.volume = Decayed()  # key = "", scope -> typing volume
        self.spacing = Decayed()  # key = "spaced" | "tight": whether free Chinese-English boundaries are typed with a space
        self.spacing_mode = "auto"  # setting zh_en_space (spacing.MODES; memory only, set by the frontend)
        # typo habits: key = error description (typo.py) / (word, error descriptions)
        self.typo_pat = Decayed()
        self.typo_word = Decayed()
        self.neg_typo_word = Decayed()
        # punctuation habits: key = (key, what precedes it, "half" | "full"); the global and program layers use the normal layering
        self.punct = Decayed()
        # punctuation habits of this session (one PIME client): memory only, session -> {key: count}
        self.session: object | None = None
        self.session_punct: dict[object, dict[tuple, float]] = {}
        self._session_journal: list[tuple[dict, tuple, float]] = []  # what the last commit added (for undo)
        self.session_counts = SessionCounts()  # the session layer (LearnConfig.session_gamma_*)
        self.sitting: object | None = None  # the simulation's sessions (sittings); None = this typing session and scope
        # log likelihood of the user's choices under each of SESSION_WEIGHTS (_observe_session); the weight used is the posterior mean
        self.retyped: list[float] = [0.0, 0.0]  # deleted while composing and typed again the same: kept after all, changed (retype_cost)
        self.session_ll: list[float] = [0.0] * (len(SESSION_WEIGHTS) * len(SESSION_BI_WEIGHTS))  # by (uni, bi), row by uni
        self._session_w: tuple[float, float] | None = None  # (uni, bi) weight in use; None: to compute
        self._session_w_fixed: tuple[float, float] | None = None  # (_observe_session: each weight in turn)
        # words the dictionary lacks (project words, words added in the settings): bases -> [Entry]; prefixes are for engine pruning.
        # Their frequency is the prior of composing them from dictionary words (Engine.composed_freq, set_composer), not a constant
        self.words: dict[tuple[str, ...], list[Entry]] = defaultdict(list)
        self.prefixes: set[tuple[str, ...]] = set()
        self.composer: Callable[[str, tuple[str, ...]], float] | None = None
        self.prior_cost: Callable[[str, tuple[str, ...]], float] | None = None  # -log P of a text before the user (Engine.prior_cost)
        self.dict_has: Callable[[str, tuple[str, ...]], bool] | None = None  # the dictionary has this word (Engine.has_word)
        self.follow_ratio: Callable[[str, str], float] | None = None  # log P(b | a) / P(b) in general text (Engine.follow_ratio)
        # words grown from counts (_grow): word -> (the units it is made of, its syllables); also in self.words
        self.grown: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {}
        # Candidate words grown from everyday text (corpus_words.tsv; Engine.candidates, from the data, not saved): not words until
        # the user types them; then they grow (_grow) as any pair does, from candidate_prior (just short of a word) instead of
        # grow_prior, and go the same way. With them in the dictionary they are words until the user's typing says otherwise (prune).
        # (word, sounds) -> (-log P at their frequency (floors), first unit)
        self.candidates: dict[tuple[str, tuple[str, ...]], tuple[float, str]] = {}
        self.dissolved: set[str] = set()  # candidates of the dictionary that went for this user: not words (adjust)
        # links (a, b) of a candidate word that grew and went again -> how much likelier b follows a than general text expects, by the
        # candidate's frequency: what the user typed of it decays to this and no further (_gain), the prior is not forgotten
        self.floors: dict[tuple[str, str], float] = {}
        self.last_unit: Unit | None = None  # the last word of the last commit, as _grow left it
        self._moves: list[tuple] = []  # what growing moved in the last commit (undone before its counts)
        self._tones: dict[str, tuple[int, ...]] = {}  # this commit's words -> tones typed (for grown words)
        # project words (MCP): word -> which projects added it; term_owned means the word was added only because of a project (removed together with that project)
        self.term_sources: dict[str, set[str]] = {}
        self.term_owned: set[str] = set()
        # projects the agent is working on in the window being typed in (pime.agents; memory only): words added only for a project are valid only in those projects
        self.projects: frozenset[str] = frozenset()
        self.topics = Topics()  # categories and aliases of project terms, and how relevant they are in each window
        self.window: object = None  # the window being typed in (memory only)
        self._relevance: tuple[int, dict[str, tuple[float, float]]] = (-1, {})  # (version, word -> relevance)
        # user / project English words (lowercase; treated as English even if not in the word list, so typing them in Chinese text does not convert them to Bopomofo). Added, forgotten and removed with projects, the same as Chinese words
        self.en_words: set[str] = set()
        self.triggers: dict[str, tuple[str, ...]] = {}  # Chinese triggers of quick phrases that are words only for that: word -> syllables (not saved)
        self._phrase_triggers: tuple[str, ...] = ()  # what phrases.add_to_words last set
        self.symbol_picks: dict[str, int] = {}  # symbols and emoji that were picked: counts (bonus for candidate-list ordering)
        # symbol habits (emoji and other symbols counted separately): [times shown on the first page, times picked]; decides how many are shown on the first page (symbol_slots)
        self.symbol_stats: dict[str, list[int]] = {}
        self.spell_ignored: dict[str, int] = {}  # words whose English-mode spelling hint was not accepted: count (no hint after two in a row)
        # state for asking "remember this English word?" (pime/wordask.py): seen = commit count, declined = words the user said no to, muted, per-day counts
        self.word_ask: dict = {}
        self.scope: Scope = ("", "")
        self.version = 0  # changes on every learn / forget / undo; the engine uses it to invalidate its caches
        self._journal: list[tuple] | None = None
        self._last_journal: list[tuple] = []
        # learning history (setting learn_history; history.py): when on, each commit puts "what was learned" into history_new, which is written to the database on save
        self.history_on = False
        self.history_new: list[dict] = []
        self.history_undone: list[float] = []  # entries already saved and then undone with Ctrl+Backspace (their time); marked on the next save
        self._last_entry: dict | None = None  # the entry of the last commit
        self._promoted: list[str] = []  # words promoted to new words in this commit
        self._undo: list = []  # what the last commit changed outside the count tables: functions that put it back
        # a few engine weights learned from each commit (online.py; used when attached to the engine, setting online_weights)
        self.online = OnlineWeights()
        self.completion = CompletionModel()  # completion.py: which word each start of a word turned out to be
        self.completion.session_of = self._session_key

    # ---- Context ----

    def set_scope(self, app: str = "", context: str = "") -> None:
        if (app, context) != self.scope:
            self.scope = (app, context)
            self.version += 1

    def set_projects(self, projects) -> None:
        projects = frozenset(projects)
        if projects != self.projects:
            self.projects = projects
            self.version += 1

    def visible(self, word: str) -> bool:
        """Whether an English word is completed and used for spelling here: a word added only for a project (term_owned) where that project is relevant; all other words always."""
        return word not in self.term_owned or self.relevance(word)[0] >= ACTIVE

    def relevance(self, word: str) -> tuple[float, float]:
        """Of a project term in this window: Topics.source."""
        if self._relevance[0] != self.version:
            self._relevance = (self.version, {})
        memo = self._relevance[1]
        r = memo.get(word)
        if r is None:
            if word in self.topics.terms:
                r = self.topics.source(word, self.window, self.clock, self.projects)
            else:  # saved by an earlier version, not synced since
                here = float(bool(self.term_sources.get(word, set()) & self.projects))
                r = here, here / MIN_TERMS
            memo[word] = r
        return r

    def set_window(self, window: object) -> None:
        if window != self.window:
            self.window = window
            self.version += 1

    def active_en_words(self) -> set[str]:
        """English words valid now (handed to the engine and the spell checker)."""
        if not self.term_owned:
            return self.en_words
        hidden = {w.lower() for w in self.term_owned if w.isascii() and not self.visible(w)}
        return self.en_words - hidden if hidden else self.en_words

    def quiet_en_words(self) -> set[str]:
        """English project terms that are not relevant here but that no word list has either: still not converted to Bopomofo, so that typing one shows which project this is."""
        return {w.lower() for w in self.term_owned if w.isascii() and w not in self.topics.general and not self.visible(w)}

    def claim(self, word: str) -> None:
        """The user added this project word themselves: it no longer belongs only to the project (it stays and is valid everywhere, even when the project is removed)."""
        if word in self.term_owned:
            self.term_owned.discard(word)
            self.version += 1

    def set_session(self, session: object | None) -> None:
        """The current typing session (the finest layer of punctuation habits; memory only)."""
        if session is not self.session:
            self.session = session
            self.version += 1

    # ---- Scoring (engine.Scorer) ----

    def knows(self, word: str) -> bool:
        """Whether the user has ever typed this word (the engine keeps all learned words when it truncates homophones)."""
        return word in self.uni.data and bool(self.uni.data[word])

    def _effective(self, table: Decayed, key: object) -> float:
        apps, scopes = table.by_app(key, self.clock, self.decay)
        if not apps:
            return 0.0
        app, _ = self.scope
        total = sum(apps.values())
        here = apps.get(app, 0.0)
        others = total - here
        if others > 0:
            others *= 1.0 - self._specificity(apps, total, app)
        return here + others + self.config.ctx_weight * scopes.get(self.scope, 0.0)

    def _specificity(self, apps: dict[str, float], total: float, current_app: str) -> float:
        """How much this entry is specific to another program: 0 = global habit, 1 = entirely specific to another program."""
        top_app = max(apps, key=apps.get)  # type: ignore[arg-type]
        if top_app == current_app:
            return 0.0
        vol_apps, _ = self.volume.by_app("", self.clock, self.decay)
        vol_total = sum(vol_apps.values())
        if vol_total <= 0:
            return 0.0
        p_top = apps[top_app] / total
        v_top = vol_apps.get(top_app, 0.0) / vol_total
        if v_top >= 1.0:
            return 0.0
        concentration = max(0.0, (p_top - v_top) / (1.0 - v_top))
        evidence = total / (total + self.config.spec_evidence)
        return concentration * evidence

    def adjust(self, prev: str | None, seg: Segment) -> float:
        if seg.kind in _SKIP_KINDS:
            out = 0.0
            if seg.kind == "raw" and (self.punct.data or self.session_punct.get(self.session)):
                out += self._punct_habit(prev, seg)
            if prev is not None and is_punct(seg):  # punctuation looks only at the word before it (e.g. often typed 「嗎？」)
                b = self.bi.data.get((prev, seg.text))
                if b:
                    out -= self.config.bi_scale * math.log1p(self._effective(self.bi, (prev, seg.text)))
            return out
        t = seg.text
        if t in self.dissolved:
            return DISSOLVED
        typo = self._typo_bonus(seg) if seg.typo else 0.0
        term = self.config.term_prior * self.relevance(t)[1] if t in self.term_sources and seg.kind != "en" else 0.0
        # fast path: most words the user has never learned
        if (
            not term and not self.uni.data.get(t) and not self.neg_uni.data.get(t)
            and (prev is None or (not self.bi.data.get((prev, t)) and not self.neg_bi.data.get((prev, t)) and (prev, t) not in self.floors))
            and not self._in_session(prev, t)
        ):
            return -typo
        cfg = self.config
        bonus = self._gain(prev, seg, term)
        if prev is not None:
            bonus -= cfg.neg_bi_scale * math.log1p(self._effective(self.neg_bi, (prev, seg.text)))
        bonus -= cfg.neg_uni_scale * math.log1p(self._effective(self.neg_uni, seg.text))
        return -bonus - typo

    def adjust_parts(self, prev: str | None, seg: Segment) -> dict[str, float]:
        """adjust() taken apart into features (features.py): adjust = sum(weight × value). user_gain and user_typo_habit have weight 1
        (their parameters are inside them); the others are scaled by the LearnConfig field named in features.WEIGHTS."""
        out: dict[str, float] = {}
        cfg = self.config
        if seg.kind in _SKIP_KINDS:
            if seg.kind == "raw" and (self.punct.data or self.session_punct.get(self.session)):
                form = punct_form(seg)
                if form is not None:
                    key, kind = form
                    ctx = punct_context(prev)
                    other = "full" if kind == "half" else "half"
                    out["user_punct_form"] = -(math.log1p(self._punct_count((key, ctx, kind)))
                                               - math.log1p(self._punct_count((key, ctx, other))))
            if prev is not None and is_punct(seg) and self.bi.data.get((prev, seg.text)):
                out["user_punct_bi"] = -math.log1p(self._effective(self.bi, (prev, seg.text)))
            return out
        t = seg.text
        if t in self.dissolved:
            out["user_gain"] = DISSOLVED
            return out
        if seg.typo:
            out["user_typo_habit"] = -self._typo_bonus(seg)
        term = cfg.term_prior * self.relevance(t)[1] if t in self.term_sources and seg.kind != "en" else 0.0
        if (
            not term and not self.uni.data.get(t) and not self.neg_uni.data.get(t)
            and (prev is None or (not self.bi.data.get((prev, t)) and not self.neg_bi.data.get((prev, t)) and (prev, t) not in self.floors))
            and not self._in_session(prev, t)
        ):
            return out
        out["user_gain"] = -self._gain(prev, seg, term)
        if prev is not None:
            out["user_neg_bi"] = math.log1p(self._effective(self.neg_bi, (prev, seg.text)))
        out["user_neg_uni"] = math.log1p(self._effective(self.neg_uni, seg.text))
        return out

    def _session_key(self) -> object:
        """The session layer is per typing session and scope, unless the simulation gives its own sessions (sitting)."""
        return self.sitting if self.sitting is not None else (self.session, self.scope)

    def session_weights(self) -> tuple[float, float]:
        """(uni, bi) weight of the session layer's counts: 1 / gamma_u and 1 / gamma_b. The posterior mean over SESSION_WEIGHTS."""
        if self._session_w_fixed is not None:
            return self._session_w_fixed
        if self._session_w is None:
            cfg = self.config
            if not cfg.session_layer:
                self._session_w = (0.0, 0.0)
            elif cfg.session_gamma_uni > 0:
                self._session_w = (1.0 / cfg.session_gamma_uni, 100.0 / cfg.session_gamma_uni)
            else:
                prior = [p for row in SESSION_PRIOR for p in row]
                logs = [math.log(p) + ll if p > 0 else -math.inf for p, ll in zip(prior, self.session_ll)]
                top = max(logs)
                post = [math.exp(x - top) for x in logs]
                z = sum(post)
                pairs = session_pairs()
                self._session_w = (sum(p * u for p, (u, _) in zip(post, pairs)) / z, sum(p * b for p, (_, b) in zip(post, pairs)) / z)
        return self._session_w

    def _path_adjust(self, prev: str | None, segments: list[Segment]) -> float:
        out = 0.0
        for seg in segments:
            if seg.kind == "space":
                continue
            out += self.adjust(prev, seg)
            prev = seg.text
        return out

    def _observe_session(self, choice: tuple[str | None, list[tuple[list[Segment], float]], int]) -> None:
        """The user's evidence on the session layer's weight. choice: (the word before, the N-best of the sentence's keys as
        (segments, cost) with the user model as it is, which of them was sent). Under each of SESSION_WEIGHTS the costs are taken
        again (the user model's part with that weight instead) and the log likelihood of what was sent, a softmax over the N-best,
        is added (as online.py learns the engine's weights). Only sentences where a word was typed in this session can tell the
        weights apart. Before this commit's counts are added."""
        mine = self.session_counts.sessions.get(self._session_key())
        if not mine:
            return
        prev, cands, label = choice
        if not any(("uni", seg.text) in mine for segs, _ in cands for seg in segs):
            return
        now = [self._path_adjust(prev, segs) for segs, _ in cands]
        before = list(self.session_ll)
        for k, pair in enumerate(session_pairs()):
            self._session_w_fixed = pair
            cost = [c - a + self._path_adjust(prev, segs) for (segs, c), a in zip(cands, now)]
            lo = min(cost)
            self.session_ll[k] += lo - cost[label] - math.log(sum(math.exp(lo - c) for c in cost))
        self._session_w_fixed = None
        self._session_w = None

        def undo() -> None:
            self.session_ll = before
            self._session_w = None

        self._undo.append(undo)

    def _in_session(self, prev: str | None, t: str) -> bool:
        if self.session_weights()[0] <= 0:
            return False
        sess = self._session_key()
        return bool(self.session_counts.get(sess, "uni", t) or (prev is not None and self.session_counts.get(sess, "bi", (prev, t))))

    def _gain(self, prev: str | None, seg: Segment, term: float = 0.0) -> float:
        """How much likelier the word is for this user than in general: log P(word | prev, what the user typed) - log P(word).

        P(word) = (count + A * general) / (total + A); P(word | prev) = (count after prev + B * P(word)) / (total after prev + B), A and B from the config.
        So typing a rare word once says a lot about the user, typing a common one hardly anything. The totals are left out: they are the same for
        every word at a place, and including them made no difference.
        term: probability that it is typed as a term of a project; added to the general probability (two sources of words)."""
        cfg = self.config
        n = self._effective(self.uni, seg.text)
        after = self._effective(self.bi, (prev, seg.text)) if prev is not None else 0.0
        # the session layer: P_s(w) is proportional to P(w) + n_s(w) / gamma_u, P_s(b | a) to P(b | a) + n_s(a, b) / gamma_b
        n_s = after_s = 0.0
        w_uni, w_bi = self.session_weights()
        if w_uni > 0:
            sess = self._session_key()
            n_s = self.session_counts.get(sess, "uni", seg.text) * w_uni
            if prev is not None:
                after_s = self.session_counts.get(sess, "bi", (prev, seg.text)) * w_bi
        floor = self.floors.get((prev, seg.text)) if prev is not None else None
        if n <= 0 and after <= 0 and not term and not floor and not n_s and not after_s:
            return 0.0
        cost = self.general(seg.text) if self.general is not None else None
        general = math.exp(-(cost if cost is not None else max(0.5, seg.cost - seg.typo_cost)))
        own = general + term + n / cfg.prior_words + n_s
        if floor:  # a candidate word once grown: b after a stays at least as likely as the candidate's prior says
            after = max(after, cfg.prior_after * own * (floor - 1.0))
        return math.log(own / general) + math.log1p((after / cfg.prior_after + after_s) / own)

    def _punct_count(self, key: tuple) -> float:
        n = self._effective(self.punct, key)
        mine = self.session_punct.get(self.session)
        if mine:
            n += self.config.punct_session_weight * mine.get(key, 0.0)
        return n

    def _punct_habit(self, prev: str | None, seg: Segment) -> float:
        """The habit for this form (full or half width) in this preceding text: frequently used ones lower the cost; often-replaced ones raise it."""
        form = punct_form(seg)
        if form is None:
            return 0.0
        key, kind = form
        ctx = punct_context(prev)
        other = "full" if kind == "half" else "half"
        mine = self._punct_count((key, ctx, kind))
        theirs = self._punct_count((key, ctx, other))
        return -self.config.punct_scale * (math.log1p(mine) - math.log1p(theirs))

    def _learn_punct(self, segments: list[Segment], manual, prev: str | None) -> None:
        """Record the punctuation form used in this commit (the preceding text is the text of the previous segment, including spaces)."""
        w_manual, w_accept = self.config.manual_weight, self.config.accept_weight
        mine = None
        for i, seg in enumerate(segments):
            form = punct_form(seg)
            if form is not None:
                key = (form[0], punct_context(prev), form[1])
                w = w_manual if i in manual else w_accept
                self._add(self.punct, key, w)
                if self.session is not None:
                    if mine is None:
                        mine = self.session_punct.pop(self.session, {})
                        self.session_punct[self.session] = mine  # most recently used goes last
                        while len(self.session_punct) > SESSION_LIMIT:
                            del self.session_punct[next(iter(self.session_punct))]
                    mine[key] = mine.get(key, 0.0) + w
                    self._session_journal.append((mine, key, w))
            prev = seg.text

    def _typo_bonus(self, seg: Segment) -> float:
        """How much of a correction segment's penalty should be offset (the user often types it this way). A negative value means this correction is often rejected."""
        cfg = self.config
        bonus = 0.0
        if self.typo_pat.data:
            pat = min(self._effective(self.typo_pat, d) for d in seg.typo)  # every error must be a common one
            bonus += cfg.typo_pattern_scale * math.log1p(pat)
        key = (seg.text, seg.typo)
        if self.typo_word.data.get(key):
            bonus += cfg.typo_word_scale * math.log1p(self._effective(self.typo_word, key))
        bonus = min(bonus, seg.typo_cost)
        if self.neg_typo_word.data.get(key):
            bonus -= cfg.typo_neg_scale * math.log1p(self._effective(self.neg_typo_word, key))
        return bonus

    def next_words(self, prev: str, n: int = 10) -> list[tuple[str, float]]:
        """Words the user has typed after prev, sorted by their effective (layered, decayed) counts."""
        return self._after(self.bi, (prev,), n)

    def next_after_two(self, first: str, second: str) -> list[tuple[str, float]]:
        """The same after two words; the word "" is the end of what was typed."""
        return self._after(self.tri, (first, second), 1000)

    def _after(self, table: Decayed, before: tuple, n: int) -> list[tuple[str, float]]:
        out = [(key[-1], c) for key in table.after(before) if (c := self._effective(table, key)) > 0]
        out.sort(key=lambda x: (-x[1], x[0]))
        return out[:n]

    def spacing_policy(self) -> SpacingPolicy:
        """Decide the output form from the spacing habit of the current scope. With no data: keep required separators as typed, and do not auto-insert.
        spacing_mode (setting zh_en_space) other than "auto" replaces the habit."""
        mode = self.spacing_mode
        if mode == "keep":
            return SpacingPolicy(keep_required=True, auto_insert=False)
        if mode == "always":
            return SpacingPolicy(keep_required=True, auto_insert=True)
        if mode == "never":
            return SpacingPolicy(keep_required=False, auto_insert=False, keep_free=False)
        spaced = self._effective(self.spacing, "spaced")
        tight = self._effective(self.spacing, "tight")
        ratio = (spaced + 1.0) / (spaced + tight + 2.0)  # prior: half and half
        cfg = self.config
        return SpacingPolicy(
            keep_required=ratio >= 0.5,
            auto_insert=spaced + tight >= cfg.spacing_auto_evidence and ratio >= cfg.spacing_auto_ratio,
        )

    # ---- Learning ----

    def _add(self, table: Decayed, key: object, amount: float) -> None:
        table.add(key, self.scope, amount, self.clock, self.decay)
        if self._journal is not None:
            self._journal.append((table, key, self.scope, amount, self.clock))

    def observe_commit(
        self,
        segments: list[Segment],
        manual: set[int] | frozenset[int] = frozenset(),
        rejected: list[tuple[str | None, Segment]] = (),  # type: ignore[assignment]
        prev: str | None = None,
        keys: str | None = None,
        retyped: list[Segment] = (),  # type: ignore[assignment]
        take_back: list[tuple] = (),  # type: ignore[assignment]
        following: str | None = None,
        wrong_last: bool = False,
        choice: tuple | None = None,
        before: Unit | None = None,
    ) -> None:
        """One commit. manual: indices of the segments the user picked themselves; rejected: the (preceding text, automatic segmentation) pairs that were changed.

        keys, if given, is also used to learn the space habit from free Chinese-English boundaries.
        retyped: segments typed wrongly before a backspace-and-retype (text is the word finally committed, typo is the error made), used to learn typo habits.
        take_back: journal items of earlier commits that this one corrects (aftercommit.py); following: the word after the corrected place.
        wrong_last: a word of the last commit turned out to be wrong.
        before: the last unit of the commit right before, when the text continues it (then prev is its word): the two may be one word (_grow).
        choice: the N-best of the sentence and which was sent, for the session layer's weight (_observe_session).
        """
        cfg = self.config
        self.clock += 1
        self.version += 1
        self._journal = []
        self._session_journal = []
        self._promoted = []
        self._undo = []
        self._moves = []
        self._unfold(take_back)
        for item in take_back:
            self._take_back(*item)
        if choice is not None:
            self._observe_session(choice)
        self._learn_punct(segments, manual, prev)
        undo_hit = self.topics.hit("".join(s.text for s in segments), self.window, self.clock)
        if undo_hit is not None:
            self._undo.append(undo_hit)
        chars = 0
        self._learn_phrases(segments, manual)
        for i, seg in enumerate(segments):
            if seg.kind in _SKIP_KINDS:
                if seg.kind == "sym":
                    self._pick_symbol(seg.text)
                if prev is not None and is_punct(seg):
                    self._add(self.bi, (prev, seg.text), cfg.accept_weight)
                prev = None if seg.kind == "space" else prev
                continue
            w = cfg.manual_weight if i in manual else cfg.accept_weight
            if i in manual and seg.text in self.term_owned:  # picked by hand: the user's own word now, not only the project's
                self.claim(seg.text)
                self._undo.append(lambda t=seg.text: self.term_owned.add(t))
            if seg.typo:
                # accepted correction: an automatic correction accepted as-is also counts as full evidence (the user did not revert it)
                tw = max(w, 1.0)
                for d in seg.typo:
                    self._add(self.typo_pat, d, tw)
                self._add(self.typo_word, (seg.text, seg.typo), tw)
            self._add_word(self.uni, seg.text, w)
            if prev is not None:
                self._add_word(self.bi, (prev, seg.text), w)
            prev = seg.text
            chars += len(seg.text)
        if following is not None and prev is not None:
            self._add_word(self.bi, (prev, following), cfg.accept_weight)
        for seg in retyped:
            for d in seg.typo:
                self._add(self.typo_pat, d, cfg.typo_retype_weight)
            self._add(self.typo_word, (seg.text, seg.typo), cfg.typo_retype_weight)
        english_spans = {(s.start, s.end) for s in segments if s.kind in ("en", "code")}
        for p, seg in rejected:
            if seg.kind in ("en", "code") and (seg.start, seg.end) in english_spans:
                # an English word replaced by another English word over the same keys (tomor -> tumor): a spelling correction,
                # learned by completion.py. Counting it against the typed word would teach the segmentation that these keys are
                # not English, and tomor would come out as tomo 之
                continue
            if seg.typo:
                # what was rejected is "this correction", not the word itself
                self._add(self.neg_typo_word, (seg.text, seg.typo), cfg.reject_weight)
                continue
            self._add(self.neg_uni, seg.text, cfg.reject_weight)
            if p is not None:
                self._add(self.neg_bi, (p, seg.text), cfg.reject_weight)
        self._add(self.volume, "", float(max(chars, 1)))
        self._grow(segments, before)
        if keys is not None:
            for b in find_boundaries(segments, keys):
                if not b.required and not b.number:
                    self._add(self.spacing, "spaced" if b.space is not None else "tight", 1.0)
        if self.config.prune_every and int(self.clock) % self.config.prune_every == 0:
            self.prune()
        self._last_entry = None
        if self.history_on:
            from .history import entry_from_journal

            entry = entry_from_journal(self, self._journal, self._promoted)
            if entry is not None:
                self.history_new.append(entry)
                self._last_entry = entry
        self._last_journal, self._journal = self._journal, None

    def _add_word(self, table: Decayed, key: object, amount: float) -> None:
        """Words and collocations: into the table, and into this session's counts for the session layer (undone with the commit)."""
        self._add(table, key, amount)
        mine = self.session_counts.mine(self._session_key())  # (counted even while the weight is 0: it is learned from them)
        k = ("uni" if table is self.uni else "bi", key)
        mine[k] = mine.get(k, 0.0) + 1.0  # a word typed counts once, picked or not (as fitted: fit_session_layer.py)
        self._session_journal.append((mine, k, 1.0))

    def _take_back(self, table: Decayed, key: object, scope: Scope, amount: float, clock: float) -> None:
        gone = table.subtract(key, scope, amount * self.decay ** (self.clock - clock), self.clock, self.decay)
        if gone:
            self._undo.append(lambda: table.add(key, scope, gone, self.clock, self.decay))

    def retype_cost(self) -> float:
        """What was deleted while composing and is typed again with the same sounds costs this much more: the odds that it was wrong,
        seen that it was deleted (Beta-Bernoulli: how often this user kept it after all), against the odds before that
        (FIRST_RIGHT). 0 for a user who usually types the same again."""
        kept, changed = (a + b for a, b in zip(RETYPE_PRIOR, self.retyped))
        return max(0.0, math.log(changed / kept) + math.log(FIRST_RIGHT / (1.0 - FIRST_RIGHT)))

    def observe_retyped(self, kept: int, changed: int) -> None:
        """At a commit (undone with it)."""
        if not kept and not changed:
            return
        before = list(self.retyped)
        self.retyped = [before[0] + kept, before[1] + changed]
        self._undo.append(lambda: setattr(self, "retyped", before))

    def _unfold(self, items: list[tuple]) -> None:
        """Before counts of b after a (items as in the journal) are taken back: those that went to the word a + b since (_absorb,
        _grow_word) go back to a, b and the two in a row, where the items say they are."""
        for table, key, scope, amount, clock in items:
            if table is not self.bi:
                continue
            here = self.bi.data.get(key, {}).get(scope)
            have = here[0] * self.decay ** (self.clock - here[1]) if here is not None else 0.0
            gone = amount * self.decay ** (self.clock - clock) - have
            if gone <= 1e-6:
                continue
            a, b = key
            x = self.uni.subtract(a + b, scope, gone, self.clock, self.decay)
            if not x:
                continue
            for t, k in ((self.uni, a), (self.uni, b), (self.bi, key)):
                t.add(k, scope, x, self.clock, self.decay)

            def undo(a=a, b=b, key=key, scope=scope, x=x) -> None:
                for t, k in ((self.uni, a), (self.uni, b), (self.bi, key)):
                    t.subtract(k, scope, x, self.clock, self.decay)
                self.uni.add(a + b, scope, x, self.clock, self.decay)

            self._undo.append(undo)

    @property
    def last_journal(self) -> list[tuple]:
        return self._last_journal

    def _pick_symbol(self, sym: str) -> None:
        cls = symbol_class(sym)
        self.symbol_picks[sym] = self.symbol_picks.get(sym, 0) + 1
        self.symbol_stats.setdefault(cls, [0, 0])[1] += 1

        def undo() -> None:
            n = self.symbol_picks.pop(sym, 0) - 1
            if n > 0:
                self.symbol_picks[sym] = n
            self.symbol_stats[cls][1] = max(0, self.symbol_stats[cls][1] - 1)

        self._undo.append(undo)

    def _learn_phrases(self, segments: list[Segment], manual: set[int] | frozenset[int]) -> None:
        """Three Chinese words in a row (numbers, English and links never get in)."""
        cfg = self.config
        run: list[tuple[str, float]] = []
        for i, seg in enumerate([*segments, None]):
            if seg is not None and seg.kind == "zh":
                run.append((seg.text, cfg.manual_weight if i in manual else cfg.accept_weight))
                if len(run) < 3:
                    continue
            elif len(run) >= 2:
                run.append(("", cfg.accept_weight))
            else:
                run = []
                continue
            self._add(self.tri, tuple(w for w, _ in run[-3:]), run[-1][1])
            if seg is None or seg.kind != "zh":
                run = []

    def add_word(self, word: str, reading: tuple[str, ...]) -> bool:
        """Add a word the dictionary lacks (returns whether it was newly added); reading may omit tones. Its prior is what composing
        it from dictionary words costs (set_composer); until a composer is attached it has the lowest frequency."""
        from .bopomofo import parse_syllable

        syls = [parse_syllable(r) for r in reading]
        if len(syls) != len(word) or any(s is None for s in syls):
            return False
        bases = tuple(s[0] for s in syls)  # type: ignore[index]
        # a segment's reading cannot tell tone 1 apart from an unspecified tone, so user words always allow any tone (0 = wildcard)
        tones = (0,) * len(bases)
        entries = self.words[bases]
        if any(e.word == word for e in entries):
            return False
        entries.append(Entry(word, tones, self.composer(word, bases) if self.composer is not None else 0))
        self.version += 1
        for i in range(1, len(bases) + 1):
            self.prefixes.add(bases[:i])
        return True

    def add_own_word(self, word: str, reading: tuple[str, ...]) -> bool:
        """A word the user adds in the settings: the word, and one sighting of it as if picked by hand (with only the prior of
        composing it, adding it would change nothing)."""
        added = self.add_word(word, reading)
        if self.triggers.pop(word, None) is not None:  # now a word of the user's own
            added = True
        if added:
            self.uni.add(word, ("", ""), self.config.manual_weight, self.clock, self.decay)
        return added

    def set_triggers(self, words: dict[str, tuple[str, ...]], freq: float) -> None:
        """Chinese triggers of quick phrases (pime/phrases.py), word -> its syllables: words while they are triggers, not saved (the
        settings file has them). freq: how common they are taken to be."""
        for w in [w for w in self.triggers if w not in words]:
            del self.triggers[w]
            self.remove_user_word(w)
        for w, bases in words.items():
            if w not in self.triggers and self.add_word(w, bases):
                b = next(b for b, es in self.words.items() if any(e.word == w for e in es))
                self.words[b] = [Entry(e.word, e.tones, max(freq, e.freq)) if e.word == w else e for e in self.words[b]]
                self.triggers[w] = b

    def set_composer(self, composer: Callable[[str, tuple[str, ...]], float],
                     prior_cost: Callable[[str, tuple[str, ...]], float] | None = None,
                     has_word: Callable[[str, tuple[str, ...]], bool] | None = None,
                     follow_ratio: Callable[[str, str], float] | None = None) -> None:
        """Attach the engine's prior for words it lacks (Engine.composed_freq) and give every word its frequency from it;
        prior_cost (Engine.prior_cost) is what growing words weighs evidence against."""
        if prior_cost is not None:
            self.prior_cost = prior_cost
        if has_word is not None:
            self.dict_has = has_word
        if follow_ratio is not None:
            self.follow_ratio = follow_ratio
        if composer is self.composer:
            return
        self.composer = composer
        for bases, entries in self.words.items():
            entries[:] = [e if e.word in self.triggers else Entry(e.word, e.tones, composer(e.word, bases)) for e in entries]
        self.version += 1

    def symbol_bonus(self, sym: str) -> float:
        n = self.symbol_picks.get(sym, 0)
        return min(0.45, 0.25 + 0.1 * math.log2(n)) if n else 0.0  # picked once is already enough to rank it near the top

    def symbol_slots(self, cls: str, default: int = 2) -> int:
        """How many of this kind of symbol to show on the first page: if it is never picked (shown 20 times, under 2% picked) it is not shown; if often picked, three are shown."""
        shown, picks = self.symbol_stats.get(cls, (0, 0))
        if shown >= 20 and picks < 0.02 * shown:
            return 0
        if picks >= 5 and picks >= 0.2 * shown:
            return default + 1
        return default

    def symbol_shown(self, cls: str) -> None:
        st = self.symbol_stats.setdefault(cls, [0, 0])
        st[0] += 1
        if st[0] > 400:  # old habits fade slowly
            st[0], st[1] = st[0] // 2, st[1] // 2

    def typed_runs(self) -> tuple[str, ...]:
        """Strings of keys the user has kept as typed that the engine has no edge for (uni/bi, v2.1: not a run of letters, which
        are English edges already): Engine.own_edges makes them edges, and their counts (uni/bi, as any word) do the rest.
        Rebuilt when the words counted change."""
        n = len(self.uni.data)
        cached = getattr(self, "_runs", None)
        if cached is None or cached[0] != n:
            runs = tuple(w for w in self.uni.data if len(w) >= 2 and w.isascii() and not w.isalpha() and not w.isspace()
                         and any(c.isalnum() for c in w) and " " not in w)
            self._runs = cached = (n, runs)
        return cached[1]

    def has_word(self, word: str) -> bool:
        if is_english_word(word):
            return word.lower() in self.en_words
        return any(e.word == word for es in self.words.values() for e in es)

    def add_en_word(self, word: str) -> None:
        self.en_words.add(word.lower())
        self.version += 1

    def remove_user_word(self, word: str) -> None:
        """Remove only user words from the dictionary (learned usage counts and collocations are kept). A grown word goes back to
        the units it was grown from, with its counts (it grows again if the user keeps typing it)."""
        if word in self.grown:
            self._dissolve(word)
            return
        self.en_words.discard(word.lower())
        for bases in list(self.words):
            self.words[bases] = [e for e in self.words[bases] if e.word != word]
            if not self.words[bases]:
                del self.words[bases]
        self.prefixes = {b[:i] for b in self.words for i in range(1, len(b) + 1)}
        self.version += 1

    # ---- Project words (MCP) ----

    def add_term(self, project: str, word: str, reading: tuple[str, ...], categories=("",), general: float | None = None,
                 alias_of: str | None = None) -> str:
        """Add a project word (Chinese or English); returns "added" (a new word), "exists" (it was already there; only the source is recorded), or "bad" (the reading does not match).
        general: -log P of the word in general text, None if the word lists do not have it."""
        existed = self.has_word(word)
        if not existed:
            if is_english_word(word):
                self.add_en_word(word)
            elif not self.add_word(word, reading):
                return "bad"
            self.term_owned.add(word)
        self.term_sources.setdefault(word, set()).add(project)
        self.topics.add(project, word, categories, general, alias_of)
        self.version += 1
        return "exists" if existed else "added"

    def drop_term(self, project: str, word: str) -> None:
        self.topics.drop(project, word)
        srcs = self.term_sources.get(word)
        if not srcs:
            return
        srcs.discard(project)
        if not srcs:
            del self.term_sources[word]
            if word in self.term_owned:
                self.term_owned.discard(word)
                self.remove_user_word(word)

    def project_terms(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for w, srcs in self.term_sources.items():
            for p in srcs:
                out.setdefault(p, []).append(w)
        return {p: sorted(ws) for p, ws in sorted(out.items())}

    def prune(self) -> None:
        """Words grown from counts whose evidence no longer holds go back to their units (_dissolve); then the counts that have not
        been used for a long time and have decayed to almost nothing are cleared."""
        for w in list(self.grown):
            if w in self.grown and self._unit_odds_of(w) < 0:
                self._dissolve(w, fade=True)
        if self.config.candidate_prior > 0 and self.dict_has is not None:  # candidates of the dictionary the user's typing touched
            for (w, bases), (_, first) in self.candidates.items():
                if (w not in self.dissolved and w not in self.grown and (self.uni.data.get(first) or self.uni.data.get(w))
                        and self.dict_has(w, bases) and self._candidate_odds(w, bases) < 0):
                    self._dissolve_candidate(w, bases)
        for name in TABLE_NAMES:  # phrases (tri) only count when typed a few times, so they go earlier
            getattr(self, name).fade(0.5 * self.config.accept_weight if name == "tri" else self.config.prune_below, self.clock, self.decay)
        self.version += 1

    # ---- Words grown from counts ----

    def _total(self, table: Decayed, key: object) -> float:
        return sum(v * self.decay ** (self.clock - t) for v, t in table.data.get(key, {}).values())

    def _unit_odds(self, first: str, rest: str, rest_bases: tuple[str, ...], k: float, n: float,
                   prior: float | None = None) -> float:
        """log posterior odds that a unit followed by rest k times out of its n times is one word with it, not two that happen to
        follow each other: prior odds (grow_prior) times the Bayes factor of "rest follows it at a rate of its own" (uniform prior
        on the rate) against "at the rate general text already has rest after it" (p: rest's prior plus what the user typed of it,
        as _gain, times the language model's P(rest | first) / P(rest)). What the engine already expects (就 + 可以) is no
        evidence; a rare rest it does not expect there (暗 + 源) says a lot each time."""
        # counts are in weights (a hand pick manual_weight, an accepted result accept_weight): in hand picks for the Bayes factor
        # (an accepted result is weaker evidence than a pick; as times seen, picks made junk grow and accepts nothing; measured)
        # prior: log prior odds (a candidate word's); grow_prior otherwise. No evidence (k = n = 0): the prior odds
        k, n = max(0.0, min(k, n)) / self.config.manual_weight, n / self.config.manual_weight
        pi = self.config.grow_prior
        if prior is None:
            prior = math.log(pi / (1 - pi))
        p = math.exp(-self.prior_cost(rest, rest_bases)) if self.prior_cost is not None else 0.0  # type: ignore[misc]
        p += self._total(self.uni, rest) / self.config.prior_words
        if self.follow_ratio is not None:
            p *= math.exp(self.follow_ratio(first, rest))
        p = min(0.999, max(1e-12, p))
        # one-sided: the rate of its own is above p (uniform on (p, 1)); seen less often than general text expects (k = 0 when p is
        # large: 標 + 註 is common in the LM's text) is evidence against, not for
        above = _log_betainc(n - k + 1, k + 1, 1.0 - p)  # log P(rate > p) under Beta(k + 1, n - k + 1): log I_{1-p}(n-k+1, k+1)
        return (prior + math.lgamma(k + 1) + math.lgamma(n - k + 1) - math.lgamma(n + 2) + above - math.log1p(-p)
                - k * math.log(p) - (n - k) * math.log1p(-p))

    def _unit_odds_of(self, word: str) -> float:
        """_unit_odds of a grown word, its first unit against the rest: is the evidence still there?"""
        parts, bases = self.grown[word]
        k = self._total(self.uni, word)
        return self._unit_odds(parts[0], "".join(parts[1:]), bases[len(parts[0]):], k, k + self._total(self.uni, parts[0]),
                               self.config.candidate_prior if (word, bases) in self.candidates else None)

    def _candidate_odds(self, word: str, bases: tuple[str, ...]) -> float:
        """_unit_odds of a candidate word of the dictionary: its first unit against the rest, from candidate_prior."""
        first = self.candidates[(word, bases)][1]
        k = self._total(self.uni, word)
        return self._unit_odds(first, word[len(first):], bases[len(first):], k, k + self._total(self.uni, first),
                               self.config.candidate_prior)

    def _is_word(self, text: str, bases: tuple[str, ...]) -> bool:
        if text in self.dissolved:
            return False
        return (self.dict_has is not None and self.dict_has(text, bases)) or any(e.word == text for e in self.words.get(bases, ()))

    def _grow(self, segments: list[Segment], before: Unit | None = None) -> None:
        """After a commit's counts: in each run of Chinese words, the neighbouring pair with the best odds of being one word
        (_unit_odds > 0) becomes one, and the run is looked at again with it as a unit, up to MAX_GROWN characters: 暗 + 源 picked
        by hand -> 暗源, then 暗源 + 精華 -> 暗源精華, in one commit when the evidence is strong enough. Only pairs this commit has.
        Up to MAX_GROWN characters from words of the dictionary; when one of the two is grown already, up to MAX_PHRASE (phrases
        made of learned words: 暗源精華 + 強化石). The prior is the same (fitted on pairs of at most MAX_GROWN).
        A pair that already is a word with these sounds (金 + 天 picked one by one, the dictionary has 金天) gives that word what
        this commit counted of the pair, first (_absorb).
        before: a word typed in two commits (有, then 事) is a pair too. last_unit: what the next commit may go on from."""
        self.last_unit = None
        if not self.config.grow_words or self.prior_cost is None or self.composer is None:
            return
        from .bopomofo import parse_syllable

        runs: list[list[tuple[str, tuple[str, ...]]]] = [[]]
        self._tones = {}
        if before is not None:
            runs[0].append(before[:2])
            self._tones[before[0]] = before[2]
        for seg in segments:
            syls = [parse_syllable(r) for r in seg.reading] if seg.kind == "zh" and not seg.typo else []
            if not syls or len(syls) != len(seg.text) or any(x is None for x in syls):
                runs.append([])
                continue
            runs[-1].append((seg.text, tuple(x[0] for x in syls)))  # type: ignore[index]
            self._tones[seg.text] = tuple(x[1] or 0 for x in syls)  # type: ignore[index]
        # what this commit counted of each pair: (a, b) -> [(scope, amount)]; merging moves it along
        self._this_bi: dict[tuple, list[tuple[Scope, float]]] = defaultdict(list)
        for table, key, scope, amount, _ in self._journal or ():
            if table is self.bi and amount > 0:
                self._this_bi[key].append((scope, amount))
        for run in runs:
            j = 0
            while j < len(run) - 1:
                (a, ba), (b, bb) = run[j], run[j + 1]
                if len(a) + len(b) <= self._max_len(a, b) and self._is_word(a + b, ba + bb):
                    self._absorb(a, b)
                    self._tones[a + b] = self._tones.get(a, (0,) * len(a)) + self._tones.get(b, (0,) * len(b))
                    run[j : j + 2] = [(a + b, ba + bb)]
                else:
                    j += 1
            while len(run) >= 2:
                best: tuple[float, int] | None = None
                for j in range(len(run) - 1):
                    (a, ba), (b, bb) = run[j], run[j + 1]
                    if len(a) + len(b) > self._max_len(a, b) or self._is_word(a + b, ba + bb):
                        continue
                    odds = self._unit_odds(a, b, bb, self._total(self.bi, (a, b)), self._total(self.uni, a),
                                           self.config.candidate_prior if (a + b, ba + bb) in self.candidates else None)
                    if odds > 0 and (best is None or odds > best[0]):
                        best = (odds, j)
                if best is None:
                    break
                j = best[1]
                (a, ba), (b, bb) = run[j], run[j + 1]
                self._grow_word(a, ba, b, bb, register=a + b not in self.dissolved)
                run[j : j + 2] = [(a + b, ba + bb)]
                self._tones[a + b] = self._tones.get(a, (0,) * len(a)) + self._tones.get(b, (0,) * len(b))
        if runs[-1]:
            text, bases = runs[-1][-1]
            self.last_unit = (text, bases, self._tones.get(text, (0,) * len(text)))

    def _max_len(self, a: str, b: str) -> int:
        return MAX_PHRASE if a in self.grown or b in self.grown else MAX_GROWN

    def _move(self, table: Decayed, key: object, scope: Scope, amount: float) -> None:
        """Add (amount > 0) or take away, remembered so that undo_last_commit can put it back."""
        if amount > 0:
            table.add(key, scope, amount, self.clock, self.decay)
            self._moves.append((table, key, scope, amount))
        elif amount < 0:
            taken = table.subtract(key, scope, -amount, self.clock, self.decay)
            self._moves.append((table, key, scope, -taken))

    def _unmove(self) -> None:
        for item in reversed(self._moves):
            if item[0] == "back":
                self.dissolved.add(item[1])
                self.version += 1
                continue
            if item[0] == "word":
                _, word, entry = item
                if entry is None:
                    self._unregister(word)
                else:
                    self._register(word, *entry)  # (only words grown in this commit are put back here)
                continue
            table, key, scope, amount = item
            if amount > 0:
                table.subtract(key, scope, amount, self.clock, self.decay)
            else:
                table.add(key, scope, -amount, self.clock, self.decay)
        self._moves = []

    def _register(self, word: str, parts: tuple[str, ...], bases: tuple[str, ...], tones: tuple[int, ...] | None = None) -> None:
        """tones: as typed (0: left out, any); a grown word matches only those, not every tone of its sounds (在有 is not 載有)."""
        self.grown[word] = (parts, bases)
        entries = self.words[bases]
        if not any(e.word == word for e in entries):
            entries.append(Entry(word, tones or (0,) * len(bases), self.composer(word, bases) if self.composer is not None else 0))
        for i in range(1, len(bases) + 1):
            self.prefixes.add(bases[:i])
        self.version += 1

    def _unregister(self, word: str) -> None:
        _, bases = self.grown.pop(word)
        entries = self.words.get(bases)
        if entries is not None:
            entries[:] = [e for e in entries if e.word != word]
            if not entries:
                del self.words[bases]
                self.prefixes = {b[:i] for b in self.words for i in range(1, len(b) + 1)}
        self.version += 1

    def _absorb(self, a: str, b: str) -> None:
        """a + b is already a word: what this commit counted of a followed by b is a time of that word (moved as _grow_word does,
        only this commit's: earlier times of a + b may have been other words)."""
        word = a + b
        # (what this commit counted of the word before a, or after b, stays with a and b: moving it to the word was measured
        # worse, 8 other users x 200: new words right the second time on 99.3% -> 96.7%, actions 3.485 -> 3.543)
        for scope, amount in self._this_bi.pop((a, b), ()):
            self._move(self.uni, word, scope, amount)
            self._move(self.uni, a, scope, -amount)
            self._move(self.uni, b, scope, -amount)
            self._move(self.bi, (a, b), scope, -amount)

    def _grow_word(self, a: str, ba: tuple[str, ...], b: str, bb: tuple[str, ...], register: bool = True) -> None:
        """a + b becomes a word. Counts are moved, not copied: every time b followed a (bi) is now a time of the word (its uni) and
        no longer a time of a or of b. Its prior is composing it (the entry's frequency), so what changes is that the user's evidence
        now counts against that small prior (_gain) instead of as a collocation."""
        word = a + b
        self._this_bi.pop((a, b), None)
        for scope, (v, t) in list(self.bi.data.get((a, b), {}).items()):
            x = v * self.decay ** (self.clock - t)
            self._move(self.uni, word, scope, x)
            self._move(self.uni, a, scope, -x)
            self._move(self.uni, b, scope, -x)
            self._move(self.bi, (a, b), scope, -x)
        if not register:  # a candidate of the dictionary that went grows back: a word of the dictionary again
            self.dissolved.discard(word)
            self._moves.append(("back", word, None))
            self.version += 1
            return
        self._register(word, (a, b), ba + bb, self._tones.get(a, (0,) * len(a)) + self._tones.get(b, (0,) * len(b)))
        self._moves.append(("word", word, None))
        self._promoted.append(word)

    def _dissolve(self, word: str, fade: bool = False) -> None:
        """A grown word goes back to its units, with its counts (the reverse of _grow_word): each time of the word is again a time
        of each unit and of each unit following the one before; what followed or came before it now follows or comes before its
        last or first unit. Words grown on it are now made of its units.
        fade (it went for lack of use, not removed by the user), a candidate from everyday text: the link between its first unit and
        the rest keeps the candidate's prior (floors): it is r times likelier than its two units one after the other in general
        text (the engine's LM adds that on top), so the rest after the first stays at least r times likelier."""
        parts, bases = self.grown[word]
        if fade:
            self._floor(word, bases, parts[0], parts[1] if len(parts) > 1 else "")
        self._split(word, parts)
        self._drop_grown(word)

    def _floor(self, word: str, bases: tuple[str, ...], first: str, second: str) -> None:
        """A candidate from everyday text went: the link between its first unit and the rest keeps the candidate's prior: it is r
        times likelier than its two units one after the other in general text (the engine's LM adds that on top), so the rest
        after the first stays at least r times likelier (floors)."""
        cand = self.candidates.get((word, bases))
        if cand is None or self.prior_cost is None or not second:
            return
        n = len(cand[1]) if word.startswith(cand[1]) and cand[1] != word else len(first)
        a, rest = word[:n], word[n:]
        apart = self.prior_cost(a, bases[:n]) + self.prior_cost(rest, bases[n:])
        if self.follow_ratio is not None:
            apart -= self.follow_ratio(a, rest)
        r = math.exp(apart - cand[0])
        if r > 1:
            self.floors[(first, second)] = max(self.floors.get((first, second), 0.0), r)

    def _dissolve_candidate(self, word: str, bases: tuple[str, ...]) -> None:
        """A candidate word of the dictionary goes for this user (_candidate_odds < 0), as a grown word does: its counts go back to
        its first unit and the rest, it is no longer a word (adjust), the link keeps its prior (_floor)."""
        first = self.candidates[(word, bases)][1]
        parts = (first, word[len(first):])
        self._floor(word, bases, *parts)
        self._split(word, parts)
        self.dissolved.add(word)
        self.version += 1

    def _split(self, word: str, parts: tuple[str, ...]) -> None:
        """word's counts go to its parts (see _dissolve)."""
        for scope, (v, t) in list(self.uni.data.get(word, {}).items()):
            x = v * self.decay ** (self.clock - t)
            self._move(self.uni, word, scope, -x)
            for u in parts:
                self._move(self.uni, u, scope, x)
            for u, w in zip(parts, parts[1:]):
                self._move(self.bi, (u, w), scope, x)
        for key in [k for k in self.bi.data if isinstance(k, tuple) and word in k]:
            to = (key[0], parts[0]) if key[1] == word else (parts[-1], key[1])
            for scope, (v, t) in list(self.bi.data.get(key, {}).items()):
                x = v * self.decay ** (self.clock - t)
                self._move(self.bi, key, scope, -x)
                self._move(self.bi, to, scope, x)

    def _drop_grown(self, word: str) -> None:
        parts, _ = self.grown[word]
        self._unregister(word)
        for w, (ps, bs) in list(self.grown.items()):
            if word in ps:
                self.grown[w] = (tuple(x for p in ps for x in (parts if p == word else (p,))), bs)

    # ---- Forgetting and undo ----

    def forget(self, word: str, penalties: bool = True) -> None:
        """Forget a learned word: counts, collocations and user words are all removed, and (penalties) that it was rejected before."""
        self.version += 1
        self.uni.remove(lambda k: k == word)
        self.bi.remove(lambda k: isinstance(k, tuple) and word in k)
        self.tri.remove(lambda k: word in k)
        self.typo_word.remove(lambda k: k[0] == word)
        if penalties:
            self.neg_uni.remove(lambda k: k == word)
            self.neg_bi.remove(lambda k: word in k)
            self.neg_typo_word.remove(lambda k: k[0] == word)
        if word in self.grown:
            self._drop_grown(word)
        self.floors = {k: v for k, v in self.floors.items() if word not in k}
        self.term_sources.pop(word, None)
        self.topics.forget(word)
        self.symbol_picks.pop(word, None)
        self.term_owned.discard(word)
        self.en_words.discard(word.lower())
        for bases in list(self.words):
            self.words[bases] = [e for e in self.words[bases] if e.word != word]
            if not self.words[bases]:
                del self.words[bases]
        self.prefixes = {b[:i] for b in self.words for i in range(1, len(b) + 1)}

    def undo_last_commit(self, clock: float | None = None) -> bool:
        """Undo the last commit's learning (Ctrl+Backspace). clock: when that commit was; the model is shared by all windows, so if another one
        has committed since, nothing is done (returns False)."""
        if clock is not None and clock != self.clock:
            return False
        self.version += 1
        self._unmove()  # growing came after the counts of this commit: taken back first
        for table, key, scope, amount, clock in reversed(self._last_journal):
            if isinstance(table, Decayed):  # never below 0: the word may have been forgotten since
                table.subtract(key, scope, amount * self.decay ** (self.clock - clock), self.clock, self.decay)
        self._last_journal.clear()  # in place: the session's record of this commit has the same list
        for counts, key, w in self._session_journal:
            counts[key] = max(0.0, counts.get(key, 0.0) - w)
        self._session_journal = []
        self._promoted = []
        for undo in reversed(self._undo):
            undo()
        self._undo = []
        if self._last_entry is not None:
            if any(e is self._last_entry for e in self.history_new):
                self.history_new = [e for e in self.history_new if e is not self._last_entry]
            else:  # already in the database
                self.history_undone.append(self._last_entry["time"])
            self._last_entry = None
        return True

    def undo_items(self, items: list, words: list[str] = ()) -> None:  # type: ignore[assignment]
        """Undo one learning record (the items in history.py): subtract back according to time decay. ("phrase" items and words are
        from versions that learned words: those words are removed.)"""
        self.version += 1
        kept, self._undo = self._undo, []  # (not part of the last commit)
        self._unfold([(self.bi, _dec(k), (app, ctx), amount, clock) for name, k, app, ctx, amount, clock in items if name == "bi"])
        self._undo = kept
        for name, key, app, ctx, amount, clock in items:
            if name == "phrase":
                if key not in self.term_sources:
                    self.remove_user_word(key)
                continue
            table = getattr(self, name, None)
            if isinstance(table, Decayed):
                table.subtract(_dec(key), (app, ctx), amount * self.decay ** (self.clock - clock), self.clock, self.decay)
        for w in words:
            if w in self.grown:
                self._dissolve(w)
            elif w not in self.term_sources:
                self.forget(w)

    # ---- Saving ----

    def to_json(self) -> dict:
        def dump(t: Decayed) -> list:
            return [[_enc(k), [[s[0], s[1], v[0], v[1]] for s, v in scopes.items()]] for k, scopes in t.data.items()]

        return {
            "version": 1,
            "config": asdict(self.config),
            "clock": self.clock,
            "tables": {n: dump(getattr(self, n)) for n in TABLE_NAMES},
            "words": [[list(b), e.word, list(e.tones), e.freq] for b, es in self.words.items() for e in es
                      if e.word not in self.triggers],
            "term_sources": {w: sorted(p) for w, p in self.term_sources.items()},
            "term_owned": sorted(self.term_owned),
            "grown": [[w, list(ps), list(bs)] for w, (ps, bs) in self.grown.items()],
            "floors": [[a, b, r] for (a, b), r in self.floors.items()],
            "dissolved": sorted(self.dissolved),
            "session_ll": list(self.session_ll),
            "retyped": list(self.retyped),
            "topics": self.topics.dump(),
            "en_words": sorted(self.en_words),
            "symbol_picks": self.symbol_picks,
            "symbol_stats": self.symbol_stats,
            "spell_ignored": self.spell_ignored,
            "word_ask": self.word_ask,
            "online": self.online.dump(),
            "completion": self.completion.dump(),
        }

    def drop_learned_words(self, words) -> None:
        """Words an earlier version learned on its own (wordscore.py, picks promoted to words): no longer kept as words; their counts stay."""
        for w in words:
            if w not in self.term_sources:
                self.remove_user_word(w)

    @classmethod
    def from_json(cls, data: dict) -> UserModel:
        m = cls(LearnConfig.from_saved(data["config"]))
        m.clock = data["clock"]
        for name, rows in data["tables"].items():
            t: Decayed = getattr(m, name)
            for k, scopes in rows:
                for app, ctx, v, clock in scopes:
                    t.data[_dec(k)][(app, ctx)] = [v, clock]
        for bases, word, tones, freq in data["words"]:
            m.words[tuple(bases)].append(Entry(word, tuple(tones), freq))
            for i in range(1, len(bases) + 1):
                m.prefixes.add(tuple(bases[:i]))
        m.term_sources = {w: set(p) for w, p in data.get("term_sources", {}).items()}
        m.term_owned = set(data.get("term_owned", []))
        m.grown = {w: (tuple(ps), tuple(bs)) for w, ps, bs in data.get("grown", [])}
        m.floors = {(a, b): r for a, b, r in data.get("floors", [])}
        m.dissolved = set(data.get("dissolved", []))
        ll = data.get("session_ll")
        if ll and len(ll) == len(m.session_ll):
            m.session_ll = list(ll)
        m.retyped = list(data.get("retyped", m.retyped))
        m.drop_learned_words(data.get("auto_words", ()))
        m.topics.load(data.get("topics", {}))
        m.en_words = set(data.get("en_words", []))
        m.symbol_picks = dict(data.get("symbol_picks", {}))
        m.symbol_stats = {k: list(v) for k, v in data.get("symbol_stats", {}).items()}
        m.spell_ignored = dict(data.get("spell_ignored", {}))
        m.word_ask = dict(data.get("word_ask", {}))
        m.online = OnlineWeights.from_dump(data.get("online"))
        m.completion = CompletionModel.from_dump(data.get("completion"))
        m.completion.session_of = m._session_key
        return m

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_json(), ensure_ascii=False), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> UserModel:
        return cls.from_json(json.loads(Path(path).read_text(encoding="utf-8")))


def _enc(k: object) -> object:
    return [_enc(x) for x in k] if isinstance(k, tuple) else k


def _dec(k: object) -> object:
    return tuple(_dec(x) for x in k) if isinstance(k, list) else k


def is_english_word(word: str) -> bool:
    """English words (user words, project words): start with an English letter, only alphanumerics, 2-24 characters."""
    return 2 <= len(word) <= 24 and word.isascii() and word[0].isalpha() and word.isalnum()
