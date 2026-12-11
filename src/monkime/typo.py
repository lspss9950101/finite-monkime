"""打錯／漏打校正：鍵盤相鄰、模糊音、漏打、多打、順序顛倒、聲調打錯。

合法音節只有約 400 個，所以預先算好「每個音節差一個錯誤的所有打法」：
    打出來的符號串 -> [(想打的音節, 成本, 錯誤描述)]
引擎遇到按鍵片段時查這張表，產生「校正音節」邊。

錯誤描述（也是學習使用者錯誤習慣的單位）：
- ("sub", 想打的符號, 打成的符號)：按到隔壁鍵或模糊音
- ("del", 漏掉的符號, "")
- ("ins", "", 多打的符號)
- ("swap", 想打的兩個符號, "")：相鄰兩個符號順序顛倒
- ("over", 想打的符號, 先打錯的符號)：同一格（聲母／介音／韻母）先打錯再打對。傳統注音會直接覆蓋，
  這裡不覆蓋（「ㄅㄆ」也可能是簡拼），當成打錯讓引擎校正
- ("tone", 想打的聲調, 打成的聲調)
"""

from __future__ import annotations

import math

import random
from dataclasses import dataclass

from .bopomofo import KEY_TO_SYMBOL, SYMBOL_TO_KEY, TONE_TO_KEY

TypoDesc = tuple[str, str, str]

# 注音的三格：同一格連打兩個符號就是「覆蓋」
SLOTS = (set("ㄅㄆㄇㄈㄉㄊㄋㄌㄍㄎㄏㄐㄑㄒㄓㄔㄕㄖㄗㄘㄙ"), set("ㄧㄨㄩ"), set("ㄚㄛㄜㄝㄞㄟㄠㄡㄢㄣㄤㄥㄦ"))


def same_slot(ch: str) -> set[str]:
    for slot in SLOTS:
        if ch in slot:
            return slot - {ch}
    return set()

def canonical_order(symbols: str) -> str | None:
    """把一個音節的符號照「聲母、介音、韻母」排好（ㄨㄓ -> ㄓㄨ）；同一格有兩個、或有不認得的符號就 None。

    一般注音輸入法照格子放符號，打的順序不重要；引擎用這個讓亂序的打法也能轉（見 EngineConfig.order_free）。
    """
    slots: list[str | None] = [None, None, None]
    for ch in symbols:
        for i, slot in enumerate(SLOTS):
            if ch in slot:
                if slots[i] is not None:
                    return None
                slots[i] = ch
                break
        else:
            return None
    return "".join(c for c in slots if c)


# 大千鍵盤的實體位置（列, 水平位置）；各列的錯位近似一般鍵盤
_ROWS = [
    ("1234567890-", 0.0),
    ("qwertyuiop", 0.5),
    ("asdfghjkl;", 0.75),
    ("zxcvbnm,./", 1.25),
]
_POS = {k: (r, i + off) for r, (keys, off) in enumerate(_ROWS) for i, k in enumerate(keys)}


def key_neighbors(key: str) -> set[str]:
    """實體鍵盤上相鄰的鍵（同列左右、上下列水平距離 < 1）。"""
    if key not in _POS:
        return set()
    r, x = _POS[key]
    out = set()
    for k, (r2, x2) in _POS.items():
        if k == key:
            continue
        if (r2 == r and abs(x2 - x) == 1) or (abs(r2 - r) == 1 and abs(x2 - x) < 1):
            out.add(k)
    return out


def symbol_neighbors(sym: str) -> set[str]:
    return {KEY_TO_SYMBOL[k] for k in key_neighbors(SYMBOL_TO_KEY[sym]) if k in KEY_TO_SYMBOL}


