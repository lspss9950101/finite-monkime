"""整句轉換引擎：按鍵串 -> lattice -> k-best Viterbi。

Lattice 以「按鍵位置」為節點（0..len(keys)），邊有：
- zh：一段按鍵 -> 一個或多個音節 -> 詞庫裡的詞
- en：一整段連續英文字母（前後都不是字母）-> 英文詞；保留使用者打的大小寫
- abbrev：簡拼，每個按鍵是一個音節的第一個注音符號（rw = ㄐㄊ -> 今天），只查 2 字以上的詞
- code：程式碼片段（路徑、網址、識別字、旗標……，見 code.py），原樣輸出
- space：沒被當成一聲的空白，原樣輸出一個空白
- raw：單一按鍵原樣輸出，成本很高，保證一定有路徑
"""

from __future__ import annotations

import os
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Protocol

from .bopomofo import KEY_TO_SYMBOL, KEY_TO_TONE, MAX_SYLLABLE_SYMBOLS, format_syllable, is_zhuyin_text
from .dictionary import Dictionary
from .code import code_spans
from .english import EnglishLexicon
from .typo import canonical_order

# Rust 版的熱點（core/，monkime-core 套件）；沒裝或 MONKIME_PURE=1 時用 Python 版（結果一樣，比較慢）
try:
    import monkime_core as _core
except ImportError:  # pragma: no cover
    _core = None
if os.environ.get("MONKIME_PURE"):
    _core = None

# (結束位置, base, tone 或 None, 校正成本, 校正描述或 None, 打出來的是不是合法音節)
SyllableEdge = tuple[int, str, int | None, float, tuple | None, bool]


@dataclass(frozen=True, slots=True)
class Segment:
    start: int  # 按鍵位置（含）
    end: int  # 按鍵位置（不含）
    text: str
    kind: str  # "zh" | "abbrev" | "en" | "code" | "space" | "raw"
    reading: tuple[str, ...] = ()  # 使用者實際打的音節（未打聲調的不帶聲調符號）
    cost: float = 0.0
    typo: tuple = ()  # 被校正過的錯誤描述（見 typo.py）；空的表示照打的
    typo_cost: float = 0.0  # 校正懲罰（已含在 cost 裡；使用者模型最多抵銷這麼多）


@dataclass(slots=True)
class Candidate:
    text: str
    cost: float
    segments: list[Segment] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Constraint:
    """解碼約束：[start, end) 必須是一個分段；text 不是 None 時連文字也固定。
    whole=False 是範圍約束：只要求 start、end 是分段邊界，中間可以是好幾個分段（Shift+方向選的範圍不是一個詞時）。"""

    start: int
    end: int
    text: str | None = None
    whole: bool = True


class Scorer(Protocol):
    """在詞庫成本之上加減分（使用者模型、上下文）。回傳值加到成本上，負的是加分。

    若另有 `words`（bases -> [Entry]）與 `prefixes` 屬性，會當成額外詞庫（使用者新詞）一起查。
    聲調 0 表示任何聲調都可以。
    """

    def adjust(self, prev: str | None, seg: Segment) -> float: ...


# 句尾標點與常接在它前面的語尾字（內建先驗；使用者模型另外學個人的搭配）。
# 標點在詞後面才出現，所以把加分放在標點這一段，等於「後面接了 ？ 就回頭偏好 嗎」
PUNCT_FINALS = {
    "？": set("嗎呢麼么啥誰哪何"),
    "！": set("啊呀啦喔耶哇唷囉呦"),
}

# 聰明標點：[ ] ' 在中文句子裡是「 」、，接在英文／程式碼後面（arr[0]、'foo'）照原樣用半形。
# 整句一起轉換，所以由 lattice 看前文決定（見 Engine._smart_punct）
FULL_PUNCT = {"[": "「", "]": "」", "'": "、"}
# 同時是注音鍵的 ASCII 標點（ㄝ ㄡ ㄤ ㄥ ㄦ）：只有接在英文／程式碼後面、後面是空白或結尾時才當半形標點
ASCII_PUNCT = frozenset(",.;/-")
# 這三個另外有全形的寫法（選字清單找得到；接在英文後面時預設半形，使用者常選全形就會學起來）
ASCII_FULL = {",": "，", ".": "。", ";": "；"}
_CLOSE_OPEN = {"]": "[", "」": "「"}
# 英文縮寫的撇號後半（don't、it's、we're、you'll、I'm、I'd、we've）
CONTRACTIONS = frozenset({"t", "s", "re", "ve", "ll", "d", "m"})


