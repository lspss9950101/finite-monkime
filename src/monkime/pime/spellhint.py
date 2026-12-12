"""Spelling hints in English mode: a misspelled English word shows a correction in a small window; Tab replaces it directly.

In English mode, keys go straight to the program (no composition), so this module only watches: it records what the current word has been typed as.
- When a word is misspelled (spell.Speller.correction is confident), send spellHint to the DLL, which shows "teh → the　Tab" next to the cursor
- Pressing Tab now: the Tab is swallowed and replaceBeforeCaret {expect, text} is sent; the DLL first checks that the text before the cursor really is expect, and replaces only then
  (if the cursor moved elsewhere and the text no longer lines up, nothing is done, so no wrong characters are deleted)
- If it is ignored (typing continues with a space or punctuation): one "not accepted" is recorded. If the same word is not accepted twice in a row, no hint is shown for it again (it is the user's own spelling)
- A half-typed word that is the start of a project word or a user English word is also shown, and Tab completes it (complete.py; setting complete_en).
  Completion competes with spelling correction by which is closer to what was typed; when equally close, completion wins

Requires the finite-monkime build of the PIME DLL: the official DLL does not recognize spellHint or replaceBeforeCaret, so a swallowed Tab would be wasted,
so when the official DLL is detected the whole feature is turned off (service.custom_dll, see dll.py) and Tab goes to the program as usual.
"""

from __future__ import annotations

from ..complete import complete_en, prefer_completion
from ..learning import UserModel
from ..spell import Speller
from .keys import VK_BACK, VK_DELETE, VK_TAB, KeyEvent

IGNORE_LIMIT = 2  # after this many non-accepts of the same word, stop hinting it


class SpellHint:
    def __init__(self, speller: Speller, user: UserModel | None):
        self.speller = speller
        self.user = user
        self.word = ""
        self.fix: str | None = None
        self.shown = ""  # the hint currently shown ("" means nothing is shown)
        self.completing = False  # fix is a completion (not a correction): non-accepts are not recorded
        self.words = None  # source of completions: () -> project words plus user English words
        self.complete = False  # setting complete_en

    def reset(self) -> None:
        self.word, self.fix, self.completing = "", None, False

    def wants_tab(self, ev: KeyEvent) -> bool:
        return ev.key_code == VK_TAB and self.fix is not None and not (ev.ctrl or ev.alt or ev.shift)

    def feed(self, ev: KeyEvent) -> None:
        """In English mode, every key pressed (the ones to hand to the program) is sent here."""
        ch = ev.char
        if ev.ctrl or ev.alt:
            self.reset()  # Ctrl+Backspace, Ctrl+←, shortcuts: we do not know how the text changed
        elif ev.key_code == VK_BACK:
            self.word = self.word[:-1]
        elif ch and ch.isascii() and (ch.isalpha() or (ch in "'_" and self.word) or (ch.isdigit() and self.word)):
            self.word += ch
        elif ev.key_code == VK_DELETE or ch or ev.key_code:
            self._finish()
        self.fix = self._suggest()

    def _finish(self) -> None:
        if self.fix is not None and not self.completing and self.user is not None:  # a hint was shown but not accepted
            w = self.word.lower()
            self.user.spell_ignored[w] = self.user.spell_ignored.get(w, 0) + 1
        self.reset()

    def _suggest(self) -> str | None:
        self.completing = False
        w = self.word.rstrip("'")
        if len(w) < 2 or w != self.word:
            return None
        done = complete_en(w, self.words()) if self.complete and self.words is not None else None
        fix = None
        if w.isalpha() and not (self.user is not None and self.user.spell_ignored.get(w.lower(), 0) >= IGNORE_LIMIT):
            fix = self.speller.correction(w)
        if prefer_completion(w, done, fix):  # the one closer to what was typed wins; when equally close, the remembered word wins
            self.completing = True
            return w + done[len(w):]  # the part already typed keeps the case it was typed in
        return fix

    def accept(self) -> dict:
        """Tab pressed: return the replacement command to send to the DLL."""
        cmd = {"expect": self.word, "text": self.fix}
        if self.user is not None and not self.completing:
            self.user.spell_ignored.pop(self.word.lower(), None)
        self.reset()
        return cmd

    def hint_update(self) -> str | None:
        """Return the new content only when the hint has changed (an empty string means turn it off)."""
        text = "" if not self.fix else f"{self.fix}　Tab" if self.completing else f"{self.word} → {self.fix}　Tab"
        if text == self.shown:
            return None
        self.shown = text
        return text
