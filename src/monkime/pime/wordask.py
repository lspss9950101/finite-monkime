"""An unseen English word: on the second commit, ask next to the cursor "Remember it?" (F1 remember, F2 no thanks, F3 do not ask again).

Remember = add it to the user's English words (learning.UserModel.add_en_word): then it is recognized everywhere (typing it in Chinese text does not convert it to Bopomofo),
and it becomes a target for spelling correction (monkmie → monkime). A project word (MCP) typed in another project's window can also be asked about; remembering it makes it valid everywhere.

What counts as an unseen word: English segments committed in Chinese mode (kind "en"), starting with an English letter, 3-24 alphanumerics long, and
not in the frequency list, the spelling dictionary, or the currently valid user / project English words, and the spell checker does not think it is a typo (typos go to the spelling hint).
The first time only counts occurrences (one-off words are not bothered); it is asked on the second. A word the user said no to is never asked again.
Whether or not the question was answered, a word typed AUTO_AFTER times is learned (setting learn_en_words), unless the user said no to it.
Longer words from the word lists (claude, kubectl) are learned the same way but never asked about: completion only offers the user's own words.

English mode: the keys go to the program, so WordWatch only watches which words are finished. Something typed there may be a password (a terminal
does not tell), so only plain letters count, a word ended by Enter or Tab does not, and the counts stay in memory until the word is learned.

Frequency: at least GAP seconds between two questions, at most DAILY_MAX per day; the state is stored in the user model (word_ask) and is backed up together with the learning data.
"""

from __future__ import annotations

import datetime as _dt
import re
import time

from ..learning import UserModel
from .askrate import ANSWER_NAMES, Question
from .keys import VK_BACK, KeyEvent

AUTO_AFTER = 3  # typed this many times: learned without asking (unless the user said no)
KNOWN_MIN = 6  # words already in the word lists are only worth remembering (for completion) from this length on
ASK_AFTER = 2  # which commit number to ask at
DAILY_MAX = 8
GAP = 30.0
SEEN_LIMIT = 500  # only the counts of this many most recent words are kept
_WORD = re.compile(r"^[A-Za-z][A-Za-z0-9]{2,23}$")
REPLIES = {"bad": "記住了", "ok": "好，不記", "mute": "好，以後不問英文字"}  # F1 / F2 / F3 (names in ANSWER_KEYS)


class WordAsk:
    def __init__(self, user: UserModel, engine, clock=time.time):
        self.user = user
        self.engine = engine
        self.clock = clock
        self.auto = True  # setting learn_en_words
        self.ask = True  # setting ask_words
        self._watched: dict[str, int] = {}  # English mode: counts, memory only

    @property
    def state(self) -> dict:
        st = self.user.word_ask
        st.setdefault("seen", {})
        st.setdefault("declined", [])
        st.setdefault("muted", False)
        today = _dt.date.today().isoformat()
        if st.get("day") != today:
            st["day"], st["n_today"] = today, 0
        st.setdefault("last", 0.0)
        return st

    def unknown(self, word: str) -> bool:
        if not _WORD.match(word):
            return False
        w = word.lower()
        e = self.engine
        if e.english.cost(w) is not None or w in e.speller.words or w in self.user.active_en_words() or w in e.triggers:
            return False
        return e.speller.correction(word) is None

    def worth(self, word: str) -> bool:
        """Worth learning without asking: an unseen word, or a longer one from the word lists that completion does not offer yet."""
        if self.unknown(word):
            return True
        return (len(word) >= KNOWN_MIN and bool(_WORD.match(word)) and word.lower() not in self.user.active_en_words()
                and self.engine.speller.correction(word) is None)

    def _learn(self, word: str) -> None:
        self.user.add_en_word(word)
        self.user.claim(word)

    def typed(self, word: str) -> bool:
        """A word finished in English mode; returns whether it was learned now."""
        w = word.lower()
        if not self.auto or not word.isalpha() or w in self.state["declined"] or not self.worth(word):
            return False
        self._watched[w] = self._watched.pop(w, 0) + 1  # moved to the end: the oldest are dropped first
        if self._watched[w] < AUTO_AFTER:
            if len(self._watched) > SEEN_LIMIT:
                del self._watched[next(iter(self._watched))]
            return False
        del self._watched[w]
        self.state["seen"].pop(w, None)
        self._learn(word)
        return True

    def _uncount(self, w: str, word: str, n: int, known: bool, owned: bool) -> None:
        """Ctrl+Backspace after a commit: as if the word had not been in it."""
        seen = self.state["seen"]
        if n:
            seen[w] = n
        else:
            seen.pop(w, None)
        if not known:
            self.user.en_words.discard(w)
        if owned:
            self.user.term_owned.add(word)

    def consider(self, words: list[str]) -> Question | None:
        """English segments of this commit; returns the question if one should be asked (at most one word per commit)."""
        st = self.state
        self.learned = False
        seen, declined = st["seen"], set(st["declined"])
        ask = None
        for word in dict.fromkeys(words):
            w = word.lower()
            unknown = self.unknown(word)
            if w in declined or not (unknown or (self.auto and self.worth(word))):
                continue
            before = seen.get(w, 0)
            known = w in self.user.en_words
            owned = word in self.user.term_owned
            self.user._undo.append(lambda w=w, word=word, n=before, known=known, owned=owned: self._uncount(w, word, n, known, owned))
            seen[w] = before + 1
            if self.auto and seen[w] >= AUTO_AFTER:
                del seen[w]
                self._learn(word)
                self.learned = True
            elif ask is None and unknown and seen[w] >= ASK_AFTER:
                ask = word
        if len(seen) > SEEN_LIMIT:  # keep only the ones with many counts
            for w in sorted(seen, key=seen.get)[: len(seen) - SEEN_LIMIT]:
                del seen[w]
        now = self.clock()
        if not self.ask or st["muted"] or ask is None or st["n_today"] >= DAILY_MAX or now - st["last"] < GAP:
            return None
        st["last"] = now
        st["n_today"] += 1
        yes, no, mute = ANSWER_NAMES
        text = f"記住英文字「{ask}」？　{yes} 記住　{no} 不用　{mute} 不要再問"
        return Question("learn_word", ask, text, now, REPLIES)

    def answer(self, q: Question, answer: str) -> None:
        """answer: bad (F1 remember), ok (F2 no thanks), mute (F3 do not ask again), ignored (no answer; ask again next time)."""
        st = self.state
        w = q.sig.lower()
        if answer == "bad":
            self.user.add_en_word(q.sig)
            self.user.claim(q.sig)
            st["seen"].pop(w, None)
        elif answer == "ok":
            st["declined"] = sorted(set(st["declined"]) | {w})[-SEEN_LIMIT:]
            st["seen"].pop(w, None)
        elif answer == "mute":
            st["muted"] = True


class WordWatch:
    """English mode: which word has just been finished. Only plain typing counts; anything that may have moved the caret starts over."""

    def __init__(self) -> None:
        self.word = ""

    def reset(self) -> None:
        self.word = ""

    def feed(self, ev: KeyEvent) -> str | None:
        ch = ev.char
        if ev.ctrl or ev.alt:
            self.word = ""
        elif ev.key_code == VK_BACK:
            self.word = self.word[:-1]
        elif ch and ch.isascii() and ch.isprintable() and ch not in " .,;:!?)\"":
            self.word += ch  # digits and symbols stay in: they make the whole thing not a word
        else:
            done, self.word = self.word, ""
            if ch and ch.isprintable() and done.isascii() and done.isalpha():  # ended by a space or punctuation, not by Enter or Tab
                return done
        return None
