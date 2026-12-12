"""Typo and dropped-key correction: keyboard neighbors, fuzzy sounds, dropped keys, extra keys, swapped order, wrong tones.

There are only about 400 legal syllables, so for each one we precompute every way of typing it with one error:
    typed symbol string -> [(intended syllable, cost, error description)]
The engine looks this table up when it sees a key segment, and creates "corrected syllable" edges.

Error descriptions (also the unit used to learn the user's error habits):
- ("sub", intended symbol, typed symbol): pressed a neighboring key, or a fuzzy sound
- ("del", dropped symbol, "")
- ("ins", "", extra symbol)
- ("swap", the two intended symbols, ""): two adjacent symbols typed in the wrong order
- ("over", intended symbol, symbol typed first by mistake): a symbol from the same slot (initial / medial / final) was typed before the right one. Traditional Bopomofo would overwrite directly; here it does not overwrite ("ㄅㄆ" may also be an abbreviated input), it is treated as a typo for the engine to correct
- ("tone", intended tone, typed tone)
"""

from __future__ import annotations

import math

import random
from dataclasses import dataclass

from .bopomofo import KEY_TO_SYMBOL, SYMBOL_TO_KEY, TONE_TO_KEY

TypoDesc = tuple[str, str, str]

# The three slots of Bopomofo: typing two symbols from the same slot counts as an overwrite
SLOTS = (set("ㄅㄆㄇㄈㄉㄊㄋㄌㄍㄎㄏㄐㄑㄒㄓㄔㄕㄖㄗㄘㄙ"), set("ㄧㄨㄩ"), set("ㄚㄛㄜㄝㄞㄟㄠㄡㄢㄣㄤㄥㄦ"))


def same_slot(ch: str) -> set[str]:
    for slot in SLOTS:
        if ch in slot:
            return slot - {ch}
    return set()

