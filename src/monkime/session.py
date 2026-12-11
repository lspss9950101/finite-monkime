"""組字狀態機：前端把按鍵翻成 action，Session 執行 action 並維護組字狀態。

引擎只認 action（見 DESIGN.md「快捷鍵」），按鍵對應由前端／設定檔決定。

狀態：
- keys：目前組字區的按鍵
- constraints：已確定的分段（使用者選過的字、調整過的斷詞）
- cursor：目前分段的起點（按鍵位置）
- candidates：選字清單（打開時才有）與反白位置
"""

from __future__ import annotations

import itertools
import re
import math
from dataclasses import dataclass, field, replace
from typing import Callable

from .bopomofo import KEY_TO_SYMBOL, KEY_TO_TONE, keys_to_display, keys_to_zhuyin
from .engine import Candidate, Constraint, Engine, Segment
from .learning import UserModel
from .spacing import SpacingPolicy, render
from .typinglog import Report

PAGE_SIZE = 9
_SESSION_IDS = itertools.count(1)


@dataclass
class Committed:
    text: str
    segments: list[Segment]
    manual: set[int]
    rejected: list[tuple[str | None, Segment]]
    prev: str | None


@dataclass
class View:
    """給前端顯示用。"""

    text: str
    segments: list[Segment]
    cursor: int  # 目前分段在 segments 裡的索引
    candidates: list[Segment] | None = None
    highlight: int = 0
    picking: bool = False


@dataclass
class _Selection:
    """Shift+方向的選取：units 是開始選時的字邊界（按鍵位置），範圍是 [units[lo], units[hi])，
    錨點（插入點前面那個字）是 [units[anchor], units[anchor + 1])，一定是範圍的一端。"""

    keys: str
    caret: int | None
    units: list[int]
    anchor: int
    lo: int
    hi: int