@dataclass(slots=True)
class EngineConfig:
    toneless_penalty: float = 2.0  # 每個沒打聲調的音節的懲罰（評測調出來的值）
    raw_cost: float = 25.0  # 原始按鍵邊的成本
    beam: int = 8  # 每個節點保留幾條路徑
    max_words_per_span: int = 4  # 同一段按鍵最多保留幾個同音詞進入解碼
    # 英文
    en_penalty: float = 2.0  # 每個英文詞額外成本（切換語言的代價）
    en_oov_base: float = 14.0  # 不在詞表的小寫英文片段
    en_oov_per_char: float = 2.0
    en_dict_cost: float = 20.0  # 詞頻表沒有、但字典有的英文字
    en_project_cost: float = 10.0  # 使用者／專案的英文詞（加詞、MCP 掃專案的檔名與函式名；見 set_project_words）
    en_compound: float = 3.0  # 兩個常見字黏成一個（overfit）另外加的成本
    en_upper_base: float = 4.0  # 含大寫字母（按了 Shift）的片段，幾乎一定是英文
    space_cost: float = 1.0  # 空白原樣輸出
    space_after_toneless: float = 2.0  # 空白緊接在注音符號後面（沒打聲調）時另外加
    literal_cost: float = 1.0  # 非 ASCII 字元（全形標點等）原樣輸出：不會是注音或英文
    punct_final_bonus: float = 1.5  # 句尾標點前面是對應的語尾字（嗎？、啊！）
    # 聰明標點（見 FULL_PUNCT）
    smart_punct: bool = True
    punct_half_cost: float = 3.0  # [ ] ' 照原樣（半形）的基本成本；全形是 literal_cost
    punct_half_bonus: float = 3.0  # 緊接在英文／程式碼後面時，半形減這麼多
    punct_pair_cost: float = 6.0  # 括號配不起來（「…] 或 […」）
    punct_space_cost: float = 4.0  # , . ; 後面接空白（也可能是一聲）時，半形標點另外加的成本
    en_apostrophe_cost: float = 0.5  # 英文縮寫（don't）的撇號
    en_hyphen_cost: float = 0.5  # 英文複合詞（top-down）每個連字號
    # 英文後直接接中文、不打空白時，在一段字母中切開的懲罰（見 english_edges）
    en_split_case: float = 0.5  # 大寫轉小寫（YT｜g）
    en_split_known: float = 3.0  # 前半段是已知英文詞
    en_split_upper_oov: float = 5.0  # 前半段含大寫但不在詞表
    # 程式碼片段（各模式的成本見 code.py）
    code: bool = True
    code_split: float = 2.0  # 片段後面直接黏著英數字（可能是接中文的注音）時，在這裡切開的懲罰
    code_unknown_tail: float = 6.0  # 片段結尾的英文詞不在詞表（--tokensdk 的 tokensdk）
    # 簡拼
    abbrev: bool = True
    abbrev_penalty: float = 3.0  # 每個簡拼音節的懲罰
    # 注音順序不拘（像一般注音輸入法：聲母、介音、韻母各一個時，打的順序不影響）
    order_free: bool = True
    order_cost: float = 0.5  # 小成本：「ㄨㄓˇ」也可能是「ㄨ」＋「ㄓˇ」，交給前後文決定
    order_split_cost: float = 4.0  # 打的順序本身就能切成兩個合法音節時另外加
    # 打錯校正（成本見 typo.TypoConfig）
    typo: bool = True
    typo_max_per_word: int = 1  # 每個詞最多校正幾個音節（控制誤改與速度）
    neutral_tone_single: bool = True  # 單字也允許輕聲和其他聲調互相校正（的／得）
    neutral_tone_cost: float = 2.5  # 論壇模擬：2 不打錯時略差、3 救回的 的／得 較少
    typo_scale: float = 1.0  # 校正成本的倍數；有 typo_rate 時依最近的打錯率自動調整（見 typo.TypoRate）
    # 沒打聲調的音節被當成「多打一個鍵」或「覆蓋」（刪掉一個鍵）：沒打聲調時音節界線本來就看不出來，
    # 刪掉的鍵多半是另一個字（ㄕㄅㄨ 是「是不」不是「不」）；而且少一個音節就少扣一次 toneless_penalty，要補回來
    typo_untoned_drop: float = 8.0
    typo_valid_extra: float = 4.0  # 打出來是合法音節卻當成打錯（模糊音、隔壁鍵、聲調）的額外懲罰


