"""Project terms as a soft gate: how probable it is that the window being typed in is about a project, judged from the terms typed there.

Terms belong to a topic = (project, category); the categories come from the project's .monkime folder (termfiles.py).

For every window we keep the evidence for each project. A typed term w adds (part of) its log likelihood ratio,

    log P(w | this project) - log P(w | any text)

so what counts is P(project | w), not that w is on the list: 組字區 is never seen elsewhere (strong evidence), 設定 is seen everywhere (none).
P(w | any text) is the frequency in the general word lists; P(w | project) assumes that TERM_SHARE of the text is terms, all equally frequent.
Together with the prior this gives P(project | what was typed lately); projects compete, so a term that several have settles little.
Evidence halves every HALF_COMMITS commits and every HALF_SECONDS seconds. An agent that has registered for the project in this window
(pime/agents.py) makes it certain from the start. Within a project, a category whose terms were typed is ahead of the others.

Relevance (0 to 1) only ever makes terms cheaper: the project is a second source of words next to general text (UserModel._gain). Making the terms of irrelevant projects more expensive was measured and
is worse than leaving them alone (docs/project-words.md), and a term that can always be typed is also how a project gets noticed without an agent.

The evidence is kept in memory only; what is saved are the terms, their topics and aliases.
"""

from __future__ import annotations

import math
import re
import time
from collections import Counter
from collections.abc import Callable, Iterable

UNSEEN = 18.0  # -log P of a word that the general word lists do not have
TERM_SHARE = 0.1
MIN_TERMS = 300  # a project with fewer terms is treated as if it had this many
TEMPER = 0.5  # part of the log likelihood ratio that counts: terms of a text are not independent of each other
OTHER_WORD = 0.1  # taken off for every other word (2 characters): text about a project has its terms in it
MAX_WEIGHT = 4.0  # most that one term can add
MAX_EVIDENCE = 8.0  # of the leading project; the others keep their distance to it
PRIOR = -3.0  # log odds of a project before anything was typed
HALF_COMMITS = 40.0
HALF_SECONDS = 1800.0
WINDOWS = 64  # windows remembered
ACTIVE = 0.5  # from this relevance on an English term is completed and used for spelling

Topic = tuple[str, str]  # (project, category; "" = none)
_HAN = re.compile(r"[一-鿿]+")
_RUN = re.compile(r"[A-Za-z0-9]+")
_PARTS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z0-9]+")


