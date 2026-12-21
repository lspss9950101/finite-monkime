"""Keyboard shortcut settings: each action maps to a key combination; the "keys" in settings.json override the defaults.

Combination syntax: modifier keys plus a key name, joined with +, e.g. "Ctrl+Enter", "Shift+Left", "PageDown", "Ctrl+Shift+K".
Key names: see KEY_NAMES; the modifier keys are Ctrl, Shift and Alt. Modifiers must match exactly when comparing (Shift+Left does not trigger Left).

Contexts (within one context, two actions cannot use the same keys; different contexts can):
- compose: composing (candidate list not open)
- cand: the candidate list is open
- pick: while the pick key (default Alt) is held; the comparison then ignores Alt itself
- global: works even when not composing (toggle Chinese/English, undo learning)

Two special actions:
- toggle_english can be a "single tap" modifier ("Shift", "LShift", "RShift", "Ctrl"), or an ordinary combination ("Ctrl+Space")
- pick_hold is the modifier held for picking: ["Alt"] or [] (off). TSF does not pass Alt to the input method, so the backend swaps it for F24 with a keyboard hook
"""

from __future__ import annotations

from dataclasses import dataclass

from .keys import (
    VK_BACK, VK_DELETE, VK_DOWN, VK_END, VK_ESCAPE, VK_HOME, VK_LEFT, VK_NEXT, VK_PRIOR, VK_RETURN, VK_RIGHT,
    VK_SPACE, VK_TAB, VK_UP, KeyEvent,
)

KEY_NAMES: dict[str, int] = {
    "Enter": VK_RETURN, "Esc": VK_ESCAPE, "Backspace": VK_BACK, "Tab": VK_TAB, "Space": VK_SPACE,
    "Delete": VK_DELETE, "Insert": 0x2D, "Home": VK_HOME, "End": VK_END, "PageUp": VK_PRIOR, "PageDown": VK_NEXT,
    "Left": VK_LEFT, "Right": VK_RIGHT, "Up": VK_UP, "Down": VK_DOWN,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0, "[": 0xDB, "\\": 0xDC, "]": 0xDD,
    "'": 0xDE,
    **{chr(c): c for c in range(0x41, 0x5B)},  # A-Z
    **{str(d): 0x30 + d for d in range(10)},
    **{f"F{i}": 0x6F + i for i in range(1, 13)},
}
VK_TO_NAME = {v: k for k, v in KEY_NAMES.items()}
MODS = ("Ctrl", "Shift", "Alt")
TAP_KEYS = ("Shift", "LShift", "RShift", "Ctrl")  # the "single tap" keys that toggle_english can use


@dataclass(frozen=True)
class Action:
    id: str
    context: str
    label: str
    default: tuple[str, ...]
    note: str = ""


ACTIONS: tuple[Action, ...] = (
    Action("toggle_english", "global", "切換中文／英數", ("Shift",), "單按修飾鍵，或一般組合"),
    Action("undo_learn", "global", "撤銷剛才送出的學習", ("Ctrl+Backspace",), "送出後馬上按才有效"),
    Action("commit", "compose", "送出", ("Enter", "Ctrl+Enter")),
    Action("cancel", "compose", "取消組字", ("Esc",), "有建議時先收起建議，再按一次才取消"),
    Action("backspace", "compose", "刪前一個詞／字", ("Backspace",),
           "句中一次刪一個詞；在最後面一次刪一個字，還沒打聲調的音節一次刪一個鍵"),
    Action("delete_forward", "compose", "刪後一個詞", ("Delete",), "游標停在詞中間時刪一個字"),
    Action("caret_left", "compose", "游標往前一個詞", ("Left",)),
    Action("caret_right", "compose", "游標往後一個詞", ("Right",)),
    Action("caret_char_left", "compose", "游標往前一個字", ("Ctrl+Left",)),
    Action("caret_char_right", "compose", "游標往後一個字", ("Ctrl+Right",)),
    Action("caret_home", "compose", "游標到開頭", ("Home",)),
    Action("caret_end", "compose", "游標到結尾", ("End",)),
    # Action names are kept (custom keys still work); the behavior is selecting a range with the character before the insertion point as one end (Session._select_move)
    Action("shrink", "compose", "往左選", ("Shift+Left",)),
    Action("extend", "compose", "往右選", ("Shift+Right",)),
    Action("open_candidates", "compose", "打開候選", ("Down",)),
    Action("toggle_raw", "compose", "換回原本按的鍵", ("Tab",)),
    Action("cand_next", "cand", "下一個候選", ("Down",)),
    Action("cand_prev", "cand", "上一個候選", ("Up",)),
    Action("cand_right", "cand", "展開成表格／往右", ("Right",), "沒展開時展開成 9 欄的表格；展開後往右"),
    Action("cand_left", "cand", "上一頁／往左", ("Left",), "沒展開時是上一頁；展開後往左，最左邊再按就收回"),
    Action("page_next", "cand", "下一頁", ("PageDown",)),
    Action("page_prev", "cand", "上一頁", ("PageUp",)),
    Action("cand_select", "cand", "選反白的候選", ("Enter", "Space")),
    Action("cand_forget", "cand", "忘記反白的詞", ("Ctrl+Delete",)),
    Action("cand_close", "cand", "關閉候選", ("Esc", "Backspace")),
    Action("pick_hold", "pick", "按住選字", ("Alt",), "按住時用方向鍵或選字鍵挑，放開就選定；可關閉"),
    Action("pick_next", "pick", "按住選字：下一個", ("Down",)),
    Action("pick_prev", "pick", "按住選字：上一個", ("Up",)),
    Action("pick_right", "pick", "按住選字：展開／往右", ("Right",), "沒展開時展開成多欄；展開後往右一欄"),
    Action("pick_left", "pick", "按住選字：往左", ("Left",), "展開後往左一欄，第一欄再按就收回"),
    Action("pick_cancel", "pick", "按住選字：取消", ("Esc",)),
)
BY_ID = {a.id: a for a in ACTIONS}
RETIRED = frozenset({"commit_learn"})  # actions that are gone (Ctrl+Enter added a word): saved overrides of them are ignored
CONTEXTS = {"global": "任何時候", "compose": "組字中", "cand": "候選開著", "pick": "按住選字"}


