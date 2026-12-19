"""Spaces at the Chinese-English boundary: detect boundaries, learn the user's habit, decide the output.

- **Required separator**: the keys on both sides of the space are letters (e.g. YT␣g;4 = YT上). Without the space the letters would stick together, so the user must type it; this does not mean they want a space in the output.

- **Free boundary**: other Chinese-English boundaries (e.g. 2k7meeting = 的meeting) convert correctly with or without a typed space, so the user's choice reflects their habit.

Learning looks only at free boundaries. On output:
- Required separator: kept or dropped according to the habit
- Free boundary with no typed space: when the habit is clear (enough evidence, high ratio), a space is inserted automatically
- The boundary with the document (the text right before or after the composition; #5): a space is added there the same way

The setting zh_en_space replaces the habit with a fixed choice (MODES).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .engine import Segment

_ALNUM_END, _ALNUM_START = re.compile(r"[A-Za-z0-9]+$"), re.compile(r"^[A-Za-z0-9]+")
LANG_KINDS = {"zh", "abbrev", "en", "code", "user"}


@dataclass(frozen=True, slots=True)
class Boundary:
    left: int  # index of the segment on the left
    right: int  # index of the segment on the right
    space: int | None  # index of the space segment between them (None if there is none)
    required: bool  # whether the space is a required separator
    number: bool = False  # next to a number (10分鐘): no space is added, and the user's choice there says nothing about English


# zh_en_space: "auto" follows the learned habit; "keep" outputs spaces as typed; "always" adds one at every boundary; "never" drops them
MODES = ("auto", "keep", "always", "never")


@dataclass(frozen=True, slots=True)
class SpacingPolicy:
    keep_required: bool = True  # whether to output required-separator spaces
    auto_insert: bool = False  # whether to auto-insert spaces at free boundaries typed without one
    keep_free: bool = True  # whether to output spaces typed at free boundaries ("never" drops them)
    lead: bool = False  # a space before the composition: the document text before it is the other language (decided by Session)
    tail: bool = False  # a space after it, likewise for the text after it (added to the whole text only, not to partial renders)


_NUMBER = re.compile(r"\d[\d.,:/%~-]*")


def text_lang(text: str, end: bool) -> str | None:
    """The language of the document's text next to the composition, at its end (before the composition) or start (after it):
    "en" for English (python3 too), "zh" for CJK, None for anything else, numbers included (10 ｜ 分鐘: no space)."""
    ch = text[-1:] if end else text[:1]
    if not ch:
        return None
    if ch.isascii():
        run = (_ALNUM_END if end else _ALNUM_START).search(text)
        return "en" if run and not run.group().isdigit() else None
    return "zh" if "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff" else None


def edge_lang(seg: Segment) -> str | None:
    return None if seg.kind == "code" and _NUMBER.fullmatch(seg.text) else _lang(seg)


def _lang(seg: Segment) -> str | None:
    if seg.kind in ("en", "code"):  # spacing habits for code snippets follow English
        return "en"
    if seg.kind in ("zh", "abbrev", "user"):
        return "en" if seg.text.isascii() else "zh"
    return None


def find_boundaries(segments: list[Segment], keys: str) -> list[Boundary]:
    """Find Chinese-English boundaries (at most one space segment between the two sides)."""
    out = []
    i = 0
    n = len(segments)
    while i < n:
        a = _lang(segments[i])
        if a is None:
            i += 1
            continue
        j = i + 1
        space = None
        if j < n and segments[j].kind == "space":
            space = j
            j += 1
        if j < n:
            b = _lang(segments[j])
            if b is not None and b != a:
                required = False
                if space is not None:
                    s = segments[space]
                    before = keys[s.start - 1] if s.start > 0 else ""
                    after = keys[s.end] if s.end < len(keys) else ""
                    required = before.isascii() and before.isalpha() and after.isascii() and after.isalpha()
                number = any(segments[k].kind == "code" and _NUMBER.fullmatch(segments[k].text) for k in (i, j))
                out.append(Boundary(i, j, space, required, number))
        i += 1
    return out


def render(segments: list[Segment], keys: str, policy: SpacingPolicy) -> str:
    """Output the text according to the habit."""
    drop: set[int] = set()
    insert_after: set[int] = set()
    for b in find_boundaries(segments, keys):
        if b.space is not None and (not policy.keep_required if b.required else not policy.keep_free):
            drop.add(b.space)
        elif b.space is None and policy.auto_insert and not b.number:
            insert_after.add(b.left)
    parts = [" "] if policy.lead else []
    for i, seg in enumerate(segments):
        if i not in drop:
            parts.append(seg.text)
        if i in insert_after:
            parts.append(" ")
    return "".join(parts)
