"""ASCII combinations: "->" just typed offers "→" in the small window, and Tab replaces it; without Tab nothing changes.

Both modes: in English mode the text before the caret is checked (service._offer_phrase, replaced by the DLL like a quick phrase);
while composing, the keys (Session.symbol_fix: the composition goes on after it). The keys are what was pressed, so > counts only when
typed with Shift: -. is ㄦㄡ, never ->.
These are specific enough that a combination not taken is offered again next time (no ignore count as for corrections).
Turned off with the symbol category "ascii" (settings symbol_off).
"""

from __future__ import annotations

CATEGORY = "ascii"

COMBOS = {
    "<->": "↔", "<=>": "⇔", "->": "→", "<-": "←", "=>": "⇒",
    "<-->": "⟷", "<==>": "⟺", "-->": "⟶", "<--": "⟵", "==>": "⟹", "<==": "⟸",  # long arrows
    "!=": "≠", "<=": "≤", ">=": "≥", "~=": "≈", "+-": "±",
    "...": "…", "--": "—",
    "(c)": "©", "(r)": "®", "(tm)": "™",
}
_LONGEST_FIRST = sorted(COMBOS, key=len, reverse=True)


def at_end(text: str) -> tuple[str, str] | None:
    """The combination text ends with: (as typed, the symbol); the longest one wins (<-> rather than ->)."""
    low = text.lower()
    for c in _LONGEST_FIRST:
        if low.endswith(c):
            return text[-len(c):], COMBOS[c]
    return None