class Engine:
    def __init__(
        self,
        dictionary: Dictionary,
        english: EnglishLexicon | None = None,
        config: EngineConfig | None = None,
        lm: Scorer | None = None,
        reranker: object | None = None,
    ):
        self.dict = dictionary
        self.lm = lm  # 通用語言模型（lm.BigramLM），在使用者模型之外另外加減分
        self.reranker = reranker  # 候選重排（rerank.Reranker），依前文重排前幾名整句候選
        self.english = english if english is not None else EnglishLexicon({})
        self.config = config or EngineConfig()
        from .typo import TypoTable

        popularity: dict[str, float] = {}  # 音節多常見：這個讀音最常用的字的頻率（「我」讓 ㄨㄛ 排前面）
        for bases, entries in dictionary.by_bases.items():
            if len(bases) == 1:
                popularity[bases[0]] = max(popularity.get(bases[0], 0.0), max(e.freq for e in entries))
        self._popularity = popularity
        self.typos = TypoTable(dictionary.syllables, popularity=popularity)
        from .symbols import SymbolTable

        self.symbols = SymbolTable.load()  # 特殊符號（選字清單用；server 會換成含使用者表的版本）
        from .spell import Speller

        self.speller = Speller(self.english)  # 英文拼字修正（選字清單、英數模式）
        # 快取：同一串按鍵重複解碼（修正、查候選）時不重建 lattice。按鍵一變就清空；
        # 依使用者模型的 version 區分，學習後自動失效
        self._memo_keys: str | None = None
        self._memo: dict = {}
        self.project_words: frozenset[str] = frozenset()  # 使用者／專案的英文詞（小寫；UserModel.en_words）
        self.core = None  # Rust 版的詞庫（monkime_core.Lexicon）
        if _core is not None:
            cost = dictionary.cost
            self.core = _core.Lexicon([
                (bases, [(e.word, e.tones, cost(e.freq)) for e in entries])
                for bases, entries in dictionary.by_bases.items()
            ])
        self._core_user: tuple | None = None  # ((id(words), version), UserLexicon)
        self.typo_rate = None  # typo.TypoRate：最近的打錯率 → 校正成本倍數；None 用固定的 config.typo_scale

    def set_project_words(self, words) -> None:
        """專案裡的英文詞（pime、monkime、typinglog）：詞表沒有也當成英文，接著中文打也不會被轉成注音。"""
        words = frozenset(w.lower() for w in words)
        if words != self.project_words:
            self.project_words = words
            self.speller.set_extra(words)
            self._memo_keys = None

    def set_typo_options(self, off=(), fuzzy_off=()) -> None:
        """設定的細項開關：關掉某些錯法、模糊音組合（重建校正表，約零點幾秒；沒變就不動）。"""
        from dataclasses import replace

        from .typo import TypoTable

        off, fuzzy_off = frozenset(off), frozenset(fuzzy_off)
        cfg = self.typos.config
        if cfg.off == off and cfg.fuzzy_off == fuzzy_off:
            return
        self.typos = TypoTable(self.dict.syllables, replace(cfg, off=off, fuzzy_off=fuzzy_off), self._popularity)
        self._memo_keys = None

    @property
    def typo_scale(self) -> float:
        return self.typo_rate.scale if self.typo_rate is not None else self.config.typo_scale

    def _cached(self, keys: str, name: str, extra: object | None, args: tuple, compute):
        if keys != self._memo_keys:
            self._memo_keys = keys
            self._memo = {}
        k = (name, args, id(extra) if extra is not None else None, getattr(extra, "version", None))
        v = self._memo.get(k)
        if v is None:
            v = compute()
            self._memo[k] = v
        return v

    # ---- lattice ----

    def syllable_edges(self, keys: str) -> list[list[SyllableEdge]]:
        return self._cached(keys, "syl", None, (), lambda: self._compute_syllable_edges(keys))

    def _compute_syllable_edges(self, keys: str) -> list[list[SyllableEdge]]:
        """每個起點可以切出哪些合法音節。"""
        n = len(keys)
        valid = self.dict.syllables
        edges: list[list[SyllableEdge]] = [[] for _ in range(n)]
        for i in range(n):
            symbols = []
            for j in range(i, min(n, i + max(MAX_SYLLABLE_SYMBOLS, self.typos.max_typed_len))):
                sym = KEY_TO_SYMBOL.get(keys[j])
                if sym is None:
                    break
                symbols.append(sym)
                typed = "".join(symbols)
                end = j + 1
                is_valid = typed in valid
                options: list[tuple[str, float, tuple | None]] = []
                if is_valid:
                    options.append((typed, 0.0, None))
                elif self.config.order_free and len(symbols) >= 2 and end < n and keys[end] in KEY_TO_TONE:
                    # 像一般注音：聲調鍵結束音節時，前面的順序不重要。沒打聲調不重排（切法太多，省略聲調會變差）
                    canon = canonical_order(typed)
                    if canon is not None and canon in valid:
                        # 前後各是合法音節（ㄨㄟ｜ㄓ：未知少打聲調）時，比較可能是兩個字：重排要貴很多
                        split = any(typed[:k] in valid and typed[k:] in valid for k in range(1, len(typed)))
                        cost = self.config.order_cost + (self.config.order_split_cost if split else 0.0)
                        options.append((canon, cost, None))
                if self.config.typo:
                    options.extend(self.typos.corrections(typed))
                for base, ecost, desc in options:
                    if end < n and keys[end] in KEY_TO_TONE:
                        edges[i].append((end + 1, base, KEY_TO_TONE[keys[end]], ecost, desc, is_valid))
                        # 空白可能是一聲，也可能只是分隔（例如省略聲調時，在英文詞前打的空白）
                        if keys[end] == " ":
                            edges[i].append((end, base, None, ecost, desc, is_valid))
                    else:
                        edges[i].append((end, base, None, ecost, desc, is_valid))
        return edges

    def word_edges(self, keys: str, cap: int | None = -1, extra: object | None = None) -> list[list[Segment]]:
        """每個起點可以接哪些詞（同一段同一個字只留最便宜的讀音）。

        cap：同一段最多留幾個同音詞；-1 用設定值，None 不限。
        """
        syl = self.syllable_edges(keys)
        if cap == -1:
            cap = self.config.max_words_per_span
        if self.core is not None:
            return self._cached(
                keys, "words", extra, (cap, self.typo_scale),
                lambda: _core.word_edges(self.core, self._core_edges(keys), cap, self._core_params(), *self._core_extra(extra), Segment),
            )
        return self._cached(
            keys, "words", extra, (cap, self.typo_scale),
            lambda: [self._words_from(keys, syl, start, cap, extra) for start in range(len(keys))],
        )

    # ---- Rust 版（monkime_core）----

    def _core_edges(self, keys: str):
        def build():
            return self.core.edges([
                [(*e, format_syllable(e[1], e[2])) for e in row] for row in self.syllable_edges(keys)
            ])
        return self._cached(keys, "core_syl", None, (), build)

    def _core_params(self):
        cfg, tc = self.config, self.typos.config
        return _core.Params(
            cfg.toneless_penalty, cfg.typo_untoned_drop, cfg.typo, cfg.typo_max_per_word, tc.tone, "tone" not in tc.off,
            self.typo_scale, cfg.typo_valid_extra, cfg.neutral_tone_single, cfg.neutral_tone_cost,
            max(self.dict.max_word_len, 12),
        )

    def _core_extra(self, extra: object | None) -> tuple:
        """(使用者新詞 UserLexicon 或 None, knows 或 None)：新詞依使用者模型的 version 快取。"""
        words = getattr(extra, "words", None)
        knows = getattr(extra, "knows", None)
        if not words:
            return None, knows
        version = getattr(extra, "version", None)
        key = (id(words), version)
        if version is None or self._core_user is None or self._core_user[0] != key:
            visible = getattr(extra, "visible", None)
            cost = self.dict.cost
            groups = []
            for bases, entries in words.items():
                if visible is not None:
                    entries = [e for e in entries if visible(e.word)]
                if entries:
                    groups.append((bases, [(e.word, e.tones, cost(e.freq)) for e in entries]))
            self._core_user = (key, self.core.user(groups))
        return self._core_user[1], knows

    def _words_from(
        self, keys: str, syl: list[list[SyllableEdge]], start: int, cap: int | None,
        extra: object | None = None,
    ) -> list[Segment]:
        return self._cached(
            keys, "from", extra, (start, cap, self.typo_scale), lambda: self._compute_words_from(keys, syl, start, cap, extra)
        )

    def _compute_words_from(
        self, keys: str, syl: list[list[SyllableEdge]], start: int, cap: int | None,
        extra: object | None = None,
    ) -> list[Segment]:
        if self.core is not None:
            return _core.words_from(
                self.core, self._core_edges(keys), start, cap, self._core_params(), *self._core_extra(extra), Segment
            )
        d = self.dict
        extra_words = getattr(extra, "words", None) or {}
        extra_prefixes = getattr(extra, "prefixes", None) or set()
        penalty = self.config.toneless_penalty
        drop_extra = self.config.typo_untoned_drop
        typo_on = self.config.typo
        max_err = self.config.typo_max_per_word
        tone_cost = self.typos.config.tone
        tone_on = "tone" not in self.typos.config.off
        scale = self.typo_scale
        knows = getattr(extra, "knows", None)
        visible = getattr(extra, "visible", None)  # 因專案才加的詞只在那個專案的視窗裡有效（UserModel.visible）
        best: dict[tuple[int, str], Segment] = {}
        # DFS：(位置, 已收集的音節, 已校正的音節數)
        stack: list[tuple[int, tuple[SyllableEdge, ...], int]] = [(start, (), 0)]
        while stack:
            pos, path, errs = stack.pop()
            if pos >= len(keys):
                continue
            for edge in syl[pos]:
                e_errs = errs + (edge[4] is not None)
                if e_errs > max_err:
                    continue
                new_path = path + (edge,)
                bases = tuple(e[1] for e in new_path)
                if bases not in d.prefixes and bases not in extra_prefixes:
                    continue
                entries = d.by_bases.get(bases, [])  # 依成本由低到高
                user_entries = extra_words.get(bases, ()) if extra_words else ()
                if user_entries and visible is not None:
                    user_entries = [e for e in user_entries if visible(e.word)]
                if user_entries:
                    entries = [*user_entries, *entries]  # 使用者詞一律保留，放前面
                # 打出來是合法音節卻當成打錯（模糊音、隔壁鍵）：只在 2 字以上的詞裡才可信
                if entries and len(new_path) == 1 and edge[4] is not None and edge[5]:
                    entries = []
                if entries:
                    tones_in = [e[2] for e in new_path]
                    toneless = sum(t is None for t in tones_in)
                    ecost = sum(
                        (e[3] + (self.config.typo_valid_extra if e[5] else 0.0)) * scale
                        + (drop_extra if e[2] is None and e[4][0] in ("over", "ins") else 0.0)
                        if e[4] is not None else e[3]
                        for e in new_path
                    )
                    descs = tuple(e[4] for e in new_path if e[4] is not None)
                    end = edge[0]
                    reading = tuple(format_syllable(e[1], e[2]) for e in new_path)
                    # 有上限時：詞已依成本排序，照打的與聲調打錯的各取前 cap 個（加使用者學過的）就夠了；
                    # 同一條路徑的固定成本都一樣，所以這就是這條路徑的前 cap 名
                    n_exact = n_wrong = 0
                    # 聲調打錯的校正：只在 2 字以上的詞、且還有校正額度時允許
                    wrong_ok = typo_on and tone_on and len(new_path) >= 2 and e_errs < max_err
                    # 單字只允許「輕聲 ↔ 其他聲調」（的ˊ → 的˙、得˙ → 得ˊ）：虛詞最常這樣打錯，交給上下文決定
                    neutral_ok = (typo_on and tone_on and len(new_path) == 1 and e_errs < max_err
                                  and self.config.neutral_tone_single)
                    n_user = len(user_entries)
                    for idx, entry in enumerate(entries):
                        if cap is not None and idx >= n_user and n_exact >= cap and (n_wrong >= cap or not (wrong_ok or neutral_ok)):
                            if knows is None:
                                break
                            if not knows(entry.word):
                                continue
                        wrong = [
                            (et, t) for t, et in zip(tones_in, entry.tones) if t is not None and et and t != et
                        ]
                        typo = descs
                        extra_cost = 0.0
                        if wrong:
                            neutral = neutral_ok and all(5 in pair for pair in wrong)
                            if not (wrong_ok or neutral) or e_errs + len(wrong) > max_err:
                                continue
                            typo = descs + tuple(("tone", str(a), str(b)) for a, b in wrong)
                            if all(5 in pair for pair in wrong) and self.config.neutral_tone_single:
                                # 輕聲打錯（我的ˊ、跑得˙）：常見又難察覺，比一般聲調錯便宜
                                extra_cost = self.config.neutral_tone_cost * len(wrong)
                            else:
                                extra_cost = (tone_cost + self.config.typo_valid_extra) * len(wrong)
                            extra_cost *= scale
                            n_wrong += 1
                        else:
                            n_exact += 1
                        cost = d.cost(entry.freq) + penalty * toneless + ecost + extra_cost
                        key = (end, entry.word)
                        old = best.get(key)
                        if old is None or cost < old.cost:
                            best[key] = Segment(start, end, entry.word, "zh", reading, cost, typo, ecost + extra_cost)
                if len(new_path) < max(d.max_word_len, 12):
                    stack.append((edge[0], new_path, e_errs))
        # 同一段 (start, end) 的同音詞只留最好的幾個；其餘只會出現在很後面的候選
        by_end: dict[int, list[Segment]] = defaultdict(list)
        for seg in best.values():
            by_end[seg.end].append(seg)
        out: list[Segment] = []
        for segs in by_end.values():
            segs.sort(key=lambda s: s.cost)
            out.extend(_cap(segs, cap, extra))
        return out

    def _en_cost(self, word: str) -> float:
        cfg = self.config
        known = self.english.cost(word)
        if any(c.isupper() for c in word):
            # 大寫字母不是注音鍵，沒有中文能跟它競爭；只需比 raw 便宜
            return cfg.en_upper_base if known is None else min(known, cfg.en_upper_base)
        if word in self.project_words:  # 專案用到的：詞表裡很罕見（dll）也當常見
            return min(known if known is not None else 99.0, cfg.en_project_cost)
        if known is not None:
            return known
        oov = cfg.en_oov_base + cfg.en_oov_per_char * len(word)
        # 詞頻表沒有、但是真的英文字：字典裡有（tokenizer），或兩個常見字黏成的（overfit = over + fit）
        if self.speller.has_dict and word in self.speller.words:
            return min(oov, cfg.en_dict_cost)
        if len(word) >= 5:
            best = None
            for i in range(2, len(word) - 1):
                a, b = self.english.cost(word[:i]), self.english.cost(word[i:])
                if a is not None and b is not None and min(i, len(word) - i) >= 3:
                    c = a + b + cfg.en_compound
                    best = c if best is None else min(best, c)
            if best is not None:
                return min(oov, best)
        return oov

    def abbrev_edges(self, keys: str, cap: int | None = -1, extra: object | None = None) -> list[list[Segment]]:
        return self._cached(keys, "abbrev", extra, (cap,), lambda: self._compute_abbrev_edges(keys, cap, extra))

    def _compute_abbrev_edges(
        self, keys: str, cap: int | None = -1, extra: object | None = None
    ) -> list[list[Segment]]:
        """簡拼：連續 2–6 個注音符號鍵，每鍵當成一個音節的開頭，查詞。cap 同 word_edges。"""
        from .dictionary import MAX_ABBREV_LEN

        out: list[list[Segment]] = [[] for _ in range(len(keys))]
        if not self.config.abbrev:
            return out
        d = self.dict
        if cap == -1:
            cap = self.config.max_words_per_span
        penalty = self.config.abbrev_penalty
        n = len(keys)
        for i in range(n):
            symbols = []
            for j in range(i, min(n, i + MAX_ABBREV_LEN)):
                sym = KEY_TO_SYMBOL.get(keys[j])
                if sym is None:
                    break
                symbols.append(sym)
                if len(symbols) < 2:
                    continue
                segs = [
                    Segment(i, j + 1, word, "abbrev", bases, d.cost(freq) + penalty * len(bases))
                    for word, bases, freq in d.by_initials.get(tuple(symbols), ())
                ]
                out[i].extend(_cap(segs, cap, extra))
        return out

    def english_edges(self, keys: str) -> list[list[Segment]]:
        return self._cached(keys, "en", None, (), lambda: self._compute_english_edges(keys))

    def _compute_english_edges(self, keys: str) -> list[list[Segment]]:
        """英文邊：一段連續字母（左邊不是字母）的整段，以及可以接中文的前半段。

        英文後面直接接中文不打空白時（YT上 = YTg;4），字母會連在一起；允許在段內切開：
        - 大寫轉小寫、前半段全大寫（YT｜g）：幾乎確定，懲罰很小
        - 前半段是已知英文詞（YouTube｜g）：中等懲罰
        - 前半段含大寫但不在詞表（Gsync｜u）：較大懲罰
        全小寫且不在詞表的前半段不切（會和省略聲調的中文混淆）。後半段能不能轉成中文由 lattice 決定。
        """
        cfg = self.config
        out: list[list[Segment]] = [[] for _ in range(len(keys))]
        n = len(keys)
        i = 0
        while i < n:
            if not _is_letter(keys[i]):
                i += 1
                continue
            j = i
            while j < n and _is_letter(keys[j]):
                j += 1
            word = keys[i:j]
            out[i].append(Segment(i, j, word, "en", (), self._en_cost(word) + cfg.en_penalty))
            for k in range(i + 1, j):
                prefix = keys[i:k]
                if keys[k - 1].isupper() and keys[k].islower() and prefix.isupper():
                    split = cfg.en_split_case
                elif prefix in self.english:
                    split = cfg.en_split_known
                elif any(c.isupper() for c in prefix):
                    split = cfg.en_split_upper_oov
                else:
                    continue
                out[i].append(Segment(i, k, prefix, "en", (), self._en_cost(prefix) + cfg.en_penalty + split))
            # 連字號複合詞（Software-defined、top-down）：- 是 ㄦ 的鍵，但夾在兩段字母中間時多半是英文
            cost = self._en_cost(word)
            end = j
            while end + 1 < n and keys[end] == "-" and _is_letter(keys[end + 1]):
                k = end + 1
                while k < n and _is_letter(keys[k]):
                    k += 1
                cost += self._en_cost(keys[end + 1 : k]) + cfg.en_hyphen_cost
                end = k
                out[i].append(Segment(i, end, keys[i:end], "en", (), cost + cfg.en_penalty))
            # 縮寫（don't、it's）：' 在中文裡是「、」，夾在英文字和縮寫後半中間時是撇號
            if cfg.smart_punct and j + 1 < n and keys[j] == "'" and _is_letter(keys[j + 1]):
                k = j + 1
                while k < n and _is_letter(keys[k]):
                    k += 1
                tail = keys[j + 1 : k]
                if tail.lower() in CONTRACTIONS:
                    c = self._en_cost(word) + cfg.en_apostrophe_cost
                    out[i].append(Segment(i, k, keys[i:k], "en", (), c + cfg.en_penalty))
            i = j
        # 程式碼片段後面直接黏著英文字母（origin/mainTZ）：片段結尾也是一個英文詞的起點
        seen: set[int] = set()
        for edges in self.code_edges(keys):
            for seg in edges:
                e = seg.end
                if e in seen or e >= n or not _is_letter(keys[e]) or not _is_letter(keys[e - 1]):
                    continue
                seen.add(e)
                j = e
                while j < n and _is_letter(keys[j]):
                    j += 1
                word = keys[e:j]
                out[e].append(Segment(e, j, word, "en", (), self._en_cost(word) + cfg.en_penalty))
        return out

    def code_edges(self, keys: str) -> list[list[Segment]]:
        return self._cached(keys, "code", None, (), lambda: self._compute_code_edges(keys))

    def _compute_code_edges(self, keys: str) -> list[list[Segment]]:
        """程式碼片段邊：證據很強的路徑、網址、識別字等（code.code_spans），原樣輸出。"""
        out: list[list[Segment]] = [[] for _ in range(len(keys))]
        if not self.config.code:
            return out
        for i in range(len(keys)):
            for end, cost, glued, tail in code_spans(keys, i, self.english.__contains__):
                cost += self.config.code_split if glued else 0.0
                if tail and (len(tail) < 3 or tail not in self.english):  # 結尾不是英文詞：可能吞了後面的注音
                    cost += self.config.code_unknown_tail
                out[i].append(Segment(i, end, keys[i:end], "code", (), cost))
        return out

    def _english_after(self, keys: str, pos: int) -> bool:
        """pos 起連續的英文字母是不是英文字（有大寫、或是認得的字，且後面不是接聲調鍵）。"""
        j = pos
        while j < len(keys) and keys[j].isascii() and keys[j].isalpha():
            j += 1
        word = keys[pos:j]
        if not word:
            return False
        if any(c.isupper() for c in word):
            return True
        if j < len(keys) and keys[j] in KEY_TO_TONE and keys[j] != " ":
            return False
        return len(word) >= 2 and self._en_cost(word) < self.config.en_oov_base

    def _english_before(self, keys: str, pos: int) -> bool:
        """pos 前面連續的英文字母是不是一個英文字。"""
        i = pos
        while i > 0 and keys[i - 1].isascii() and keys[i - 1].isalpha():
            i -= 1
        word = keys[i:pos]
        return len(word) >= 2 and self._en_cost(word.lower()) < self.config.en_oov_base

    def _extra_edges(self, keys: str, pos: int) -> list[Segment]:
        ch = keys[pos]
        if ch in FULL_PUNCT:  # 全形或半形，由前文決定（_smart_punct）
            full = Segment(pos, pos + 1, FULL_PUNCT[ch], "raw", (), self.config.literal_cost)
            if not self.config.smart_punct:
                return [full]
            return [full, Segment(pos, pos + 1, ch, "raw", (), self._half_punct_cost(keys, pos))]
        cost = self.config.literal_cost if ord(ch) > 127 else self.config.raw_cost
        extra = [Segment(pos, pos + 1, ch, "raw", (), cost)]
        if ch in ASCII_FULL and self.config.smart_punct:
            extra.append(Segment(pos, pos + 1, ASCII_FULL[ch], "raw", (), self.config.raw_cost))
        if keys[pos] == " ":
            cost = self.config.space_cost
            if (
                pos > 0 and keys[pos - 1] in KEY_TO_SYMBOL
                and not self._english_before(keys, pos) and not self._english_after(keys, pos + 1)
            ):
                # 緊接在沒打聲調的注音後面：比較可能是一聲（ㄓ␣ 是「知」）。
                # 前面是英文字（ok␣）、或後面接英文字（省略聲調時「在␣Notion」）就是分隔，照常
                cost += self.config.space_after_toneless
            extra.append(Segment(pos, pos + 1, " ", "space", (), cost))
        return extra

    def span_candidates(
        self,
        keys: str,
        start: int,
        end: int | None = None,
        scorer: Scorer | None = None,
        prev: str | None = None,
    ) -> list[Segment]:
        """選字清單：從 start 開始的候選。end 有給就只列剛好 [start, end) 的。

        排序：先依長度由長到短，同長度依（含使用者模型的）成本由低到高。
        """
        syl = self.syllable_edges(keys)
        segs = list(self._words_from(keys, syl, start, None, scorer))
        segs += [s for s in self.english_edges(keys)[start]]
        segs += self.abbrev_edges(keys, cap=None, extra=scorer)[start]
        segs += self.code_edges(keys)[start]
        segs += self._extra_edges(keys, start)
        if end is not None:
            segs = [s for s in segs if s.end == end]

        def score(s: Segment) -> float:
            return (
                s.cost + (scorer.adjust(prev, s) if scorer else 0.0) + (self.lm.adjust(prev, s) if self.lm else 0.0)
            )

        seen: set[tuple[int, str]] = set()
        out = []
        for s in sorted(segs, key=lambda s: (-s.end, score(s))):
            if (s.end, s.text) not in seen:
                seen.add((s.end, s.text))
                out.append(s)
        return out

    def true_reading(self, seg: Segment) -> tuple[str, ...]:
        """校正過的分段在詞庫裡的正確讀音（含聲調）；查不到就回傳 seg.reading。"""
        bases = tuple(r.rstrip("ˊˇˋ˙") for r in seg.reading)
        for entry in self.dict.by_bases.get(bases, []):
            if entry.word == seg.text:
                return tuple(format_syllable(b, t or None) for b, t in zip(bases, entry.tones))
        return seg.reading

    def single_typo_candidates(self, keys: str, start: int, end: int, limit: int = 2) -> list[Segment]:
        """單字的校正候選（只給選字清單，不進解碼）：打出來是合法音節卻可能打錯（ㄨˇ「五」→ ㄨㄛˇ「我」），
        或聲調打錯（解碼時單字只允許輕聲）。單字的這兩種校正太容易誤改，所以只放在選字清單讓使用者自己選。
        reading 是校正後的讀音（含正確聲調）。"""
        if not self.config.typo:
            return []
        d = self.dict
        scale = self.typo_scale
        tone_cost = (self.typos.config.tone + self.config.typo_valid_extra) * scale
        out: dict[str, Segment] = {}
        for edge in self.syllable_edges(keys)[start]:
            e_end, base, tone, ecost, desc, is_valid = edge
            if e_end != end:
                continue
            if desc is not None:
                if not is_valid:
                    continue  # 打出來不是合法音節：解碼本來就會校正
                cost0 = (ecost + self.config.typo_valid_extra) * scale
            else:
                cost0 = ecost
            for entry in d.by_bases.get((base,), [])[:12]:
                et = entry.tones[0]
                wrong_tone = tone is not None and et and tone != et
                if desc is None and not wrong_tone:
                    continue  # 照打的：一般候選已經有
                if wrong_tone and "tone" in self.typos.config.off:
                    continue
                if desc is not None and wrong_tone:
                    continue  # 一個音節只校正一種錯
                typo = (desc,) if desc is not None else (("tone", str(et), str(tone)),)
                cost = d.cost(entry.freq) + cost0 + (tone_cost if wrong_tone else 0.0)
                if tone is None:
                    cost += self.config.toneless_penalty
                old = out.get(entry.word)
                if old is None or cost < old.cost:
                    out[entry.word] = Segment(start, end, entry.word, "zh", (format_syllable(base, et or tone),),
                                              cost, typo, cost0)
        return sorted(out.values(), key=lambda s: s.cost)[:limit]

    # ---- 解碼 ----

    def _half_punct_cost(self, keys: str, pos: int) -> float:
        """[ ] ' 照原樣（半形）的成本。' 後面到下一個 ' 之間是英文字或程式碼（'foo'、'src/a.py'）時是引號，
        開頭這個 ' 前面通常是空白或中文，看不出來，所以看後面。"""
        cfg = self.config
        if keys[pos] == "'":
            q = keys.find("'", pos + 1)
            inner = keys[pos + 1 : q] if q > pos + 1 else ""
            if inner and inner.isascii() and " " not in inner and (
                any(c.isupper() or c in "_./()" for c in inner)
                or (inner.isalpha() and self._en_cost(inner) < cfg.en_oov_base)
            ):
                return cfg.literal_cost - 0.5
        return cfg.punct_half_cost

    def _smart_punct(self, keys: str, prev: Segment | None, seg: Segment, text: str) -> float:
        """聰明標點的成本調整：text 是這條路徑到目前為止的輸出，prev 是前一個分段。
        - 括號跟著還沒配對的左括號：[ 配 ]、「 配 」，配錯很貴
        - [ ] 緊接在英文／程式碼後面（arr[、list[str]）：半形；半形 [ 裡的數字照原樣（arr[0]）
        - ' 前面有還沒配對的半形引號（'foo'）：結尾引號；否則是「、」（a.py、b.py）
        - , . ; / -（也是注音鍵）緊接在英文／程式碼後面、後面是空白或結尾：半形標點（hello, world）"""
        cfg = self.config
        t = seg.text
        if t.isdigit():
            return cfg.literal_cost - cfg.raw_cost if _open_bracket(text) == "[" else 0.0
        if t in _CLOSE_OPEN:
            opener = _open_bracket(text)
            if opener is not None:
                if opener != _CLOSE_OPEN[t]:
                    return cfg.punct_pair_cost
                return -cfg.punct_half_bonus if t == "]" else 0.0
        if t == "'":
            return -cfg.punct_half_bonus if _glued_ascii(prev) and _open_quote(text) else 0.0
        if t in FULL_PUNCT:
            return -cfg.punct_half_bonus if _glued_ascii(prev) else 0.0
        if keys[seg.start] in ASCII_PUNCT and prev is not None and prev.kind in ("en", "code"):
            after = keys[seg.end] if seg.end < len(keys) else ""
            if after not in ("", " ", "\n", "\t"):
                return 0.0
            # 程式碼片段可能吞了下一個音節的聲母（main2; = main ㄉㄤ），後面接空白（一聲）也常是注音：
            # 只有在結尾、而且前面那個鍵組不成音節時才當標點。英文字（test.）不受這條限制
            if prev.kind == "code" and (after or self._ends_syllable(keys, seg.start, seg.end)):
                return 0.0
            # 全形比半形貴一點：預設半形，使用者常選全形（learning 的標點習慣）就換過來
            adj = cfg.literal_cost - cfg.raw_cost + (1.0 if t in _ASCII_FULL_TEXTS else 0.0)
            # 後面接空白也可能是一聲（. ␣ = ㄡ 歐）：折扣少一點，交給前後文
            return adj + (cfg.punct_space_cost if after else 0.0)
        return 0.0

    def _ends_syllable(self, keys: str, start: int, end: int) -> bool:
        """前面的按鍵和 keys[start:end] 能組成一個音節（main2; = main ㄉㄤ）：那就不是標點。"""
        syl = self.syllable_edges(keys)
        for p in range(max(0, start - 4), start):
            for e in syl[p]:
                if e[4] is None and e[5] and e[0] in (end, end + 1):
                    return True
        return False

    def _punct_bonus(self, prev: str | None, seg: Segment) -> float:
        finals = PUNCT_FINALS.get(seg.text)
        if finals is None or not prev or prev[-1] not in finals:
            return 0.0
        return self.config.punct_final_bonus

    def convert(
        self,
        keys: str,
        n: int = 5,
        constraints: list[Constraint] | tuple[Constraint, ...] = (),
        scorer: Scorer | None = None,
        prev: str | None = None,
        context: str | None = None,
    ) -> list[Candidate]:
        """回傳最多 n 個整句候選（依成本低到高，文字不重複）。

        constraints：已確定的分段；scorer：使用者模型等加減分；prev：組字區之前的最後一個詞（上下文）。
        context：組字區之前已送出的文字；有重排模型時用來重排前幾名候選。
        """
        if not keys:
            return [Candidate("", 0.0, [])]
        edges = self.word_edges(keys, extra=scorer)
        en_edges = self.english_edges(keys)
        ab_edges = self.abbrev_edges(keys, extra=scorer)
        code_edges = self.code_edges(keys)
        beam = max(self.config.beam, n)
        size = len(keys)

        # 約束：起點只能走指定的邊；約束內部的位置不能當節點。
        # 範圍約束（whole=False）只要求兩端是分段邊界，裡面怎麼斷由 lattice 決定
        forced: dict[int, Constraint] = {}
        blocked: set[int] = set()
        cuts: set[int] = set()
        for c in constraints:
            if not c.whole:
                cuts.update((c.start, c.end))
                continue
            forced[c.start] = c
            blocked.update(range(c.start + 1, c.end))
        constraints = [c for c in constraints if c.whole]
        uncapped: dict[int, list[Segment]] = {}
        if forced:
            syl = self.syllable_edges(keys)
            for c in forced.values():
                # 使用者指定的詞可能被同音詞上限截掉，這裡不設上限
                uncapped[c.start] = self._words_from(keys, syl, c.start, None, scorer)

        # hyps[pos]: text -> (cost, 分段 linked list)
        # 每個位置可以接的分段（blocked 的位置是 None）
        outs: list[list[Segment] | None] = [None] * size
        for pos in range(size):
            if pos in blocked:
                continue
            if pos in forced:
                c = forced[pos]
                pool = (*uncapped[pos], *en_edges[pos], *ab_edges[pos], *code_edges[pos], *self._extra_edges(keys, pos))
                out = [s for s in pool if s.end == c.end and (c.text is None or s.text == c.text)]
                if not out or (c.text is not None and all(s.kind != "zh" for s in out)):
                    # 單字的校正候選（只在選字清單出現）：選了它、或分段改成只有它的長度
                    fixes = self.single_typo_candidates(keys, c.start, c.end, limit=50)
                    out += [s for s in fixes if c.text is None or s.text == c.text][: 1 if c.text is None else None]
                if not out and c.text is not None:
                    kind = (
                        "sym" if c.text in self.symbols.all_symbols
                        else "zhuyin" if is_zhuyin_text(c.text)
                        else "en" if c.text.isascii() else "user"
                    )
                    out = [Segment(c.start, c.end, c.text, kind, (), 0.0)]
                if not out:  # 這段沒有任何詞（理論上不會）：照打的按鍵，整句至少轉得出來
                    out = [Segment(c.start, c.end, keys[c.start : c.end], "raw", (), self.config.raw_cost)]
            else:
                out = [s for s in (*edges[pos], *en_edges[pos], *ab_edges[pos], *code_edges[pos], *self._extra_edges(keys, pos))
                       if not any(c.start < s.end < c.end for c in constraints)
                       and not any(s.start < c.start < s.end for c in constraints)
                       and not any(s.start < p < s.end for p in cuts)]
            outs[pos] = out

        rr = self.reranker if context is not None else None
        k = max(n, rr.top_k) if rr is not None else n  # type: ignore[attr-defined]
        lm = self.lm
        smart = self.config.smart_punct
        if self.core is not None:
            core_lm = getattr(lm, "core", None)
            lm_args = (core_lm, lm.config.weight, lm.config.beta, lm.config.floor, lm.config.ceil) if core_lm else None
            found = _core.beam_search(
                outs, beam, k, prev, scorer.adjust if scorer is not None else None, lm_args,
                lm.adjust if lm is not None and core_lm is None else None,
                PUNCT_FINALS, self.config.punct_final_bonus, _SMART_TEXTS,
                (lambda head, seg, text: self._smart_punct(keys, head, seg, text)) if smart else None,
            )
            results = [Candidate(text, cost, segs) for text, cost, segs in found]
            if rr is not None:
                results = rr.rerank(context, results)[:n]  # type: ignore[attr-defined]
            return results

        hyps: list[dict[str, tuple[float, tuple | None]]] = [{} for _ in range(size + 1)]
        hyps[0][""] = (0.0, None)
        adjust_memo: dict[tuple, float] = {}
        for pos in range(size):
            out = outs[pos]
            if not hyps[pos] or out is None:
                continue
            current = sorted(hyps[pos].items(), key=lambda kv: kv[1][0])[:beam]
            for seg in out:
                target = hyps[seg.end]
                for text, (cost, chain) in current:
                    new_cost = cost + seg.cost
                    if scorer is not None or lm is not None or seg.text in PUNCT_FINALS:
                        p = chain[0].text if chain else prev
                        ak = (p, seg.text, seg.kind, seg.typo)
                        adj = adjust_memo.get(ak)
                        if adj is None:
                            adj = (scorer.adjust(p, seg) if scorer is not None else 0.0) + (
                                lm.adjust(p, seg) if lm is not None else 0.0
                            ) - self._punct_bonus(p, seg)
                            adjust_memo[ak] = adj
                        new_cost += adj
                    if smart and seg.kind == "raw" and seg.text in _SMART_TEXTS:
                        new_cost += self._smart_punct(keys, chain[0] if chain else None, seg, text)
                    new_text = text + seg.text
                    old = target.get(new_text)
                    if old is None or new_cost < old[0]:
                        target[new_text] = (new_cost, (seg, chain))

        final = sorted(hyps[size].items(), key=lambda kv: kv[1][0])[:k]
        results = []
        for text, (cost, chain) in final:
            segs: list[Segment] = []
            while chain is not None:
                segs.append(chain[0])
                chain = chain[1]
            segs.reverse()
            results.append(Candidate(text, cost, segs))
        if rr is not None:
            results = rr.rerank(context, results)[:n]  # type: ignore[attr-defined]
        return results


