"""使用者學習：分層（全域 -> 程式 -> 情境）的 unigram／bigram／負回饋，與使用者新詞。

計數都存在最細的一層：(程式, 情境)。全域與程式層是加總，所以一筆觀察只寫一次。

**一個習慣屬於哪一層**由資料決定：比較「這個詞在各程式的分布」與「使用者在各程式的
打字量分布」。若某詞集中在程式 B（遠超 B 的打字量比例）且證據夠多，就視為 B 專屬：
在其他程式時，B 的計數只打折算入。分布與打字量相近 -> 全域習慣，各程式都算。

時間衰減以「送出次數」當時鐘，半衰期可調；衰減是查詢時才算（lazy），不需要定期掃描。
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .dictionary import Entry
from .engine import Segment
from .spacing import SpacingPolicy, find_boundaries

# 不學習的分段種類
_SKIP_KINDS = {"space", "raw", "code", "sym", "zhuyin"}  # 程式碼片段、特殊符號不學成詞


def is_punct(seg: Segment) -> bool:
    """全形標點（原樣輸出的單一非 ASCII 符號）；有半形寫法的（，。；「」、）不算，那些看標點習慣（punct_form）。"""
    return (
        seg.kind == "raw" and len(seg.text) == 1 and ord(seg.text) > 127 and not seg.text.isalnum()
        and seg.text not in _FULL_TO_KEY
    )


# 標點的全形／半形習慣（聰明標點，engine.FULL_PUNCT）：同一個鍵的兩種寫法
PUNCT_FORMS = {"[": "「", "]": "」", "'": "、", ",": "，", ".": "。", ";": "；"}
_FULL_TO_KEY = {v: k for k, v in PUNCT_FORMS.items()}
SESSION_LIMIT = 64  # 記住幾個 session 的標點習慣（只在記憶體）


def punct_form(seg: Segment) -> tuple[str, str] | None:
    """(按鍵, "half" | "full")；不是有兩種寫法的標點就 None。"""
    if seg.kind != "raw":
        return None
    if seg.text in PUNCT_FORMS:
        return seg.text, "half"
    key = _FULL_TO_KEY.get(seg.text)
    return (key, "full") if key is not None else None


def punct_context(prev: str | None) -> str:
    """標點前面接的是什麼："en"（英數字、程式碼）、"zh"、"space"、"start"。"""
    if not prev:
        return "start"
    ch = prev[-1]
    if ch.isspace():
        return "space"
    if ch.isascii() and (ch.isalnum() or ch in "_)]'\""):
        return "en"
    return "zh"


@dataclass(slots=True)
class LearnConfig:
    half_life: float = 3000.0  # 送出次數
    manual_weight: float = 3.0  # 使用者親自選的
    accept_weight: float = 0.3  # 自動結果被直接接受
    reject_weight: float = 2.0  # 自動結果被改掉
    uni_scale: float = 1.2  # 加分 = scale * log(1 + 有效計數)
    bi_scale: float = 2.0
    neg_bi_scale: float = 2.5  # 在同一個前文下被拒絕
    neg_uni_scale: float = 0.8  # 不分前文，較弱
    ctx_weight: float = 1.0  # 同一情境（視窗標題）的計數額外再算幾倍
    spec_evidence: float = 5.0  # 判斷程式專屬需要的證據量（越大越保守）
    new_word_min: int = 2  # 連續手選的單字組合出現幾次升級為新詞
    # 自動升級的新詞：起始頻率低（像罕用詞），手選證據記成使用次數，之後依實際使用加分、不用就衰減
    # （對應維基新詞的頻率校準）；自動轉換中被改掉多過被接受 -> 自動移除（對應篩選）
    new_word_freq: int = 10
    phrase_word_freq: int = 50  # Ctrl+Enter 明確加入的詞：使用者的意圖，頻率較高、不自動移除
    prune_every: int = 500  # 每幾次送出清一次長期沒用的自動新詞
    prune_below: float = 0.05  # 有效使用次數低於這個就清掉
    # 中英交界的空白習慣（見 spacing.py）
    spacing_auto_evidence: float = 5.0  # 自動補空白至少要觀察到幾次自由交界
    spacing_auto_ratio: float = 0.85  # 自由交界有打空白的比例超過這個才自動補
    # 打錯習慣：被接受的校正降低懲罰（最多抵銷到跟照打一樣）
    typo_pattern_scale: float = 1.0  # 錯誤模式（例如 ㄣ->ㄥ），所有詞共用
    typo_word_scale: float = 2.5  # 某個詞的某種錯誤打法
    typo_neg_scale: float = 2.5  # 校正被拒絕
    typo_retype_weight: float = 1.0  # 打錯 -> 退格 -> 打對（真實的打錯，不需要校正先猜對）
    # 標點全形／半形：加分 = scale * (log(1 + 這種寫法) - log(1 + 另一種))；session 的計數另外再算幾倍
    punct_scale: float = 2.0
    punct_session_weight: float = 2.0


Scope = tuple[str, str]  # (程式, 情境)

# UserModel 裡所有 Decayed 計數表的屬性名稱（存檔用）
TABLE_NAMES = (
    "uni", "bi", "neg_uni", "neg_bi", "volume", "spacing", "typo_pat", "typo_word", "neg_typo_word", "punct",
)


class Decayed:
    """會隨時鐘衰減的計數表：key -> {scope -> (值, 上次更新時鐘)}。"""

    def __init__(self) -> None:
        self.data: dict[object, dict[Scope, list[float]]] = defaultdict(dict)
        self.dirty: set[object] = set()  # 上次存檔後改過的鍵（store.py 只寫這些）

    def add(self, key: object, scope: Scope, amount: float, clock: float, decay: float) -> None:
        self.dirty.add(key)
        cell = self.data[key].get(scope)
        if cell is None:
            self.data[key][scope] = [amount, clock]
        else:
            cell[0] = cell[0] * decay ** (clock - cell[1]) + amount
            cell[1] = clock
            if cell[0] <= 1e-6:
                del self.data[key][scope]

    def by_app(self, key: object, clock: float, decay: float) -> tuple[dict[str, float], dict[Scope, float]]:
        apps: dict[str, float] = defaultdict(float)
        scopes: dict[Scope, float] = {}
        for scope, (v, t) in self.data.get(key, {}).items():
            val = v * decay ** (clock - t)
            apps[scope[0]] += val
            scopes[scope] = val
        return apps, scopes

    def subtract(self, key: object, scope: Scope, amount: float, clock: float, decay: float) -> None:
        """扣掉（撤銷舊的學習）：只扣現有的格子、最多扣到 0（之後忘記或衰減掉的不會變成負的）。"""
        cell = self.data.get(key, {}).get(scope)
        if cell is None:
            return
        self.dirty.add(key)
        v = cell[0] * decay ** (clock - cell[1]) - amount
        if v <= 1e-6:
            del self.data[key][scope]
            if not self.data[key]:
                del self.data[key]
        else:
            cell[0], cell[1] = v, clock

    def remove(self, predicate) -> None:
        for k in [k for k in self.data if predicate(k)]:
            del self.data[k]
            self.dirty.add(k)


def symbol_class(sym: str) -> str:
    """emoji 或其他符號（→、°）：兩種習慣分開算。"""
    return "emoji" if "\ufe0f" in sym or any(ord(c) >= 0x1F000 for c in sym) else "symbol"


class UserModel:
    """實作 engine.Scorer；另外提供使用者新詞（lexicon）。"""

    def __init__(self, config: LearnConfig | None = None):
        self.config = config or LearnConfig()
        self.clock = 0.0
        self.decay = 0.5 ** (1.0 / self.config.half_life)
        self.uni = Decayed()
        self.bi = Decayed()
        self.neg_uni = Decayed()
        self.neg_bi = Decayed()
        self.volume = Decayed()  # key = "" ，scope -> 打字量
        self.spacing = Decayed()  # key = "spaced" | "tight"：自由中英交界有沒有打空白
        # 打錯習慣：key = 錯誤描述（typo.py）／(詞, 錯誤描述們)
        self.typo_pat = Decayed()
        self.typo_word = Decayed()
        self.neg_typo_word = Decayed()
        # 標點習慣：key = (按鍵, 前面接的, "half" | "full")；全域、程式兩層照一般的分層
        self.punct = Decayed()
        # 這個 session（PIME 的一個 client）的標點習慣：只在記憶體，session -> {key: 次數}
        self.session: object | None = None
        self.session_punct: dict[object, dict[tuple, float]] = {}
        self._session_journal: list[tuple[dict, tuple, float]] = []  # 上一次送出加的（撤銷用）
        # 使用者新詞：bases -> [Entry]；prefixes 給引擎剪枝
        self.words: dict[tuple[str, ...], list[Entry]] = defaultdict(list)
        self.prefixes: set[tuple[str, ...]] = set()
        self._candidate_words: dict[tuple[str, tuple[str, ...]], int] = defaultdict(int)
        self.auto_words: set[str] = set()  # 自動升級（非 Ctrl+Enter）的新詞
        # 專案用詞（MCP）：詞 -> 哪些專案加的；term_owned 是因為專案才新增的詞（移除專案時一起拿掉）
        self.term_sources: dict[str, set[str]] = {}
        self.term_owned: set[str] = set()
        # 目前打字的視窗裡 agent 在做的專案（pime.agents；只在記憶體）：因專案才加的詞只在這些專案裡有效
        self.projects: frozenset[str] = frozenset()
        # 使用者／專案的英文詞（小寫；詞表沒有也當英文，接著中文打不會被轉成注音）。和中文詞一樣加、忘記、隨專案移除
        self.en_words: set[str] = set()
        self.symbol_picks: dict[str, int] = {}  # 選過的符號與 emoji：次數（選字清單排序加分）
        # 符號習慣（emoji、其他符號分開）：[在第一頁出現的次數, 選的次數]，決定第一頁放幾個（symbol_slots）
        self.symbol_stats: dict[str, list[int]] = {}
        self.spell_ignored: dict[str, int] = {}  # 英數模式拼字提示沒接受的字：次數（連續兩次就不提示）
        # 問「要不要記住這個英文字」的狀態（pime/wordask.py）：seen 送出次數、declined 說不用的字、muted、每天的次數
        self.word_ask: dict = {}
        self.scope: Scope = ("", "")
        self.version = 0  # 每次學習／遺忘／撤銷都會變；引擎用來讓快取失效
        self._journal: list[tuple] | None = None
        self._last_journal: list[tuple] = []
        # 學習紀錄（設定 learn_history；history.py）：開著時每次送出把「學到的東西」放進 history_new，存檔時寫進資料庫
        self.history_on = False
        self.history_new: list[dict] = []
        self._promoted: list[str] = []  # 這次送出升級成新詞的

    # ---- 情境 ----

    def set_scope(self, app: str = "", context: str = "") -> None:
        if (app, context) != self.scope:
            self.scope = (app, context)
            self.version += 1

    def set_projects(self, projects) -> None:
        projects = frozenset(projects)
        if projects != self.projects:
            self.projects = projects
            self.version += 1

    def visible(self, word: str) -> bool:
        """這個詞現在有沒有效：因專案才加的詞（term_owned）只在那個專案的視窗裡有效；其他詞一律有效。"""
        if word not in self.term_owned:
            return True
        return bool(self.term_sources.get(word, set()) & self.projects)

    def active_en_words(self) -> set[str]:
        """現在有效的英文詞（交給引擎與拼字器）。"""
        if not self.term_owned:
            return self.en_words
        hidden = {w.lower() for w in self.term_owned if not self.visible(w)}
        return self.en_words - hidden if hidden else self.en_words

    def claim(self, word: str) -> None:
        """使用者自己加了專案用詞：不再只屬於專案（移除專案時也留著、到處有效）。"""
        if word in self.term_owned:
            self.term_owned.discard(word)
            self.version += 1

    def set_session(self, session: object | None) -> None:
        """目前打字的 session（標點習慣的最細一層，只在記憶體）。"""
        if session is not self.session:
            self.session = session
            self.version += 1

    # ---- 評分（engine.Scorer）----

    def knows(self, word: str) -> bool:
        """使用者有沒有用過這個詞（引擎截斷同音詞時，學過的一律保留）。"""
        return word in self.uni.data and bool(self.uni.data[word])

    def _effective(self, table: Decayed, key: object) -> float:
        apps, scopes = table.by_app(key, self.clock, self.decay)
        if not apps:
            return 0.0
        app, _ = self.scope
        total = sum(apps.values())
        here = apps.get(app, 0.0)
        others = total - here
        if others > 0:
            others *= 1.0 - self._specificity(apps, total, app)
        return here + others + self.config.ctx_weight * scopes.get(self.scope, 0.0)

    def _specificity(self, apps: dict[str, float], total: float, current_app: str) -> float:
        """這個項目有多「專屬於別的程式」：0 = 全域習慣，1 = 完全專屬於別的程式。"""
        top_app = max(apps, key=apps.get)  # type: ignore[arg-type]
        if top_app == current_app:
            return 0.0
        vol_apps, _ = self.volume.by_app("", self.clock, self.decay)
        vol_total = sum(vol_apps.values())
        if vol_total <= 0:
            return 0.0
        p_top = apps[top_app] / total
        v_top = vol_apps.get(top_app, 0.0) / vol_total
        if v_top >= 1.0:
            return 0.0
        concentration = max(0.0, (p_top - v_top) / (1.0 - v_top))
        evidence = total / (total + self.config.spec_evidence)
        return concentration * evidence

    def adjust(self, prev: str | None, seg: Segment) -> float:
        if seg.kind in _SKIP_KINDS:
            out = 0.0
            if seg.kind == "raw" and (self.punct.data or self.session_punct.get(self.session)):
                out += self._punct_habit(prev, seg)
            if prev is not None and is_punct(seg):  # 標點只看前面接的詞（例：常打「嗎？」）
                b = self.bi.data.get((prev, seg.text))
                if b:
                    out -= self.config.bi_scale * math.log1p(self._effective(self.bi, (prev, seg.text)))
            return out
        t = seg.text
        typo = self._typo_bonus(seg) if seg.typo else 0.0
        # 快速路徑：絕大多數詞使用者沒學過
        if (
            not self.uni.data.get(t) and not self.neg_uni.data.get(t)
            and (prev is None or (not self.bi.data.get((prev, t)) and not self.neg_bi.data.get((prev, t))))
        ):
            return -typo
        cfg = self.config
        bonus = cfg.uni_scale * math.log1p(self._effective(self.uni, seg.text))
        if prev is not None:
            bonus += cfg.bi_scale * math.log1p(self._effective(self.bi, (prev, seg.text)))
            bonus -= cfg.neg_bi_scale * math.log1p(self._effective(self.neg_bi, (prev, seg.text)))
        bonus -= cfg.neg_uni_scale * math.log1p(self._effective(self.neg_uni, seg.text))
        return -bonus - typo

    def _punct_count(self, key: tuple) -> float:
        n = self._effective(self.punct, key)
        mine = self.session_punct.get(self.session)
        if mine:
            n += self.config.punct_session_weight * mine.get(key, 0.0)
        return n

    def _punct_habit(self, prev: str | None, seg: Segment) -> float:
        """這種寫法（全形／半形）在這個前文下的習慣：常用的減成本，常被換掉的加成本。"""
        form = punct_form(seg)
        if form is None:
            return 0.0
        key, kind = form
        ctx = punct_context(prev)
        other = "full" if kind == "half" else "half"
        mine = self._punct_count((key, ctx, kind))
        theirs = self._punct_count((key, ctx, other))
        return -self.config.punct_scale * (math.log1p(mine) - math.log1p(theirs))

    def _learn_punct(self, segments: list[Segment], manual, prev: str | None) -> None:
        """記下這次送出的標點寫法（前文是前一個分段的文字，包含空白）。"""
        w_manual, w_accept = self.config.manual_weight, self.config.accept_weight
        mine = None
        for i, seg in enumerate(segments):
            form = punct_form(seg)
            if form is not None:
                key = (form[0], punct_context(prev), form[1])
                w = w_manual if i in manual else w_accept
                self._add(self.punct, key, w)
                if self.session is not None:
                    if mine is None:
                        mine = self.session_punct.pop(self.session, {})
                        self.session_punct[self.session] = mine  # 最近用的放最後
                        while len(self.session_punct) > SESSION_LIMIT:
                            del self.session_punct[next(iter(self.session_punct))]
                    mine[key] = mine.get(key, 0.0) + w
                    self._session_journal.append((mine, key, w))
            prev = seg.text

    def _typo_bonus(self, seg: Segment) -> float:
        """校正分段的懲罰該抵銷多少（使用者常這樣打錯）。負值表示這種校正常被拒絕。"""
        cfg = self.config
        bonus = 0.0
        if self.typo_pat.data:
            pat = min(self._effective(self.typo_pat, d) for d in seg.typo)  # 每個錯誤都要是常犯的
            bonus += cfg.typo_pattern_scale * math.log1p(pat)
        key = (seg.text, seg.typo)
        if self.typo_word.data.get(key):
            bonus += cfg.typo_word_scale * math.log1p(self._effective(self.typo_word, key))
        bonus = min(bonus, seg.typo_cost)
        if self.neg_typo_word.data.get(key):
            bonus -= cfg.typo_neg_scale * math.log1p(self._effective(self.neg_typo_word, key))
        return bonus

    def next_words(self, prev: str, n: int = 10) -> list[tuple[str, float]]:
        """使用者自己在 prev 之後打過的詞，依（分層、衰減後的）有效計數排序。"""
        out = []
        for key in self.bi.data:
            if key[0] == prev:  # type: ignore[index]
                c = self._effective(self.bi, key)
                if c > 0:
                    out.append((key[1], c))  # type: ignore[index]
        out.sort(key=lambda x: -x[1])
        return out[:n]

    def spacing_policy(self) -> SpacingPolicy:
        """依目前範圍的空白習慣決定輸出方式。沒有資料時：必要分隔照打的輸出、不自動補。"""
        spaced = self._effective(self.spacing, "spaced")
        tight = self._effective(self.spacing, "tight")
        ratio = (spaced + 1.0) / (spaced + tight + 2.0)  # 先驗：一半一半
        cfg = self.config
        return SpacingPolicy(
            keep_required=ratio >= 0.5,
            auto_insert=spaced + tight >= cfg.spacing_auto_evidence and ratio >= cfg.spacing_auto_ratio,
        )

    # ---- 學習 ----

    def _add(self, table: Decayed, key: object, amount: float) -> None:
        table.add(key, self.scope, amount, self.clock, self.decay)
        if self._journal is not None:
            self._journal.append((table, key, self.scope, amount, self.clock))

    def observe_commit(
        self,
        segments: list[Segment],
        manual: set[int] | frozenset[int] = frozenset(),
        rejected: list[tuple[str | None, Segment]] = (),  # type: ignore[assignment]
        prev: str | None = None,
        keys: str | None = None,
        retyped: list[Segment] = (),  # type: ignore[assignment]
    ) -> None:
        """一次送出。manual：使用者親自選過的分段索引；rejected：被改掉的 (前文, 自動分段)。

        keys 有給時，另外從自由中英交界學空白習慣。
        retyped：退格重打前打錯的分段（text 是最後送出的詞、typo 是犯的錯），學打錯習慣。
        """
        cfg = self.config
        self.clock += 1
        self.version += 1
        self._journal = []
        self._session_journal = []
        self._promoted = []
        self._learn_punct(segments, manual, prev)
        chars = 0
        for i, seg in enumerate(segments):
            if seg.kind in _SKIP_KINDS:
                if seg.kind == "sym":
                    self.symbol_picks[seg.text] = self.symbol_picks.get(seg.text, 0) + 1
                    self.symbol_stats.setdefault(symbol_class(seg.text), [0, 0])[1] += 1
                if prev is not None and is_punct(seg):
                    self._add(self.bi, (prev, seg.text), cfg.accept_weight)
                prev = None if seg.kind == "space" else prev
                continue
            w = cfg.manual_weight if i in manual else cfg.accept_weight
            if seg.typo:
                # 接受校正：自動校正被直接接受也算完整證據（使用者沒退回）
                tw = max(w, 1.0)
                for d in seg.typo:
                    self._add(self.typo_pat, d, tw)
                self._add(self.typo_word, (seg.text, seg.typo), tw)
            self._add(self.uni, seg.text, w)
            if prev is not None:
                self._add(self.bi, (prev, seg.text), w)
            prev = seg.text
            chars += len(seg.text)
        for seg in retyped:
            for d in seg.typo:
                self._add(self.typo_pat, d, cfg.typo_retype_weight)
            self._add(self.typo_word, (seg.text, seg.typo), cfg.typo_retype_weight)
        for p, seg in rejected:
            if seg.typo:
                # 拒絕的是「這樣校正」，不是這個詞本身
                self._add(self.neg_typo_word, (seg.text, seg.typo), cfg.reject_weight)
                continue
            self._add(self.neg_uni, seg.text, cfg.reject_weight)
            if p is not None:
                self._add(self.neg_bi, (p, seg.text), cfg.reject_weight)
        self._add(self.volume, "", float(max(chars, 1)))
        if keys is not None:
            for b in find_boundaries(segments, keys):
                if not b.required:
                    self._add(self.spacing, "spaced" if b.space is not None else "tight", 1.0)
        self._learn_new_words(segments, manual)
        self._drop_rejected_words(rejected)
        if self.config.prune_every and int(self.clock) % self.config.prune_every == 0:
            self.prune()
        if self.history_on:
            from .history import entry_from_journal

            entry = entry_from_journal(self, self._journal, self._promoted)
            if entry is not None:
                self.history_new.append(entry)
        self._last_journal, self._journal = self._journal, None

    def _learn_new_words(self, segments: list[Segment], manual: set[int] | frozenset[int]) -> None:
        """連續手選的單字（中文）組成的片段，出現 new_word_min 次就升級為使用者詞。"""
        run: list[Segment] = []
        for i, seg in enumerate([*segments, None]):  # type: ignore[list-item]
            if seg is not None and i in manual and seg.kind == "zh" and len(seg.text) == 1:
                run.append(seg)
                continue
            if len(run) >= 2:
                word = "".join(s.text for s in run)
                reading = tuple(r for s in run for r in s.reading)
                self._candidate_words[(word, reading)] += 1
                n = self._candidate_words[(word, reading)]
                if n >= self.config.new_word_min and not self._has_word(word):
                    self.add_word(word, reading, explicit=False)
                    self._promoted.append(word)
                    # 手選的證據記成這個詞的使用次數（之後照常衰減）
                    self._add(self.uni, word, self.config.manual_weight * n)
            run = []

    def _has_word(self, word: str) -> bool:
        return any(e.word == word for es in self.words.values() for e in es)

    def add_word(self, word: str, reading: tuple[str, ...], explicit: bool = True, freq: int | None = None) -> bool:
        """加入使用者詞（回傳是不是新加的）。explicit：Ctrl+Enter 明確加入；False 是自動升級的新詞。
        reading 可不帶聲調；freq 指定起始頻率（預設依 explicit）。"""
        from .bopomofo import parse_syllable

        syls = [parse_syllable(r) for r in reading]
        if len(syls) != len(word) or any(s is None for s in syls):
            return False
        bases = tuple(s[0] for s in syls)  # type: ignore[index]
        # 分段的讀音分不出「一聲」與「沒打聲調」，使用者詞一律允許任何聲調（0 = 萬用）
        tones = (0,) * len(bases)
        entries = self.words[bases]
        if any(e.word == word for e in entries):
            if explicit and word in self.auto_words:  # 自動新詞被明確加入：升格
                self.auto_words.discard(word)
                self.words[bases] = [
                    Entry(e.word, e.tones, self.config.phrase_word_freq) if e.word == word else e for e in entries
                ]
                self.version += 1
            return False
        if freq is None:
            freq = self.config.phrase_word_freq if explicit else self.config.new_word_freq
        entries.append(Entry(word, tones, freq))
        if not explicit:
            self.auto_words.add(word)
        self.version += 1
        for i in range(1, len(bases) + 1):
            self.prefixes.add(bases[:i])
        return True

    def symbol_bonus(self, sym: str) -> float:
        n = self.symbol_picks.get(sym, 0)
        return min(0.45, 0.25 + 0.1 * math.log2(n)) if n else 0.0  # 選過一次就能排到前面

    def symbol_slots(self, cls: str, default: int = 2) -> int:
        """第一頁放幾個這類符號：一直沒選（出現 20 次、選不到 2%）就不放，常選就放三個。"""
        shown, picks = self.symbol_stats.get(cls, (0, 0))
        if shown >= 20 and picks < 0.02 * shown:
            return 0
        if picks >= 5 and picks >= 0.2 * shown:
            return default + 1
        return default

    def symbol_shown(self, cls: str) -> None:
        st = self.symbol_stats.setdefault(cls, [0, 0])
        st[0] += 1
        if st[0] > 400:  # 舊的習慣慢慢淡掉
            st[0], st[1] = st[0] // 2, st[1] // 2

    def has_word(self, word: str) -> bool:
        if is_english_word(word):
            return word.lower() in self.en_words
        return any(e.word == word for es in self.words.values() for e in es)

    def add_en_word(self, word: str) -> None:
        self.en_words.add(word.lower())
        self.version += 1

    def remove_user_word(self, word: str) -> None:
        """只拿掉詞庫裡的使用者詞（學到的使用次數與搭配保留）。"""
        self.en_words.discard(word.lower())
        for bases in list(self.words):
            self.words[bases] = [e for e in self.words[bases] if e.word != word]
            if not self.words[bases]:
                del self.words[bases]
        self.auto_words.discard(word)
        self.prefixes = {b[:i] for b in self.words for i in range(1, len(b) + 1)}
        self.version += 1

    # ---- 專案用詞（MCP）----

    def add_term(self, project: str, word: str, reading: tuple[str, ...]) -> str:
        """專案加一個詞（中文或英文）；回傳 "added"（新詞）、"exists"（本來就有，只記來源）或 "bad"（讀音不合）。"""
        existed = self.has_word(word)
        if not existed:
            if is_english_word(word):
                self.add_en_word(word)
            elif not self.add_word(word, reading, explicit=True, freq=self.config.new_word_freq):
                return "bad"
            self.term_owned.add(word)
        self.term_sources.setdefault(word, set()).add(project)
        return "exists" if existed else "added"

    def drop_term(self, project: str, word: str) -> None:
        srcs = self.term_sources.get(word)
        if not srcs:
            return
        srcs.discard(project)
        if not srcs:
            del self.term_sources[word]
            if word in self.term_owned:
                self.term_owned.discard(word)
                self.remove_user_word(word)

    def project_terms(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for w, srcs in self.term_sources.items():
            for p in srcs:
                out.setdefault(p, []).append(w)
        return {p: sorted(ws) for p, ws in sorted(out.items())}

    def _drop_rejected_words(self, rejected) -> None:
        """自動新詞在自動轉換中被改掉的（有效）次數超過被接受的：學錯了，移除。"""
        for _, seg in rejected:
            w = seg.text
            if w in self.auto_words and self._effective(self.neg_uni, w) > self._effective(self.uni, w):
                self.forget(w)

    def prune(self) -> None:
        """清掉長期沒用、有效使用次數衰減到幾乎沒有的自動新詞。"""
        for w in list(self.auto_words):
            apps, _ = self.uni.by_app(w, self.clock, self.decay)
            if sum(apps.values()) < self.config.prune_below:
                self.forget(w)

    # ---- 遺忘與撤銷 ----

    def forget(self, word: str) -> None:
        """忘記學到的詞：計數、搭配、使用者詞全部移除。"""
        self.version += 1
        self.uni.remove(lambda k: k == word)
        self.bi.remove(lambda k: isinstance(k, tuple) and word in k)
        self.typo_word.remove(lambda k: k[0] == word)
        self.auto_words.discard(word)
        self.term_sources.pop(word, None)
        self.symbol_picks.pop(word, None)
        self.term_owned.discard(word)
        self.en_words.discard(word.lower())
        for bases in list(self.words):
            self.words[bases] = [e for e in self.words[bases] if e.word != word]
            if not self.words[bases]:
                del self.words[bases]
        self.prefixes = {b[:i] for b in self.words for i in range(1, len(b) + 1)}

    def undo_last_commit(self) -> None:
        """撤銷上一次送出的學習（Ctrl+Backspace）。使用者新詞的升級不撤銷。"""
        self.version += 1
        for table, key, scope, amount, clock in reversed(self._last_journal):
            table.add(key, scope, -amount * self.decay ** (self.clock - clock), self.clock, self.decay)
        self._last_journal = []
        for counts, key, w in self._session_journal:
            counts[key] = max(0.0, counts.get(key, 0.0) - w)
        self._session_journal = []

    def undo_items(self, items: list, words: list[str] = ()) -> None:  # type: ignore[assignment]
        """撤銷一筆學習紀錄（history.py 的 items）：照時間衰減扣回去；那次升級的新詞（還是自動新詞時）一起拿掉。"""
        self.version += 1
        for name, key, app, ctx, amount, clock in items:
            table = getattr(self, name, None)
            if isinstance(table, Decayed):
                table.subtract(_dec(key), (app, ctx), amount * self.decay ** (self.clock - clock), self.clock, self.decay)
        for w in words:
            if w in self.auto_words:
                self.forget(w)

    # ---- 存檔 ----

    def to_json(self) -> dict:
        def dump(t: Decayed) -> list:
            return [[_enc(k), [[s[0], s[1], v[0], v[1]] for s, v in scopes.items()]] for k, scopes in t.data.items()]

        return {
            "version": 1,
            "config": asdict(self.config),
            "clock": self.clock,
            "tables": {n: dump(getattr(self, n)) for n in TABLE_NAMES},
            "words": [[list(b), e.word, list(e.tones), e.freq] for b, es in self.words.items() for e in es],
            "candidate_words": [[w, list(r), c] for (w, r), c in self._candidate_words.items()],
            "auto_words": sorted(self.auto_words),
            "term_sources": {w: sorted(p) for w, p in self.term_sources.items()},
            "term_owned": sorted(self.term_owned),
            "en_words": sorted(self.en_words),
            "symbol_picks": self.symbol_picks,
            "symbol_stats": self.symbol_stats,
            "spell_ignored": self.spell_ignored,
            "word_ask": self.word_ask,
        }

    @classmethod
    def from_json(cls, data: dict) -> UserModel:
        m = cls(LearnConfig(**data["config"]))
        m.clock = data["clock"]
        for name, rows in data["tables"].items():
            t: Decayed = getattr(m, name)
            for k, scopes in rows:
                for app, ctx, v, clock in scopes:
                    t.data[_dec(k)][(app, ctx)] = [v, clock]
        for bases, word, tones, freq in data["words"]:
            m.words[tuple(bases)].append(Entry(word, tuple(tones), freq))
            for i in range(1, len(bases) + 1):
                m.prefixes.add(tuple(bases[:i]))
        for w, r, c in data["candidate_words"]:
            m._candidate_words[(w, tuple(r))] = c
        m.auto_words = set(data.get("auto_words", []))
        m.term_sources = {w: set(p) for w, p in data.get("term_sources", {}).items()}
        m.term_owned = set(data.get("term_owned", []))
        m.en_words = set(data.get("en_words", []))
        m.symbol_picks = dict(data.get("symbol_picks", {}))
        m.symbol_stats = {k: list(v) for k, v in data.get("symbol_stats", {}).items()}
        m.spell_ignored = dict(data.get("spell_ignored", {}))
        m.word_ask = dict(data.get("word_ask", {}))
        return m

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_json(), ensure_ascii=False), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> UserModel:
        return cls.from_json(json.loads(Path(path).read_text(encoding="utf-8")))


def _enc(k: object) -> object:
    return [_enc(x) for x in k] if isinstance(k, tuple) else k


def _dec(k: object) -> object:
    return tuple(_dec(x) for x in k) if isinstance(k, list) else k


def is_english_word(word: str) -> bool:
    """英文詞（使用者詞、專案用詞）：英文字母開頭、只有英數字，2–24 個字元。"""
    return 2 <= len(word) <= 24 and word.isascii() and word[0].isalpha() and word.isalnum()