# 台灣口音常見的模糊音（雙向）
FUZZY_PAIRS = [("ㄣ", "ㄥ"), ("ㄓ", "ㄗ"), ("ㄔ", "ㄘ"), ("ㄕ", "ㄙ"), ("ㄈ", "ㄏ"), ("ㄌ", "ㄋ"), ("ㄢ", "ㄤ")]
FUZZY: dict[str, set[str]] = {}
# 設定頁的細項開關：錯法（鍵 → 名稱、例子）
TYPO_KINDS = {
    "neighbor": ("按到隔壁鍵", "ㄨ 按成旁邊的 ㄧ"),
    "delete": ("漏打一個注音", "ㄨㄛˇ 打成 ㄨˇ"),
    "insert": ("多打一個注音", "ㄇㄣ 打成 ㄇㄤㄣ"),
    "swap": ("順序顛倒", "ㄨㄛ 打成 ㄛㄨ"),
    "overwrite": ("同一格先打錯再打對", "ㄅ 前面多了 ㄆ"),
    "tone": ("聲調打錯", "ㄨㄛˋ 打成 ㄨㄛˇ"),
    "fuzzy": ("模糊音", "依下面的組合"),
}
for a, b in FUZZY_PAIRS:
    FUZZY.setdefault(a, set()).add(b)
    FUZZY.setdefault(b, set()).add(a)

TONE_KEYS = {1: " ", 2: "6", 3: "3", 4: "4", 5: "7"}


@dataclass(slots=True)
class TypoConfig:
    neighbor: float = 4.0  # 按到隔壁鍵
    fuzzy: float = 2.5  # 模糊音
    delete: float = 4.5  # 漏打一個符號
    insert: float = 4.5  # 多打一個符號
    swap: float = 4.0  # 相鄰順序顛倒
    tone: float = 3.0  # 聲調打錯
    overwrite: float = 2.0  # 同一格先打錯再打對（傳統注音的覆蓋）
    # 被蓋掉的是 ㄓㄔㄕㄖㄗㄘㄙ：它們自己就是一個字（吃、是、四…），沒打聲調時「ㄔㄈㄢ」多半是「吃飯」不是打錯
    overwrite_syllable: float = 6.0
    off: frozenset = frozenset()  # 關掉的錯法（TYPO_KINDS 的鍵；設定 typo_off）
    fuzzy_off: frozenset = frozenset()  # 關掉的模糊音（"ㄣㄥ" 這樣的兩個符號；設定 fuzzy_off）
    max_per_typed: int = 8  # 同一種錯誤打法最多保留幾個可能的音節
    per_kind: int = 2  # 另外每種錯法再保留最常見的幾個


