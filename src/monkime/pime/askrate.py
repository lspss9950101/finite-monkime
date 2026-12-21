"""Automatic question: when the sentence just typed had a serious problem, ask next to the cursor "Does it matter much?" (F1 = very laggy, F2 = fine, F3 = do not ask about this kind again).

Deciding whether to ask:
1. Severity: the problems in the sentence (typinglog.Report.problems) each have a weight; only considered when the total is ≥ THRESHOLD;
   a sentence with no single problem but many edits (≥ 4) also counts as a kind (many_edits)
2. Ask only while the user's feeling about this kind is still unclear: answered ≥ 3 times and very consistently (the Beta-posterior share of "laggy" > 0.75 or < 0.25),
   or answered ≥ 8 times, then stop asking; a kind that got F3 is never asked
3. Frequency: at first it asks almost every time (rate = 1); each answer × 0.85, each unanswered question × 0.6, minimum 0.08;
   two questions are at least 60 seconds / rate apart (1 minute at first, about 12 minutes at the lowest rate), at most DAILY_MAX per day

Answers are stored in the ratings table of typing_log.sqlite (the analysis report uses them to order the kinds of problems); the state is stored in kv.
"""

from __future__ import annotations

import datetime as _dt
import random
import sys
import time
from dataclasses import dataclass

from ..typinglog import Report, TypingLog

# the keys of the three answers as shown; a Mac keeps F1-F3 for brightness and Mission Control
ANSWER_NAMES = ("⌥1", "⌥2", "⌥3") if sys.platform == "darwin" else ("F1", "F2", "F3")

WEIGHTS = {
    "retype_unknown": 3.0,
    "abandon": 3.0,
    "retype_known": 2.0,
    "reverted_correction": 2.0,
    "resegment": 2.0,
    "many_edits": 2.0,
    "pick_far": 1.5,
}
THRESHOLD = 2.0
MANY_EDITS = 4
DAILY_MAX = 6
TIMEOUT = 10.0  # how many seconds the question stays up; after that, or if another key is pressed, it counts as no answer
RATE_MIN = 0.08
ANSWER_DECAY, IGNORE_DECAY = 0.85, 0.6
BASE_GAP = 60.0


@dataclass
class Question:
    kind: str
    sig: str
    text: str
    asked_at: float
    replies: dict | None = None  # text shown after an answer (answer -> text); None uses the default wording of the feeling question


def describe(kind: str, s: dict, edits: int) -> str:
    """First half of the question: what just happened (as short as possible; shown next to the cursor)."""
    if kind in ("retype_unknown", "retype_known"):
        return f"「{s.get('final', '')}」要刪掉重打（{s.get('typed')}→{s.get('fixed')}）"
    if kind == "resegment":
        return f"「{s.get('final', '').replace('｜', '')}」要改分段"
    if kind == "pick_far":
        return f"「{s.get('final', '')}」在第 {s.get('rank')} 個候選才找到"
    if kind == "reverted_correction":
        return f"自動校正成「{s.get('auto', '')}」不對"
    if kind == "abandon":
        return "剛剛改了還是放棄"
    if kind == "many_edits":
        return f"這句改了 {edits} 次"
    return "剛剛那句"


def edits_of(rep: Report) -> int:
    return rep.picks + rep.resizes + rep.retypes + rep.mid_deletes + rep.toggles


CONSENT = "typing_log"  # kind of the consent question
CONSENT_TEXT = f"要記錄打字狀況嗎？只記次數與出問題的那一小段，只存在這台電腦。　{ANSWER_NAMES[0]} 記錄　{ANSWER_NAMES[1]} 不要"
CONSENT_REPLIES = {"bad": "好，開始記錄（設定視窗可以關掉）", "ok": "好，不記錄", "mute": "好，不記錄"}  # F1 / F2 / F3
CONSENT_AFTER = 3  # ask after this many commits, not on the very first one
CONSENT_GAP = 24 * 3600.0
CONSENT_MAX = 3  # unanswered this many times: stop asking (nothing is recorded; the settings window can still turn it on)


