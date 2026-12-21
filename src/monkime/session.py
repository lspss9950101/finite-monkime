"""Session state machine: the frontend maps keystrokes to actions; Session carries out the actions and maintains the composition state.

The engine only understands actions (see docs/keys.md); which key maps to which action is decided by the frontend or the settings file.

State:
- keys: keystrokes in the composition area
- constraints: confirmed segmentation (characters the user picked, word breaks the user adjusted)
- cursor: start of the current segment (a keystroke position)
- candidates: the candidate list (only while it is open) and the highlighted position
"""

from __future__ import annotations

import itertools
import logging
import re
import math
from dataclasses import dataclass, field, replace
from typing import Callable

from .bopomofo import KEY_TO_SYMBOL, KEY_TO_TONE, keys_to_display, keys_to_zhuyin
from .aftercommit import Fix, Recent, items_of, rejections_of
from .engine import PUNCT_RUN, Candidate, Constraint, Engine, Segment
from .learning import UserModel
from .spacing import SpacingPolicy, edge_lang, render, text_lang
from .typinglog import Report

BEFORE = 24  # document text before the composition handed to the engine (Chinese words use up to 3 characters, English parts of a word up to 24)
# Tab on punctuation cycles the forms of the key it was typed with: the full-width form (Ctrl+key) -> the half-width form -> the key without
# Shift, when that is a Bopomofo key (ㄝㄡㄤㄥㄅㄞㄢ) and so can't be typed in Chinese mode (？ ? /). Per key and Shift layer, so , is in
# two cycles (，, and 《<,): the cycle is the one of the key typed (a typed Bopomofo key is not punctuation and keeps the usual cycle)
PUNCT_CYCLES = (
    "，,", "。.", "；;", "、'", "「[", "」]",  # Ctrl+key / key
    "《<,", "》>.", "：:;", "？?/", "！!1", "（(9", "）)0", "『{", "』}",  # Ctrl+Shift+key / Shift+key / key
)
log = logging.getLogger("monkime.session")
PAGE_SIZE = 9
_SESSION_IDS = itertools.count(1)


@dataclass
class Committed:
    text: str
    segments: list[Segment]
    manual: set[int]
    rejected: list[tuple[str | None, Segment]]
    prev: str | None
    clock: float | None = None  # UserModel.clock of this commit
    keys: str = ""
    journal: list[tuple] = field(default_factory=list)  # what it taught (UserModel.last_journal)
    first_ok: bool = False  # sent without any change, and no mistake found since
    tried: set[int] = field(default_factory=set)  # segments that were looked up in the candidate list

    def replaced(self, seg: int) -> list[str]:
        """The automatic results that were replaced by a pick here."""
        return [s.text for _, s in self.rejected if s.start == self.segments[seg].start]


_HAN = re.compile(r"[\u3400-\u9fff]")


@dataclass
class Dropped:
    """A word that was looked up in the candidate list and then deleted while composing: what was wanted was not there."""

    start: int
    keys: str
    text: str
    reading: tuple[str, ...]
    rejected: list[tuple[str | None, Segment]]  # what the pick replaced


@dataclass
class View:
    """For display by the frontend."""

    text: str
    segments: list[Segment]
    cursor: int  # index of the current segment in segments
    candidates: list[Segment] | None = None
    highlight: int = 0
    picking: bool = False


@dataclass
class _Erased:
    """What one run of Backspaces took away while composing: the keys from start on and the text shown for them."""

    start: int
    keys: str
    text: str
    words: list[tuple[str | None, Segment, _Erased]] = field(default_factory=list)  # the words any of it was in: the text before, the word, its keys

    def typed_again(self, keys: str) -> int | None:
        """Where the same sounds typed again end (tones left out the first time may have been added); None if they are not there."""
        i = self.start
        for k in self.keys:
            while i < len(keys) and keys[i] != k and keys[i] in KEY_TO_TONE and i > self.start:
                i += 1
            if i >= len(keys) or keys[i] != k:
                return None
            i += 1
        if i < len(keys) and keys[i] in KEY_TO_TONE and self.keys[-1] not in KEY_TO_TONE:
            i += 1
        return i


@dataclass
class _Selection:
    """Shift+arrow selection: units are the character boundaries (keystroke positions) at the start of selection; the range is [units[lo], units[hi]),
    the anchor (the character before the insertion point) is [units[anchor], units[anchor + 1]), always one end of the range."""

    keys: str
    caret: int | None
    units: list[int]
    anchor: int
    lo: int
    hi: int
    segs: list[Segment] = field(default_factory=list)  # the segments when the selection started: what is shown stays these (#15)
    base: list = field(default_factory=list)  # the constraints when the selection started (outside the range they come back on a pick)


_KEY_CYCLE = {ch: c for c in PUNCT_CYCLES for ch in c if keys_to_zhuyin(ch) is None}  # punctuation key typed -> its cycle


def _next_form(key: str, ch: str) -> str:
    cycle = _KEY_CYCLE[key]
    return cycle[(cycle.index(ch) + 1) % len(cycle)]