def canonical_order(symbols: str) -> str | None:
    """Sort one syllable's symbols into initial, medial, final order (ㄨㄓ -> ㄓㄨ). Returns None if one slot gets two symbols or a symbol is not recognized.

    Traditional Bopomofo input places symbols by slot, so the typing order does not matter; the engine uses this so that out-of-order typing also converts (see EngineConfig.order_free).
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


# Physical positions of the Dachen keyboard (row, horizontal offset); each row's stagger approximates a standard keyboard
_ROWS = [
    ("1234567890-", 0.0),
    ("qwertyuiop", 0.5),
    ("asdfghjkl;", 0.75),
    ("zxcvbnm,./", 1.25),
]
_POS = {k: (r, i + off) for r, (keys, off) in enumerate(_ROWS) for i, k in enumerate(keys)}


def key_neighbors(key: str) -> set[str]:
    """Keys physically adjacent on the keyboard (left and right in the same row, or in the rows above and below at a horizontal distance < 1)."""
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


# Fuzzy sound pairs common in Taiwanese accents (both directions)
FUZZY_PAIRS = [("ㄣ", "ㄥ"), ("ㄓ", "ㄗ"), ("ㄔ", "ㄘ"), ("ㄕ", "ㄙ"), ("ㄈ", "ㄏ"), ("ㄌ", "ㄋ"), ("ㄢ", "ㄤ")]
FUZZY: dict[str, set[str]] = {}
# Settings page toggles for each item: error kinds (key -> name, examples)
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
    neighbor: float = 4.0  # pressed a neighboring key
    fuzzy: float = 2.5  # fuzzy sound
    delete: float = 4.5  # dropped one symbol
    insert: float = 4.5  # extra symbol
    swap: float = 4.0  # adjacent symbols swapped
    tone: float = 3.0  # wrong tone
    overwrite: float = 2.0  # same slot typed wrong before right (overwrite in traditional Bopomofo)
    # The overwritten ones are ㄓㄔㄕㄖㄗㄘㄙ: each is a complete syllable on its own (吃, 是, 四 ...). With no tone typed, "ㄔㄈㄢ" is more likely 「吃飯」 than a typo
    overwrite_syllable: float = 6.0
    off: frozenset = frozenset()  # disabled error kinds (keys of TYPO_KINDS; setting typo_off)
    fuzzy_off: frozenset = frozenset()  # disabled fuzzy sounds (two symbols such as "ㄣㄥ"; setting fuzzy_off)
    max_per_typed: int = 8  # at most how many possible syllables to keep for the same typed string
    per_kind: int = 2  # additionally keep the most common few for each error kind


class TypoTable:
    def __init__(self, syllables: set[str], config: TypoConfig | None = None, popularity: dict[str, float] | None = None):
        """popularity: how common the syllable is. Among equal-cost corrections, keep common ones first: when ㄨ is typed with ㄛ dropped, keep ㄨㄛ 「我」."""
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
                # Extra key: repeat an adjacent symbol, or press the neighboring key of an adjacent symbol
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
            for i, ch in enumerate(s if "overwrite" not in off else ""):  # overwrite: a different symbol from the same slot was typed before the intended ch
                for wrong in same_slot(ch):
                    cost = cfg.overwrite_syllable if i == 0 and wrong in SELF_SYLLABLE else cfg.overwrite
                    add(s[:i] + wrong + s[i:], base, cost, ("over", ch, wrong))

        def keep(cands: dict[str, tuple[float, TypoDesc]]) -> list[tuple[str, float, TypoDesc]]:
            # By cost; at equal cost by syllable popularity, then by the syllable itself. The result is fixed (earlier, equal-cost order followed set hashing and changed on every startup)
            ranked = sorted(((b, c, d) for b, (c, d) in cands.items()), key=lambda x: (x[1], -pop.get(x[0], 0.0), x[0]))
            out = ranked[: cfg.max_per_typed]
            # Each error kind (wrong key, dropped, extra, ...) keeps its most common few separately: many wrong-key options would crowd out "dropped" (ㄨˇ with ㄛ dropped gives 「我」)
            for kind in {d[0] for _, _, d in ranked}:
                same = [x for x in ranked if x[2][0] == kind]
                same.sort(key=lambda x: (-pop.get(x[0], 0.0), x[1], x[0]))
                out += [x for x in same[: cfg.per_kind] if x not in out]
            return out

        self.table: dict[str, list[tuple[str, float, TypoDesc]]] = {typed: keep(cands) for typed, cands in table.items()}
        self.max_typed_len = max((len(t) for t in self.table), default=0)

    def corrections(self, typed: str) -> list[tuple[str, float, TypoDesc]]:
        return self.table.get(typed, [])


# ---- For evaluation: inject errors ----

SELF_SYLLABLE = set("ㄓㄔㄕㄖㄗㄘㄙ")  # initials that alone form a complete syllable
ERROR_KINDS = ("neighbor", "fuzzy", "delete", "insert", "swap", "tone", "overwrite")


def corrupt_syllable(base: str, tone: int | None, rng: random.Random, kinds=ERROR_KINDS) -> str:
    """Mistype one syllable once and return the keys typed. If that fails (e.g. a single symbol cannot be dropped), return the correct keys."""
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
    """Simulated typist: types at random with errors, plus the person's fixed error habits.

    rate: probability that each syllable is randomly mistyped.
    habits: number of personal habits. Each habit is "one symbol is always typed as another" (a fuzzy sound or a neighboring key).
    When that symbol comes up, the habit happens with probability habit_rate; the same person keeps the same habits.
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
    """Recent typo rate -> multiplier on the correction cost (the same person's accuracy varies from time to time).

    observe on each commit: number of syllables, confirmed corrections (corrected syllables in the committed sentence), and corrections that were replaced (over-corrections).
    Both use an exponentially weighted moving average (half-life about half_life syllables). At the start there is a prior: prior syllables at the usual typo rate base.
    multiplier = 1 - k * log(effective typo rate / base), clamped to [lo, hi]: many typos make correction cheap (willing to correct), accurate typing makes it expensive (fewer wrong corrections).
    effective typo rate = confirmed - replaced * over (penalty for over-correcting), at least 0.1 * base.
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
