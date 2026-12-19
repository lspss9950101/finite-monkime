"""Quick phrases (#9): a trigger the user chose ("email1") stands for a longer text (an address, a phone number). When the trigger has
been typed, the small window shows "email1 → …　Tab", and Tab replaces it; without Tab nothing changes.

The texts are often personal data, so they only ever go from settings.json to the program being typed in: they do not enter the
composition (Session), so nothing is learned or logged from them, and the diagnostics file leaves them out (diagexport.py).
"""

from __future__ import annotations

import math

from ..bopomofo import KEY_TO_TONE

MAX_PHRASES, MAX_TRIGGER, MAX_TEXT = 100, 20, 500
EXAMPLE = {"trigger": "monkime", "text": "有限猴子輸入法"}  # there from the start (settings.py); the tutorial has it even when it was deleted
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


def add_to_words(engine, user, phrases: list[dict]) -> None:
    """The triggers are words: typed whole they are not converted to something else (email1 was email不), and a start of one is
    completed. English or symbols: Engine.set_triggers; Chinese: the user model's words, as likely as a project word. Called at
    every key (Server.sync_engine), so it returns at once when nothing changed."""
    triggers = tuple(p["trigger"] for p in phrases)
    if user._phrase_triggers == triggers and getattr(engine, "_phrase_triggers", ()) == triggers:
        return
    from ..reverse import ReverseLookupError, sentence_to_syllables

    engine.set_triggers(t for t in triggers if t.isascii())
    chinese = {}
    for t in triggers:
        if not any(c.isascii() for c in t) and t not in engine.dict.word_freq:
            try:
                chinese[t] = tuple(base for base, _ in sentence_to_syllables(t, engine.dict))
            except ReverseLookupError:
                pass  # a character without a reading: it still works when it is on the screen
    user.set_triggers(chinese, math.exp(engine.dict.log_total - engine.config.en_project_cost))
    user._phrase_triggers = engine._phrase_triggers = triggers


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
    An ASCII trigger is looked for in the keys (as Bopomofo it may look like anything), with English words as shown, so one that a
    completion or a correction finished counts too (ema → email, then 1); any other one is compared with whole words as shown."""
    starts = {s.start for s in segments}
    typed = [(keys[s.start : s.end], s.start, True) for s in segments]
    shown = [(s.text, s.start, False) if s.kind in ("en", "code") else t for s, t in zip(segments, typed)]
    for p in sorted(phrases, key=lambda p: -len(p["trigger"])):
        trigger, n = p["trigger"], len(p["trigger"])
        if trigger.isascii():
            for pieces in (typed, shown):
                text = "".join(x for x, _, _ in pieces)
                at = len(text) - n
                if at < 0 or text[at:].lower() != trigger.lower():
                    continue
                before, start, passed = text[at - 1 : at] if at else "", None, 0
                for x, k, exact in pieces:
                    if passed <= at < passed + len(x):
                        start = k + at - passed if exact or x == keys[k : k + len(x)] else k if at == passed else None
                    passed += len(x)
                if start is not None and (at == 0 or start in starts or before in KEY_TO_TONE or not (before.isalnum() and trigger[0].isalnum())):
                    return start, text[at:], p["text"]
        else:
            tail = ""
            for s in reversed(segments):
                tail = s.text + tail
                if len(tail) >= n:
                    if tail == trigger:
                        return s.start, trigger, p["text"]
                    break
    return None