class TypoTable:
    def __init__(self, syllables: set[str], config: TypoConfig | None = None, popularity: dict[str, float] | None = None):
        """popularity：音節多常見（同成本的校正先留常見的：ㄨ 少打 ㄛ 時要留 ㄨㄛ「我」）。"""
        self.config = cfg = config or TypoConfig()
        pop = popularity or {}
        table: dict[str, dict[str, tuple[float, TypoDesc]]] = {}

        off = cfg.off
        fuzzy = {} if "fuzzy" in off else {
            ch: {o for o in others if ch + o not in cfg.fuzzy_off and o + ch not in cfg.fuzzy_off}
            for ch, others in FUZZY.items()
        }

        def add(typed: str, base: str, cost: float, desc: TypoDesc) -> None:
            if typed == base or not typed or len(typed) > 5:
                return
            cur = table.setdefault(typed, {})
            if base not in cur or cost < cur[base][0]:
                cur[base] = (cost, desc)

        for base in syllables:
            s = base
            for i, ch in enumerate(s):
                if "neighbor" not in off:
                    for nb in symbol_neighbors(ch):
                        add(s[:i] + nb + s[i + 1 :], base, cfg.neighbor, ("sub", ch, nb))
                for fz in fuzzy.get(ch, ()):
                    add(s[:i] + fz + s[i + 1 :], base, cfg.fuzzy, ("sub", ch, fz))
                if len(s) >= 2 and "delete" not in off:
                    add(s[:i] + s[i + 1 :], base, cfg.delete, ("del", ch, ""))
            for i in range(len(s) + 1 if "insert" not in off else 0):
                # 多打：重複相鄰的符號，或按到相鄰符號的隔壁鍵
                around = {s[i - 1]} if i > 0 else set()
                if i < len(s):
                    around.add(s[i])
                extra = set(around)
                for ch in around:
                    extra |= symbol_neighbors(ch)
                for ch in extra:
                    add(s[:i] + ch + s[i:], base, cfg.insert, ("ins", "", ch))
            for i in range(len(s) - 1 if "swap" not in off else 0):
                add(s[:i] + s[i + 1] + s[i] + s[i + 2 :], base, cfg.swap, ("swap", s[i : i + 2], ""))
            for i, ch in enumerate(s if "overwrite" not in off else ""):  # 覆蓋：想打 ch 之前先打了同一格的別的符號
                for wrong in same_slot(ch):
                    cost = cfg.overwrite_syllable if i == 0 and wrong in SELF_SYLLABLE else cfg.overwrite
                    add(s[:i] + wrong + s[i:], base, cost, ("over", ch, wrong))

        def keep(cands: dict[str, tuple[float, TypoDesc]]) -> list[tuple[str, float, TypoDesc]]:
            # 依成本，同成本依音節多常見，再依音節本身：結果固定（以前同成本的順序看 set 的雜湊，每次啟動都不同）
            ranked = sorted(((b, c, d) for b, (c, d) in cands.items()), key=lambda x: (x[1], -pop.get(x[0], 0.0), x[0]))
            out = ranked[: cfg.max_per_typed]
            # 每種錯法（按錯、少打、多打…）另外保留最常見的幾個：按錯的選項多，會把「少打」擠掉（ㄨˇ 少打 ㄛ 的「我」）
            for kind in {d[0] for _, _, d in ranked}:
                same = [x for x in ranked if x[2][0] == kind]
                same.sort(key=lambda x: (-pop.get(x[0], 0.0), x[1], x[0]))
                out += [x for x in same[: cfg.per_kind] if x not in out]
            return out

        self.table: dict[str, list[tuple[str, float, TypoDesc]]] = {typed: keep(cands) for typed, cands in table.items()}
        self.max_typed_len = max((len(t) for t in self.table), default=0)

    def corrections(self, typed: str) -> list[tuple[str, float, TypoDesc]]:
        return self.table.get(typed, [])


# ---- 評測用：注入錯誤 ----

SELF_SYLLABLE = set("ㄓㄔㄕㄖㄗㄘㄙ")  # 單獨就是完整音節的聲母
ERROR_KINDS = ("neighbor", "fuzzy", "delete", "insert", "swap", "tone", "overwrite")


def corrupt_syllable(base: str, tone: int | None, rng: random.Random, kinds=ERROR_KINDS) -> str:
    """把一個音節打錯一次，回傳打出來的按鍵。失敗（例如單一符號不能漏打）時照正確打法。"""
    s = list(base)
    kind = rng.choice(kinds)
    if kind == "neighbor":
        i = rng.randrange(len(s))
        nbs = sorted(symbol_neighbors(s[i]))
        if nbs:
            s[i] = rng.choice(nbs)
    elif kind == "fuzzy":
        idx = [i for i, ch in enumerate(s) if ch in FUZZY]
        if idx:
            i = rng.choice(idx)
            s[i] = rng.choice(sorted(FUZZY[s[i]]))
    elif kind == "delete" and len(s) >= 2:
        del s[rng.randrange(len(s))]
    elif kind == "insert":
        i = rng.randrange(len(s) + 1)
        near = s[max(i - 1, 0)]
        s.insert(i, rng.choice(sorted(symbol_neighbors(near) | {near})))
    elif kind == "swap" and len(s) >= 2:
        i = rng.randrange(len(s) - 1)
        s[i], s[i + 1] = s[i + 1], s[i]
    elif kind == "overwrite":
        i = rng.randrange(len(s))
        others = sorted(same_slot(s[i]))
        if others:
            s.insert(i, rng.choice(others))
    elif kind == "tone" and tone is not None:
        tone = rng.choice([t for t in TONE_KEYS if t != tone])
    keys = "".join(SYMBOL_TO_KEY[ch] for ch in s)
    if tone is not None:
        keys += TONE_TO_KEY[tone]
    return keys


