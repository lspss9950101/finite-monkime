"""Corrections made after the commit: the sentence is sent with a wrong word, then the word is deleted in the document and typed again.

Recent follows the last committed characters and the caret among them, from the keys that go to the program (Backspace, Delete, left, right) and,
where the program tells, from the text around the caret (so a mouse click is followed too). What was deleted at the caret is compared with the next commit:

- same sounds, other characters: the old word was the wrong choice. What its commit taught is taken back, it counts as rejected and the new word as picked
- same sounds, same characters (typed again because they were behind the mistake): taken back too, otherwise they would count twice
- other sounds: another wording, nothing to learn (a typo is recognized by Session._retyped_typos from the keystrokes). But if the first deleted word
  had been looked up in the candidate list (Committed.tried), the right one was not there and any was taken: that pick is taken back

The position can be wrong (a terminal tells nothing about its text), so nothing is concluded from a deletion alone: the sounds have to match.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from .bopomofo import parse_syllable

if TYPE_CHECKING:
    from .engine import Segment
    from .session import Committed

KEEP = 200  # characters


@dataclass(frozen=True, eq=False)
class Cell:
    """One committed character."""

    char: str
    sound: object  # base syllable (without tone) of a Chinese character, otherwise None
    record: Committed
    seg: int | None  # index in record.segments; None for a space that was added


def cells_of(record: Committed) -> list[Cell]:
    flat: list[tuple[str, object, int]] = []
    for i, s in enumerate(record.segments):
        sounds: list = [None] * len(s.text)
        if s.kind == "zh" and len(s.reading) == len(s.text):
            sounds = [p[0] if (p := parse_syllable(r)) is not None else None for r in s.reading]
        flat += [(ch, snd, i) for ch, snd in zip(s.text, sounds)]
    out, k = [], 0
    for ch in record.text:
        if k < len(flat) and flat[k][0] == ch:
            out.append(Cell(ch, flat[k][1], record, flat[k][2]))
            k += 1
        else:
            out.append(Cell(ch, None, record, None))
    return out


def _same(a: Cell, b: Cell) -> bool:
    return a.char == b.char or (a.sound is not None and a.sound == b.sound)


@dataclass
class Fix:
    """What a commit corrects in earlier ones."""

    segments: list[Segment]  # of the new commit; a retyped part of a word is completed with the rest of the word that stayed
    manual: set[int]
    prev: str | None
    following: str | None = None  # the word after the caret that stayed in the document
    rejected: list[tuple[str | None, Segment]] = field(default_factory=list)
    take_back: list[tuple] = field(default_factory=list)  # journal items of earlier commits
    changes: list[tuple[str, str, tuple[str, ...]]] = field(default_factory=list)  # (old word, corrected word, reading)
    records: list[Committed] = field(default_factory=list)  # commits that turned out to be wrong


class Recent:
    def __init__(self) -> None:
        self.cells: list[Cell] = []
        self.caret: int | None = None  # None: unknown
        self.anchor: int | None = None  # other end of a Shift+arrow selection
        self.removed: list[Cell] = []  # deleted at the caret, in text order

    def lost(self) -> None:
        """The caret went somewhere unknown. The characters are kept: the text around the caret may tell where it is (locate)."""
        self.caret = self.anchor = None
        self.removed = []

    def _cut(self, start: int, end: int, before: bool) -> None:
        gone = self.cells[start:end]
        del self.cells[start:end]
        self.removed = [*gone, *self.removed] if before else [*self.removed, *gone]
        self.caret, self.anchor = start, None

    def cut_selection(self) -> bool:
        if self.caret is None or self.anchor is None or self.anchor == self.caret:
            self.anchor = None
            return False
        a, b = sorted((self.caret, self.anchor))
        self.removed = []
        self._cut(a, b, True)
        return True

    def backspace(self) -> None:
        if self.caret is None or self.cut_selection():
            return
        if self.caret == 0:
            self.lost()
        else:
            self._cut(self.caret - 1, self.caret, True)

    def delete(self) -> None:
        if self.caret is None or self.cut_selection():
            return
        if self.caret == len(self.cells):
            self.lost()
        else:
            self._cut(self.caret, self.caret + 1, False)

    def move(self, step: int, select: bool = False) -> None:
        if self.caret is None:
            return
        if not select and self.anchor is not None and self.anchor != self.caret:  # an arrow key ends the selection at that side
            self.caret = (max if step > 0 else min)(self.caret, self.anchor)
            self.anchor = None
            return
        if not select:
            self.anchor = None
        elif self.anchor is None:
            self.anchor = self.caret
        self.removed = []
        to = self.caret + step
        if 0 <= to <= len(self.cells):
            self.caret = to
        else:
            self.lost()

    def locate(self, before: str, after: str) -> None:
        """The document's text around the caret: find out where that is and which characters are gone."""
        if not before or not self.cells:  # programs that cannot tell say it is empty
            return
        text = "".join(c.char for c in self.cells)
        n = len(text)

        def left(i: int) -> int | None:
            """How many characters before position i agree; None if they do not."""
            k = min(i, len(before), 8)
            return k if text[i - k : i] == before[len(before) - k :] else None

        def right(j: int) -> int | None:
            k = min(n - j, len(after))
            return k if text[j : j + k] == after[:k] and (k or j == n) else None

        if self.caret is not None and left(self.caret) is not None and right(self.caret) is not None:
            return  # as followed from the keys
        ends = [(j, k) for j in range(n + 1) if (k := right(j)) is not None]
        found = [(j - i, -(a + b), i, j) for i in range(n + 1) if (a := left(i)) is not None for j, b in ends if j >= i and a + b >= 2]
        self.lost()
        if found:
            _, _, i, j = min(found)
            self._cut(i, j, True)
        else:
            self.cells = []

    def commit(self, record: Committed, matched: int = 0) -> None:
        """A commit went in at the caret; its first characters replaced `matched` of the removed ones."""
        new = cells_of(record)
        if self.caret is None:
            self.cells, self.caret = [], 0
        self.cells[self.caret : self.caret] = new
        self.caret += len(new)
        self.removed = self.removed[matched:] if matched == len(new) else []
        self.anchor = None
        extra = min(len(self.cells) - KEEP, self.caret)
        if extra > 0:
            del self.cells[:extra]
            self.caret -= extra

    def take_out(self, record: Committed) -> None:
        """The commit was undone and its text deleted."""
        if self.caret is not None:
            self.caret -= sum(c.record is record for c in self.cells[: self.caret])
        self.cells = [c for c in self.cells if c.record is not record]
        self.removed, self.anchor = [], None

    def deleted(self) -> list[str]:
        """Beginnings that are probably wrong when the same sounds are typed again: everything that was deleted (something in it was wrong);
        up to a word that was looked up in the candidate list, with the word taken there and with the one it replaced."""
        if not any(c.sound is not None for c in self.removed):
            return []
        out, text, last = ["".join(c.char for c in self.removed)], "", None
        for c in self.removed:
            if c.seg is not None and (c.record, c.seg) != last and c.seg in c.record.tried and self._whole(c):
                out += [text + t for t in (c.record.segments[c.seg].text, *c.record.replaced(c.seg))]
            last = (c.record, c.seg)
            text += c.char
        return list(dict.fromkeys(out))

    def _whole(self, cell: Cell) -> bool:
        """All of the word is deleted."""
        return not any(c.record is cell.record and c.seg == cell.seg for c in self.cells)

    def given_up(self) -> Cell | None:
        """The first deleted word, if it was looked up in the candidate list: what was wanted was not there."""
        c = self.removed[0] if self.removed else None
        return c if c is not None and c.seg is not None and c.seg in c.record.tried and self._whole(c) else None

    # ---- Comparing ----

    def old_keys(self) -> str | None:
        """Keystrokes of what was deleted, if it starts at a word (to recognize a typo)."""
        if not self.removed or self.removed[0].seg is None:
            return None
        rec, si = self.removed[0].record, self.removed[0].seg
        if self.caret and (p := self.cells[self.caret - 1]).record is rec and p.seg == si:
            return None
        last = max(c.seg for c in self.removed if c.record is rec and c.seg is not None)
        return rec.keys[rec.segments[si].start : rec.segments[last].end]

    def compare(self, record: Committed, known) -> tuple[Fix | None, int]:
        """The fix in a new commit (not put in yet) and how many of the deleted characters it replaces. known(word): whether it is a word."""
        new, old = cells_of(record), self.removed
        n = 0
        while n < min(len(new), len(old)) and _same(old[n], new[n]):
            n += 1
        if n == 0 or (n == 1 and len(new) > 1 and len(old) > 1 and old[0].char != new[0].char):
            return None, 0  # nothing in common, or a single syllable that may be a coincidence
        fix = Fix(list(record.segments), set(record.manual), record.prev)
        caret = self.caret or 0
        words: dict[tuple[int, int], list[int]] = {}  # (commit, its segment) -> positions in old/new
        for k in range(n):
            if (si := old[k].seg) is not None:
                words.setdefault((id(old[k].record), si), []).append(k)
        touched: dict[int, tuple[Committed, set[int]]] = {}
        merged: dict[int, tuple[int, Segment]] = {}  # first new segment -> (index after the last one, completed word)
        for (rid, si), at in words.items():
            rec = old[at[0]].record
            seg = rec.segments[si]
            kept_left = "".join(c.char for c in self.cells[:caret] if c.record is rec and c.seg == si)
            kept_right = "".join(c.char for c in self.cells[caret:] if c.record is rec and c.seg == si)
            word = kept_left + "".join(new[k].char for k in at) + kept_right
            changed = [k for k in at if old[k].char != new[k].char]
            prev = next((s.text for s in reversed(rec.segments[:si]) if s.kind not in ("space", "raw")), rec.prev)
            complete = len(word) == len(seg.text)  # all of the word is there again
            if at[0] == 0 and not kept_left:
                fix.prev = prev
            if complete and (kept_left or kept_right):
                span = sorted({i for k in at if (i := new[k].seg) is not None})
                inside = all(c.seg not in span or k in at for k, c in enumerate(new))
                complete = bool(span) and inside and (not changed or known(word))
                if complete:
                    a, b = record.segments[span[0]], record.segments[span[-1]]
                    merged[span[0]] = (span[-1] + 1, replace(seg, start=a.start, end=b.end, text=word, typo=(), typo_cost=0.0))
                    if at[0] == 0:
                        fix.prev = prev
            if changed:
                fix.rejected.append((prev, replace(seg, typo=(), typo_cost=0.0)))
                fix.changes.append((seg.text, word, seg.reading))
                fix.manual |= {i for k in changed if (i := new[k].seg) is not None}
                if not any(r is rec for r in fix.records):
                    fix.records.append(rec)
                if word in rec.replaced(si):  # back to what it was before the pick
                    fix.take_back += rejections_of(rec, si)
            if changed or complete:
                touched.setdefault(rid, (rec, set()))[1].add(si)
        for rec, idx in touched.values():
            fix.take_back += items_of(rec, idx)
        if n == len(new) == len(old) and caret < len(self.cells) and (c := self.cells[caret]).seg is not None:
            i = c.seg + (c.record is old[-1].record and c.seg == old[-1].seg)  # the rest of a completed word is not the next word
            if i < len(c.record.segments) and c.record.segments[i].kind == "zh":
                fix.following = c.record.segments[i].text
        if merged:
            segments: list[Segment] = []
            manual: set[int] = set()
            i = 0
            while i < len(fix.segments):
                end, seg = merged.get(i, (i + 1, fix.segments[i]))
                if any(j in fix.manual for j in range(i, end)):
                    manual.add(len(segments))
                segments.append(seg)
                i = end
            fix.segments, fix.manual = segments, manual
        return fix, n


def rejections_of(record: Committed, seg: int) -> list[tuple]:
    """What the commit held against the words that were replaced by this one."""
    texts = set(record.replaced(seg))
    want = Counter(k for p, s in record.rejected if s.text in texts for k in (s.text, (p, s.text)))
    out = []
    for item in reversed(record.journal):  # rejections come after the counts
        if want[item[1]] > 0:
            want[item[1]] -= 1
            out.append(item)
    return out


def items_of(record: Committed, segs: set[int]) -> list[tuple]:
    """What the commit taught about these words: counts and collocations with their neighbours."""
    words = [record.prev, *(s.text for s in record.segments), ""]
    at = {i + 1 for i in segs}
    want: Counter = Counter()
    for size in (1, 2, 3):
        for i in range(len(words) - size + 1):
            if at & set(range(i, i + size)):
                want[words[i] if size == 1 else tuple(words[i : i + size])] += 1
    out = []
    for item in record.journal:  # (table, key, scope, amount, clock)
        if item[0] != "phrase" and item[1] != "" and want[item[1]] > 0:
            want[item[1]] -= 1
            out.append(item)
    return out