class Consent:
    """Asks once whether typing may be logged. Until it is answered nothing is recorded, only how often it was asked."""

    def __init__(self, log: TypingLog, clock=time.time):
        self.log = log
        self.clock = clock
        self.commits = 0

    def consider(self) -> Question | None:
        self.commits += 1
        st = self.log.get_state("consent")
        now = self.clock()
        if self.commits < CONSENT_AFTER or st.get("n", 0) >= CONSENT_MAX or now - st.get("last", 0.0) < CONSENT_GAP:
            return None
        self.log.set_state("consent", {"n": st.get("n", 0) + 1, "last": now})
        return Question(CONSENT, "", CONSENT_TEXT, now, CONSENT_REPLIES)


class AskPolicy:
    def __init__(self, log: TypingLog, rng: random.Random | None = None, clock=time.time):
        self.log = log
        self.rng = rng or random.Random()
        self.clock = clock

    # ---- State ----

    def _global(self) -> dict:
        g = self.log.get_state("ask")
        g.setdefault("rate", 1.0)
        g.setdefault("last", 0.0)
        today = _dt.date.today().isoformat()
        if g.get("day") != today:
            g["day"], g["n_today"] = today, 0
        return g

    def _kind(self, kind: str) -> dict:
        k = self.log.get_state(f"ask:{kind}")
        for key in ("bad", "ok", "ignored"):
            k.setdefault(key, 0)
        k.setdefault("muted", False)
        return k

    def settled(self, kind: str) -> bool:
        """The feeling about this kind of problem is already known (or we were told not to ask)."""
        k = self._kind(kind)
        if k["muted"]:
            return True
        n = k["bad"] + k["ok"]
        p = (k["bad"] + 1) / (n + 2)
        return n >= 8 or (n >= 3 and (p > 0.75 or p < 0.25))

    # ---- Decision ----

    def topic(self, rep: Report) -> tuple[str, str, dict] | None:
        """The most worth-asking problem of this sentence (kind, sig, sample); returns None if none is serious enough."""
        cands = [(WEIGHTS.get(p["kind"], 1.0), p["kind"], p["sig"], p.get("sample") or {}) for p in rep.problems]
        edits = edits_of(rep)
        if edits >= MANY_EDITS:
            cands.append((WEIGHTS["many_edits"], "many_edits", f"edits≥{MANY_EDITS}", {}))
        if not cands:
            return None
        score = sum(c[0] for c in cands) + 0.5 * max(0, edits - 2)
        if score < THRESHOLD:
            return None
        open_ = [c for c in cands if not self.settled(c[1])]
        if not open_:
            return None
        _, kind, sig, sample = max(open_, key=lambda c: c[0])
        return kind, sig, sample

    def consider(self, rep: Report) -> Question | None:
        if rep.undo:
            return None
        t = self.topic(rep)
        if t is None:
            return None
        g = self._global()
        now = self.clock()
        if g["n_today"] >= DAILY_MAX or now - g["last"] < BASE_GAP / g["rate"]:
            return None
        if self.rng.random() > g["rate"]:
            return None
        kind, sig, sample = t
        g["last"] = now
        g["n_today"] += 1
        self.log.set_state("ask", g)
        bad, ok, mute = ANSWER_NAMES
        text = f"{describe(kind, sample, edits_of(rep))}，影響大嗎？　{bad} 很卡　{ok} 還好　{mute} 這類別再問"
        return Question(kind, sig, text, now)

    def answer(self, q: Question, answer: str) -> None:
        """answer: bad (F1), ok (F2), mute (F3), ignored (no answer)."""
        g = self._global()
        k = self._kind(q.kind)
        if answer == "ignored":
            k["ignored"] += 1
            g["rate"] = max(RATE_MIN, g["rate"] * IGNORE_DECAY)
        else:
            if answer == "mute":
                k["muted"] = True
            else:
                k[answer] += 1
            g["rate"] = max(RATE_MIN, g["rate"] * ANSWER_DECAY)
        self.log.set_state("ask", g)
        self.log.set_state(f"ask:{q.kind}", k)
        self.log.add_rating(q.kind, q.sig, answer)