def _cap(segs: list[Segment], cap: int | None, extra: object | None) -> list[Segment]:
    """同一段只留成本最低的 cap 個（segs 已依成本排序）；使用者學過的詞一律保留，
    否則排名靠後的學過的詞永遠進不了解碼，學了也沒用。"""
    if cap is None or len(segs) <= cap:
        return segs
    knows = getattr(extra, "knows", None)
    if knows is None:
        return segs[:cap]
    return segs[:cap] + [s for s in segs[cap:] if knows(s.text)]


def _is_letter(ch: str) -> bool:
    return ch.isascii() and ch.isalpha()


_ASCII_FULL_TEXTS = frozenset(ASCII_FULL.values())
_SMART_TEXTS = (
    frozenset(FULL_PUNCT) | frozenset(_CLOSE_OPEN) | ASCII_PUNCT | _ASCII_FULL_TEXTS | frozenset("0123456789")
)


def _open_quote(text: str) -> bool:
    """text 裡有還沒配對的半形單引號（不算縮寫裡的撇號：前後都是英數字）。"""
    open_ = False
    for i, ch in enumerate(text):
        if ch == "'":
            before = text[i - 1] if i > 0 else ""
            after = text[i + 1] if i + 1 < len(text) else ""
            if not (before.isascii() and before.isalnum() and after.isascii() and after.isalpha()):
                open_ = not open_
    return open_


def _open_bracket(text: str) -> str | None:
    """text 裡最後一個還沒配對的左括號（[ 或 「）。"""
    stack: list[str] = []
    for ch in text:
        if ch in "[「":
            stack.append(ch)
        elif ch in "]」" and stack:
            stack.pop()
    return stack[-1] if stack else None


def _glued_ascii(prev: Segment | None) -> bool:
    """前一個分段緊接著英數字或程式碼常見的結尾（arr[、foo'、list[str]]）。"""
    if prev is None or prev.kind == "space" or not prev.text:
        return False
    ch = prev.text[-1]
    return ch.isascii() and (ch.isalnum() or ch in "_)]'\"")
