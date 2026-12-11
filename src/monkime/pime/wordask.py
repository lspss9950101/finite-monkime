"""沒見過的英文字：第二次送出時在游標旁問「要記住嗎？」（F1 記住、F2 不用、F3 不要再問）。

記住 = 加進使用者的英文詞（learning.UserModel.add_en_word）：到處都認得（接著中文打不會被轉成注音），
也是拼字修正的目標（monkmie → monkime）。專案用詞（MCP）在別的專案視窗裡打到，一樣可以問，記住就變成到處有效。

什麼字算沒見過：中文模式送出的英文分段（kind "en"）、英文字母開頭的 3–24 個英數字，而且
詞頻表、拼字字典、目前有效的使用者／專案英文詞都沒有，拼字器也不覺得是打錯（打錯的走拼字提示）。
第一次只記次數（一次性的字不打擾），第二次才問；說「不用」的字不再問。
頻率：兩次提問至少間隔 GAP 秒、一天最多 DAILY_MAX 次；狀態存在使用者模型（word_ask），跟學習資料一起備份。
"""

from __future__ import annotations

import datetime as _dt
import re
import time

from ..learning import UserModel
from .askrate import Question

ASK_AFTER = 2  # 第幾次送出時問
DAILY_MAX = 8
GAP = 30.0
SEEN_LIMIT = 500  # 只記最近的這麼多個字的次數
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
        """這次送出的英文分段；該問就回傳問題（同一次最多問一個字）。"""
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
        if len(seen) > SEEN_LIMIT:  # 只留次數多的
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
        """answer：bad（F1 記住）、ok（F2 不用）、mute（F3 不要再問）、ignored（沒回答，下次再問）。"""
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