@dataclass
class Session:
    engine: Engine
    user: UserModel | None = None
    keys: str = ""
    constraints: list[Constraint] = field(default_factory=list)
    manual: set[tuple[int, int]] = field(default_factory=set)  # manually picked (start, end)
    rejected: list[tuple[str | None, Segment]] = field(default_factory=list)
    # keystrokes before each consecutive backspace (typo -> backspace -> correct: when committed, the typo habit is learned from here)
    retyped_from: list[str] = field(default_factory=list)
    _backspacing: bool = False
    _before_erasing: tuple | None = None  # (keys, [(start, end, character)]) when the current run of Backspaces began
    erased: list[_Erased] = field(default_factory=list)  # deleted while composing: not the first choice when typed again (_avoid)
    cursor: int = 0  # a keystroke position inside the current segment (decides which segment is the "current segment")
    caret: int | None = None  # insertion point (keystroke position, on a syllable boundary); None means at the end
    candidates: list[Segment] | None = None
    highlight: int = 0
    picking: bool = False
    prev_context: str | None = None  # last word before the composition area (the end of the last commit, or the text before the cursor)
    context_text: str = ""  # text already committed before the composition area (last 64 characters); the reranking model uses it as context
    after_text: str = ""  # a few characters of the document right after the composition area (only if the program tells)
    adjacent: bool = False  # context_text directly precedes the insertion point (no key that moves the caret since the last commit)
    here: int = 64  # how many characters at the end of context_text are known to be one piece of text (the caret may have moved in between)
    _toned_en: tuple[str, int] | None = None  # the last tone key was typed when the keys before it ended in an English word: they, its start
    _unit: tuple | None = None  # the last word committed (UserModel.last_unit): the next commit may go on from it
    last_commit: Committed | None = None
    recent: Recent = field(default_factory=Recent)  # follows deletions in the document after a commit
    looked: set[tuple[int, int]] = field(default_factory=set)  # ranges whose candidate list was opened
    dropped: list[Dropped] = field(default_factory=list)
    learn_after: bool = True  # learn from a word deleted after the commit and typed again
    _best: Candidate | None = None
    # typing log (typinglog.py): edit counts during composition and problems worth analyzing; handed to report_sink on commit or abandon
    report_sink: Callable[[Report], None] | None = None
    learning: bool = True  # False while the tutorial is being typed: nothing is learned or counted
    _rep: Report = field(default_factory=Report)
    _seg_snapshot: list[tuple[int, int, str]] | None = None  # automatic segmentation before the first segment change
    _resize_span: tuple[int, int] | None = None
    _n_reverted: int = 0  # corrections in this sentence that were replaced (for engine.typo_rate)
    _sel: _Selection | None = None  # Shift+arrow selection (see _select_move)
    _pick_explicit: bool = False  # while holding to pick: a number key was pressed (so item 1 is also a pick, not a cancel)
    _phrase_parts: dict[str, list[Segment]] = field(default_factory=dict)  # segments of a whole-range candidate (whole-range conversion)
    # number of this session (for the session layer of punctuation habits in the user model)
    session_id: int = field(default_factory=lambda: next(_SESSION_IDS))

    def __post_init__(self) -> None:
        if self.user is not None and self.user.general is None:
            self.user.general = self.engine.general_cost
        if self.user is not None:
            self.user.set_composer(self.engine.composed_freq, self.engine.prior_cost, self.engine.has_word, self.engine.follow_ratio)
            self.user.candidates = self.engine.candidates()

    # ---- Queries ----

    @property
    def best(self) -> Candidate:
        if self._best is None:
            self._best = self.engine.convert(
                self.keys, n=1, constraints=self.constraints, scorer=self.user, prev=self.prev_context,
                context=self.context_text, before=self.text_before()[-BEFORE:],
                after=self.after_text, avoid=self._avoid(),
            )[0]
        return self._best

    def _avoid(self) -> tuple[tuple[int, str], ...]:
        if not self.learn_after:
            return ()
        out = [(0, t) for t in self.recent.deleted()]
        for d in self._dropped_again():
            out += [(d.start, t) for t in (d.text, *(s.text for _, s in d.rejected))]
        if self.avoid_erased and self.erased and (cost := self._retype_cost()) > 0:
            share = cost / self.engine.config.avoid_cost
            # not the whole word a deleted character was a part of (在學): no more sentences came out right, and more right ones changed
            out += [(e.start, e.text, share) for e in self.erased if e.typed_again(self.keys) is not None]
        return tuple(dict.fromkeys(out))

    def _retype_cost(self) -> float:
        return self.user.retype_cost() if self.user is not None else self.engine.config.avoid_cost / 2

    def _learn_retyped(self) -> None:
        """Before a commit is cleared: was what was deleted and typed again wrong after all? (UserModel.retype_cost)"""
        kept = changed = 0
        chars = self._characters() if self.erased else []
        for at in {e.start for e in self.erased}:
            again = [(e, end) for e in self.erased if e.start == at and (end := e.typed_again(self.keys)) is not None]
            if again:  # the first time it was deleted is the one that says whether what was shown was wrong
                e, end = again[0]
                same = "".join(c[2] for c in chars if c[0] >= at and c[1] <= end) == e.text
                kept, changed = kept + same, changed + (not same)
        self.user.observe_retyped(kept, changed)  # type: ignore[union-attr]

    def _dropped_again(self) -> list[Dropped]:
        """Dropped words whose keystrokes are there again."""
        return [d for d in self.dropped if self.keys.startswith(d.keys, d.start)]

    def _tried(self, seg: Segment) -> bool:
        return seg.kind == "zh" and any(a < seg.end and b > seg.start for a, b in self.looked)

    def segments(self) -> list[Segment]:
        return self.best.segments

    @property
    def text(self) -> str:
        """The text actually output (spaces at Chinese-English boundaries are handled according to the user's habit; see spacing.py)."""
        policy = self.spacing_policy()
        return render(self.segments(), self.keys, policy) + (" " if policy.tail else "")

    def spacing_policy(self) -> SpacingPolicy:
        """How spaces at Chinese-English boundaries are output (spacing.py): the user's habit or setting, plus a space before (after)
        the composition when the document text right next to it is the other language and spaces are being added (#5)."""
        policy = self.user.spacing_policy() if self.user is not None else SpacingPolicy()
        segs = self.segments()
        if not policy.auto_insert or not segs:
            return policy
        first, last = edge_lang(segs[0]), edge_lang(segs[-1])
        before = text_lang(self.context_text, True) if self.adjacent else None
        after = text_lang(self.after_text, False)
        lead = first is not None and before is not None and before != first
        tail = last is not None and after is not None and after != last
        return replace(policy, lead=lead, tail=tail) if lead or tail else policy

    def cursor_index(self) -> int:
        segs = self.segments()
        for i, s in enumerate(segs):
            if s.start <= self.cursor < s.end:
                return i
        return max(len(segs) - 1, 0)

    def current_segment(self) -> Segment | None:
        """The segment holding the character before the insertion point; None at the very start (nothing is before it, so nothing is selected)."""
        segs = self.segments()
        if not segs or self.caret == 0:
            return None
        return segs[self.cursor_index()]

    def caret_pos(self) -> int:
        return len(self.keys) if self.caret is None else min(self.caret, len(self.keys))

    def units(self) -> list[int]:
        """Positions where the insertion point can stop: segment boundaries, plus the boundary of each syllable inside a Chinese segment (ascending, including 0 and the end)."""
        bounds = {0, len(self.keys)}
        for seg in self.segments():
            bounds.update((seg.start, seg.end))
            if seg.kind != "zh" or len(seg.reading) < 2:
                continue
            pos, inner = seg.start, []
            for syl in seg.reading:  # cut the keystrokes by the syllables actually typed: a syllable's symbol count, plus a tone key typed after it, count together
                pos += sum(1 for ch in syl if ch not in "ˉˊˇˋ˙")
                if pos < seg.end and self.keys[pos] in KEY_TO_TONE:
                    pos += 1
                inner.append(pos)
            if pos == seg.end:  # if it does not line up (should not happen), use only the segment boundaries
                bounds.update(inner)
        return sorted(bounds)

    def caret_text_pos(self) -> int:
        """Position of the insertion point in the composition text (in characters)."""
        caret = self.caret_pos()
        segs = self.segments()
        policy = self.spacing_policy()
        done = [s for s in segs if s.end <= caret]
        pos = len(render(done, self.keys, policy))
        inside = next((s for s in segs if s.start < caret < s.end), None)
        if inside is not None and inside.kind == "zh":  # in a Chinese segment, one character per syllable
            if len(done) < len(segs) and done and render(segs[: len(done) + 1], self.keys, policy)[pos:pos + 1] == " ":
                pos += 1
            pos += sum(1 for u in self.units() if inside.start < u <= caret)
        return min(pos, len(self.text))

    def _set_caret(self, pos: int) -> None:
        self._picked = None
        self.caret = None if pos >= len(self.keys) else pos
        self.cursor = max(pos - 1, 0)  # current segment: the segment containing the character before the insertion point

    def view(self) -> View:
        return View(self.text, self.segments(), self.cursor_index(), self.candidates, self.highlight, self.picking)

    def _changed(self) -> None:
        self._picked = None
        self._best = None
        self.candidates = None
        self.highlight = 0
        self.picking = False

    def _prev_of(self, seg: Segment) -> str | None:
        prev = self.prev_context
        for s in self.segments():
            if s.start >= seg.start:
                break
            if s.kind not in ("space", "raw"):
                prev = s.text
        return prev

    # ---- Input ----

    def type(self, key: str) -> None:
        self._note_erased()
        self._backspacing = False
        if not self.keys:
            self.recent.cut_selection()  # typing replaces what is selected in the document
        at = self.caret_pos()
        if key in KEY_TO_TONE and self.caret is None and self._best is not None and self._best.segments:
            seg = self._best.segments[-1]
            self._toned_en = (self.keys, seg.start) if seg.kind == "en" else None
        self.keys = self.keys[:at] + key + self.keys[at:]
        self._shift(at, at, len(key))
        self._set_caret(at + len(key))
        self._changed()

    def _shift(self, start: int, end: int, delta: int) -> None:
        """Replace keystrokes [start, end) with end-start+delta keystrokes (for an insertion, start == end): the constraints after it move along, and those touched are dropped.

        If the insertion point is exactly at the end of a constraint, the constraint stays unchanged (the new keys come after it); exactly at its start, the whole thing moves later.
        """
        def keep(a: int, b: int) -> bool:
            return b <= start or a >= end

        def move(a: int, b: int) -> tuple[int, int]:
            return (a + delta, b + delta) if a >= end else (a, b)

        self.constraints = [
            replace(c, start=move(c.start, c.end)[0], end=move(c.start, c.end)[1])
            for c in self.constraints if keep(c.start, c.end)
        ]
        self.manual = {move(a, b) for a, b in self.manual if keep(a, b)}
        self.looked = {move(a, b) for a, b in self.looked if keep(a, b)}

    def backspace(self) -> None:
        """At the end: delete the previous character. A syllable whose tone has been typed is deleted whole (like ordinary Bopomofo); a syllable still being typed (no tone key yet) is deleted keystroke by keystroke.
        A tone key that did not end a syllable (envi3: it turned English into Bopomofo; s3: ㄋˇ is none) is deleted alone, so what was there comes back.
        In the middle of a sentence: with the insertion point at a word boundary (where the arrow keys stop), delete the previous word; with Ctrl+arrow stopped in the middle of a word, delete one character."""
        if not self.keys:
            return
        if not self._backspacing:
            self._backspacing = True
            self.retyped_from = [*self.retyped_from[-4:], self.keys]
            self._before_erasing = (self.keys, self._characters(), self.segments(), self.prev_context)
        if self._delete_selection():
            return
        at = self.caret_pos()
        if at == 0:
            return
        if self.caret is None and (self.keys[at - 1] not in KEY_TO_TONE or self._stray_tone(at)):
            start = at - 1  # a half-typed syllable or English: one keystroke
        else:
            bounds = self._word_bounds()
            if self.caret is not None and at in bounds:
                start = max(b for b in bounds if b < at)
            else:
                start = max(u for u in self.units() if u < at)
            if self.caret is None:
                self._rep.retypes += 1
            else:
                self._rep.mid_deletes += 1
        self._delete(start, at)

    def _stray_tone(self, at: int) -> bool:
        """The tone key before at was not the end of a syllable typed on purpose."""
        start = max(u for u in self.units() if u < at)
        if self._toned_en is not None and self._toned_en[0] == self.keys[: at - 1] and self._toned_en[1] < start:
            return True  # in the middle of an English word (a whole syllable that happens to look like one, sup4, is a syllable)
        base = KEY_TO_SYMBOL.get(self.keys[start]) if at - start == 2 else None
        return base is not None and base not in self.engine.dict.syllables

    def _characters(self) -> list[tuple[int, int, str]]:
        """What is shown, cut as finely as it can be: the characters of Chinese words, other segments whole."""
        out = []
        units = self.units()
        for seg in self.segments():
            at = [seg.start, *(u for u in units if seg.start < u < seg.end), seg.end]
            if len(at) - 1 == len(seg.text):
                out += zip(at, at[1:], seg.text)
            else:
                out.append((seg.start, seg.end, seg.text))
        return out

    def _note_erased(self) -> None:
        """The run of Backspaces is over (something is typed): remember what it took away, with its first character whole."""
        if self._before_erasing is None:
            return
        old, chars, segs, prev = self._before_erasing
        self._before_erasing = None
        lo = self.caret_pos()
        hi = len(old) - (len(self.keys) - lo)
        gone = [c for c in chars if c[1] > lo and c[0] < hi]
        if gone and hi > lo and _HAN.search("".join(c[2] for c in gone)):
            words = []
            for seg in segs:
                if seg.kind == "zh" and seg.end > gone[0][0] and seg.start < gone[-1][1]:
                    words.append((prev, seg, _Erased(seg.start, old[seg.start : seg.end], seg.text)))
                if seg.kind not in ("space", "raw"):
                    prev = seg.text
            self.erased = [*self.erased[-4:],
                           _Erased(gone[0][0], old[gone[0][0] : gone[-1][1]], "".join(c[2] for c in gone), words)]

    def _delete_selection(self) -> bool:
        """Backspace or Delete with a range selected (Shift+arrow) deletes the range, to type it again in place."""
        sel = self.selection
        if sel is None:
            return False
        self._rep.mid_deletes += 1
        self._delete(*sel)
        return True

    def delete_forward(self) -> None:
        """Delete: delete the word after the insertion point (in the middle of a word, delete one character)."""
        if self._delete_selection():
            return
        at = self.caret_pos()
        if at >= len(self.keys):
            return
        self._rep.mid_deletes += 1
        bounds = self._word_bounds()
        stops = bounds if at in bounds else self.units()
        self._delete(at, min(u for u in stops if u > at))

    def _drop_tried(self, start: int, end: int) -> None:
        if not self.looked:
            return
        for seg in self.segments():
            if seg.start < end and seg.end > start and self._tried(seg):
                replaced = [(p, s) for p, s in self.rejected if s.start == seg.start]
                self.rejected = [(p, s) for p, s in self.rejected if s.start != seg.start]  # whether it was wrong is seen when it is typed again
                self.dropped = [*self.dropped[-4:], Dropped(seg.start, self.keys[seg.start : seg.end], seg.text, seg.reading, replaced)]

    def _delete(self, start: int, end: int) -> None:
        self._drop_tried(start, end)
        if start > 0 and end < len(self.keys):
            self._freeze_away_from(start, end)
        self.keys = self.keys[:start] + self.keys[end:]
        self._shift(start, end, start - end)
        self._set_caret(start)
        self._changed()

    def cut_tail(self, start: int) -> None:
        """Take away everything from start on (a trigger replaced by its phrase, pime/phrases.py); the words before it stay as shown."""
        taken = [(c.start, c.end) for c in self.constraints]
        for seg in self.segments():
            if seg.end <= start and seg.kind != "space" and not any(a < seg.end and seg.start < b for a, b in taken):
                self.constraints.append(Constraint(seg.start, seg.end, seg.text))
        end = len(self.keys)
        self.keys = self.keys[:start]
        self._shift(start, end, start - end)
        self.caret = None
        self._changed()

    def _freeze_away_from(self, start: int, end: int) -> None:
        """Delete in the middle and retype: segments far from the edit are fixed to their current characters (they do not change because of the retyping).
        Adjacent segments are not fixed: the retyped characters may form a word with them. Not counted as a manual pick (not learned)."""
        taken = [(c.start, c.end) for c in self.constraints]
        for seg in self.segments():
            if seg.end < start or seg.start > end:
                if seg.kind in ("space",) or any(a < seg.end and seg.start < b for a, b in taken):
                    continue
                self.constraints.append(Constraint(seg.start, seg.end, seg.text))

    def _word_bounds(self) -> list[int]:
        """Where the insertion point stops when moved with the arrow keys: segment (word) boundaries. Backspace and Delete in the middle of a sentence also go one word at a time."""
        return sorted({0, len(self.keys), *(b for seg in self.segments() for b in (seg.start, seg.end))})

    def caret_left(self, word: bool = True) -> None:
        """One word (segment) at a time; word=False: one character at a time (one syllable for Chinese).
        With a Shift+arrow range: to its left edge, and the selection ends (而偶 selected, ←: the very start, nothing selected)."""
        if (rng := self.selection) is not None:
            self._keep_selected_word()
            self._set_caret(rng[0])
            self.candidates = None
            return
        at = self.caret_pos()
        before = [u for u in (self._word_bounds() if word else self.units()) if u < at]
        if before:
            self._set_caret(before[-1])
            self.candidates = None

    def caret_right(self, word: bool = True) -> None:
        if self.selection is not None:  # the insertion point is already at the right edge of the range: only the selection ends
            self._keep_selected_word()
            self.candidates = None
            return
        at = self.caret_pos()
        after = [u for u in (self._word_bounds() if word else self.units()) if u > at]
        if after:
            self._set_caret(after[0])
            self.candidates = None

    def caret_home(self) -> None:
        self._keep_selected_word()
        self._set_caret(0)
        self.candidates = None

    def caret_end(self) -> None:
        self._keep_selected_word()
        self._set_caret(len(self.keys))
        self.candidates = None

    # ---- Segment movement and word breaking ----

    def cursor_left(self) -> None:
        i = self.cursor_index()
        if i > 0:
            self.cursor = self.segments()[i - 1].start
            self.candidates = None
            self._end_selection()

    def cursor_right(self) -> None:
        segs = self.segments()
        i = self.cursor_index()
        if i + 1 < len(segs):
            self.cursor = segs[i + 1].start
            self.candidates = None
            self._end_selection()

    def _resize(self, new_end: int) -> None:
        seg = self.current_segment()
        if seg is None or not (seg.start < new_end <= len(self.keys)):
            return
        self._rep.resizes += 1
        if self._seg_snapshot is None:
            self._seg_snapshot = [(g.start, g.end, g.text) for g in self.segments()]
        lo, hi = seg.start, max(seg.end, new_end)
        if self._resize_span is not None:
            lo, hi = min(lo, self._resize_span[0]), max(hi, self._resize_span[1])
        self._resize_span = (lo, hi)
        self.constraints = [
            c for c in self.constraints if c.end <= seg.start or c.start >= new_end
        ] + [Constraint(seg.start, new_end, None)]
        self.manual = {m for m in self.manual if m[1] <= seg.start or m[0] >= new_end}
        self._changed()

    def _boundaries_after(self, start: int, natural_only: bool = True) -> list[int]:
        """From start, the possible segment end points (word or syllable boundaries, English word endings); if there are none, a single keystroke."""
        cands = self.engine.span_candidates(self.keys, start, scorer=self.user)
        ends = {s.end for s in cands if s.kind != "raw"} or {s.end for s in cands}
        # Natural boundaries: after a tone key, after a non-Bopomofo key, or at the end of the composition area. When tones are typed, a cut in the middle of a syllable
        # (the "tone omitted" reading, e.g. ㄐㄧ|ㄚ) means nothing to the user; only when no tone is typed at all do we fall back to all boundaries
        natural = {
            e for e in ends
            if e == len(self.keys) or self.keys[e - 1] in KEY_TO_TONE or self.keys[e - 1] not in KEY_TO_SYMBOL
        }
        return sorted((natural if natural_only else set()) or ends)

    # Shift+←/→: select a range anchored on the character before the insertion point (the anchor is always one end of the range).
    # The first press shrinks to the anchor character; then it expands to one side, and in the opposite direction it first shrinks back to the anchor, then expands to the other side.
    # The range need not be one word (range constraint); ↓ lists the whole-range conversions.

    def shrink(self) -> None:
        """Shift+← (the action name is kept from the old version; custom keys still work)."""
        self._select_move(-1)

    def extend(self) -> None:
        """Shift+→。"""
        self._select_move(+1)

    @property
    def selection(self) -> tuple[int, int] | None:
        """Range selected by Shift+direction (keystroke positions); None if nothing is selected."""
        sel = self._active_selection()
        return (sel.units[sel.lo], sel.units[sel.hi]) if sel is not None else None

    def _active_selection(self) -> _Selection | None:
        sel = self._sel
        if sel is None or sel.keys != self.keys or sel.caret != self.caret:  # typing, deleting, or moving the insertion point ends the selection
            return None
        return sel

    def _select_units(self) -> list[int]:
        """Selection moves one character at a time: a Chinese syllable, or a whole English word or code snippet. A corrected single syllable (ㄨㄟㄓ read as 「追」)
        additionally gets the possible syllable boundaries inside it, so it can be split."""
        bounds = set(self.units())
        # Natural boundaries (after tone keys and non-Bopomofo keys): when tones are typed these are character boundaries; when the current conversion cut the syllables wrongly, the correct boundary can be selected
        bounds.update(p for p in range(1, len(self.keys))
                      if self.keys[p - 1] in KEY_TO_TONE or self.keys[p - 1] not in KEY_TO_SYMBOL)
        for seg in self.segments():
            if seg.kind != "zh" or len(seg.reading) != 1:
                continue
            typed = "".join(KEY_TO_SYMBOL.get(k, "") for k in self.keys[seg.start : seg.end])
            if seg.typo or typed != seg.reading[0].rstrip("ˉˊˇˋ˙"):  # corrected, or the keys were typed in a different order
                bounds.update(e for e in self._boundaries_after(seg.start, natural_only=False)
                              if seg.start < e < seg.end and self._syllable(seg.start, e) and self._syllable(e, seg.end))
        return sorted(bounds)

    def _syllable(self, a: int, b: int) -> bool:
        """Keys [a, b) read as one syllable as typed (no correction, not an abbreviation): ㄨㄟ|ㄓ can be split there; ㄧ|ㄐㄝ
        (ㄐㄝ is a syllable only when corrected) and ㄧㄐ|ㄝ (ㄧㄐ only as an abbreviation) cannot."""
        return any(c.end == b and c.kind == "zh" and not c.typo and len(c.reading) == 1
                   for c in self.engine.span_candidates(self.keys, a, scorer=self.user))

    def _select_move(self, d: int) -> None:
        sel = self._active_selection()
        if sel is None:
            units = self._select_units()
            if len(units) < 2:
                return
            caret = self.caret_pos()
            if caret == 0 and d < 0:
                return  # nothing before the insertion point
            a = max((i for i in range(len(units) - 1) if units[i] < caret), default=0)
            sel = self._sel = _Selection(self.keys, self.caret, units, a, a, a + 1, list(self.segments()), list(self.constraints))
            if caret == 0:  # Shift+→ at the very start: the first character, and the insertion point moves after it
                self._follow(sel)
                self._apply_selection(sel)
                return
            seg = self.current_segment()
            if self.select_first_word and seg is not None and seg.start in units and units[a + 1] == seg.end:
                sel.lo = units.index(seg.start)
                self._apply_selection(sel)
                return
            if seg is None or (seg.start, seg.end) != (units[a], units[a + 1]):
                self._apply_selection(sel)  # first press: shrink to the selected character
                return
        if d < 0:
            if sel.hi > sel.anchor + 1:
                sel.hi -= 1
            elif sel.lo > 0:
                sel.lo -= 1
            else:
                return
        else:
            if sel.lo < sel.anchor:
                sel.lo += 1
            elif sel.hi < len(sel.units) - 1:
                sel.hi += 1
            else:
                return
        self._follow(sel)
        self._apply_selection(sel)

    def _follow(self, sel: _Selection) -> None:
        """The insertion point is always right after the range: it moves with the right edge (Shift+→ past it carries it along)."""
        pos = sel.units[sel.hi]
        if pos != self.caret_pos():
            self._set_caret(pos)
            sel.caret = self.caret

    def _apply_selection(self, sel: _Selection) -> None:
        """Moving the selection does not change what is shown (#15): the whole composition is fixed to the characters shown when the
        selection started (a word an edge of the range cuts, character by character). Only when a word exactly covers the range, what
        is shown there is not a word, and that word scores better, the range becomes that word (工圓 → 公園)."""
        lo, hi = sel.units[sel.lo], sel.units[sel.hi]
        if self._keep_wrapped(lo, hi):
            return
        self._rep.resizes += 1
        if self._seg_snapshot is None:
            self._seg_snapshot = [(g.start, g.end, g.text) for g in self.segments()]
        span = (lo, hi) if self._resize_span is None else (min(lo, self._resize_span[0]), max(hi, self._resize_span[1]))
        self._resize_span = span
        pieces = self._pieces(lo, hi, sel.segs, sel.units) if self.select_keeps_text else None
        if pieces is not None:
            inside = [c for c in pieces if c.start >= lo and c.end <= hi]
            outside = [c for c in pieces if c.end <= lo or c.start >= hi]
            current = "".join(c.text or "" for c in inside)
            words = [w for w in self.engine.span_candidates(self.keys, lo, hi, scorer=self.user, prev=self._prev_at(lo))
                     if w.kind != "raw"]
            if any(w.text == current for w in words):
                inside = [Constraint(lo, hi, current)]
            elif self._word_is_better(lo, hi, inside, words):
                inside = [Constraint(lo, hi, None)]
            before = self.constraints
            self.constraints = outside + inside
            self._best = None
            shown = "".join(g.text for g in sel.segs)
            if inside[0].text is not None and self.text != shown:  # cannot be fixed this way (e.g. a corrected syllable)
                self.constraints = before
                pieces = None
        if pieces is None:  # as before: only the range is constrained
            whole = any(w.kind != "raw" for w in self.engine.span_candidates(self.keys, lo, hi, scorer=self.user))
            self.constraints = [c for c in self.constraints if c.end <= lo or c.start >= hi] + [
                Constraint(lo, hi, None, whole=whole)
            ]
        self.manual = {m for m in self.manual if m[1] <= lo or m[0] >= hi}
        self.cursor = lo
        self._changed()

    def _word_is_better(self, lo: int, hi: int, inside: list[Constraint], words: list[Segment]) -> bool:
        """Whether the best word covering [lo, hi) scores better than what is shown there (both with the word before the range)."""
        if not words:
            return False
        prev = self._prev_at(lo)
        shown = [replace(c, start=c.start - lo, end=c.end - lo) for c in inside]
        keys = self.keys[lo:hi]
        best = self.engine.convert(keys, n=1, constraints=[Constraint(0, hi - lo, None)], scorer=self.user, prev=prev)
        now = self.engine.convert(keys, n=1, constraints=shown, scorer=self.user, prev=prev)
        return bool(best) and (not now or best[0].cost < now[0].cost)

    def _prev_at(self, pos: int) -> str | None:
        prev = self.prev_context
        for s in self.segments():
            if s.start >= pos:
                break
            if s.kind not in ("space", "raw"):
                prev = s.text
        return prev

    def _pieces(self, lo: int, hi: int, segs: list[Segment], units: list[int], only_overlap: bool = False) -> list[Constraint] | None:
        """segs as constraints fixed to their text; a segment an edge of [lo, hi) cuts is fixed character by character on both sides
        of the cut. only_overlap: only the segments that overlap the range. None when a cut word cannot be split that way (not Chinese,
        or picked by hand)."""
        fixed = []
        for seg in segs:
            if only_overlap and (seg.end <= lo or seg.start >= hi or seg.kind == "space"):
                continue
            cuts = [seg.start, *(p for p in (lo, hi) if seg.start < p < seg.end), seg.end]
            if len(cuts) == 2:
                fixed.append(Constraint(seg.start, seg.end, seg.text))
                continue
            if seg.kind != "zh" or (seg.start, seg.end) in self.manual:
                return None
            done = 0
            for a, b in zip(cuts, cuts[1:]):
                n = sum(1 for u in units if a < u <= b)
                fixed.append(Constraint(a, b, seg.text[done : done + n]))
                done += n
            if done != len(seg.text):
                return None
        return fixed

    def _keep_wrapped(self, lo: int, hi: int) -> bool:
        """The range contains characters the user picked: keep the text exactly as it is (only the selection changes).
        Returns False when nothing was picked inside (_apply_selection decides)."""
        if not any(a >= lo and b <= hi for a, b in self.manual):
            return False
        text = self.text
        fixed = self._pieces(lo, hi, self.segments(), self.units(), only_overlap=True)
        if fixed is None:
            return False
        before = self.constraints
        self.constraints = [c for c in before if not any(c.end > f.start and c.start < f.end for f in fixed)] + fixed
        self.cursor = lo
        self._changed()
        if self.text != text:  # the pieces cannot be fixed separately (e.g. a corrected syllable): convert as usual
            self.constraints = before
            self._changed()
            return False
        return True

    def _end_selection(self) -> None:
        self._sel = None

    def _keep_selected_word(self) -> None:
        """The insertion point moves away from a Shift+arrow range: the range stays one word, as shown (測試而>, 而> selected: still one
        segment when the insertion point comes back). Outside it, what was fixed only to keep the text still while selecting is let go,
        as after a pick (測|試, cut while passing, is 測試 again)."""
        sel = self._active_selection()
        if sel is None:
            return
        lo, hi = sel.units[sel.lo], sel.units[sel.hi]
        word = Constraint(lo, hi, "".join(g.text for g in self.segments() if g.start >= lo and g.end <= hi))
        outside = self._unfreeze()
        self._end_selection()
        self.constraints = self._settle(
            [c for c in self.constraints if c.end <= lo or c.start >= hi] + [word],
            None if outside is None else [c for c in outside if c.end <= lo or c.start >= hi] + [word],
        )
        if not any((g.start, g.end) == (lo, hi) for g in sel.segs):  # a word of its own now (not just the one that was there)
            self.manual = {m for m in self.manual if m[1] <= lo or m[0] >= hi} | {(lo, hi)}
        self._changed()

    def _settle(self, kept: list[Constraint], released: list[Constraint] | None) -> list[Constraint]:
        """After a pick while selecting: the rest of the sentence as shown (kept), or converted again (released) when that is better by
        more than select_release_margin."""
        if released is None or self.select_release_margin == math.inf:
            return kept

        def cost(constraints: list[Constraint]) -> float:
            found = self.engine.convert(
                self.keys, n=1, constraints=constraints, scorer=self.user, prev=self.prev_context,
                before=self.text_before()[-BEFORE:], after=self.after_text, avoid=self._avoid(),
            )
            return found[0].cost if found else math.inf

        return released if cost(kept) - cost(released) > self.select_release_margin else kept

    def _unfreeze(self) -> list[Constraint] | None:
        """Picking a candidate while selecting: outside the range the constraints go back to those before the selection (what was
        fixed only to keep the text still while selecting is let go), so the rest of the sentence can follow the pick. Inside the
        range they stay as they are (the pick replaces what it covers). None when nothing is being selected."""
        sel = self._active_selection()
        if sel is None or not self.select_keeps_text:
            return None
        lo, hi = sel.units[sel.lo], sel.units[sel.hi]
        return [c for c in sel.base if c.end <= lo or c.start >= hi] + [
            c for c in self.constraints if c.start >= lo and c.end <= hi]

    # ---- Candidate selection ----

    def _range_segments(self) -> list[Segment] | None:
        """Segments inside the selected range; None when the range is exactly one segment (or nothing is selected), in which case candidates are picked as usual."""
        rng = self.selection
        if rng is None:
            return None
        inside = [s for s in self.segments() if s.start >= rng[0] and s.end <= rng[1]]
        return inside if len(inside) > 1 else None

    def _open_range(self, lo: int, hi: int, inside: list[Segment]) -> None:
        """The range is not one word: list the words that exactly cover it, then list the whole-sentence conversions of this range (kind="phrase"; when picked, it splits back into fixed segments)."""
        prev = self._prev_of(inside[0])
        cands = [s for s in self.engine.span_candidates(self.keys, lo, hi, scorer=self.user, prev=prev)
                 if s.kind != "raw"]
        have = {c.text for c in cands}
        self._phrase_parts = {}
        current = "".join(s.text for s in inside)
        options = [(current, inside)] + [
            (c.text, [replace(s, start=s.start + lo, end=s.end + lo) for s in c.segments])
            for c in self.engine.convert(self.keys[lo:hi], n=PAGE_SIZE, scorer=self.user, prev=prev)
        ]
        phrases = []
        for text, parts in options:
            if text in have:
                continue
            have.add(text)
            self._phrase_parts[text] = parts
            phrases.append(Segment(lo, hi, text, "phrase", tuple(r for s in parts for r in s.reading)))
        # the current conversion first, then the words that cover the range (a range the user made is usually meant to be one word),
        # then the other conversions of the range, then words one symbol away (a typo inside the range)
        cands = phrases[:1] + cands + phrases[1:]
        self._add_near(cands, lo, hi)
        # the keys as typed and the Bopomofo symbols of the range, first on page 2 (as for a single segment)
        raw, zhuyin = self.keys[lo:hi], keys_to_zhuyin(self.keys[lo:hi])
        if raw.strip() and raw not in have:
            cands.append(Segment(lo, hi, raw, "raw"))
        if zhuyin and all(c.text != zhuyin for c in cands):
            cands.append(Segment(lo, hi, zhuyin, "zhuyin"))
        self._keys_to_page_two(cands, raw, zhuyin)
        # symbols, emoji and kaomoji named by the range (翻桌, 我回來了: names that are not one word)
        self._add_symbols(cands, Segment(lo, hi, current, "zh"), current)
        self.candidates = cands
        self.highlight = 0

    def open_candidates(self) -> None:
        self._pick_next()
        inside = self._range_segments()
        if inside is not None:
            self.looked.add((inside[0].start, inside[-1].end))
            self._open_range(inside[0].start, inside[-1].end, inside)
            return
        seg = self.current_segment()
        if seg is None:
            return
        self.looked.add((seg.start, seg.end))
        cands = self.engine.span_candidates(
            self.keys, seg.start, seg.end, scorer=self.user, prev=self._prev_of(seg), before=self.text_before()[-BEFORE:]
        )
        # Typed ASCII (e.g. "1." when it was read as ㄅㄡ) is listed too; it is moved to the start of page 2 below (Tab can also replace it directly)
        raw = self.keys[seg.start : seg.end]
        if raw.strip() and all(c.text != raw for c in cands):
            cands.append(Segment(seg.start, seg.end, raw, "raw"))
        chinese = bool(cands) and cands[0].kind in ("zh", "abbrev")
        self._phrase_parts = {}
        if seg.kind == "zh" and 2 <= len(seg.reading) <= 4:
            self._add_composed(cands, seg)
        if self.select_word_phrases and self._active_selection() is not None and self.selection == (seg.start, seg.end):
            self._add_range_conversions(cands, seg)
        if chinese and len(seg.reading) == 1 and seg.kind == "zh":
            # A single character may have been typed as another valid syllable (ㄨˇ, which should really be ㄨㄛˇ 「我」) or with the wrong tone: put it after the first 5 homophones
            have = {c.text for c in cands}
            fixes = [c for c in self.engine.single_typo_candidates(self.keys, seg.start, seg.end) if c.text not in have]
            at = min(5, sum(1 for c in cands if c.kind in ("zh", "abbrev")))
            cands[at:at] = fixes
        if seg.kind in ("zh", "abbrev", "raw") and len(seg.reading) != 1:
            self._add_near(cands, seg.start, seg.end)
        self._add_spelling(cands, seg, raw)
        self._add_symbols(cands, seg, raw)
        zhuyin = keys_to_zhuyin(raw)
        if chinese and zhuyin and all(c.text != zhuyin for c in cands):
            # Typing the Bopomofo symbols themselves (ㄅㄆㄇ): after the normal candidates and before the later-page symbols (the switch key also works: Chinese -> keys as typed -> Bopomofo)
            # The first page is unchanged (the last symbol on it stays); from page 2 on they go before the later symbols
            tail = next(
                (i for i in range(PAGE_SIZE, len(cands)) if all(c.kind == "sym" for c in cands[i:])), len(cands)
            )
            cands.insert(tail, Segment(seg.start, seg.end, zhuyin, "zhuyin"))
        if cands and cands[0].text != seg.text:
            # The current text always comes first (the sentence conversion uses context and reranking, so the list order can differ from it;
            # otherwise holding Alt while picking, a highlight that stops on the first item looks like nothing changed, and the original Chinese cannot be picked back)
            cur = next((i for i, c in enumerate(cands) if c.text == seg.text), None)
            cands.insert(0, cands.pop(cur) if cur is not None else seg)
        self._add_runs(cands, seg)
        if chinese:
            self._keys_to_page_two(cands, raw, zhuyin)
        self.candidates = cands
        self.highlight = 0

    @staticmethod
    def _keys_to_page_two(cands: list[Segment], raw: str, zhuyin: str | None) -> None:
        """The keys as typed (English) and the Bopomofo symbols go first on page 2: the first page keeps its Chinese, and expanded into
        columns they are at the top of the second one (#4). Otherwise they could be far down: ㄎ alone has some 260 characters before ㄎ."""
        if len(cands) <= PAGE_SIZE:
            return
        moved = []
        for want in (raw, zhuyin):
            i = next((i for i, c in enumerate(cands) if i > 0 and want and c.text == want and c.kind in ("raw", "en", "code", "zhuyin")), None)
            if i is not None:
                moved.append(cands.pop(i))
        cands[PAGE_SIZE:PAGE_SIZE] = moved
    def _add_runs(self, cands: list[Segment], seg: Segment) -> None:
        """Punctuation typed in a row: read as Chinese, the punctuation is also listed (last on the first page); and the other way round."""
        for m in PUNCT_RUN.finditer(self.keys):
            if m.start() < seg.end and seg.start < m.end() and m.span() != (seg.start, seg.end):
                cands.insert(min(8, len(cands)), Segment(m.start(), m.end(), m.group(), "raw"))
            elif m.span() == (seg.start, seg.end) and seg.kind == "raw":
                keys = self.keys[seg.start : seg.end]
                for r in self.engine.convert(keys, n=12, scorer=self.user, prev=self._prev_of(seg)):
                    if all(s.kind == "zh" for s in r.segments) and all(c.text != r.text for c in cands):
                        self._phrase_parts[r.text] = [
                            replace(s, start=s.start + seg.start, end=s.end + seg.start) for s in r.segments
                        ]
                        reading = tuple(x for s in r.segments for x in s.reading)
                        cands.insert(min(8, len(cands)), Segment(seg.start, seg.end, r.text, "phrase", reading))
                        break

    COMPOSED = 3  # how many composed conversions to list for a multi-character segment

    def _add_near(self, cands: list[Segment], lo: int, hi: int) -> None:
        """Words one Bopomofo symbol or tone away from the keys (a dropped symbol often leaves another legal syllable, and decoding then
        does not offer the word): after the last word or conversion, so nothing that was listed moves."""
        if not self.near_typos or hi - lo < 2:
            return
        have = {c.text for c in cands}
        found = [c for c in self.engine.near_candidates(self.keys, lo, hi) if c.text not in have]
        if not found:
            return
        at = max((i + 1 for i, c in enumerate(cands) if c.kind in ("zh", "abbrev", "phrase")), default=len(cands))
        cands[at:at] = found

    def _add_range_conversions(self, cands: list[Segment], seg: Segment) -> None:
        """The user selected exactly this word with Shift+arrow: also list conversions of its keys that are not words (a rare name,
        a typo inside it), after the last word so the words do not move."""
        have = {c.text for c in cands}
        found = []
        for r in self.engine.convert(self.keys[seg.start : seg.end], n=PAGE_SIZE + self.select_word_phrases, scorer=self.user,
                                     prev=self._prev_of(seg)):
            if len(found) >= self.select_word_phrases:
                break
            if r.text in have or any(s.kind not in ("zh", "abbrev") for s in r.segments):
                continue
            have.add(r.text)
            parts = [replace(s, start=s.start + seg.start, end=s.end + seg.start) for s in r.segments]
            self._phrase_parts[r.text] = parts
            found.append(Segment(seg.start, seg.end, r.text, "phrase", tuple(x for s in parts for x in s.reading)))
        at = max((i + 1 for i, c in enumerate(cands) if c.kind in ("zh", "abbrev", "phrase")), default=len(cands))
        cands[at:at] = found

    def _add_composed(self, cands: list[Segment], seg: Segment) -> None:
        """A word that is not in the dictionary (改完) cannot appear among the words covering the segment: also list the best
        conversions made of shorter words (kind="phrase"; when picked, its parts are learned as picked), after the first words and on the first page."""
        have = {c.text for c in cands}
        n_words = sum(1 for c in cands if c.kind == "zh")
        limit = self.COMPOSED if n_words < 4 else self.COMPOSED - 1
        found = []
        results = self.engine.convert(self.keys[seg.start : seg.end], n=12, scorer=self.user, prev=self._prev_of(seg))
        for r in results:
            if len(found) >= limit:
                break
            if len(r.segments) < 2 or r.text in have or len(r.text) != len(seg.reading):
                continue
            if any(s.kind != "zh" or s.typo for s in r.segments):
                continue
            have.add(r.text)
            parts = [replace(s, start=s.start + seg.start, end=s.end + seg.start) for s in r.segments]
            self._phrase_parts[r.text] = parts
            found.append(Segment(seg.start, seg.end, r.text, "phrase", tuple(x for s in parts for x in s.reading)))
        at = min(5, n_words)
        cands[at:at] = found

    show_spelling = True  # set by spell_candidates (changed by the frontend)
    avoid_erased = True  # what was deleted while composing is not the first choice when the same sounds are typed again
    select_keeps_text = True  # #15: moving the selection does not convert again (False: the old behavior, for comparing in the simulation)
    select_first_word = False  # the first Shift+arrow selects the whole word before the insertion point (False: only its last character)
    # Picking a candidate while selecting: the rest of the sentence (fixed while selecting) is converted again only when that lowers
    # the cost of the whole sentence by more than this; otherwise it stays as shown (inf: never)
    select_release_margin = 2.0
    # A Shift+arrow range that is exactly one word: also list up to this many more whole-range conversions (typo corrections too),
    # after all the words, so the words keep their places (0: only the usual composed ones)
    select_word_phrases = 6
    near_typos = True  # list dictionary words one Bopomofo symbol or tone away from what was typed, after the usual words (Engine.near_candidates)

    def text_before(self) -> str:
        """The text directly before the composition (or the caret), as far as it is known."""
        return self.context_text[-self.here :] if self.adjacent and self.here > 0 else ""

    def letters_before(self) -> str:
        """The English letters in the document right before the composition (or the caret): the start of the word typed on now."""
        m = re.search(r"[A-Za-z]{1,24}\Z", self.text_before())  # not $: it also matches before a new line at the end
        return m.group() if m else ""

    def english_hint(self, fix: bool = True, complete: bool = True) -> tuple[str, str, bool, str] | None:
        """What the English word at the end will be (completion.py: completion and correction in one model):
        (the word typed, the segment text with it replaced, whether it is a correction, the word it becomes), or None. A word begun in
        the document (tomor, then row) counts as a whole; only what is being composed can change.
        In a code snippet only its last identifier is completed (corrections there: spelling_fix)."""
        from .completion import en_prefix

        if self.user is None or self.candidates is not None or self.picking or self.caret_pos() != len(self.keys):
            return None
        segs = self.segments()
        if not segs or segs[-1].kind not in ("en", "code"):
            return None
        seg = segs[-1]
        typed = seg.text if seg.kind == "en" else en_prefix(seg.text)
        left = self.letters_before() if seg.kind == "en" and seg.start == 0 else ""
        if self.adjacent and self.after_text[:1].isascii() and self.after_text[:1].isalpha():
            return None  # typed into the middle of a word
        typed = left + typed
        own = set(self.engine.project_words) | self.user.active_en_words()
        g = self.user.completion.suggest(self.engine.en_words, typed, self.engine.speller, own,
                                         fix=fix and seg.kind == "en", complete=complete)
        if g is None or not g.word.startswith(left):
            return None
        return typed, seg.text[: len(left) + len(seg.text) - len(typed)] + g.word[len(left):], g.fix, g.word

    def spelling_fix(self, ignored=None) -> tuple[str, str] | None:
        """If the current segment is a misspelled English word: (the misspelled word, the corrected segment text) (spelling hint: shown next to the cursor, adopted with Tab); None if there is none.
        A code snippet (DESGIN.md) fixes the first misspelled English word. A word for which ignored(word) is true is not fixed (a spelling the user keeps rejecting)."""
        seg = self.current_segment()
        if seg is None or seg.kind not in ("en", "code") or self.candidates is not None:
            return None
        speller = self.engine.speller
        for m in re.finditer(r"[A-Za-z]+", seg.text) if seg.kind == "code" else [None]:
            word = seg.text if m is None else m.group()
            if ignored is not None and ignored(word):
                continue
            fix = speller.correction(word)
            if fix:
                return word, (fix if m is None else seg.text[: m.start()] + fix + seg.text[m.end() :])
        return None

    ZH_MAX_TYPED = 6  # Chinese completion: the word being typed starts at most this many syllables back

    def zh_before(self) -> list[tuple[str, str, bool]]:
        """The Chinese right before the composition, in the document: (character, syllable without tone, whether a word starts there),
        at most ZH_MAX_TYPED. The sounds are those typed, if it was typed here; otherwise the dictionary's most frequent."""
        if not self.adjacent:
            return []
        m = re.search(r"[一-鿿]+\Z", self.text_before()[-12:])
        if m is None:
            return []
        text, cells = m.group(), self.recent.cells[: self.recent.caret or 0][-12:]
        key = (text, tuple((c.char, c.sound) for c in cells))
        cached = getattr(self, "_zh_before", None)
        if cached is None or cached[0] != key:
            from .reverse import ReverseLookupError, sentence_to_words

            try:
                out = [(ch, base, i == 0) for w, syls in sentence_to_words(text, self.engine.dict) for i, (ch, (base, _)) in enumerate(zip(w, syls))]
            except ReverseLookupError:
                out = []
            for k in range(1, min(len(out), len(cells)) + 1):
                if cells[-k].char != out[-k][0]:
                    break
                if cells[-k].sound is not None:
                    out[-k] = (out[-k][0], cells[-k].sound, out[-k][2])
            self._zh_before = cached = (key, out[-self.ZH_MAX_TYPED :])
        return cached[1]

    def _guess_after(self, lex, bases: list[str], tones: list[int | None]) -> tuple[tuple | None, bool]:
        """The word being typed may have started in the document (迫不 sent, now 及): ((the best guess, how many syllables of it are
        there, reading typed, the word's characters) or None, whether the composition goes on with a word rather than starting one)."""
        from .completion import AfterText, reading

        ctx, model = self.zh_before(), self.user.completion
        mine = self.user.words
        words_of = lambda b: [(e.word, e.freq) for e in (*self.engine.dict.by_bases.get(b, ()), *mine.get(b, ()))]  # noqa: E731
        best, goes_on = None, False
        for i, (_, _, first) in enumerate(ctx):
            there = ctx[i:]
            if not first or len(there) + len(bases) > self.ZH_MAX_TYPED:
                continue
            before = "".join(c for c, _, _ in there)
            typed = reading([b for _, b, _ in there] + bases)
            after = AfterText(lex, (None,) * len(there) + tuple(tones), before, words_of, model.texts)
            if after.mass(typed) <= 0:  # most starts: no word goes on from what is there
                if not any(o and after.fits(o) for o in model.mine("zh:" + typed)):
                    continue
            else:
                goes_on = goes_on or after.one_word(typed)
            g = model.suggest_zh(after, typed)
            if g is None or best is not None and g.score <= best[0].score:
                continue
            texts = [(w, f) for w, f in words_of(tuple(g.word.split())) if w.startswith(before)]
            texts = texts or [(t, f) for t, f in model.texts.get(g.word, {}).items() if t.startswith(before)]
            pair = lex.text_of(g.word)
            texts = texts or ([(pair, 1.0)] if pair is not None and pair.startswith(before) else [])
            if texts:
                best = (g, len(there), typed, max(texts, key=lambda x: x[1])[0])
        return best, goes_on

    def chinese_hint(self) -> tuple[int, str, str, str, str, float, int] | None:
        """What the Chinese word at the end will be (completion.py, by reading): (keystroke where the word starts, its text now,
        the whole word, the reading typed, the reading completed, P(right), 0), or None. A word that starts in the document, before the
        composition: (0, what is composed, what it should be, the whole reading typed, the whole reading completed, P(right), how many
        syllables are in the document). The word starts at a segment boundary among the last
        Chinese segments; of those starts the one saving most is taken. The text now may differ from the word (迫不 shown as 破布):
        then Tab changes it (the small window), otherwise it only adds (faint text)."""
        from .bopomofo import TONE_MARKS, parse_syllable
        from .completion import MAX_RUN, reading

        TONE_MARK_CHARS = "".join(TONE_MARKS)
        if self.user is None or self.candidates is not None or self.picking or self.caret_pos() != len(self.keys):
            return None
        tail: list[Segment] = []
        n = 0
        for seg in reversed(self.segments()):
            if seg.kind != "zh" or not seg.reading or len(seg.reading) != len(seg.text) or n + len(seg.reading) > self.ZH_MAX_TYPED:
                break
            tail.append(seg)
            n += len(seg.reading)
        tail.reverse()
        lex, model = self.zh_lexicon(), self.user.completion
        best = None
        joined = None  # a word that starts in the document
        if tail and tail[0].start == 0 and self.adjacent:
            syls = [r for s in tail for r in s.reading]
            parsed = [parse_syllable(r) for r in syls]
            if all(p is not None for p in parsed):
                marks = [p[1] if r[-1:] in TONE_MARK_CHARS or r[:1] == "˙" else None for r, p in zip(syls, parsed)]  # type: ignore[index]
                joined, goes_on = self._guess_after(lex, [p[0] for p in parsed], marks)  # type: ignore[index]
                if goes_on:  # no word starts inside it (交通 sent, 大學 typed: not 大學生)
                    tail = []
        for i in range(len(tail)):
            part = tail[i:]
            syls = [r for s in part for r in s.reading]
            bases = [parse_syllable(r) for r in syls]
            if any(b is None for b in bases) or len(bases) < 2:
                continue
            typed = reading(b[0] for b in bases)  # type: ignore[index]
            # the tones typed are evidence (Lexicon.toned); a syllable without a mark is tone 1 or no tone at all: no evidence
            tones = tuple(b[1] if r[-1:] in TONE_MARK_CHARS or r[:1] == "˙" else None for r, b in zip(syls, bases))  # type: ignore[index]
            g = model.suggest_zh(lex, typed, tones)
            if g is not None and (best is None or g.score > best[0].score):
                best = (g, part, typed)
        # nothing typed of the next word: what the user typed after the run just finished (completion.suggest_chain)
        chain = None
        for i in range(len(tail)):
            bases = [parse_syllable(r) for s in tail[i:] for r in s.reading]
            if any(b is None for b in bases) or not 2 <= len(bases) <= MAX_RUN:
                continue
            g = model.suggest_chain(reading(b[0] for b in bases))  # type: ignore[index]
            if g is not None and (chain is None or g.score > chain.score):
                chain = g
        if joined is not None and all(x is None or joined[0].score >= x.score for x in (best and best[0], chain)):
            g, n_there, typed, word = joined
            return 0, self.text, word[n_there:], typed, g.word, g.p, n_there
        if chain is not None and (best is None or chain.score > best[0].score):
            word = model.text_of(chain.word) or self._zh_word(tuple(chain.word.split()), "") or lex.text_of(chain.word)
            return None if word is None else (len(self.keys), "", word, "", chain.word, chain.p, 0)
        if best is None:
            return None
        g, part, typed = best
        shown = "".join(s.text for s in part)
        word = self._zh_word(tuple(g.word.split()), shown) or model.text_of(g.word) or lex.text_of(g.word)
        if word is None:
            return None
        return part[0].start, shown, word, typed, g.word, g.p, 0

    def zh_lexicon(self):
        """The Chinese completion's word list: the dictionary's (Engine.zh_words) and the user's words (Lexicon.with_words), one
        list for completion as for conversion. Built again only when the user's words change."""
        lex = self.engine.zh_words
        if self.user is None:
            return lex
        rows = tuple(sorted((bases, e.word, e.tones, float(e.freq)) for bases, es in self.user.words.items() for e in es))
        if not rows:
            return lex
        cached = getattr(self, "_zh_lex", None)
        if cached is None or cached[0] is not lex or cached[1] != rows:
            self._zh_lex = (lex, rows, lex.with_words(rows))
        return self._zh_lex[2]

    def _zh_word(self, bases: tuple[str, ...], shown: str) -> str | None:
        """The characters for a completed reading: a word that keeps what is shown first, then the user's words, then the most frequent."""
        entries = [*self.engine.dict.by_bases.get(bases, ()), *(self.user.words.get(bases, ()) if self.user is not None else ())]
        if not entries:
            return None
        uni = self.user.uni.data if self.user is not None else {}
        return max(entries, key=lambda e: (e.word.startswith(shown), e.word in uni, e.freq)).word

    def apply_zh_completion(self, start: int, word: str) -> None:
        """Tab on a Chinese completion: the rest of the word is typed in (its keystrokes looked up), and the whole word from start
        is fixed to it (what was shown before is changed too when it differed)."""
        typed = sum(len(s.reading) for s in self.segments() if s.start >= start)
        keys = self._keys_of(word[typed:])
        if keys is None:
            return
        self.type(keys)
        end = len(self.keys)
        self.constraints = [c for c in self.constraints if c.end <= start]
        units = [u for u in self.units() if u >= start]
        if word not in self.engine.dict.word_freq and not (self.user is not None and self.user.has_word(word)) and len(units) == len(word) + 1:
            # the end of a word that starts in the document (及待 of 迫不及待) is not a word: one character at a time, nothing new is learned
            self.constraints += [Constraint(a, b, ch) for a, b, ch in zip(units, units[1:], word)]
        else:
            self.constraints.append(Constraint(start, end, word))
            self.manual.add((start, end))
        self._changed()

    def _keys_of(self, text: str) -> str | None:
        """Keystrokes of Chinese text; None if the dictionary has no reading for a character (a rare one in a word the user added)."""
        from .reverse import ReverseLookupError, sentence_to_keys

        try:
            return sentence_to_keys(text, self.engine.dict)
        except ReverseLookupError:
            return None

    SYMBOL_PICKS = 1  # a symbol picked this many times is offered with Tab when its name is typed

    def symbol_fix(self, ignored=None) -> tuple[str, str, int, int] | None:
        """What Tab can turn into symbols at the current segment: (what it is now, the symbols, start, end); None if nothing.
        - punctuation typed in a row that was read as Chinese (a..b read as 某日, 5.. as 州區)
        - a word whose symbol or emoji the user has picked SYMBOL_PICKS times (讚 -> 👍)
        - an ASCII combination just typed (-> → →, combos.py), never ignored
        Automatic results only: nothing for a segment the user has fixed. ignored(what it is now): the user does not want this one."""
        seg = self.current_segment()
        if seg is not None and self.candidates is None and (combo := self._combo_fix(seg)) is not None:
            return combo  # never ignored: specific enough to offer every time
        if seg is None or self.candidates is not None or seg.kind not in ("zh", "abbrev", "en") or (seg.start, seg.end) in self.manual:
            return None
        found = self._run_fix(seg) or self._emoji_fix(seg)
        return None if found is None or ignored is not None and ignored(found[0]) else found

    def _combo_fix(self, seg: Segment) -> tuple[str, str, int, int] | None:
        """An ASCII combination (combos.py) the keys end with at the current segment: -> offers →. Looked for in the keys, so > counts only
        typed with Shift (-. is ㄦㄡ). Not when something inside was fixed by hand (after Tab, the → itself)."""
        from .combos import CATEGORY, at_end

        if not self.show_symbols or CATEGORY in self.symbol_off:
            return None
        found = at_end(self.keys[: seg.end])
        if found is None:
            return None
        lo, hi = seg.end - len(found[0]), seg.end
        if any(a < hi and lo < b for a, b in self.manual):
            return None
        return found[0], found[1], lo, hi

    def _run_fix(self, seg: Segment) -> tuple[str, str, int, int] | None:
        for m in PUNCT_RUN.finditer(self.keys):
            if m.start() >= seg.end or m.end() <= seg.start:
                continue
            after = self.keys[m.end() : m.end() + 1]
            over = [s for s in self.segments() if s.start < m.end() and m.start() < s.end]
            if after != " " and after in KEY_TO_TONE or any(s.kind not in ("zh", "abbrev") or (s.start, s.end) in self.manual for s in over):
                return None
            lo, hi = over[0].start, over[-1].end
            # a..b: what is stuck to both sides is a word of its own (from space to space), so it is not Bopomofo either
            if not (lo < m.start() and m.end() < hi and self.keys[lo - 1 : lo] in ("", " ") and self.keys[hi : hi + 1] in ("", " ")):
                lo, hi = m.span()
            return "".join(s.text for s in over), self.keys[lo:hi], lo, hi
        return None

    def _emoji_fix(self, seg: Segment) -> tuple[str, str, int, int] | None:
        if not self.show_symbols or self.user is None:
            return None
        from .symbols import EXACT

        table, picks = self.engine.symbols, self.user.symbol_picks
        least = EXACT if len(seg.text) == 1 else 0.5
        syms = [s for s, score in table.lookup(seg.text) if score >= least and picks.get(s, 0) >= self.SYMBOL_PICKS
                and table.category.get(s, "other") not in self.symbol_off]
        return (seg.text, max(syms, key=lambda s: picks[s]), seg.start, seg.end) if syms else None

    def apply_symbol(self, text: str, lo: int, hi: int) -> None:
        """Accept symbol_fix with Tab."""
        self._fix_span(lo, hi, text)

    def apply_completion(self, extra: str) -> None:
        """Accept an English completion with Tab: appended after the current segment (Chinese: apply_zh_completion)."""
        seg = self.segments()[-1]
        if seg.kind in ("en", "code"):
            self.apply_fix(seg.text + extra)

    def apply_fix(self, text: str) -> bool:
        """Replace the current segment with text (Tab on the spelling hint): same as picking from the candidate list: fixed and learned as usual."""
        seg = self.current_segment()
        if seg is None:
            return False
        self.open_candidates()
        cands = self.candidates if self.candidates is not None else []
        idx = next((i for i, c in enumerate(cands) if c.text == text and c.end == seg.end), None)
        if idx is None:  # the correction range of the candidate list differs (looser, at most two per word): if it is not listed, add it
            idx = min(1, len(cands))
            cands.insert(idx, Segment(seg.start, seg.end, text, seg.kind))
            self.candidates = cands
        self.select(idx)
        return True

    def _add_spelling(self, cands: list[Segment], seg: Segment, raw: str) -> None:
        """English segment misspelled (teh, recieve): the correction goes after the first candidate."""
        if not self.show_spelling or not cands or cands[0].kind not in ("en", "raw", "code"):
            return
        word = cands[0].text
        have = {c.text for c in cands}
        if cands[0].kind == "code":
            # Misspelled English words in file names and paths (DESGIN.md, TYPINGLGO.py): fix one word at a time, and type the rest as is
            fixes = []
            for m in re.finditer(r"[A-Za-z]+", word):
                for w in self.engine.speller.candidates(m.group())[:2]:
                    fixes.append(word[: m.start()] + w + word[m.end() :])
            fixes = [w for w in dict.fromkeys(fixes) if w not in have][:3]
            cands[1:1] = [Segment(seg.start, seg.end, w, "code") for w in fixes]
            return
        fixes = [w for w in self.engine.speller.candidates(word) if w not in have]
        cands[1:1] = [Segment(seg.start, seg.end, w, "en") for w in fixes]

    # Symbols and emoji must not drown out normal candidates: at most SYMBOLS_FIRST_PAGE on the first page, placed last on that page; the rest go after all normal candidates
    show_symbols = True  # set by symbols (changed by the frontend)
    symbol_off: frozenset = frozenset()  # set by symbol_off: disabled categories (a hard switch; even previously picked ones do not appear)
    SYMBOLS_FIRST_PAGE = 2
    SYMBOLS_TAIL = 30

    def _add_symbols(self, cands: list[Segment], seg: Segment, raw: str) -> None:
        """Symbols and emoji whose names match (scores in symbols.py; previously picked ones get an extra bonus).
        - Last on the first page: the first candidate (two or more characters) or the typed English that matches, up to two whose score reaches EARLY; if the first candidate is a single character (度, 火), only the one with the same name
        - The rest (keywords, much lower scores, and names of other homophones) go after all normal candidates"""
        if not self.show_symbols or not cands:
            return
        from .symbols import EARLY, EXACT

        table = self.engine.symbols
        table.refresh()
        bonus = self.user.symbol_bonus if self.user is not None else (lambda s: 0.0)
        top = cands[0].text
        scores: dict[str, float] = {}

        def add(name: str, min_score: float = 0.0, scale: float = 1.0) -> None:
            for sym, sc in table.lookup(name):
                if sc >= min_score:
                    sc = sc * scale + bonus(sym)
                    if sc > scores.get(sym, -1.0):
                        scores[sym] = sc

        single_top = len(top) == 1
        for q in dict.fromkeys((top, raw)):
            if len(q) >= 2 or (q == top and single_top):
                add(q)
        for c in cands[1:10]:  # names of homophones: only exact-name matches, with a discounted score
            add(c.text, EXACT, 0.5)
        have = {c.text for c in cands}
        off = self.symbol_off
        cat = table.category
        ranked = [s for s in sorted(scores, key=lambda s: -scores[s])
                  if s not in have and cat.get(s, "other") not in off]
        from .learning import symbol_class

        # How many to show on the first page depends on the user's habit (kaomoji, emoji and other symbols counted separately; those never picked are not shown; see UserModel.symbol_slots)
        limit, threshold = (1, EXACT) if single_top else (self.SYMBOLS_FIRST_PAGE, EARLY)
        user = self.user
        slots = {c: (user.symbol_slots(c, limit) if user is not None else limit) for c in ("emoji", "symbol", "kaomoji")}
        if single_top:
            slots = {c: min(n, 1) for c, n in slots.items()}
        first: list[str] = []
        for sym in ranked:
            if scores[sym] < threshold or len(first) >= max(slots.values()):
                break
            if slots[symbol_class(sym)] > sum(symbol_class(f) == symbol_class(sym) for f in first):
                first.append(sym)
        if user is not None and self.learning:
            for c in {symbol_class(f) for f in first}:
                user.symbol_shown(c)
        late = [s for s in ranked if s not in first][: self.SYMBOLS_TAIL]
        mk = lambda t: Segment(seg.start, seg.end, t, "sym")  # noqa: E731
        pos = min(PAGE_SIZE - len(first), len(cands))
        cands[pos:pos] = [mk(t) for t in first]
        cands.extend(mk(t) for t in late)

    def close_candidates(self) -> None:
        self.candidates = None
        self.highlight = 0

    def select(self, index: int) -> None:
        """Pick candidate number index (0-based; the frontend's 1-9 are positions 0-8 on the current page)."""
        if not self.candidates or not (0 <= index < len(self.candidates)):
            return
        chosen = self.candidates[index]
        if chosen.kind == "phrase":
            self._select_phrase(index, chosen)
            return
        outside = self._unfreeze()
        self._end_selection()
        prev = self._prev_of(chosen)
        self._note_pick(index, chosen)
        # Automatic results that were changed (negative feedback): segments that overlap the chosen range and were not manually picked. Picking a symbol or Bopomofo does not count (wanting 🐎 does not mean 「馬」 was wrong)
        for s in self.segments() if chosen.kind not in ("sym", "zhuyin") else ():
            if s.end > chosen.start and s.start < chosen.end and (s.start, s.end) not in self.manual:
                if s.text != chosen.text and s.kind not in ("space", "raw", "code"):
                    self.rejected.append((prev, s))
        pick = [Constraint(chosen.start, chosen.end, chosen.text)]
        self.constraints = self._settle(
            [c for c in self.constraints if c.end <= chosen.start or c.start >= chosen.end] + pick,
            None if outside is None else [c for c in outside if c.end <= chosen.start or c.start >= chosen.end] + pick,
        )
        self.manual = {m for m in self.manual if m[1] <= chosen.start or m[0] >= chosen.end}
        self.manual.add((chosen.start, chosen.end))
        self.cursor = chosen.start
        if self.caret is not None:  # move the insertion point to after the chosen segment (or keep the same segment selected)
            self._set_caret(chosen.end)
        self._changed()
        self._picked = (self.keys, chosen.start, chosen.end)

    _picked: tuple | None = None  # (keys, start, end) of the segment just picked, until anything else happens (#10)

    def _pick_next(self) -> None:
        """↓ right after a pick goes on to the next word (continuous picking, #10): the insertion point moves to after it. Anything
        in between (typing, moving the insertion point, another key that changes the composition) ends this. After the last
        word, ↓ opens the same one again."""
        picked, self._picked = self._picked, None
        if picked is None or self._active_selection() is not None:
            return
        keys, start, end = picked
        seg = self.current_segment()
        if keys != self.keys or seg is None or seg.end != end or seg.start < start:  # a phrase pick ends in several segments
            return
        nxt = next((s for s in self.segments() if s.start >= end and s.kind != "space"), None)
        if nxt is not None:
            self._set_caret(nxt.end)

    def _select_phrase(self, index: int, chosen: Segment) -> None:
        """Picked the whole-range conversion: split it back into segments, each fixed as a manual pick."""
        parts = self._phrase_parts.get(chosen.text, [])
        outside = self._unfreeze()
        self._end_selection()
        prev = self._prev_of(chosen)
        self._note_pick(index, chosen)
        lo, hi = chosen.start, chosen.end
        texts = {(p.start, p.end, p.text) for p in parts}
        for s in self.segments():
            if s.end > lo and s.start < hi and (s.start, s.end) not in self.manual:
                if (s.start, s.end, s.text) not in texts and s.kind not in ("space", "raw", "code"):
                    self.rejected.append((prev, s))
        pick = [Constraint(p.start, p.end, p.text) for p in parts]
        self.constraints = self._settle(
            [c for c in self.constraints if c.end <= lo or c.start >= hi] + pick,
            None if outside is None else [c for c in outside if c.end <= lo or c.start >= hi] + pick,
        )
        self.manual = {m for m in self.manual if m[1] <= lo or m[0] >= hi} | {(p.start, p.end) for p in parts}
        self.cursor = lo
        if self.caret is not None:
            self._set_caret(hi)
        self._changed()
        self._picked = (self.keys, lo, hi)

    def _note_pick(self, index: int, chosen: Segment) -> None:
        """Typing log: number of candidate picks; found only after page 2, or a typo correction that was replaced, is recorded as a problem. Picking symbols or Bopomofo does not count as a correction."""
        if chosen.kind in ("sym", "zhuyin"):
            return
        if chosen.kind == "raw":
            self._rep.toggles += 1
            return
        self._rep.picks += 1
        keys = self.keys[chosen.start : chosen.end]
        replaced = [s for s in self.segments() if s.end > chosen.start and s.start < chosen.end
                    and (s.start, s.end) not in self.manual]
        auto = "".join(s.text for s in replaced)
        if auto == chosen.text:
            return
        if index >= PAGE_SIZE:
            self._rep.far_picks += 1
            self._problem("pick_far", f"{keys}→{chosen.text}",
                          {"keys": keys, "reading": keys_to_display(keys), "auto": auto, "final": chosen.text, "rank": index + 1})
        if any(s.typo for s in replaced):
            self._n_reverted += 1
            descs = [list(d) for s in replaced for d in s.typo]
            self._problem("reverted_correction", f"{keys}:{auto}→{chosen.text}",
                          {"keys": keys, "reading": keys_to_display(keys), "auto": auto, "final": chosen.text, "typo": descs})

    def _problem(self, kind: str, sig: str, sample: dict) -> None:
        self._rep.problems.append({"kind": kind, "sig": sig, "sample": sample})

    def toggle_raw(self) -> None:
        """Cycle the current segment among: Chinese -> raw English (keys as typed) -> Bopomofo symbols -> Chinese (if the keys are not Bopomofo keys, there is no Bopomofo step)."""
        seg = self.current_segment()
        if seg is None:
            return
        rng = self.selection
        if rng is not None and rng != (seg.start, seg.end):  # Shift+arrow selected a range: the whole range changes at once
            self._toggle_range(*rng)
            return
        self._rep.toggles += 1
        raw = self.keys[seg.start : seg.end]
        run = self._width_run(seg)
        if run:  # punctuation: the other forms of the same key (#6: Ctrl+, then Tab = ,)
            lo, hi = run[0].start, run[-1].end
            self._fix_span(lo, hi, "".join(_next_form(k, ch) for g in run for k, ch in zip(self.keys[g.start : g.end], g.text)))
            return
        zhuyin = keys_to_zhuyin(raw)
        runs = self._punct_runs(seg)  # .. is one unit: the first press changes all of it
        if runs and seg.text != zhuyin:
            at = (seg.start, seg.end)
            span = runs[0] if seg.text != raw else runs[-1] if at != runs[-1] else None
            if span is not None:
                self._fix_span(*span)
                return
        if seg.text == raw and zhuyin and zhuyin != raw:
            self.constraints = [
                c for c in self.constraints if c.end <= seg.start or c.start >= seg.end
            ] + [Constraint(seg.start, seg.end, zhuyin)]
            self.manual.add((seg.start, seg.end))
        elif seg.text in (raw, zhuyin):
            self.constraints = [c for c in self.constraints if (c.start, c.end) != (seg.start, seg.end)]
            self.manual.discard((seg.start, seg.end))
        else:
            self.constraints = [
                c for c in self.constraints if c.end <= seg.start or c.start >= seg.end
            ] + [Constraint(seg.start, seg.end, raw)]
            self.manual.add((seg.start, seg.end))
        self._changed()

    def _toggle_range(self, lo: int, hi: int) -> None:
        """toggle_raw on a selected range (ㄦㄡ selected whole -> "-." rather than "-偶"); the selection stays, so Tab keeps cycling:
        Chinese -> keys as typed -> Bopomofo symbols -> back to the Chinese shown when the selection started."""
        self._rep.toggles += 1
        raw = self.keys[lo:hi]
        zhuyin = keys_to_zhuyin(raw)
        text = "".join(g.text for g in self.segments() if g.start >= lo and g.end <= hi)
        new = zhuyin if text == raw and zhuyin and zhuyin != raw else None if text in (raw, zhuyin) else raw
        self.manual = {m for m in self.manual if m[1] <= lo or m[0] >= hi}
        if new is None:
            self._apply_selection(self._sel)
            return
        self.constraints = [c for c in self.constraints if c.end <= lo or c.start >= hi] + [Constraint(lo, hi, new)]
        self.manual.add((lo, hi))
        self.cursor = lo
        self._changed()

    def _width_run(self, seg: Segment) -> list[Segment]:
        """The punctuation marks around seg whose forms Tab cycles (PUNCT_CYCLES): typed as punctuation (Ctrl+key, or with Shift),
        not with a Bopomofo key (, typed as ㄝ keeps the Chinese -> keys -> Bopomofo cycle). Consecutive ones change together (？？)."""
        def ok(g: Segment) -> bool:
            keys = self.keys[g.start : g.end]
            return len(g.text) == len(keys) > 0 and all(k in _KEY_CYCLE and ch in _KEY_CYCLE[k] for k, ch in zip(keys, g.text))

        if not ok(seg):
            return []
        segs = self.segments()
        i = segs.index(seg) if seg in segs else -1
        if i < 0:
            return [seg]
        lo = hi = i
        while lo > 0 and ok(segs[lo - 1]):
            lo -= 1
        while hi + 1 < len(segs) and ok(segs[hi + 1]):
            hi += 1
        return segs[lo : hi + 1]

    def _punct_runs(self, seg: Segment) -> list[tuple[int, int]]:
        """The punctuation run (engine.PUNCT_RUN) that contains this segment: from the first segment boundary inside it
        (收.. : the first . belongs to 收), then all of it. Empty when there is none."""
        for m in PUNCT_RUN.finditer(self.keys):
            if m.start() <= seg.start and seg.end <= m.end():
                first = min(s.start for s in self.segments() if s.start >= m.start())
                return list(dict.fromkeys([(first, m.end()), m.span()]))
        return []

    def _fix_span(self, lo: int, hi: int, text: str | None = None) -> None:
        """Fix [lo, hi) to text (default: the keys as typed), replacing what was fixed inside it."""
        text = self.keys[lo:hi] if text is None else text
        self.constraints = [c for c in self.constraints if c.end <= lo or c.start >= hi] + [Constraint(lo, hi, text)]
        self.manual = {m for m in self.manual if m[1] <= lo or m[0] >= hi} | {(lo, hi)}
        self.cursor = lo
        if self.caret is not None:
            self._set_caret(hi)
        self._changed()

    # ---- Hold-to-pick (quasimode) ----

    def pick_begin(self) -> None:
        self.open_candidates()
        self.picking = self.candidates is not None
        self._pick_explicit = False

    def pick_move(self, delta: int) -> None:
        if self.picking and self.candidates:
            self.highlight = (self.highlight + delta) % len(self.candidates)

    def pick_to(self, index: int) -> None:
        if self.picking and self.candidates and 0 <= index < len(self.candidates):
            self.highlight = index
            self._pick_explicit = True

    def pick_commit(self) -> None:
        """On release: if the highlight did not move (and no number key was pressed), it is the same as cancelling."""
        if not self.picking:
            return
        if self.highlight == 0 and not self._pick_explicit:
            self.pick_cancel()
        else:
            self.select(self.highlight)

    def pick_cancel(self) -> None:
        self.picking = False
        self.close_candidates()

    # ---- Commit, cancel, forget, undo ----

    def commit(self) -> str:
        """Commit (Enter). When not learning (the tutorial), only the text goes out."""
        best = self.best
        segs = best.segments
        manual_idx = {i for i, s in enumerate(segs) if (s.start, s.end) in self.manual}
        self._settle_dropped(segs)
        if self.learn_after and self.learning:
            self._settle_erased()
        # Decide the output first according to the habit from before the commit, then learn
        record = Committed(self.text, segs, manual_idx, list(self.rejected), self.prev_context, keys=self.keys)
        record.first_ok = self._rep.first_ok
        record.tried = {i for i, s in enumerate(segs) if self._tried(s)}
        fix, replaced = self._compare_with_deleted(record) if self.learn_after else (None, 0)
        fix = fix or Fix(segs, manual_idx, self.prev_context)
        rate = getattr(self.engine, "typo_rate", None)
        if self.learning and rate is not None:  # recent typo rate: adjust the correction cost
            zh = [s for s in segs if s.kind == "zh"]
            rate.observe(sum(len(s.reading) for s in zh), sum(len(s.typo) for s in zh), self._n_reverted)
        if self.learning and self.report_sink is not None:
            self._finish_report(segs, record.text)
        online = self._learn_weights(record.text) if self.learning else None
        # (before the user model learns this sentence, as online learning)
        session_choice = self._session_choice(record.text) if self.learning and self.user is not None else None
        if self.learning and self.user is not None:
            self.user.set_session(self.session_id)  # the user model is shared: punctuation habits are recorded in this session
            self.user.observe_commit(
                fix.segments, fix.manual, [*record.rejected, *fix.rejected], prev=fix.prev, keys=self.keys,
                retyped=self._retyped_typos(segs),
                take_back=fix.take_back, following=fix.following,
                wrong_last=any(r.clock == self.user.clock for r in fix.records),
                choice=session_choice, before=self._unit_before(fix.prev),
            )
            self._unit = self.user.last_unit
            self._learn_retyped()
            record.clock = self.user.clock
            record.journal = self.user.last_journal
            if online is not None:  # Ctrl+Backspace takes the step back too
                user = self.user
                user._undo.append(lambda: user.online.restore(online))
        self.recent.commit(record, replaced)
        last_word = next((s.text for s in reversed(fix.segments) if s.kind not in ("space", "raw")), self.prev_context)
        self.last_commit = record if self.learning else None
        self.reset()
        if not self.learning or self.user is None:
            self._unit = None
        if self._unit is not None and last_word is not None and self._unit[0].endswith(last_word):
            last_word = self._unit[0]  # 有 then 事 is 有事: what follows it follows the whole word
        self.prev_context = last_word
        self.context_text = (self.context_text + record.text)[-64:]
        self.here = (self.here if self.adjacent else 0) + len(record.text)
        self.adjacent = True
        return record.text

    def _session_choice(self, text: str) -> tuple | None:
        """For the session layer's weight (UserModel._observe_session): the N-best of the keys as typed, with the user model as it
        is, and which of them was sent. Only while this session has typed words."""
        from .learning import SESSION_NBEST

        user = self.user
        if not self.keys or not user.session_counts.sessions.get(user._session_key()):
            return None
        try:
            cands = self.engine.convert(
                self.keys, n=SESSION_NBEST, prev=self.prev_context, scorer=user, context=self.context_text,
                before=self.text_before()[-BEFORE:], after=self.after_text, avoid=self._avoid(),
            )
        except Exception:
            log.exception("Session layer: decoding again failed")
            return None
        if any(c.rerank is not None for c in cands):  # (only the reranked ones compare: online.py)
            cands = [c for c in cands if c.rerank is not None]
        want = text.replace(" ", "")
        label = next((i for i, c in enumerate(cands) if c.text.replace(" ", "") == want), -1)
        if label < 0 or len(cands) < 2:
            return None
        return self.prev_context, [(c.segments, c.cost) for c in cands], label

    def _learn_weights(self, text: str) -> tuple | None:
        """Online learning (online.py): one step toward the committed text over the N-best of the keys, before the user model learns
        this sentence (otherwise the N-best would already favor it). Returns the state from before the step (for undo), or None."""
        online = self.user.online if self.user is not None else None
        if online is None or online.engine is not self.engine:
            return None
        snap = online.snapshot()
        corrected = bool(self.manual or self.rejected or self.constraints)
        try:
            done = online.observe(
                self.keys, text, self.prev_context, corrected, scorer=self.user, context=self.context_text,
                before=self.text_before()[-BEFORE:], after=self.after_text, avoid=self._avoid(),
            )
        except Exception:
            log.exception("Online learning failed; the weights stay as they were")
            online.restore(snap)
            return None
        return snap if done else None

    def _settle_dropped(self, segs: list[Segment]) -> None:
        """Words looked up and then deleted while composing: typed again the same, the automatic result was wrong unless it is there now."""
        again = self._dropped_again()
        for d in self.dropped:
            final = next((s.text for s in segs if s.start <= d.start < s.end), "")
            if d in again:
                self.rejected += [(p, s) for p, s in d.rejected if s.text != final]
            self._not_found(d.text, d.reading, final)

    def _settle_erased(self) -> None:
        """Words deleted while composing and typed again with the same sounds were wrong unless they are there now: counted like
        words deleted after a commit and typed again (_compare_with_deleted)."""
        chars = self._characters() if self.erased else []
        seen = {(s.start, s.text) for _, s in self.rejected}
        for prev, seg, word in (w for e in self.erased for w in e.words):
            end = word.typed_again(self.keys)
            if end is None or (seg.start, seg.text) in seen:
                continue
            if "".join(c[2] for c in chars if c[0] >= word.start and c[1] <= end) != word.text:
                seen.add((seg.start, seg.text))
                self.rejected.append((prev, seg))

    def _not_found(self, picked: str, reading: tuple[str, ...], final: str) -> None:
        if final != picked:
            self._problem("not_found", " ".join(reading), {"auto": picked, "final": final, "reading": " ".join(reading)})

    def _compare_with_deleted(self, record: Committed) -> tuple[Fix | None, int]:
        """Is this the corrected version of something committed and then deleted? Also counts it in the typing log."""
        self.recent.cut_selection()
        old = self.recent.removed
        if not old:
            return None, 0
        freq = self.engine.dict.word_freq
        fix, n = self.recent.compare(record, lambda w: w in freq or (self.user is not None and self.user.has_word(w)))
        wrong = list(fix.records) if fix is not None else []
        if fix is None and (keys := self.recent.old_keys()) is not None:  # other sounds: a typo, if the typo table explains it
            self.retyped_from = [keys, *self.retyped_from[-4:]]
            first = old[0]
            if any(t.start == 0 for t in self._retyped_typos(record.segments)):
                fix = Fix(record.segments, record.manual, self.prev_context, take_back=items_of(first.record, {first.seg}))  # type: ignore[arg-type]
                wrong = [first.record]
        if (c := self.recent.given_up()) is not None:
            seg = c.record.segments[c.seg]  # type: ignore[index]
            if fix is None:  # other sounds: neither the pick nor what it replaced says anything
                items = [*items_of(c.record, {c.seg}), *rejections_of(c.record, c.seg)]  # type: ignore[arg-type]
                fix = Fix(record.segments, record.manual, self.prev_context, take_back=items)
                wrong = [c.record]
            self._not_found(seg.text, seg.reading, record.segments[0].text if record.segments else "")
        if fix is not None:
            fix.records = wrong
        if wrong:
            self._rep.after_fixes += 1
            for rec in wrong:
                self._rep.not_ok += rec.first_ok  # it was counted as right when it was sent
                rec.first_ok = False
        for before, after, reading in fix.changes if fix is not None else ():
            self._problem("after_commit", f"{before}→{after}", {"auto": before, "final": after, "reading": " ".join(reading)})
        return fix, n

    def _unit_before(self, prev: str | None) -> tuple | None:
        """The last word committed, when the composition goes on right after it (and prev is it): the two may be one word."""
        u = self._unit
        return u if u is not None and u[0] == prev and self.text_before().endswith(u[0]) else None

    def left_position(self) -> None:
        """A key went to the program that may have moved the caret: the committed text is no longer directly before it."""
        self.adjacent = False
        self.after_text = ""

    def set_surroundings(self, before: str, after: str) -> None:
        """The document's text around the place where a composition is about to start. Programs that cannot tell often say it is empty:
        then what was committed before still counts."""
        self.after_text = after
        self.recent.locate(before, after)
        if not before:
            return
        self.follow(before)

    def follow(self, before: str) -> None:
        """This text is directly before the caret."""
        self.adjacent, self.here = True, len(before)
        if not self.context_text.endswith(before[-3:]):  # the caret was moved, or something else was typed there
            self.context_text = before
            freq = self.engine.dict.word_freq
            tail = next((before[-n:] for n in (4, 3, 2, 1) if len(before) >= n and before[-n:] in freq), None)
            self.prev_context = tail

    def deleted_before(self) -> None:
        """Backspace in the document after a commit: the last committed character is gone."""
        if not self.adjacent or not self.context_text:
            return
        self.context_text = self.context_text[:-1]
        self.here -= 1
        self.prev_context = (self.prev_context or "")[:-1] or self.context_text[-1:] or None
        self.adjacent = bool(self.context_text) and self.here > 0

    def predict_next(self, n: int = 5) -> list[str]:
        """Next-word prediction (shown after a commit, before typing): the user's own collocations first, then the general language model."""
        prev = self.prev_context
        if prev is None:
            return []
        scores: dict[str, float] = {}
        lm = self.engine.lm
        if lm is not None and hasattr(lm, "predict"):
            ctx = lm.context(prev)
            total = max(lm.uni.get(ctx, 0), 1)
            for w, c in lm.predict(prev, 30):
                scores[w] = math.log(c / total)  # <= 0
        if self.user is not None:
            for w, c in self.user.next_words(prev, 30):
                # A word the user has typed once goes ahead of the general collocations; the more often typed, the earlier
                scores[w] = scores.get(w, -20.0) + 20.0 + 2.0 * math.log1p(c)
        return [w for w, _ in sorted(scores.items(), key=lambda x: -x[1])[:n]]

    def _retyped_typos(self, segs: list[Segment]) -> list[Segment]:
        """Typo -> backspace -> correct: find out which word was typed wrong before the backspace, and which kind of typo it was.

        If the keystrokes before the backspace can be converted by typo correction into the final committed word (or its beginning, since the user may have noticed partway through),
        that is evidence of a typo habit. If the user changed their mind and switched to a different word, the correction cannot produce it, so nothing is learned.
        """
        found: list[Segment] = []
        for old in self.retyped_from:
            p = 0
            while p < min(len(old), len(self.keys)) and old[p] == self.keys[p]:
                p += 1
            if p == len(old):
                continue  # typed back to the same thing after the backspace: not a typo
            for seg in segs:
                if seg.kind != "zh" or seg.typo or not (seg.start <= p < seg.end):
                    continue
                cands = self.engine.span_candidates(old, seg.start)
                match = [c for c in cands if c.typo and c.kind == "zh" and seg.text.startswith(c.text)]
                if match:
                    best = max(match, key=lambda c: (len(c.text), -c.cost))
                    found.append(replace(best, text=seg.text))
                break
        return found

    def _finish_report(self, segs: list[Segment], text: str) -> None:
        rep = self._rep
        rep.chars, rep.keys = len(text), len(self.keys)
        try:
            self._retype_problems(segs)
            self._resegment_problem(segs)
        except Exception:  # recording errors must not affect the commit
            pass
        self._send_report(rep)

    def _send_report(self, rep: Report) -> None:
        try:
            self.report_sink(rep)  # type: ignore[misc]
        except Exception:  # only statistics
            log.exception("The typing report failed")

    def _retype_problems(self, segs: list[Segment]) -> None:
        """Delete and retype: count it as a typo only if the keystrokes before and after the backspace differ by only a little (≤ 2 keys); a big difference is a change of wording and is not recorded."""
        known = {(s.start, s.text): s.typo for s in self._retyped_typos(segs)}
        new = self.keys
        for old in self.retyped_from:
            p = 0
            while p < min(len(old), len(new)) and old[p] == new[p]:
                p += 1
            q = 0
            while q < min(len(old), len(new)) - p and old[-1 - q] == new[-1 - q]:
                q += 1
            # The difference extends to the whole syllable (ㄨˇ → ㄨㄛˇ is only one extra key): go back to the previous tone key and forward to the next tone key
            while p > 0 and old[p - 1] not in KEY_TO_TONE:
                p -= 1
            old_end, new_end = len(old) - q, len(new) - q
            while old_end < len(old) and (old_end == p or old[old_end - 1] not in KEY_TO_TONE):
                old_end += 1
                new_end += 1
            if old_end == p or old[old_end - 1] not in KEY_TO_TONE:
                continue  # changed before the tone was typed: self-correction while typing, too common, not recorded
            old_mid = old[p:old_end]
            new_mid = new[p : max(new_end, p)]
            tones = sum(ch in KEY_TO_TONE for ch in old_mid)
            seen = 0
            for i, ch in enumerate(new_mid):  # retyped and then continued: compare only as many syllables as there are
                seen += ch in KEY_TO_TONE
                if seen == tones:
                    new_mid = new_mid[: i + 1]
                    break
            if not new_mid or old_mid == new_mid or len(old_mid) > 8 or _lev(old_mid, new_mid) > 2:
                continue
            seg = next((s for s in segs if s.start <= p < s.end), None)
            if seg is None or seg.kind != "zh":
                continue
            descs = known.get((seg.start, seg.text))
            if descs is not None and self.user is not None and all(
                self.user._effective(self.user.typo_pat, d) >= 3 for d in descs
            ):
                continue  # an already-learned habit: no need to analyze it again
            kind = "retype_known" if descs is not None else "retype_unknown"
            sample = {"typed": keys_to_display(old_mid), "fixed": keys_to_display(new_mid), "keys": f"{old_mid}→{new_mid}",
                      "final": seg.text}
            if descs:
                sample["typo"] = [list(d) for d in descs]
            self._problem(kind, f"{keys_to_display(old_mid)}→{keys_to_display(new_mid)}", sample)

    def _resegment_problem(self, segs: list[Segment]) -> None:
        if self._seg_snapshot is None or self._resize_span is None:
            return
        lo, hi = self._resize_span
        before = [t for a, b, t in self._seg_snapshot if b > lo and a < hi]
        after = [s.text for s in segs if s.end > lo and s.start < hi]
        if "".join(before) == "".join(after) and len(before) == len(after):
            return
        keys = self.keys[lo:hi]
        self._problem("resegment", f"{'｜'.join(before)}→{'｜'.join(after)}",
                      {"keys": keys, "reading": keys_to_display(keys), "auto": "｜".join(before), "final": "｜".join(after)})

    def reset(self) -> None:
        self._rep = Report()
        self._n_reverted = 0
        self._seg_snapshot = None
        self._resize_span = None
        self.retyped_from = []
        self._backspacing = False
        self._before_erasing = None
        self.erased = []
        self.keys = ""
        self.constraints = []
        self.manual = set()
        self.looked = set()
        self.dropped = []
        self.rejected = []
        self.cursor = 0
        self.caret = None
        self._sel = None
        self._changed()

    def typed(self) -> tuple:
        """What is being typed, for restore() after an error."""
        return self.keys, list(self.constraints), set(self.manual), self.cursor, self.caret

    def restore(self, typed: tuple) -> None:
        self.reset()
        self.keys, self.constraints, self.manual = typed[0], list(typed[1]), set(typed[2])
        self._changed()
        self.cursor, self.caret = typed[3:]

    def cancel(self) -> None:
        """Esc: close the candidate list if it is open; otherwise clear the composition area."""
        if self.candidates is not None:
            self.close_candidates()
        else:
            rep = self._rep
            if self.learning and self.keys and self.report_sink is not None:
                rep.committed = False
                if not rep.first_ok:  # changed but still gave up
                    keys = self.keys[-24:]
                    self._problem("abandon", f"{keys}",
                                  {"keys": keys, "reading": keys_to_display(keys), "auto": self.text[-12:]})
                self._send_report(rep)
            self.reset()

    def forget_candidate(self, index: int) -> None:
        """Ctrl+Delete (in the candidate list): forget this learned word."""
        if self.user is not None and self.candidates and 0 <= index < len(self.candidates):
            self.user.forget(self.candidates[index].text)
            seg = self.current_segment()
            self._best = None
            if seg is not None:
                self.open_candidates()

    def undo_commit(self) -> str | None:
        """Ctrl+Backspace (just after a commit): undo this learning. Returns the text; it stays in the document."""
        if self.last_commit is None:
            return None
        if self.user is not None:
            if not self.user.undo_last_commit(self.last_commit.clock):  # another window has committed since
                self.last_commit = None
                return None
        text = self.last_commit.text
        self._unit = None
        self.last_commit.journal = []  # nothing left to take back if the text is deleted and typed again
        if self.report_sink is not None:
            self._send_report(Report(committed=False, undo=True))
        self.last_commit = None
        return text


def _lev(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]
