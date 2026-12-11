"""中英交界的空白：判斷交界、學習使用者習慣、決定輸出。

- **必要分隔**：空白兩側的按鍵都是字母（例如 YT␣g;4 = YT上），不打空白字母會黏在一起，
  所以使用者「必須」打，不代表他想要輸出空白。
- **自由交界**：其餘的中英交界（例如 2k7meeting = 的meeting），打不打空白都轉得出來，
  使用者的選擇才代表習慣。

學習只看自由交界；輸出時：
- 必要分隔：依習慣保留或拿掉
- 沒打空白的自由交界：習慣很明確（證據夠、比例高）時自動補上空白
"""

from __future__ import annotations

from dataclasses import dataclass

from .engine import Segment

LANG_KINDS = {"zh", "abbrev", "en", "code", "user"}


@dataclass(frozen=True, slots=True)
class Boundary:
    left: int  # 左邊分段的索引
    right: int  # 右邊分段的索引
    space: int | None  # 中間的空白分段索引（沒有則 None）
    required: bool  # 空白是不是必要分隔


@dataclass(frozen=True, slots=True)
class SpacingPolicy:
    keep_required: bool = True  # 必要分隔的空白要不要輸出
    auto_insert: bool = False  # 沒打空白的自由交界要不要自動補


def _lang(seg: Segment) -> str | None:
    if seg.kind in ("en", "code"):  # 程式碼片段的空白習慣照英文
        return "en"
    if seg.kind in ("zh", "abbrev", "user"):
        return "en" if seg.text.isascii() else "zh"
    return None


def find_boundaries(segments: list[Segment], keys: str) -> list[Boundary]:
    """找出中英交界（中間最多隔一個空白分段）。"""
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
                out.append(Boundary(i, j, space, required))
        i += 1
    return out


def render(segments: list[Segment], keys: str, policy: SpacingPolicy) -> str:
    """依習慣輸出文字。"""
    drop: set[int] = set()
    insert_after: set[int] = set()
    for b in find_boundaries(segments, keys):
        if b.space is not None and b.required and not policy.keep_required:
            drop.add(b.space)
        elif b.space is None and policy.auto_insert:
            insert_after.add(b.left)
    parts = []
    for i, seg in enumerate(segments):
        if i not in drop:
            parts.append(seg.text)
        if i in insert_after:
            parts.append(" ")
    return "".join(parts)
