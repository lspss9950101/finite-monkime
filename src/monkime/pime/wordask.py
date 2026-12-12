"""An unseen English word: on the second commit, ask next to the cursor "Remember it?" (F1 remember, F2 no thanks, F3 do not ask again).

Remember = add it to the user's English words (learning.UserModel.add_en_word): then it is recognized everywhere (typing it in Chinese text does not convert it to Bopomofo),
and it becomes a target for spelling correction (monkmie → monkime). A project word (MCP) typed in another project's window can also be asked about; remembering it makes it valid everywhere.

What counts as an unseen word: English segments committed in Chinese mode (kind "en"), starting with an English letter, 3-24 alphanumerics long, and
not in the frequency list, the spelling dictionary, or the currently valid user / project English words, and the spell checker does not think it is a typo (typos go to the spelling hint).
The first time only counts occurrences (one-off words are not bothered); it is asked on the second. A word the user said no to is never asked again.
Frequency: at least GAP seconds between two questions, at most DAILY_MAX per day; the state is stored in the user model (word_ask) and is backed up together with the learning data.
"""

from __future__ import annotations

import datetime as _dt
import re
import time

from ..learning import UserModel
from .askrate import Question

ASK_AFTER = 2  # which commit number to ask at
DAILY_MAX = 8
GAP = 30.0
SEEN_LIMIT = 500  # only the counts of this many most recent words are kept
_WORD = re.compile(r"^[A-Za-z][A-Za-z0-9]{2,23}$")
REPLIES = {"bad": "記住了", "ok": "好，不記", "mute": "好，以後不問英文字"}  # F1／F2／F3（ANSWER_KEYS 的名稱）


class WordAsk:
    def __init__(self, user: UserModel, engine, clock=time.time):
        self.user = user
        self.engine = engine
        self.clock = clock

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
        if e.english.cost(w) is not None or w in e.speller.words or w in self.user.active_en_words():
            return False
        return e.speller.correction(word) is None

    def consider(self, words: list[str]) -> Question | None:
        """English segments of this commit; returns the question if one should be asked (at most one word per commit)."""
        st = self.state
        if st["muted"]:
            return None
        seen, declined = st["seen"], set(st["declined"])
        ask = None
        for word in dict.fromkeys(words):
            w = word.lower()
            if w in declined or not self.unknown(word):
                continue
            seen[w] = seen.get(w, 0) + 1
            if ask is None and seen[w] >= ASK_AFTER:
                ask = word
        if len(seen) > SEEN_LIMIT:  # keep only the ones with many counts
            for w in sorted(seen, key=seen.get)[: len(seen) - SEEN_LIMIT]:
                del seen[w]
        now = self.clock()
        if ask is None or st["n_today"] >= DAILY_MAX or now - st["last"] < GAP:
            return None
        st["last"] = now
        st["n_today"] += 1
        text = f"記住英文字「{ask}」？　F1 記住　F2 不用　F3 不要再問"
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