class Topics:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.time = clock
        self.terms: dict[str, dict[str, list[str]]] = {}  # word -> project -> categories
        self.general: dict[str, float] = {}  # word -> -log P in general text (missing: the word lists do not have it)
        self.aliases: dict[str, dict[str, str]] = {}  # project -> other way to say it -> term
        self._heat: dict[object, dict[tuple, list[float]]] = {}  # window -> (project,) or (project, category) -> [evidence, commit clock, time]
        self._index: tuple[Counter, list[str], set[str]] | None = None  # terms per project, Chinese terms (longest first), English terms

    # ---- Terms ----

    def add(self, project: str, word: str, categories: Iterable[str] = ("",), general: float | None = None, alias_of: str | None = None) -> None:
        self._index = None
        self.terms.setdefault(word, {})[project] = sorted(set(categories)) or [""]
        if general is None:
            self.general.pop(word, None)
        else:
            self.general[word] = general
        of = self.aliases.setdefault(project, {})
        of.pop(word, None)
        if alias_of and alias_of != word:
            of[word] = alias_of
        if not of:
            del self.aliases[project]

    def drop(self, project: str, word: str) -> None:
        self._index = None
        mine = self.terms.get(word)
        if mine is not None:
            mine.pop(project, None)
            if not mine:
                del self.terms[word]
                self.general.pop(word, None)
        of = self.aliases.get(project)
        if of is not None:
            for a in [a for a, main in of.items() if word in (a, main)]:
                del of[a]
            if not of:
                del self.aliases[project]

    def forget(self, word: str) -> None:
        for project in list(self.terms.get(word, ())):
            self.drop(project, word)

    def _indexed(self) -> tuple[Counter, list[str], set[str]]:
        if self._index is None:
            sizes = Counter(p for ps in self.terms.values() for p in ps)
            chinese = sorted((w for w in self.terms if not w.isascii()), key=len, reverse=True)
            self._index = sizes, chinese, {w for w in self.terms if w.isascii()}
        return self._index

    def weight(self, word: str, project: str) -> float:
        """How much typing this term says for the project: at most MAX_WEIGHT, below 0 for a word that is more common in any text."""
        in_project = math.log(max(self._indexed()[0][project], MIN_TERMS) / TERM_SHARE)
        return min(MAX_WEIGHT, TEMPER * (self.general.get(word, UNSEEN) - in_project))

    # ---- Relevance ----

    def _evidence(self, heat: dict, key: tuple, clock: float, now: float) -> float:
        cell = heat.get(key)
        if cell is None:
            return 0.0
        return cell[0] * 0.5 ** (max(0.0, clock - cell[1]) / HALF_COMMITS + max(0.0, now - cell[2]) / HALF_SECONDS)

    def level(self, topic: Topic, window: object, clock: float, agents: frozenset[str] = frozenset()) -> float:
        """P(project | typed in this window lately), less for a category of which nothing was typed."""
        project, _ = topic
        if project in agents:
            return 1.0
        heat = self._heat.get(window)
        if not heat or (project,) not in heat:
            return 0.0
        now = self.time()
        odds = {k[0]: math.exp(PRIOR + self._evidence(heat, k, clock, now)) for k in heat if len(k) == 1}
        share = odds[project] / (1.0 + sum(odds.values()))
        return share * (1.0 - 0.5 * math.exp(-self._evidence(heat, topic, clock, now)))

    def source(self, word: str, window: object, clock: float, agents: frozenset[str] = frozenset()) -> tuple[float, float]:
        """(relevance of its best topic, P(word | a term is typed here)): every project counts by how probable it is, its terms are equally frequent."""
        best = chance = 0.0
        sizes = self._indexed()[0]
        for p, cats in self.terms.get(word, {}).items():
            r = max(self.level((p, c), window, clock, agents) for c in cats)
            best = max(best, r)
            chance += r / max(sizes[p], MIN_TERMS)
        return best, chance

    def found(self, text: str) -> list[str]:
        """The terms in a text; inside a longer term a shorter one does not count."""
        _, chinese, english = self._indexed()
        out = []
        for w in chinese:
            if w in text:
                out.append(w)
                text = text.replace(w, " ")
        if english:
            runs = _RUN.findall(text)
            words = {w.lower() for w in runs} | {p.lower() for w in runs for p in _PARTS.findall(w)}  # also pieces of identifiers
            out += [w for w in english if w.lower() in words]
        return out

    def hit(self, text: str, window: object, clock: float) -> Callable[[], None] | None:
        """One commit in this window. Returns how to undo it, or None if it said nothing about any project."""
        if not self.terms:
            return None
        gain: dict[tuple, float] = {}
        size: dict[str, float] = {}  # project -> how many words of the text are its terms
        words = sum(len(r) / 2 for r in _HAN.findall(text)) + sum(1 for _ in _RUN.findall(text))
        for w in self.found(text):
            for p, cats in self.terms[w].items():
                g = self.weight(w, p)
                gain[(p,)] = gain.get((p,), 0.0) + g
                if g > 0:
                    for c in cats:
                        gain[(p, c)] = gain.get((p, c), 0.0) + g
                size[p] = size.get(p, 0.0) + len(w) / 2
        if not gain and not self._heat.get(window):
            return None
        heat = self._heat.pop(window, {})
        self._heat[window] = heat  # most recently used goes last
        while len(self._heat) > WINDOWS:
            del self._heat[next(iter(self._heat))]
        before = dict(heat)
        now = self.time()
        new = {k: self._evidence(heat, k, clock, now) + gain.get(k, 0.0) for k in {**heat, **gain}}
        for k in new:
            if len(k) == 1:
                new[k] -= OTHER_WORD * max(0.0, words - size.get(k[0], 0.0))
        over = max(0.0, max((e for k, e in new.items() if len(k) == 1), default=0.0) - MAX_EVIDENCE)
        heat.clear()
        for k, e in new.items():
            e = e - over if len(k) == 1 else min(e, MAX_EVIDENCE)
            if e > 0.01:
                heat[k] = [e, clock, now]

        def undo() -> None:
            heat.clear()
            heat.update(before)

        return undo

    # ---- Saving ----

    def dump(self) -> dict:
        return {"terms": self.terms, "general": self.general, "aliases": self.aliases}

    def load(self, data: dict) -> None:
        self.terms = {w: {p: list(c) for p, c in ps.items()} for w, ps in data.get("terms", {}).items()}
        self.general = dict(data.get("general", {}))
        self.aliases = {p: dict(a) for p, a in data.get("aliases", {}).items()}
        self._index = None