def parse(combo: str) -> tuple[frozenset[str], int] | None:
    """"Ctrl+Shift+Left" -> ({"Ctrl","Shift"}, VK_LEFT); returns None if the combination is malformed."""
    if not isinstance(combo, str) or not combo:
        return None
    parts = combo.split("+")
    if combo.endswith("+") and len(parts) >= 2:  # "Ctrl++" is not supported (use the "=" position)
        return None
    *mods, key = parts
    if any(m not in MODS for m in mods) or len(set(mods)) != len(mods):
        return None
    vk = KEY_NAMES.get(key) or KEY_NAMES.get(key.upper() if len(key) == 1 else key)
    if vk is None:
        return None
    return frozenset(mods), vk


def normalize(combo: str) -> str:
    p = parse(combo)
    if p is None:
        return combo
    mods, vk = p
    return "+".join([m for m in MODS if m in mods] + [VK_TO_NAME[vk]])


def validate(overrides: object) -> list[str]:
    """Return the error descriptions (empty means it can be used)."""
    if not isinstance(overrides, dict):
        return ["keys 要是物件"]
    errors = []
    for aid, combos in overrides.items():
        a = BY_ID.get(aid)
        if a is None and aid in RETIRED:
            continue
        if a is None:
            errors.append(f"沒有這個動作：{aid}")
            continue
        if not isinstance(combos, list) or not all(isinstance(c, str) for c in combos):
            errors.append(f"{a.label}：要是字串陣列")
            continue
        for c in combos:
            if aid == "pick_hold":
                if c != "Alt":
                    errors.append(f"{a.label}：目前只能是 Alt 或關閉")
            elif aid == "toggle_english" and c in TAP_KEYS:
                continue
            elif parse(c) is None:
                errors.append(f"{a.label}：看不懂「{c}」")
    if errors:
        return errors
    return conflicts(resolve(overrides))


def resolve(overrides: dict | None) -> dict[str, tuple[str, ...]]:
    """Defaults with overrides applied (an override replaces the whole key list of an action)."""
    out = {a.id: a.default for a in ACTIONS}
    for aid, combos in (overrides or {}).items():
        if aid in out and isinstance(combos, list):
            out[aid] = tuple(normalize(c) for c in combos)
    return out


def conflicts(bindings: dict[str, tuple[str, ...]]) -> list[str]:
    seen: dict[tuple[str, str], str] = {}
    out = []
    for a in ACTIONS:
        if a.id == "pick_hold":
            continue
        # global keys also work while composing (except undo-learning, which only works right after a commit and not while composing), so they are compared with compose too
        ctxs = ("global", "compose") if a.context == "global" and a.id == "toggle_english" else (a.context,)
        for c in bindings[a.id]:
            for ctx in ctxs:
                other = seen.get((ctx, c))
                if other and other != a.id:
                    out.append(f"「{c}」同時是「{BY_ID[other].label}」和「{a.label}」")
                seen[(ctx, c)] = a.id
    return out


class Keymap:
    def __init__(self, overrides: dict | None = None):
        self.bindings = resolve(overrides if not validate(overrides or {}) else None)
        self._index: dict[tuple[str, frozenset[str], int], str] = {}
        for a in ACTIONS:
            for c in self.bindings[a.id]:
                p = parse(c)
                if p is not None and not (a.id == "toggle_english" and c in TAP_KEYS):
                    self._index.setdefault((a.context, *p), a.id)

    def match(self, context: str, ev: KeyEvent, ignore_alt: bool = False) -> str | None:
        mods = {m for m, on in (("Ctrl", ev.ctrl), ("Shift", ev.shift), ("Alt", ev.alt)) if on}
        if ignore_alt:
            mods.discard("Alt")
        return self._index.get((context, frozenset(mods), ev.key_code))

    @property
    def english_tap(self) -> str | None:
        """The single-tap modifier key for toggling Chinese/English (None if there is none)."""
        return next((c for c in self.bindings["toggle_english"] if c in TAP_KEYS), None)

    @property
    def pick_enabled(self) -> bool:
        return bool(self.bindings["pick_hold"])


def describe() -> list[dict]:
    """For the settings window: all actions, contexts and default keys."""
    return [{"id": a.id, "context": a.context, "contextLabel": CONTEXTS[a.context], "label": a.label,
             "default": list(a.default), "note": a.note} for a in ACTIONS]