class Typist:
    """模擬打字的人：隨機打錯，加上個人固定的錯誤習慣。

    rate：每個音節隨機打錯的機率。
    habits：個人習慣數量。每個習慣是「某個符號固定打成另一個」（模糊音或隔壁鍵），
    遇到該符號時以 habit_rate 的機率發生；同一個人一直都是同樣的習慣。
    """

    def __init__(self, rate: float, habits: int = 0, habit_rate: float = 0.6, seed: object = 0):
        self.rng = random.Random(str(seed))
        self.rate = rate
        self.habit_rate = habit_rate
        pool = sorted({(a, b) for a, bs in FUZZY.items() for b in bs})
        pool += sorted({(a, b) for a in SYMBOL_TO_KEY for b in symbol_neighbors(a) if a in "ㄧㄨㄣㄥㄢㄤㄓㄗㄕㄙ"})
        self.habits: dict[str, str] = {}
        while len(self.habits) < habits and pool:
            a, b = self.rng.choice(pool)
            if a not in self.habits:
                self.habits[a] = b

    def __call__(self, base: str, tone: int | None) -> str | None:
        hit = [i for i, ch in enumerate(base) if ch in self.habits]
        if hit and self.rng.random() < self.habit_rate:
            i = self.rng.choice(hit)
            s = base[:i] + self.habits[base[i]] + base[i + 1 :]
            keys = "".join(SYMBOL_TO_KEY[ch] for ch in s)
            return keys + TONE_TO_KEY[tone] if tone is not None else keys
        if self.rate and self.rng.random() < self.rate:
            return corrupt_syllable(base, tone, self.rng)
        return None


class TypoRate:
    """最近的打錯率 → 校正成本的倍數（同一個人不同時候打字的準確度不一樣）。

    每次送出時 observe：音節數、確認過的校正（送出的句子裡經過校正的音節）、被換掉的校正（改過頭）。
    兩者都用指數加權平均（半衰期約 half_life 個音節），一開始有 prior 個音節的「平常打錯率」base。
    倍數 = 1 − k·log(有效打錯率 / base)，夾在 [lo, hi]：打錯多就便宜（敢改），打得準就貴（少誤改）。
    有效打錯率 = 確認的 − 被換掉的 × over（改過頭的懲罰），最少 0.1·base。
    """

    def __init__(self, base: float = 0.03, half_life: float = 150.0, prior: float = 100.0, k: float = 0.15,
                 lo: float = 0.75, hi: float = 1.3, over: float = 2.0):
        self.base, self.k, self.lo, self.hi, self.over = base, k, lo, hi, over
        self.decay = 0.5 ** (1.0 / half_life)
        self.syl = prior
        self.typos = prior * base
        self.reverted = 0.0
        self.scale = 1.0

    def observe(self, syllables: int, typos: int, reverted: int = 0) -> None:
        if syllables <= 0 and not reverted:
            return
        f = self.decay ** max(syllables, 1)
        self.syl = self.syl * f + syllables
        self.typos = self.typos * f + typos
        self.reverted = self.reverted * f + reverted
        rate = max(0.1 * self.base, (self.typos - self.over * self.reverted) / max(self.syl, 1.0))
        self.scale = min(self.hi, max(self.lo, 1.0 - self.k * math.log(rate / self.base)))

    @property
    def rate(self) -> float:
        return self.typos / max(self.syl, 1.0)
