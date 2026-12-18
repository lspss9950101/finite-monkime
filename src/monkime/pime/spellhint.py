"""Spelling hints in English mode: a misspelled English word shows a correction in a small window; Tab replaces it directly.

In English mode, keys go straight to the program (no composition), so this module only watches: it records what the current word has been typed as.
- What the word being typed will be (completion.py: completion and spelling correction are one model): a correction shows
  "teh → the　Tab", a completion "tomorrow　Tab" next to the cursor (spellHint to the DLL)
- Pressing Tab now: the Tab is swallowed and replaceBeforeCaret {expect, text} is sent; the DLL first checks that the text before the cursor really is expect, and replaces only then
  (if the cursor moved elsewhere and the text no longer lines up, nothing is done, so no wrong characters are deleted)
- Every finished word is learned (CompletionModel.observe_word): a word kept as typed after a hint counts against the hint, so a
  spelling the user keeps (teh, cfg) stops being corrected; accepted corrections are learned too (observe_typed)
- Settings: spell_tab for corrections, complete_en for completions (project words and the user's English words come first)

Requires the finite-monkime build of the PIME DLL: the official DLL does not recognize spellHint or replaceBeforeCaret, so a swallowed Tab would be wasted,
so when the official DLL is detected the whole feature is turned off (service.custom_dll, see dll.py) and Tab goes to the program as usual.
"""

from __future__ import annotations

from ..completion import CompletionModel, Lexicon
from ..learning import UserModel
from ..spell import Speller
from .keys import VK_BACK, VK_DELETE, VK_RETURN, VK_TAB, KeyEvent

def once_only(undo):
    """undo, that does nothing the second time (the commit undone, and the word typed on)."""
    left = [undo]
    return lambda: left.pop()() if left else None


IGNORE_LIMIT = 2  # symbols (service.py): after this many non-accepts of the same offer, stop offering it


