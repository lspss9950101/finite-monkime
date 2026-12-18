"""Quick phrases (#9): a trigger the user chose ("email1") stands for a longer text (an address, a phone number). When the trigger has
been typed, the small window shows "email1 → …　Tab", and Tab replaces it; without Tab nothing changes.

The texts are often personal data, so they only ever go from settings.json to the program being typed in: they do not enter the
composition (Session), so nothing is learned or logged from them, and the diagnostics file leaves them out (diagexport.py).
"""

from __future__ import annotations

from ..bopomofo import KEY_TO_TONE

MAX_PHRASES, MAX_TRIGGER, MAX_TEXT = 100, 20, 500
SHOWN = 24  # characters of the text shown in the hint


def problem(phrases: object) -> str | None:
    """Why this list cannot be saved (None: it can)."""
    if not isinstance(phrases, list) or len(phrases) > MAX_PHRASES:
        return f"最多 {MAX_PHRASES} 個"
    seen = set()
    for p in phrases:
        if not isinstance(p, dict) or set(p) != {"trigger", "text"} or not all(isinstance(v, str) for v in p.values()):
            return "格式不對"
        trigger, text = p["trigger"], p["text"]
        if not 2 <= len(trigger) <= MAX_TRIGGER or not trigger.isprintable() or any(c.isspace() for c in trigger):
            return f"觸發詞要 2 到 {MAX_TRIGGER} 個字，不能有空白"
        if not text.strip() or len(text) > MAX_TEXT or not text.isprintable():
            return f"內容要 1 到 {MAX_TEXT} 個字，不能換行"
        if trigger.lower() in seen:
            return f"「{trigger}」重複了"
        seen.add(trigger.lower())
    return None


def hint(typed: str, text: str) -> str:
    return f"{typed} → {text if len(text) <= SHOWN else text[:SHOWN] + '…'}　Tab"


def in_text(phrases: list[dict], typed: str) -> tuple[str, str] | None:
    """The trigger just finished at the end of text typed directly (English mode): (as typed, what it stands for)."""
    for p in sorted(phrases, key=lambda p: -len(p["trigger"])):
        n = len(p["trigger"])
        if typed[-n:].lower() == p["trigger"].lower() and not (typed[-n].isalnum() and typed[:-n][-1:].isalnum()):
            return typed[-n:], p["text"]
    return None


def in_composition(phrases: list[dict], keys: str, segments: list) -> tuple[int, str, str] | None:
    """The trigger just finished at the end of the composition: (start keystroke, trigger as typed or shown, what it stands for).
    An ASCII trigger is compared with the keys (as Bopomofo it may look like anything), any other with whole words as shown."""
    starts = {s.start for s in segments}
    for p in sorted(phrases, key=lambda p: -len(p["trigger"])):
        trigger, n = p["trigger"], len(p["trigger"])
        if trigger.isascii():
            at = len(keys) - n
            if at < 0 or keys[at:].lower() != trigger.lower():
                continue
            before = keys[at - 1 : at]
            if at == 0 or at in starts or before in KEY_TO_TONE or not (before.isalnum() and trigger[0].isalnum()):
                return at, keys[at:], p["text"]
        else:
            shown = ""
            for s in reversed(segments):
                shown = s.text + shown
                if len(shown) >= n:
                    if shown == trigger:
                        return s.start, trigger, p["text"]
                    break
    return None