@dataclass
class Session:
    engine: Engine
    user: UserModel | None = None
    keys: str = ""
    constraints: list[Constraint] = field(default_factory=list)
    manual: set[tuple[int, int]] = field(default_factory=set)  # 手選過的 (start, end)
    rejected: list[tuple[str | None, Segment]] = field(default_factory=list)
    # 每段連續退格前的按鍵（打錯 -> 退格 -> 打對：送出時從這裡學打錯習慣）
    retyped_from: list[str] = field(default_factory=list)
    _backspacing: bool = False
    cursor: int = 0  # 目前分段裡的某個按鍵位置（決定哪一段是「目前分段」）
    caret: int | None = None  # 插入點（按鍵位置，落在音節邊界）；None 表示在最後面
    candidates: list[Segment] | None = None
    highlight: int = 0
    picking: bool = False
    prev_context: str | None = None  # 組字區前面的最後一個詞（上一次送出的結尾或游標前文字）
    context_text: str = ""  # 組字區前面已送出的文字（最後 64 字），給重排模型當前文
    last_commit: Committed | None = None
    _best: Candidate | None = None
    # 打字紀錄（typinglog.py）：組字中的編輯次數與值得分析的問題；送出、放棄時交給 report_sink
    report_sink: Callable[[Report], None] | None = None
    _rep: Report = field(default_factory=Report)
    _seg_snapshot: list[tuple[int, int, str]] | None = None  # 第一次改分段前的自動分段
    _resize_span: tuple[int, int] | None = None
    _n_reverted: int = 0  # 這句被換掉的校正（給 engine.typo_rate）
    _sel: _Selection | None = None  # Shift+方向的選取（見 _select_move）
    _phrase_parts: dict[str, list[Segment]] = field(default_factory=dict)  # 範圍候選（整段轉換）的各分段
    # 這個 session 的編號（使用者模型裡標點習慣的 session 層用）
    session_id: int = field(default_factory=lambda: next(_SESSION_IDS))

    # ---- 查詢 ----

    @property
    def best(self) -> Candidate:
        if self._best is None:
            self._best = self.engine.convert(
                self.keys, n=1, constraints=self.constraints, scorer=self.user, prev=self.prev_context,
                context=self.context_text,
            )[0]
        return self._best

    def segments(self) -> list[Segment]:
        return self.best.segments

    @property
    def text(self) -> str:
        """實際要輸出的文字（中英交界的空白依使用者習慣處理，見 spacing.py）。"""
        policy = self.user.spacing_policy() if self.user is not None else SpacingPolicy()
        return render(self.segments(), self.keys, policy)

    def cursor_index(self) -> int:
        segs = self.segments()
        for i, s in enumerate(segs):
            if s.start <= self.cursor < s.end:
                return i
        return max(len(segs) - 1, 0)

    def current_segment(self) -> Segment | None:
        segs = self.segments()
        return segs[self.cursor_index()] if segs else None

    def caret_pos(self) -> int:
        return len(self.keys) if self.caret is None else min(self.caret, len(self.keys))

    def units(self) -> list[int]:
        """插入點可以停的位置：分段邊界，以及中文分段裡每個音節的邊界（由小到大，含 0 與結尾）。"""
        bounds = {0, len(self.keys)}
        for seg in self.segments():
            bounds.update((seg.start, seg.end))
            if seg.kind != "zh" or len(seg.reading) < 2:
                continue
            pos, inner = seg.start, []
            for syl in seg.reading:  # 照實際打的音節切按鍵：音節的符號數，後面接聲調鍵就一起算
                pos += sum(1 for ch in syl if ch not in "ˉˊˇˋ˙")
                if pos < seg.end and self.keys[pos] in KEY_TO_TONE:
                    pos += 1
                inner.append(pos)
            if pos == seg.end:  # 對不起來（理論上不會）就只用分段邊界
                bounds.update(inner)
        return sorted(bounds)

    def caret_text_pos(self) -> int:
        """插入點在組字文字裡的位置（字元）。"""
        caret = self.caret_pos()
        segs = self.segments()
        policy = self.user.spacing_policy() if self.user is not None else SpacingPolicy()
        done = [s for s in segs if s.end <= caret]
        pos = len(render(done, self.keys, policy))
        inside = next((s for s in segs if s.start < caret < s.end), None)
        if inside is not None and inside.kind == "zh":  # 中文分段一個音節一個字
            if len(done) < len(segs) and done and render(segs[: len(done) + 1], self.keys, policy)[pos:pos + 1] == " ":
                pos += 1
            pos += sum(1 for u in self.units() if inside.start < u <= caret)
        return min(pos, len(self.text))

    def _set_caret(self, pos: int) -> None:
        self.caret = None if pos >= len(self.keys) else pos
        self.cursor = max(pos - 1, 0)  # 目前分段：插入點前面那個字所在的分段

    def view(self) -> View:
        return View(self.text, self.segments(), self.cursor_index(), self.candidates, self.highlight, self.picking)

    def _changed(self) -> None:
        self._best = None
        self.candidates = None
        self.highlight = 0
        self.picking = False

    def _prev_of(self, seg: Segment) -> str | None:
        prev = self.prev_context
        for s in self.segments():
            if s.start >= seg.start:
                break
            if s.kind not in ("space", "raw"):
                prev = s.text
        return prev

    # ---- 輸入 ----

    def type(self, key: str) -> None:
        self._backspacing = False
        at = self.caret_pos()
        self.keys = self.keys[:at] + key + self.keys[at:]
        self._shift(at, at, len(key))
        self._set_caret(at + len(key))
        self._changed()

    def _shift(self, start: int, end: int, delta: int) -> None:
        """按鍵 [start, end) 換成 end-start+delta 個鍵（插入時 start == end）：之後的約束跟著移，被碰到的丟掉。

        插入點剛好在約束的結尾：約束不變（新鍵在它後面）；剛好在開頭：整段往後移。
        """
        def keep(a: int, b: int) -> bool:
            return b <= start or a >= end

        def move(a: int, b: int) -> tuple[int, int]:
            return (a + delta, b + delta) if a >= end else (a, b)

        self.constraints = [
            replace(c, start=move(c.start, c.end)[0], end=move(c.start, c.end)[1])
            for c in self.constraints if keep(c.start, c.end)
        ]
        self.manual = {move(a, b) for a, b in self.manual if keep(a, b)}

    def backspace(self) -> None:
        """在最後面：刪前一個字，打完聲調的音節整個刪（像一般注音），還在打的音節（最後沒有聲調鍵）一鍵一鍵刪。
        在句中：插入點在詞的邊界（方向鍵停的地方）刪前一個詞；用 Ctrl+方向鍵停在詞中間時刪一個字。"""
        if not self.keys:
            return
        if not self._backspacing:
            self._backspacing = True
            self.retyped_from = [*self.retyped_from[-4:], self.keys]
        at = self.caret_pos()
        if at == 0:
            return
        if self.caret is None and self.keys[at - 1] not in KEY_TO_TONE:
            start = at - 1  # 打到一半的音節、英文：一個鍵
        else:
            bounds = self._word_bounds()
            if self.caret is not None and at in bounds:
                start = max(b for b in bounds if b < at)
            else:
                start = max(u for u in self.units() if u < at)
            if self.caret is None:
                self._rep.retypes += 1
            else:
                self._rep.mid_deletes += 1
        self._delete(start, at)

    def delete_forward(self) -> None:
        """Delete：刪掉插入點後面的詞（在詞中間時刪一個字）。"""
        at = self.caret_pos()
        if at >= len(self.keys):
            return
        self._rep.mid_deletes += 1
        bounds = self._word_bounds()
        stops = bounds if at in bounds else self.units()
        self._delete(at, min(u for u in stops if u > at))

    def _delete(self, start: int, end: int) -> None:
        if start > 0 and end < len(self.keys):
            self._freeze_away_from(start, end)
        self.keys = self.keys[:start] + self.keys[end:]
        self._shift(start, end, start - end)
        self._set_caret(start)
        self._changed()

    def _freeze_away_from(self, start: int, end: int) -> None:
        """在中間刪字重打：離修改處遠的分段固定成現在的字（不會因為重打而變掉）。
        緊鄰的分段不固定：重打的字可能要和它組成詞。不算手選（不學）。"""
        taken = [(c.start, c.end) for c in self.constraints]
        for seg in self.segments():
            if seg.end < start or seg.start > end:
                if seg.kind in ("space",) or any(a < seg.end and seg.start < b for a, b in taken):
                    continue
                self.constraints.append(Constraint(seg.start, seg.end, seg.text))

    def _word_bounds(self) -> list[int]:
        """插入點用方向鍵移動時停的位置：分段（詞）邊界。句中的退格／Delete 也一次一個詞。"""
        return sorted({0, len(self.keys), *(b for seg in self.segments() for b in (seg.start, seg.end))})

    def caret_left(self, word: bool = True) -> None:
        """一次一個詞（分段）；word=False 一次一個字（中文一個音節）。"""
        at = self.caret_pos()
        before = [u for u in (self._word_bounds() if word else self.units()) if u < at]
        if before:
            self._set_caret(before[-1])
            self.candidates = None

    def caret_right(self, word: bool = True) -> None:
        at = self.caret_pos()
        after = [u for u in (self._word_bounds() if word else self.units()) if u > at]
        if after:
            self._set_caret(after[0])
            self.candidates = None

    def caret_home(self) -> None:
        self._set_caret(0)
        self.candidates = None

    def caret_end(self) -> None:
        self._set_caret(len(self.keys))
        self.candidates = None

    # ---- 分段移動與斷詞 ----

    def cursor_left(self) -> None:
        i = self.cursor_index()
        if i > 0:
            self.cursor = self.segments()[i - 1].start
            self.candidates = None
            self._end_selection()

    def cursor_right(self) -> None:
        segs = self.segments()
        i = self.cursor_index()
        if i + 1 < len(segs):
            self.cursor = segs[i + 1].start
            self.candidates = None
            self._end_selection()

    def _resize(self, new_end: int) -> None:
        seg = self.current_segment()
        if seg is None or not (seg.start < new_end <= len(self.keys)):
            return
        self._rep.resizes += 1
        if self._seg_snapshot is None:
            self._seg_snapshot = [(g.start, g.end, g.text) for g in self.segments()]
        lo, hi = seg.start, max(seg.end, new_end)
        if self._resize_span is not None:
            lo, hi = min(lo, self._resize_span[0]), max(hi, self._resize_span[1])
        self._resize_span = (lo, hi)
        self.constraints = [
            c for c in self.constraints if c.end <= seg.start or c.start >= new_end
        ] + [Constraint(seg.start, new_end, None)]
        self.manual = {m for m in self.manual if m[1] <= seg.start or m[0] >= new_end}
        self._changed()

    def _boundaries_after(self, start: int, natural_only: bool = True) -> list[int]:
        """從 start 起，可能的分段終點（詞／音節邊界、英文詞尾）；都沒有才用單一按鍵。"""
        cands = self.engine.span_candidates(self.keys, start, scorer=self.user)
        ends = {s.end for s in cands if s.kind != "raw"} or {s.end for s in cands}
        # 自然邊界：聲調鍵之後、非注音鍵之後、或組字區結尾。有打聲調時，切在音節中間的
        # 「省略聲調」解讀（如 ㄐㄧ｜ㄚ）對使用者沒有意義；全部都沒打聲調時才退回所有邊界
        natural = {
            e for e in ends
            if e == len(self.keys) or self.keys[e - 1] in KEY_TO_TONE or self.keys[e - 1] not in KEY_TO_SYMBOL
        }
        return sorted((natural if natural_only else set()) or ends)

    # Shift+←／→：以插入點前面那個字為錨點選一段（錨點一定是範圍的一端）。
    # 第一下先縮成錨點那個字；之後往一邊包，反方向先縮回錨點，再往另一邊包。
    # 範圍不是一個詞也可以（範圍約束），↓ 列出整段的轉換。

    def shrink(self) -> None:
        """Shift+←（動作名稱沿用舊的，已自訂的按鍵照常有效）。"""
        self._select_move(-1)

    def extend(self) -> None:
        """Shift+→。"""
        self._select_move(+1)

    @property
    def selection(self) -> tuple[int, int] | None:
        """Shift+方向選的範圍（按鍵位置）；沒有在選就 None。"""
        sel = self._active_selection()
        return (sel.units[sel.lo], sel.units[sel.hi]) if sel is not None else None

    def _active_selection(self) -> _Selection | None:
        sel = self._sel
        if sel is None or sel.keys != self.keys or sel.caret != self.caret:  # 打字、刪字、移動插入點就結束
            return None
        return sel

    def _select_units(self) -> list[int]:
        """選取一次移動一個字：中文一個音節、英文與程式碼片段整段。校正過的單一音節（ㄨㄟㄓ 被當成「追」）
        另外加上裡面可能的音節邊界，才切得開。"""
        bounds = set(self.units())
        # 自然邊界（聲調鍵、非注音鍵之後）：有打聲調時就是字的邊界；目前的轉換切錯音節時，正解的邊界才選得到
        bounds.update(p for p in range(1, len(self.keys))
                      if self.keys[p - 1] in KEY_TO_TONE or self.keys[p - 1] not in KEY_TO_SYMBOL)
        for seg in self.segments():
            if seg.kind != "zh" or len(seg.reading) != 1:
                continue
            typed = "".join(KEY_TO_SYMBOL.get(k, "") for k in self.keys[seg.start : seg.end])
            if seg.typo or typed != seg.reading[0].rstrip("ˉˊˇˋ˙"):  # 校正過、或打的順序不同
                bounds.update(e for e in self._boundaries_after(seg.start, natural_only=False) if seg.start < e < seg.end)
        return sorted(bounds)

    def _select_move(self, d: int) -> None:
        sel = self._active_selection()
        if sel is None:
            units = self._select_units()
            if len(units) < 2:
                return
            caret = self.caret_pos()
            a = max((i for i in range(len(units) - 1) if units[i] < caret), default=0)
            sel = self._sel = _Selection(self.keys, self.caret, units, a, a, a + 1)
            seg = self.current_segment()
            if seg is None or (seg.start, seg.end) != (units[a], units[a + 1]):
                self._apply_selection(sel)  # 第一下：先縮成選中的那個字
                return
        if d < 0:
            if sel.hi > sel.anchor + 1:
                sel.hi -= 1
            elif sel.lo > 0:
                sel.lo -= 1
            else:
                return
        else:
            if sel.lo < sel.anchor:
                sel.lo += 1
            elif sel.hi < len(sel.units) - 1:
                sel.hi += 1
            else:
                return
        self._apply_selection(sel)

    def _apply_selection(self, sel: _Selection) -> None:
        lo, hi = sel.units[sel.lo], sel.units[sel.hi]
        # 有詞剛好蓋住就當一個分段（像以前調整分段長度）；沒有就只固定兩端，裡面交給 lattice
        whole = any(s.kind != "raw" for s in self.engine.span_candidates(self.keys, lo, hi, scorer=self.user))
        self._rep.resizes += 1
        if self._seg_snapshot is None:
            self._seg_snapshot = [(g.start, g.end, g.text) for g in self.segments()]
        span = (lo, hi) if self._resize_span is None else (min(lo, self._resize_span[0]), max(hi, self._resize_span[1]))
        self._resize_span = span
        self.constraints = [c for c in self.constraints if c.end <= lo or c.start >= hi] + [
            Constraint(lo, hi, None, whole=whole)
        ]
        self.manual = {m for m in self.manual if m[1] <= lo or m[0] >= hi}
        self.cursor = lo
        self._changed()

    def _end_selection(self) -> None:
        self._sel = None

    # ---- 選字 ----

    def _range_segments(self) -> list[Segment] | None:
        """選取範圍裡的分段；範圍剛好是一個分段（或沒在選）時 None，照一般的分段選字。"""
        rng = self.selection
        if rng is None:
            return None
        inside = [s for s in self.segments() if s.start >= rng[0] and s.end <= rng[1]]
        return inside if len(inside) > 1 else None

    def _open_range(self, lo: int, hi: int, inside: list[Segment]) -> None:
        """範圍不是一個詞：列出剛好蓋住的詞，再列這段的整句轉換（kind="phrase"，選了拆回各分段固定）。"""
        prev = self._prev_of(inside[0])
        cands = [s for s in self.engine.span_candidates(self.keys, lo, hi, scorer=self.user, prev=prev)
                 if s.kind != "raw"]
        have = {c.text for c in cands}
        self._phrase_parts = {}
        current = "".join(s.text for s in inside)
        options = [(current, inside)] + [
            (c.text, [replace(s, start=s.start + lo, end=s.end + lo) for s in c.segments])
            for c in self.engine.convert(self.keys[lo:hi], n=PAGE_SIZE, scorer=self.user, prev=prev)
        ]
        phrases = []
        for text, parts in options:
            if text in have:
                continue
            have.add(text)
            self._phrase_parts[text] = parts
            phrases.append(Segment(lo, hi, text, "phrase", tuple(r for s in parts for r in s.reading)))
        raw = self.keys[lo:hi]
        if raw.strip() and raw not in have:
            phrases.insert(min(8, len(phrases)), Segment(lo, hi, raw, "raw"))
        self.candidates = phrases + cands  # 目前的轉換在第一個
        self.highlight = 0

    def open_candidates(self) -> None:
        inside = self._range_segments()
        if inside is not None:
            self._open_range(inside[0].start, inside[-1].end, inside)
            return
        seg = self.current_segment()
        if seg is None:
            return
        cands = self.engine.span_candidates(
            self.keys, seg.start, seg.end, scorer=self.user, prev=self._prev_of(seg)
        )
        # 照打的英數（如「1.」被當成 ㄅㄡ 時）放在第一頁最後一個（Tab 也可以直接換）
        raw = self.keys[seg.start : seg.end]
        if raw.strip() and all(c.text != raw for c in cands):
            cands.insert(min(8, len(cands)), Segment(seg.start, seg.end, raw, "raw"))
        chinese = bool(cands) and cands[0].kind in ("zh", "abbrev")
        if chinese and len(seg.reading) == 1 and seg.kind == "zh":
            # 單字可能打成另一個合法音節（ㄨˇ「五」其實要 ㄨㄛˇ「我」）或聲調打錯：放在前 5 個同音字後面
            have = {c.text for c in cands}
            fixes = [c for c in self.engine.single_typo_candidates(self.keys, seg.start, seg.end) if c.text not in have]
            at = min(5, sum(1 for c in cands if c.kind in ("zh", "abbrev")))
            cands[at:at] = fixes
        self._add_spelling(cands, seg, raw)
        self._add_symbols(cands, seg, raw)
        zhuyin = keys_to_zhuyin(raw)
        if chinese and zhuyin and all(c.text != zhuyin for c in cands):
            # 要打注音符號本身（ㄅㄆㄇ）：一般候選之後、後段符號之前（也可以用切換鍵：中文 → 按鍵原樣 → 注音）
            # 第一頁不動（第一頁最後的符號照舊）；第二頁起放在後段符號前面
            tail = next(
                (i for i in range(PAGE_SIZE, len(cands)) if all(c.kind == "sym" for c in cands[i:])), len(cands)
            )
            cands.insert(tail, Segment(seg.start, seg.end, zhuyin, "zhuyin"))
        if seg.kind in ("zhuyin", "sym", "raw") and cands and cands[0].text != seg.text:
            # 換成了注音、照打的按鍵或符號：目前的文字放第一個（跟一般分段一樣「第一個＝現在的」；
            # 不然按住 Alt 選字時反白停在第一個會被當成沒動，選不回原本的中文）
            cur = next((i for i, c in enumerate(cands) if c.text == seg.text), None)
            cands.insert(0, cands.pop(cur) if cur is not None else seg)
        self.candidates = cands
        self.highlight = 0

    show_spelling = True  # 設定 spell_candidates（前端改）

    def spelling_fix(self, ignored=None) -> tuple[str, str] | None:
        """目前分段是打錯的英文時，(打錯的字, 修正後的分段文字)（拼字提示：游標旁顯示、Tab 採用）；沒有就 None。
        程式碼片段（DESGIN.md）修第一個打錯的英文字。ignored(字) 為真的不修（使用者連續不接受的寫法）。"""
        seg = self.current_segment()
        if seg is None or seg.kind not in ("en", "code") or self.candidates is not None:
            return None
        speller = self.engine.speller
        for m in re.finditer(r"[A-Za-z]+", seg.text) if seg.kind == "code" else [None]:
            word = seg.text if m is None else m.group()
            if ignored is not None and ignored(word):
                continue
            fix = speller.correction(word)
            if fix:
                return word, (fix if m is None else seg.text[: m.start()] + fix + seg.text[m.end() :])
        return None

    def completion(self, en: bool = True, zh: bool = True) -> str | None:
        """補完（見 complete.py）：插入點在最後、最後一段是英文或中文時，要接在後面的文字；沒把握時 None。"""
        from . import complete

        if self.candidates is not None or self.picking or self.caret_pos() != len(self.keys):
            return None
        segs = self.segments()
        if not segs:
            return None
        seg = segs[-1]
        if en and seg.kind in ("en", "code"):
            prefix = complete.en_prefix(seg.text)
            words = set(self.engine.project_words)
            if self.user is not None:
                words |= self.user.active_en_words()
            word = complete.complete_en(prefix, words)
            return word[len(prefix):] if word else None
        if zh and seg.kind == "zh" and self.user is not None:
            # 學習的計數是加權過的（直接接受一次 accept_weight，同一情境再算 ctx_weight 倍）：換回「打過幾次」
            cfg = self.user.config
            once = cfg.accept_weight * (1.0 + cfg.ctx_weight)
            return complete.complete_zh(
                seg.text, lambda w: [(x, c / once) for x, c in self.user.next_words(w, n=1000)]
            )
        return None

    def apply_completion(self, extra: str) -> None:
        """按 Tab 採用補完：英文接在目前分段後面；中文反查成注音按鍵打進去、固定成補完的字（之後照常可以改）。"""
        seg = self.segments()[-1]
        if seg.kind in ("en", "code"):
            self.apply_fix(seg.text + extra)
            return
        from .reverse import sentence_to_keys

        start = len(self.keys)
        self.type(sentence_to_keys(extra, self.engine.dict))
        end = len(self.keys)
        self.constraints = [c for c in self.constraints if c.end <= start] + [Constraint(start, end, extra)]
        self.manual.add((start, end))
        self._changed()

    def apply_fix(self, text: str) -> bool:
        """目前分段換成 text（拼字提示按 Tab）：跟從選字清單選一樣，固定下來、照常學習。"""
        seg = self.current_segment()
        if seg is None:
            return False
        self.open_candidates()
        cands = self.candidates if self.candidates is not None else []
        idx = next((i for i, c in enumerate(cands) if c.text == text and c.end == seg.end), None)
        if idx is None:  # 選字清單的修正範圍不同（寬一點、每個字最多兩個）：沒列到就補進去
            idx = min(1, len(cands))
            cands.insert(idx, Segment(seg.start, seg.end, text, seg.kind))
            self.candidates = cands
        self.select(idx)
        return True

    def _add_spelling(self, cands: list[Segment], seg: Segment, raw: str) -> None:
        """英文段打錯（teh、recieve）：修正放在首選後面。"""
        if not self.show_spelling or not cands or cands[0].kind not in ("en", "raw", "code"):
            return
        word = cands[0].text
        have = {c.text for c in cands}
        if cands[0].kind == "code":
            # 檔名、路徑裡的英文字打錯（DESGIN.md、TYPINGLGO.py）：一次修一個字，其餘照打的
            fixes = []
            for m in re.finditer(r"[A-Za-z]+", word):
                for w in self.engine.speller.candidates(m.group())[:2]:
                    fixes.append(word[: m.start()] + w + word[m.end() :])
            fixes = [w for w in dict.fromkeys(fixes) if w not in have][:3]
            cands[1:1] = [Segment(seg.start, seg.end, w, "code") for w in fixes]
            return
        fixes = [w for w in self.engine.speller.candidates(word) if w not in have]
        cands[1:1] = [Segment(seg.start, seg.end, w, "en") for w in fixes]

    # 符號與 emoji 不能淹沒一般選字：第一頁最多 SYMBOLS_FIRST_PAGE 個、放在第一頁最後，其餘接在所有一般候選後面
    show_symbols = True  # 設定 symbols（前端改）
    symbol_off: frozenset = frozenset()  # 設定 symbol_off：關掉的類別（硬開關，選過的也不出現）
    SYMBOLS_FIRST_PAGE = 2
    SYMBOLS_TAIL = 30

    def _add_symbols(self, cands: list[Segment], seg: Segment, raw: str) -> None:
        """名稱對得到的符號與 emoji（分數見 symbols.py；選過的另外加分）。
        - 第一頁最後：首選（兩個字以上）或打的英文對到、分數到 EARLY 的最多兩個；首選是單字（度、火）只放名稱相同的一個
        - 其餘（關鍵字、差比較多的、其他同音詞的名稱）接在所有一般候選後面"""
        if not self.show_symbols or not cands:
            return
        from .symbols import EARLY, EXACT

        table = self.engine.symbols
        table.refresh()
        bonus = self.user.symbol_bonus if self.user is not None else (lambda s: 0.0)
        top = cands[0].text
        scores: dict[str, float] = {}

        def add(name: str, min_score: float = 0.0, scale: float = 1.0) -> None:
            for sym, sc in table.lookup(name):
                if sc >= min_score:
                    sc = sc * scale + bonus(sym)
                    if sc > scores.get(sym, -1.0):
                        scores[sym] = sc

        single_top = len(top) == 1
        for q in dict.fromkeys((top, raw)):
            if len(q) >= 2 or (q == top and single_top):
                add(q)
        for c in cands[1:10]:  # 同音詞的名稱：只收名稱相同的，分數打折
            add(c.text, EXACT, 0.5)
        have = {c.text for c in cands}
        off = self.symbol_off
        cat = table.category
        ranked = [s for s in sorted(scores, key=lambda s: -scores[s])
                  if s not in have and cat.get(s, "other") not in off]
        from .learning import symbol_class

        # 第一頁放幾個：依使用者習慣（emoji、其他符號分開；一直不選的就不放，見 UserModel.symbol_slots）
        limit, threshold = (1, EXACT) if single_top else (self.SYMBOLS_FIRST_PAGE, EARLY)
        user = self.user
        slots = {c: (user.symbol_slots(c, limit) if user is not None else limit) for c in ("emoji", "symbol")}
        if single_top:
            slots = {c: min(n, 1) for c, n in slots.items()}
        first: list[str] = []
        for sym in ranked:
            if scores[sym] < threshold or len(first) >= max(slots.values()):
                break
            if slots[symbol_class(sym)] > sum(symbol_class(f) == symbol_class(sym) for f in first):
                first.append(sym)
        if user is not None:
            for c in {symbol_class(f) for f in first}:
                user.symbol_shown(c)
        late = [s for s in ranked if s not in first][: self.SYMBOLS_TAIL]
        mk = lambda t: Segment(seg.start, seg.end, t, "sym")  # noqa: E731
        pos = min(PAGE_SIZE - len(first), len(cands))
        cands[pos:pos] = [mk(t) for t in first]
        cands.extend(mk(t) for t in late)

    def close_candidates(self) -> None:
        self.candidates = None
        self.highlight = 0

    def select(self, index: int) -> None:
        """選第 index 個候選（0 起算；前端的 1–9 是目前頁的 0–8）。"""
        if not self.candidates or not (0 <= index < len(self.candidates)):
            return
        chosen = self.candidates[index]
        if chosen.kind == "phrase":
            self._select_phrase(index, chosen)
            return
        self._end_selection()
        prev = self._prev_of(chosen)
        self._note_pick(index, chosen)
        # 被改掉的自動結果（負回饋）：與選擇範圍重疊、且不是手選的分段。選符號、注音不算（想要 🐎 不代表「馬」錯）
        for s in self.segments() if chosen.kind not in ("sym", "zhuyin") else ():
            if s.end > chosen.start and s.start < chosen.end and (s.start, s.end) not in self.manual:
                if s.text != chosen.text and s.kind not in ("space", "raw", "code"):
                    self.rejected.append((prev, s))
        self.constraints = [
            c for c in self.constraints if c.end <= chosen.start or c.start >= chosen.end
        ] + [Constraint(chosen.start, chosen.end, chosen.text)]
        self.manual = {m for m in self.manual if m[1] <= chosen.start or m[0] >= chosen.end}
        self.manual.add((chosen.start, chosen.end))
        self.cursor = chosen.start
        if self.caret is not None:  # 插入點移到選好的那段後面（還是同一段被選著）
            self._set_caret(chosen.end)
        self._changed()

    def _select_phrase(self, index: int, chosen: Segment) -> None:
        """選了範圍的整段轉換：拆回各分段，每段都當手選的固定下來。"""
        parts = self._phrase_parts.get(chosen.text, [])
        self._end_selection()
        prev = self._prev_of(chosen)
        self._note_pick(index, chosen)
        lo, hi = chosen.start, chosen.end
        texts = {(p.start, p.end, p.text) for p in parts}
        for s in self.segments():
            if s.end > lo and s.start < hi and (s.start, s.end) not in self.manual:
                if (s.start, s.end, s.text) not in texts and s.kind not in ("space", "raw", "code"):
                    self.rejected.append((prev, s))
        self.constraints = [c for c in self.constraints if c.end <= lo or c.start >= hi] + [
            Constraint(p.start, p.end, p.text) for p in parts
        ]
        self.manual = {m for m in self.manual if m[1] <= lo or m[0] >= hi} | {(p.start, p.end) for p in parts}
        self.cursor = lo
        if self.caret is not None:
            self._set_caret(hi)
        self._changed()

    def _note_pick(self, index: int, chosen: Segment) -> None:
        """打字紀錄：選字次數；第二頁以後才找到、打錯校正被換掉，記成問題。選符號、注音不算修正。"""
        if chosen.kind in ("sym", "zhuyin"):
            return
        if chosen.kind == "raw":
            self._rep.toggles += 1
            return
        self._rep.picks += 1
        keys = self.keys[chosen.start : chosen.end]
        replaced = [s for s in self.segments() if s.end > chosen.start and s.start < chosen.end
                    and (s.start, s.end) not in self.manual]
        auto = "".join(s.text for s in replaced)
        if auto == chosen.text:
            return
        if index >= PAGE_SIZE:
            self._rep.far_picks += 1
            self._problem("pick_far", f"{keys}→{chosen.text}",
                          {"keys": keys, "reading": keys_to_display(keys), "auto": auto, "final": chosen.text, "rank": index + 1})
        if any(s.typo for s in replaced):
            self._n_reverted += 1
            descs = [list(d) for s in replaced for d in s.typo]
            self._problem("reverted_correction", f"{keys}:{auto}→{chosen.text}",
                          {"keys": keys, "reading": keys_to_display(keys), "auto": auto, "final": chosen.text, "typo": descs})

    def _problem(self, kind: str, sig: str, sample: dict) -> None:
        self._rep.problems.append({"kind": kind, "sig": sig, "sample": sample})

    def toggle_raw(self) -> None:
        """目前分段在「中文 → 原始英文（按鍵原樣）→ 注音符號 → 中文」間切換（不是注音鍵就沒有注音那一步）。"""
        seg = self.current_segment()
        if seg is None:
            return
        self._rep.toggles += 1
        raw = self.keys[seg.start : seg.end]
        zhuyin = keys_to_zhuyin(raw)
        if seg.text == raw and zhuyin and zhuyin != raw:
            self.constraints = [
                c for c in self.constraints if c.end <= seg.start or c.start >= seg.end
            ] + [Constraint(seg.start, seg.end, zhuyin)]
            self.manual.add((seg.start, seg.end))
        elif seg.text in (raw, zhuyin):
            self.constraints = [c for c in self.constraints if (c.start, c.end) != (seg.start, seg.end)]
            self.manual.discard((seg.start, seg.end))
        else:
            self.constraints = [
                c for c in self.constraints if c.end <= seg.start or c.start >= seg.end
            ] + [Constraint(seg.start, seg.end, raw)]
            self.manual.add((seg.start, seg.end))
        self._changed()

    # ---- 按住選字（quasimode）----

    def pick_begin(self) -> None:
        self.open_candidates()
        self.picking = self.candidates is not None

    def pick_move(self, delta: int) -> None:
        if self.picking and self.candidates:
            self.highlight = (self.highlight + delta) % len(self.candidates)

    def pick_to(self, index: int) -> None:
        if self.picking and self.candidates and 0 <= index < len(self.candidates):
            self.highlight = index

    def pick_commit(self) -> None:
        """放開：反白沒動過就等於取消。"""
        if not self.picking:
            return
        if self.highlight == 0:
            self.pick_cancel()
        else:
            self.select(self.highlight)

    def pick_cancel(self) -> None:
        self.picking = False
        self.close_candidates()

    # ---- 送出、取消、遺忘、撤銷 ----

    def commit(self, learn_phrase: bool = False) -> str:
        """送出（Enter）；learn_phrase=True 時把整段存成使用者詞（Ctrl+Enter）。"""
        best = self.best
        segs = best.segments
        manual_idx = {i for i, s in enumerate(segs) if (s.start, s.end) in self.manual}
        # 先依「送出前」的習慣決定輸出，再學習
        record = Committed(self.text, segs, manual_idx, list(self.rejected), self.prev_context)
        rate = getattr(self.engine, "typo_rate", None)
        if rate is not None:  # 最近的打錯率：調整校正成本
            zh = [s for s in segs if s.kind == "zh"]
            rate.observe(sum(len(s.reading) for s in zh), sum(len(s.typo) for s in zh), self._n_reverted)
        if self.report_sink is not None:
            self._finish_report(segs, record.text)
        if self.user is not None:
            self.user.set_session(self.session_id)  # 使用者模型是共用的：標點習慣記在這個 session
            self.user.observe_commit(
                segs, manual_idx, record.rejected, prev=self.prev_context, keys=self.keys,
                retyped=self._retyped_typos(segs),
            )
            if learn_phrase:
                zh = [s for s in segs if s.kind == "zh"]
                if zh and len(zh) == len([s for s in segs if s.kind not in ("space",)]):
                    self.user.add_word("".join(s.text for s in zh), tuple(r for s in zh for r in s.reading))
        last_word = next((s.text for s in reversed(segs) if s.kind not in ("space", "raw")), self.prev_context)
        self.last_commit = record
        self.reset()
        self.prev_context = last_word
        self.context_text = (self.context_text + record.text)[-64:]
        return record.text

    def predict_next(self, n: int = 5) -> list[str]:
        """下一詞預測（送出後、還沒打字時顯示）：使用者自己的搭配優先，再補通用語言模型。"""
        prev = self.prev_context
        if prev is None:
            return []
        scores: dict[str, float] = {}
        lm = self.engine.lm
        if lm is not None and hasattr(lm, "predict"):
            ctx = lm.context(prev)
            total = max(lm.uni.get(ctx, 0), 1)
            for w, c in lm.predict(prev, 30):
                scores[w] = math.log(c / total)  # <= 0
        if self.user is not None:
            for w, c in self.user.next_words(prev, 30):
                # 使用者打過一次就排到通用搭配前面；越常打越前面
                scores[w] = scores.get(w, -20.0) + 20.0 + 2.0 * math.log1p(c)
        return [w for w, _ in sorted(scores.items(), key=lambda x: -x[1])[:n]]

    def _retyped_typos(self, segs: list[Segment]) -> list[Segment]:
        """打錯 -> 退格 -> 打對：找出退格前打錯的是哪個詞、哪種錯。

        退格前的按鍵若能用打錯校正轉出最後送出的詞（或它的開頭，因為使用者可能打到一半就發現），
        就是一筆打錯習慣的證據。改變主意換了別的詞時，校正轉不出來，不會學到東西。
        """
        found: list[Segment] = []
        for old in self.retyped_from:
            p = 0
            while p < min(len(old), len(self.keys)) and old[p] == self.keys[p]:
                p += 1
            if p == len(old):
                continue  # 退格後打回一樣的：沒有打錯
            for seg in segs:
                if seg.kind != "zh" or seg.typo or not (seg.start <= p < seg.end):
                    continue
                cands = self.engine.span_candidates(old, seg.start)
                match = [c for c in cands if c.typo and c.kind == "zh" and seg.text.startswith(c.text)]
                if match:
                    best = max(match, key=lambda c: (len(c.text), -c.cost))
                    found.append(replace(best, text=seg.text))
                break
        return found

    def _finish_report(self, segs: list[Segment], text: str) -> None:
        rep = self._rep
        rep.chars, rep.keys = len(text), len(self.keys)
        try:
            self._retype_problems(segs)
            self._resegment_problem(segs)
        except Exception:  # 紀錄出錯不能影響送出
            pass
        self.report_sink(rep)  # type: ignore[misc]

    def _retype_problems(self, segs: list[Segment]) -> None:
        """刪掉重打：退格前後的按鍵只差一點（≤ 2 個鍵）才算打錯；差很多是換了說法，不記。"""
        known = {(s.start, s.text): s.typo for s in self._retyped_typos(segs)}
        new = self.keys
        for old in self.retyped_from:
            p = 0
            while p < min(len(old), len(new)) and old[p] == new[p]:
                p += 1
            q = 0
            while q < min(len(old), len(new)) - p and old[-1 - q] == new[-1 - q]:
                q += 1
            # 差異擴大到整個音節（ㄨˇ → ㄨㄛˇ 只多一個鍵）：往前到上一個聲調鍵之後，往後到下一個聲調鍵
            while p > 0 and old[p - 1] not in KEY_TO_TONE:
                p -= 1
            old_end, new_end = len(old) - q, len(new) - q
            while old_end < len(old) and (old_end == p or old[old_end - 1] not in KEY_TO_TONE):
                old_end += 1
                new_end += 1
            if old_end == p or old[old_end - 1] not in KEY_TO_TONE:
                continue  # 還沒打完聲調就改掉：打字中的自我修正，太常見，不記
            old_mid = old[p:old_end]
            new_mid = new[p : max(new_end, p)]
            tones = sum(ch in KEY_TO_TONE for ch in old_mid)
            seen = 0
            for i, ch in enumerate(new_mid):  # 重打後又繼續打：只比到同樣多的音節
                seen += ch in KEY_TO_TONE
                if seen == tones:
                    new_mid = new_mid[: i + 1]
                    break
            if not new_mid or old_mid == new_mid or len(old_mid) > 8 or _lev(old_mid, new_mid) > 2:
                continue
            seg = next((s for s in segs if s.start <= p < s.end), None)
            if seg is None or seg.kind != "zh":
                continue
            descs = known.get((seg.start, seg.text))
            if descs is not None and self.user is not None and all(
                self.user._effective(self.user.typo_pat, d) >= 3 for d in descs
            ):
                continue  # 已經學成習慣的錯：不用再分析
            kind = "retype_known" if descs is not None else "retype_unknown"
            sample = {"typed": keys_to_display(old_mid), "fixed": keys_to_display(new_mid), "keys": f"{old_mid}→{new_mid}",
                      "final": seg.text}
            if descs:
                sample["typo"] = [list(d) for d in descs]
            self._problem(kind, f"{keys_to_display(old_mid)}→{keys_to_display(new_mid)}", sample)

    def _resegment_problem(self, segs: list[Segment]) -> None:
        if self._seg_snapshot is None or self._resize_span is None:
            return
        lo, hi = self._resize_span
        before = [t for a, b, t in self._seg_snapshot if b > lo and a < hi]
        after = [s.text for s in segs if s.end > lo and s.start < hi]
        if "".join(before) == "".join(after) and len(before) == len(after):
            return
        keys = self.keys[lo:hi]
        self._problem("resegment", f"{'｜'.join(before)}→{'｜'.join(after)}",
                      {"keys": keys, "reading": keys_to_display(keys), "auto": "｜".join(before), "final": "｜".join(after)})

    def reset(self) -> None:
        self._rep = Report()
        self._n_reverted = 0
        self._seg_snapshot = None
        self._resize_span = None
        self.retyped_from = []
        self._backspacing = False
        self.keys = ""
        self.constraints = []
        self.manual = set()
        self.rejected = []
        self.cursor = 0
        self.caret = None
        self._sel = None
        self._changed()

    def cancel(self) -> None:
        """Esc：有選字清單就關閉，否則清空組字區。"""
        if self.candidates is not None:
            self.close_candidates()
        else:
            rep = self._rep
            if self.keys and self.report_sink is not None:
                rep.committed = False
                if not rep.first_ok:  # 改過還是放棄
                    keys = self.keys[-24:]
                    self._problem("abandon", f"{keys}",
                                  {"keys": keys, "reading": keys_to_display(keys), "auto": self.text[-12:]})
                self.report_sink(rep)
            self.reset()

    def forget_candidate(self, index: int) -> None:
        """Ctrl+Delete（候選中）：忘記這個學到的詞。"""
        if self.user is not None and self.candidates and 0 <= index < len(self.candidates):
            self.user.forget(self.candidates[index].text)
            seg = self.current_segment()
            self._best = None
            if seg is not None:
                self.open_candidates()

    def undo_commit(self) -> str | None:
        """Ctrl+Backspace（剛送出後）：撤銷這次的學習。回傳被撤銷的文字，前端負責刪掉它。"""
        if self.last_commit is None:
            return None
        if self.user is not None:
            self.user.undo_last_commit()
        text = self.last_commit.text
        self.prev_context = self.last_commit.prev
        if self.report_sink is not None:
            self.report_sink(Report(committed=False, undo=True))
        self.last_commit = None
        return text


def _lev(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]