class SpellHint:
    def __init__(self, speller: Speller, user: UserModel | None, lex: Lexicon | None = None):
        self.speller = speller
        self.user = user
        self.lex = lex if lex is not None else Lexicon("en", ())
        self._model = CompletionModel()  # without a user model (tests)
        self.word = ""
        self.fix: str | None = None
        self.shown = ""  # the hint currently shown ("" means nothing is shown)
        self.completing = False  # fix is a completion (adds to what was typed), not a correction
        self.words = None  # () -> project words plus user English words (lowercase is fine)
        self.complete = False  # setting complete_en
        self.correct = True  # setting spell_tab
        self.unsure = False  # typing on somewhere in a word whose start is not known: no hints, nothing learned, until it ends
        self.finished: tuple[str, list] | None = None  # the last word learned (both modes), and what takes that back
        self.sep = ""  # the word has ended with this (space, punctuation): fix is a correction of the finished word, Tab keeps sep

    @property
    def model(self) -> CompletionModel:
        return self.user.completion if self.user is not None else self._model

    def reset(self) -> None:
        self.word, self.fix, self.completing, self.sep, self.unsure = "", None, False, "", False

    def take_back(self, word: str) -> None:
        """The last word learned turned out to be unfinished (environ, then ment): as if it had not been learned."""
        if self.finished is not None and self.finished[0].lower() == word.lower():
            for undo in reversed(self.finished[1]):
                undo()
            self.finished = None

    def resume(self, word: str) -> None:
        """Back in a word that had ended (its space was deleted), or typed before: it has not ended, so its hint is shown again."""
        self.take_back(word)
        self.word, self.unsure = word, False
        self.fix = self._suggest()

    def wants_tab(self, ev: KeyEvent) -> bool:
        return ev.key_code == VK_TAB and self.fix is not None and not (ev.ctrl or ev.alt or ev.shift)

    def feed(self, ev: KeyEvent) -> None:
        """In English mode, every key pressed (the ones to hand to the program) is sent here."""
        ch = ev.char
        if self.unsure:
            if ev.key_code in (VK_RETURN, VK_TAB) or ch and not (ch.isascii() and (ch.isalnum() or ch in "'_")):
                self.reset()
            return
        if self.sep:  # a correction of the finished word was shown and Tab was not pressed: the word stays as typed
            back = ev.key_code == VK_BACK and not (ev.ctrl or ev.alt)
            word = self.word
            self._finish()
            if back:  # the separator was deleted: back in the word
                self.resume(word)
                return
        if ev.ctrl or ev.alt:
            self.reset()  # Ctrl+Backspace, Ctrl+←, shortcuts: we do not know how the text changed
        elif ev.key_code == VK_BACK:
            self.word = self.word[:-1]
        elif ch and ch.isascii() and (ch.isalpha() or (ch in "'_" and self.word) or (ch.isdigit() and self.word)):
            self.word += ch
        elif ch and ch.isascii() and ch.isprintable() and self.word and self._ended(ch):
            return  # the word ended: its correction is shown (tomor -> tumor), Tab takes it
        elif ev.key_code == VK_DELETE or ch or ev.key_code:
            self._finish()
        self.fix = self._suggest()

    def _ended(self, sep: str) -> bool:
        """The word just ended with sep (space, punctuation): what was a completion while typing is now judged as a finished word.
        Returns whether a correction is shown for it."""
        w = self.word
        if self.fix is not None:  # the hint while typing was not taken
            self.model.shown(self.fix, False, w)
        g = None
        if self.correct and len(w) >= 2 and w.replace("'", "").isalpha():
            g = self.model.suggest(self.lex, w, self.speller, fix=True, complete=False, finished=True)
        if g is None:
            self.fix = None
            self._finish()
            return False
        self.fix, self.completing, self.sep = g.word, False, sep
        return True

    def _finish(self) -> None:
        """The word ended as it was typed: learn it, and that a hint shown for it was not taken."""
        w = self.word
        if w and w.replace("'", "").isalpha():
            undo = [self.model.observe_word(self.lex, w, self.fix is not None and not self.fix.lower().startswith(w.lower()))]
            if self.fix is not None:
                undo += [self.model.shown(self.fix, False, w), self.model.observe_declined(self.lex, w)]
            self.finished = (w, undo)
        self.reset()

    def _suggest(self) -> str | None:
        self.completing = False
        w = self.word
        if len(w) < 2 or w.endswith("'"):
            return None
        own = self.words() if self.complete and self.words is not None else ()
        g = self.model.suggest(self.lex, w, self.speller, own, fix=self.correct, complete=self.complete)
        if g is None:
            return None
        self.completing = not g.fix
        return g.word

    def ghost_text(self) -> str:
        """The rest of the completion, drawn faint after the caret by the DLL. Faint text only adds: when Tab would change what is
        there (a correction, or a different case: set_Pro -> set_project), it is "" and the small window shows it."""
        if not self.fix or not self.completing or self.sep or not self.fix.startswith(self.word):
            return ""
        return self.fix[len(self.word):]

    def accept(self) -> dict:
        """Tab pressed: return the replacement command to send to the DLL."""
        cmd = {"expect": self.word + self.sep, "text": (self.fix or "") + self.sep}
        if self.fix is not None:
            self.model.shown(self.fix, True, self.fix)
            if not self.completing:
                self.model.observe_typed(self.lex, self.word, self.fix)
            self.model.observe_word(self.lex, self.fix)
        self.reset()
        return cmd

    def hint_update(self) -> str | None:
        """Return the new content only when the hint has changed (an empty string means turn it off)."""
        text = "" if not self.fix else f"{self.fix}　Tab" if self.completing else f"{self.word} → {self.fix}　Tab"
        if self.fix and self.sep.strip():
            text = f"{self.word}{self.sep} → {self.fix}{self.sep}　Tab"  # the punctuation is kept too
        if text == self.shown:
            return None
        self.shown = text
        return text
