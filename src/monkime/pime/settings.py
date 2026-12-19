"""User settings: %APPDATA%\\finite-monkime\\settings.json (default values are written on first run).

Applied automatically after saving (the backend checks the file at most every 2 seconds). Unrecognized or malformed values are skipped and written to the log.

| key | default | description |
|---|---|---|
| font | "Microsoft JhengHei UI" | candidate window font |
| font_size | 12 | font size (points; scales with screen scaling) |
| accent_color | "#279165" | theme color: the thin highlight bar, and the background of the range being picked |
| theme | "system" | light/dark for the candidate window: "system" follows the system, "light" light, "dark" dark. The composition area is drawn by the program and always follows the program's light/dark setting |
| show_reading | true | when no candidates are open, show the Bopomofo / English actually typed |
| ctrl_punct | true | Ctrl+key enters punctuation |
| symbols | true | list symbols and emoji whose names match in the candidate list (at most two on the first page, at the end) |
| symbol_off | [] | symbol categories turned off (arrows, math, emoji_people…; see symbols.CATEGORIES) |
| spell_candidates | true | Bopomofo mode: when an English segment is misspelled, put the correction in the candidate list (teh → the) |
| typing_log | true | typing log: statistics on how often the first candidate is committed directly, number of corrections, and problems worth analyzing (delete and retype, wrong segmentation…); stored only on this computer, can be cleared in the settings under "typing status" |
| ask_rating | true | when a serious problem happens (delete and retype, wrong segmentation…), ask next to the cursor "Does it matter much?" F1 = very laggy, F2 = fine, F3 = do not ask about this kind again; disappears if another key is pressed or no answer in 10 seconds. Asks often at first, and less and less after answers or ignores; only asks about problems where the feeling is still unclear |
| typo_off | [] | typo corrections turned off: neighbor (adjacent key), delete (missed key), insert (extra key), swap (transposed), overwrite (wrong then right), tone, fuzzy (fuzzy sounds) |
| fuzzy_off | [] | fuzzy-sound pairs turned off: "ㄣㄥ", "ㄓㄗ", "ㄔㄘ", "ㄕㄙ", "ㄈㄏ", "ㄌㄋ", "ㄢㄤ" |
| setup_done | false | whether the settings window's "quick setup" was done (or skipped); when false, the first time the settings window opens it starts with the Q&A |
| zh_en_space | "auto" | spaces between Chinese and English: "auto" follows your habit (learned from where a space is optional; with a clear habit one is added where you typed none, also next to the text already in the document), "keep" outputs them as you type, "always" adds one at every boundary, "never" leaves them out |
| typo_mark | "shade" | how corrected candidates are marked in the candidate list: "shade" a faint background (finite-monkime DLL), "shade_plus" that and ⁺ after them, "plus" only ⁺ (also with the official DLL), "reading" their reading (我（ㄨㄛˇ）), "none" not marked |
| check_updates | true | look for a new release on GitHub once a day; a newer installer is downloaded in the background and checked (SHA-256), and the language bar menu and the settings window ("關於") offer to install it. Only the release list is requested; nothing about you is sent |
| update_channel | "auto" | which releases count: "auto" includes pre-releases when this version is one, "stable" releases only, "prerelease" both |
| default_mode | "zh" | programs with no remembered mode start in Chinese ("zh") or English ("en") |
| complete_en | true | English mode, and English / file names / function names being typed while composing in Chinese mode: when the word being typed is very likely a longer word (the English word list, project words and your English words first; learned from what you type), a hint appears next to the cursor and Tab completes it (needs the finite-monkime DLL) |
| hint_keys | 2 | how much a wrong completion or spelling hint bothers you, in keys typed: a hint is shown when the keys it saves on average (how likely it is right, from how your hints have turned out, times how often you take a right one) outweigh this times how likely it is wrong. Higher: fewer and surer hints; lower: more |
| complete_zh | true | the word being typed, by the syllables typed (迫不及 → 迫不及待), from the dictionary and your own words: faint text after the cursor (or a small window when Tab would change what is shown), Tab completes it (needs the finite-monkime DLL) |
| online_weights | false | adjust a few conversion weights to how you type, from each sentence you send (how much a missing tone costs, how much typo correction to trust, how much the language models count); only offsets from the defaults are kept, in the user model, and Ctrl+Backspace takes the last step back. Replaces the in-memory typo-rate adjustment |
| learn_history | false | learning history: each thing learned on commit (characters you picked, things you changed, typing habits, new words; whole sentences are not stored) is recorded, and the settings window can undo them one by one; kept for 30 days |
| explain_candidates | false | while picking, explain next to the candidate window why the highlighted candidate ranks here (how often you typed it, what usually follows the preceding word, typing habits) (needs the finite-monkime DLL) |
| spell_tab | true | a misspelled English word shows the correction in a small window, and Tab replaces it directly: English mode, and English segments while composing in Chinese mode. Also offers punctuation in a row read as Chinese (a..b), and symbols and emoji picked twice for a word (讚 → 👍; needs symbols) (needs the finite-monkime DLL) |
| learn_en_words | true | an English word typed 3 times is learned by itself, in Chinese and English mode (recognized while typing Chinese, offered by completion). In English mode only plain letters count, not words ended by Enter or Tab, and the counts are not written to disk |
| ask_words | true | an unseen English word, on its second commit, asks next to the cursor whether to remember it (F1 remember, F2 no thanks, F3 do not ask again); remembered words are recognized everywhere, and are also targets for spelling correction |
| sel_keys | "123456789" | pick keys |
| style | {} | appearance details (override the defaults): spacing, corner radius, highlight style, various colors. For the full list of keys and their current values, see
|  |  | settings.reference.json in the same folder (rewritten on each start); example: {"radius": 6, "light": {"compBg": "#e0f0e8"}} |
| keys | {} | keyboard shortcuts (override the defaults): {"action": ["key combination", ...]}; for actions and syntax see keymap.py; example: {"toggle_raw": ["Ctrl+R"]} |
| phrases | [{"trigger": "monkime", "text": "有限猴子輸入法"}] | quick phrases (the default one is an example; [] = none): after the trigger is typed, Tab replaces it with the text (phrases.py) |
| mcp_enabled | false | allow agents to call the local API through MCP (only low-risk writes such as adding words) |
| mcp_read | false | additionally allow agents to read learned words (privacy; mcp_enabled must also be on) |

Appearance (theme color, light/dark, style) needs the finite-monkime build of the PIME DLL (scripts/build_pime_dll.py); the official DLL only recognizes the font and font size.
Colors are "#rrggbb"; the composition area colors (comp*, target*) can be null, meaning use the program's own colors.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field, fields
from pathlib import Path

from .phrases import EXAMPLE

log = logging.getLogger("monkime.pime")

VK_MENU = 0x12


TYPO_MARKS = ("shade", "shade_plus", "plus", "reading", "none")  # setting typo_mark

@dataclass
class Settings:
    sel_keys: str = "123456789"
    font: str = "Microsoft JhengHei UI"
    font_size: int = 12
    accent_color: str = "#279165"
    theme: str = "system"
    # When no candidates are open, show the Bopomofo / English actually typed (raw input) in the candidate window. The candidate window is used instead of the message window:
    # PIME rebuilds the message window every time it shows a message (it flickers), while the candidate window is one window whose content is just swapped
    show_reading: bool = True
    ctrl_punct: bool = True  # Ctrl+key enters punctuation (overrides program shortcuts such as Ctrl+, and Ctrl+[)
    symbols: bool = True  # list symbols and emoji in the candidate list (see symbols.py)
    symbol_off: list = field(default_factory=list)  # symbol categories turned off (hard switch; learning continues as before)
    spell_candidates: bool = True  # Bopomofo mode: misspelled English, the candidate list shows the correction
    spell_tab: bool = True  # a misspelled English word shows the correction, Tab replaces it (English mode, and while composing in Chinese mode)
    complete_en: bool = True  # English or identifiers typed partway: Tab completes (word list, project words, user English words; completion.py)
    complete_zh: bool = True  # Chinese: the word being typed, by reading (completion.py); Tab completes
    hint_keys: float = 2.0  # what a wrong completion hint costs, in keys: higher, fewer and surer hints (completion.HINT_COST)
    learn_history: bool = False  # learning history (undo one by one; history.py)
    online_weights: bool = False  # per-user weights learned from each commit (online.py)
    explain_candidates: bool = False  # while picking, explain why the highlighted candidate ranks here
    learn_en_words: bool = True  # English words typed a few times are learned by themselves (both modes; pime/wordask.py)
    ask_words: bool = True  # an unseen English word, on its second commit, asks whether to remember it
    style: dict = field(default_factory=dict)  # override values for appearance details (see default_style)
    keys: dict = field(default_factory=dict)  # keyboard shortcut overrides (see keymap.py)
    phrases: list = field(default_factory=lambda: [dict(EXAMPLE)])  # quick phrases: {"trigger", "text"} (phrases.py); personal data
    mcp_enabled: bool = False  # allow MCP (agents) to call the local API
    mcp_read: bool = False  # allow MCP to read the user's learning data
    typing_log_asked: bool = False  # whether the user was asked about the typing log; nothing is recorded before that
    typing_log: bool = True  # typing log: counts and problems worth analyzing (stored only on this computer)
    ask_rating: bool = True  # when a serious problem happens, automatically ask "Does it matter much?" (answer with F1/F2/F3; the typing log must be on)
    typo_off: list = field(default_factory=list)  # typo correction kinds turned off (keys of typo.TYPO_KINDS)
    fuzzy_off: list = field(default_factory=list)  # fuzzy-sound pairs turned off ("ㄣㄥ")
    default_mode: str = "zh"  # programs with no remembered mode start in Chinese (zh) or English (en)
    zh_en_space: str = "auto"  # spaces at Chinese-English boundaries (spacing.MODES)
    typo_mark: str = "shade"  # how corrected candidates are marked (TYPO_MARKS)
    check_updates: bool = True  # look for new releases once a day (updater.py)
    update_channel: str = "auto"  # updater.CHANNELS
    setup_done: bool = False  # whether the settings window's "quick setup" Q&A was done (or skipped)
    # the key for holding to pick. TSF does not pass Alt to the input method; when the server installs the keyboard hook (althook), it becomes F24 (not exposed in settings)
    pick_key: int = VK_MENU
    version: int = 0  # increases by one each time new settings are applied from the file; service uses it to decide whether to resend the appearance

    def keymap(self):
        """The current keyboard shortcuts (cached by version; rebuilt when keys change)."""
        from .keymap import Keymap

        cached = self.__dict__.get("_keymap")
        if cached is None or cached[0] != (self.version, id(self.keys)):
            cached = ((self.version, id(self.keys)), Keymap(self.keys))
            self.__dict__["_keymap"] = cached
        return cached[1]

    @property
    def typing_log_on(self) -> bool:
        """Record typing only when the user has answered the question (askrate.Consent, quick setup or the settings page) with yes."""
        return self.typing_log and self.typing_log_asked

    def full_style(self) -> dict:
        """Default appearance (derived from the theme color), with the user's style applied on top."""
        return merge(default_style(self.accent_color, self.theme), self.style)

    def ui(self) -> dict:
        """customizeUI sent to PIME (candStyle is recognized only by the finite-monkime DLL; the official DLL ignores it)."""
        return {
            "candFontName": self.font, "candFontSize": self.font_size, "candPerRow": 1,
            "candStyle": self.full_style(),
        }


