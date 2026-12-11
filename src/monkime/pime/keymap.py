"""快捷鍵設定：每個動作對應一組按鍵組合，settings.json 的 "keys" 覆蓋預設值。

組合的寫法：修飾鍵＋鍵名，用 + 連接，例如 "Ctrl+Enter"、"Shift+Left"、"PageDown"、"Ctrl+Shift+K"。
鍵名見 KEY_NAMES；修飾鍵是 Ctrl、Shift、Alt。比對時修飾鍵要完全相同（Shift+Left 不會觸發 Left）。

情境（同一個情境裡不能兩個動作用同一組按鍵；不同情境可以）：
- compose：組字中（候選沒開）
- cand：候選視窗開著
- pick：按住選字鍵（預設 Alt）時；這時比對會忽略 Alt 本身
- global：沒在組字也有效（切換中英、撤銷學習）

兩個特別的動作：
- toggle_english 可以是「單按」修飾鍵（"Shift"、"LShift"、"RShift"、"Ctrl"），也可以是一般組合（"Ctrl+Space"）
- pick_hold 是按住選字的修飾鍵：["Alt"] 或 []（關閉）。TSF 不把 Alt 送給輸入法，後端用鍵盤攔截把它換成 F24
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
TAP_KEYS = ("Shift", "LShift", "RShift", "Ctrl")  # toggle_english 可以用的「單按」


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
    Action("commit", "compose", "送出", ("Enter",)),
    Action("commit_learn", "compose", "送出並加入成詞", ("Ctrl+Enter",)),
    Action("cancel", "compose", "取消組字", ("Esc",)),
    Action("backspace", "compose", "刪前一個詞／字", ("Backspace",),
           "句中一次刪一個詞；在最後面一次刪一個字，還沒打聲調的音節一次刪一個鍵"),
    Action("delete_forward", "compose", "刪後一個詞", ("Delete",), "游標停在詞中間時刪一個字"),
    Action("caret_left", "compose", "游標往前一個詞", ("Left",)),
    Action("caret_right", "compose", "游標往後一個詞", ("Right",)),
    Action("caret_char_left", "compose", "游標往前一個字", ("Ctrl+Left",)),
    Action("caret_char_right", "compose", "游標往後一個字", ("Ctrl+Right",)),
    Action("caret_home", "compose", "游標到開頭", ("Home",)),
    Action("caret_end", "compose", "游標到結尾", ("End",)),
    # 動作名稱沿用（已自訂的按鍵照常有效）；行為是以插入點前的字為一端選一段（Session._select_move）
    Action("shrink", "compose", "往左選", ("Shift+Left",)),
    Action("extend", "compose", "往右選", ("Shift+Right",)),
    Action("open_candidates", "compose", "打開候選", ("Down",)),
    Action("toggle_raw", "compose", "換回原本按的鍵", ("Tab",)),
    Action("cand_next", "cand", "下一個候選", ("Down",)),
    Action("cand_prev", "cand", "上一個候選", ("Up",)),
    Action("page_next", "cand", "下一頁", ("Right", "PageDown")),
    Action("page_prev", "cand", "上一頁", ("Left", "PageUp")),
    Action("cand_select", "cand", "選反白的候選", ("Enter", "Space")),
    Action("cand_forget", "cand", "忘記反白的詞", ("Ctrl+Delete",)),
    Action("cand_close", "cand", "關閉候選", ("Esc", "Backspace")),
    Action("pick_hold", "pick", "按住選字", ("Alt",), "按住時用方向鍵或選字鍵挑，放開就選定；可關閉"),
    Action("pick_next", "pick", "按住選字：下一個", ("Down", "Right")),
    Action("pick_prev", "pick", "按住選字：上一個", ("Up", "Left")),
    Action("pick_cancel", "pick", "按住選字：取消", ("Esc",)),
)
BY_ID = {a.id: a for a in ACTIONS}
CONTEXTS = {"global": "任何時候", "compose": "組字中", "cand": "候選開著", "pick": "按住選字"}


def parse(combo: str) -> tuple[frozenset[str], int] | None:
    """"Ctrl+Shift+Left" -> ({"Ctrl","Shift"}, VK_LEFT)；寫錯回傳 None。"""
    if not isinstance(combo, str) or not combo:
        return None
    parts = combo.split("+")
    if combo.endswith("+") and len(parts) >= 2:  # "Ctrl++" 不支援（用 "=" 的位置）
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
    """回傳錯誤說明（空的表示可以用）。"""
    if not isinstance(overrides, dict):
        return ["keys 要是物件"]
    errors = []
    for aid, combos in overrides.items():
        a = BY_ID.get(aid)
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
    """預設值套上覆蓋（覆蓋的是整個動作的按鍵列表）。"""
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
        # global 的按鍵在組字中也有效（撤銷學習除外：只在剛送出、沒在組字時），所以也和 compose 比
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
        """切換中英的「單按」修飾鍵（沒有就 None）。"""
        return next((c for c in self.bindings["toggle_english"] if c in TAP_KEYS), None)

    @property
    def pick_enabled(self) -> bool:
        return bool(self.bindings["pick_hold"])


def describe() -> list[dict]:
    """給設定視窗：所有動作、情境、預設按鍵。"""
    return [{"id": a.id, "context": a.context, "contextLabel": CONTEXTS[a.context], "label": a.label,
             "default": list(a.default), "note": a.note} for a in ACTIONS]
