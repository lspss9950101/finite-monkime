"""自動提問：剛剛那句出了嚴重問題時，在游標旁問「影響大嗎？」（F1 很卡、F2 還好、F3 這類別再問）。

決定要不要問：
1. 嚴重程度：這句的問題（typinglog.Report.problems）各有權重，加總 ≥ THRESHOLD 才考慮；
   沒有個別問題但改了很多次（≥ 4）也算一類（many_edits）
2. 這類問題還不確定使用者的感受才問：回答過 ≥ 3 次且很一致（Beta 後驗的「很卡」比例 > 0.75 或 < 0.25），
   或回答過 ≥ 8 次，就不再問；按 F3 的類別永遠不問
3. 頻率：一開始幾乎每次都問（rate = 1），每次回答 × 0.85、每次沒回答 × 0.6，最低 0.08；
   兩次提問至少間隔 60 秒 / rate（一開始 1 分鐘，最低頻率時約 12 分鐘），一天最多 DAILY_MAX 次

回答存在 typing_log.sqlite 的 ratings（分析報告用來調整各類問題的優先順序），狀態存在 kv。
"""

from __future__ import annotations

import datetime as _dt
import random
import time
from dataclasses import dataclass

from ..typinglog import Report, TypingLog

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
TIMEOUT = 10.0  # 提問顯示幾秒；過了或按了別的鍵算沒回答
RATE_MIN = 0.08
ANSWER_DECAY, IGNORE_DECAY = 0.85, 0.6
BASE_GAP = 60.0


@dataclass
class Question:
    kind: str
    sig: str
    text: str
    asked_at: float
    replies: dict | None = None  # 回答後顯示的話（answer -> 文字）；None 用感受提問的預設


def describe(kind: str, s: dict, edits: int) -> str:
    """問句前半：剛剛發生了什麼（越短越好，顯示在游標旁）。"""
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


class AskPolicy:
    def __init__(self, log: TypingLog, rng: random.Random | None = None, clock=time.time):
        self.log = log
        self.rng = rng or random.Random()
        self.clock = clock

    # ---- 狀態 ----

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
        """這類問題已經知道使用者的感受（或叫我們別問）。"""
        k = self._kind(kind)
        if k["muted"]:
            return True
        n = k["bad"] + k["ok"]
        p = (k["bad"] + 1) / (n + 2)
        return n >= 8 or (n >= 3 and (p > 0.75 or p < 0.25))

    # ---- 決定 ----

    def topic(self, rep: Report) -> tuple[str, str, dict] | None:
        """這句最值得問的問題 (kind, sig, sample)；不夠嚴重回傳 None。"""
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
        text = f"{describe(kind, sample, edits_of(rep))}，影響大嗎？　F1 很卡　F2 還好　F3 這類別再問"
        return Question(kind, sig, text, now)

    def answer(self, q: Question, answer: str) -> None:
        """answer：bad（F1）、ok（F2）、mute（F3）、ignored（沒回答）。"""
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