def _rgb(hex_color: str) -> tuple[int, int, int]:
    v = int(hex_color[1:], 16)
    return (v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF


def _hex(rgb: tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % rgb


def mix(a: str, b: str, percent_a: int) -> str:
    """a is drawn over b at percent_a%% (like a semi-transparent a)."""
    return _hex(tuple((x * percent_a + y * (100 - percent_a)) // 100 for x, y in zip(_rgb(a), _rgb(b))))


def default_style(accent: str, theme: str = "system") -> dict:
    """Full appearance parameters for the candidate window and the composition area (the DLL's ImeStyle; see frontend/pime/patches)."""
    light_bg, dark_bg = "#f9f9f9", "#2b2b2b"
    return {
        "theme": theme,
        "light": {
            "bg": light_bg, "border": "#dcdcdc", "text": "#1a1a1a", "subtext": "#808080",
            "hilite": mix(accent, light_bg, 14), "accent": accent,
            "shade": mix("#1a1a1a", light_bg, 8),  # background of corrected candidates (typo_mark shade): the background with a little of the text
            "shadeText": "#1a1a1a",  # and their text
            # composition area (drawn by the program; null = use the program's colors): unconfirmed characters get a light theme-color background, the current segment a theme-color background with white text.
            # text colors must be given explicitly: Windows Terminal applies them only when both text and background colors are given (giving only the background ignores the whole group);
            # the composition area follows the program's light/dark setting (the DLL's ApplyCompositionStyle), so the text color matches the program's background.
            # the underline is also the theme color: in programs that draw a background, it blends in and is invisible; in those that do not (Chrome; the DLL does not give a text color either), the underline is what shows
            "compBg": mix(accent, "#ffffff", 22), "compText": "#1a1a1a", "compLine": accent,
            "targetBg": accent, "targetText": "#ffffff", "targetLine": accent,
            # completion drawn after the caret (needs the DLL's ghost): gray text on the composition's background. Both colors are given:
            # Notepad (like Windows Terminal) draws nothing it can see with the text color alone; Chrome ignores the background
            "ghostText": "#808080", "ghostBg": mix(accent, "#ffffff", 22), "ghostLine": None,
        },
        "dark": {
            "bg": dark_bg, "border": "#464646", "text": "#ffffff", "subtext": "#a0a0a0",
            "hilite": mix(accent, dark_bg, 25), "accent": mix(accent, "#ffffff", 80),
            "shade": mix("#ffffff", dark_bg, 8), "shadeText": "#ffffff",
            "compBg": mix(accent, "#1e1e1e", 40), "compText": "#f0f0f0", "compLine": mix(accent, "#ffffff", 80),
            "targetBg": accent, "targetText": "#ffffff", "targetLine": mix(accent, "#ffffff", 80),
            "ghostText": "#a0a0a0", "ghostBg": mix(accent, "#1e1e1e", 40), "ghostLine": None,
        },
        # candidate window (pixels at 96 DPI; scales with screen scaling)
        "margin": 4, "padX": 10, "padY": 4, "rowSpacing": 2, "colSpacing": 2, "selKeyGap": 8,
        "radius": 4,  # highlight corner radius
        "hiliteFill": True, "hiliteBar": True, "barWidth": 3, "barHeightPct": 50,  # highlight: light background fill, thin bar on the left
        "corner": 3,  # window corner: 0 system default, 1 square, 2 round, 3 slightly round (Windows 11)
        "windowGap": 4,  # gap between the candidate window and the text
        "msgPadX": 10, "msgPadY": 5,
        # composition-area line: 0 none, 1 solid, 2 dotted, 3 dashed, 4 wavy
        "compLineStyle": 3, "compLineBold": False, "targetLineStyle": 1, "targetLineBold": True,
        "ghostLineStyle": 0,
    }


def merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


USER_KEYS = (
    "font", "font_size", "accent_color", "theme", "show_reading", "ctrl_punct", "symbols", "symbol_off", "spell_candidates", "spell_tab", "complete_en", "complete_zh", "learn_history", "online_weights", "explain_candidates", "sel_keys", "style",
    "keys", "mcp_enabled", "mcp_read", "typing_log", "typing_log_asked", "ask_rating", "ask_words", "learn_en_words",
    "typo_off", "fuzzy_off", "default_mode", "zh_en_space", "typo_mark", "setup_done", "check_updates", "update_channel",
    "hint_keys", "phrases",
)
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def bad_style(style: dict) -> list[str]:
    """Known appearance keys with a wrong value (unknown keys are ignored: nothing reads them). Values end up in the page's CSS and in the DLL."""
    bad = []
    for k, d in default_style("#279165").items():
        if k not in style:
            continue
        v = style[k]
        if isinstance(d, dict):
            if not isinstance(v, dict):
                bad.append(k)
                continue
            for c in d.keys() & v.keys():
                nullable = c.startswith(("comp", "target", "ghost"))
                if not (isinstance(v[c], str) and _COLOR.match(v[c])) and not (nullable and v[c] is None):
                    bad.append(f"{k}.{c}")
        elif k == "theme":
            if v not in ("system", "light", "dark"):
                bad.append(k)
        elif isinstance(d, bool):
            if not isinstance(v, bool):
                bad.append(k)
        elif not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 200:
            bad.append(k)
    return bad


def _valid(key: str, value: object) -> bool:
    if key == "font":
        return isinstance(value, str) and 0 < len(value) < 32
    if key == "font_size":
        return isinstance(value, int) and not isinstance(value, bool) and 6 <= value <= 48
    if key == "accent_color":
        return isinstance(value, str) and bool(_COLOR.match(value))
    if key == "theme":
        return value in ("system", "light", "dark")
    if key in ("show_reading", "ctrl_punct", "symbols", "spell_candidates", "spell_tab", "complete_en", "complete_zh", "learn_history", "online_weights", "explain_candidates", "mcp_enabled", "mcp_read", "typing_log", "typing_log_asked", "ask_rating", "ask_words", "learn_en_words", "setup_done", "check_updates"):
        return isinstance(value, bool)
    if key == "phrases":
        from .phrases import problem

        return problem(value) is None
    if key == "hint_keys":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and 0.5 <= value <= 16
    if key == "update_channel":
        from .updater import CHANNELS

        return value in CHANNELS
    if key == "typo_off":
        from ..typo import TYPO_KINDS

        return isinstance(value, list) and all(v in TYPO_KINDS for v in value)
    if key == "fuzzy_off":
        from ..typo import FUZZY_PAIRS

        return isinstance(value, list) and all(v in {a + b for a, b in FUZZY_PAIRS} for v in value)
    if key == "default_mode":
        return value in ("zh", "en")
    if key == "typo_mark":
        return value in TYPO_MARKS
    if key == "zh_en_space":
        from ..spacing import MODES

        return value in MODES
    if key == "symbol_off":
        from ..symbols import CATEGORIES

        return isinstance(value, list) and all(v in CATEGORIES for v in value)
    if key == "style":
        return isinstance(value, dict) and not bad_style(value)
    if key == "keys":
        from .keymap import validate

        return not validate(value)
    if key == "sel_keys":
        return isinstance(value, str) and 1 <= len(value) <= 10 and len(set(value)) == len(value)
    return False


def apply(settings: Settings, data: dict) -> list[str]:
    """Apply file contents to settings (only valid values change); returns the skipped keys."""
    skipped = []
    defaults = Settings()
    for key in USER_KEYS:
        value = data.get(key, getattr(defaults, key))  # keys removed from the file return to the default
        if _valid(key, value):
            setattr(settings, key, value)
        else:
            skipped.append(key)
    skipped += [k for k in data if k not in USER_KEYS]
    settings.version += 1
    return skipped


class SettingsFile:
    def __init__(self, path: Path, settings: Settings, guard=None):
        self.path = path
        self.settings = settings
        self.guard = guard  # called with the settings after every read (Server.guard_mcp)
        self._mtime: float | None = None
        self._checked = 0.0

    def refresh(self, force: bool = False) -> bool:
        """Reapply when the file has changed (force: read it now even if its modification time is the same: a file written twice
        within the file system's timestamp granularity keeps it); returns whether new settings were applied."""
        now = time.monotonic()
        if not force and now - self._checked < 2.0:
            return False
        self._checked = now
        try:
            if not self.path.exists():
                self.write_defaults()
            mtime = self.path.stat().st_mtime
            if mtime == self._mtime and not force:
                return False
            self._mtime = mtime
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("the outermost value must be an object")
        except Exception as e:
            log.warning("Failed to read the settings file (%s); keeping the current settings: %s", self.path, e)
            return False
        skipped = apply(self.settings, data)
        if self.guard is not None:
            self.guard(self.settings)
        self.write_reference()
        if skipped:
            log.warning("These values in the settings file are unrecognized or malformed and were skipped: %s", ", ".join(skipped))
        log.info("Applied settings file %s", self.path)
        return True

    def retry(self) -> None:
        """Read the file again at the next check even if it has not changed."""
        self._mtime = None

    def write_reference(self) -> None:
        """settings.reference.json: the complete current appearance parameters (copy any key you want to change into the style of settings.json)."""
        try:
            ref = self.path.with_name("settings.reference.json")
            ref.write_text(json.dumps({"style": self.settings.full_style()}, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
        except OSError as e:
            log.warning("Failed to write the reference settings file: %s", e)

    def write_defaults(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        d = Settings()
        self.path.write_text(
            json.dumps({k: getattr(d, k) for k in USER_KEYS}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )


def update_file(path: Path, values: dict) -> list[str]:
    """Write values into the settings file (a None value removes the key, returning it to the default); invalid keys are not written and are returned.

    Shared by the backend's local API and the settings window (when the backend is not running). If the file is broken, it is rewritten with these values.
    """
    if isinstance(values.get("typing_log"), bool):  # switched by the user: the question is answered
        values = {**values, "typing_log_asked": True}
    bad = [k for k, v in values.items() if k not in USER_KEYS or (v is not None and not _valid(k, v))]
    if bad:
        return bad
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    for k, v in values.items():
        if v is None:
            data.pop(k, None)
        else:
            data[k] = v
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return []


def read_file(path: Path) -> Settings:
    """Read the settings file into a Settings (a broken or missing file gives the default values)."""
    s = Settings()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            apply(s, data)
    except (OSError, ValueError):
        pass
    return s


def field_names() -> set[str]:
    return {f.name for f in fields(Settings)}
