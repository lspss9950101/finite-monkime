"""Keystroke -> Session action; produces PIME replies.

Each PIME client (each program that loads the input method) gets one MonkimeService and one Session; the engine and the user model are shared by the server.
No I/O happens here, so it can be tested directly with fake key events (tests/test_pime.py).

Key mapping (docs/keys.md):
- While composing: Enter commits, Ctrl+Enter commits and saves the segment as a user word, Esc closes the candidate list or clears, Backspace,
  ←/→ move between segments, Shift+←/→ select a range from the character before the insertion point, to the left or right (the first press shrinks to that character), ↓ opens the candidates,
  Tab switches Chinese <-> raw English; when the current segment is a misspelled English word, the correction is shown next to the cursor and Tab accepts it (spelling hint, setting spell_tab)
- Candidate list open: 1–9 pick a candidate, ↑/↓ move the highlight, ←/→ or PageUp/PageDown turn pages, Enter or Space picks the highlighted one,
  Ctrl+Delete forgets the learned word; other characters close the list, and typing continues as usual
- Hold Alt (while composing): opens the candidates for the current segment; while held, 1–9 and the arrow keys move the highlight, and releasing confirms (no movement = cancel)
- Ctrl+Backspace just after a commit: undo that learning (the user deletes the text themselves)
- Single tap of Shift: Chinese <-> English (while composing, it commits first); when Caps Lock is on, new input is English directly
- Ctrl+punctuation: full-width punctuation (，。？；、「」; with Shift: 《》：！『』). [ ] ' inside Chinese become 「」、, and after English or code they are half-width
  (smart punctuation, see engine.FULL_PUNCT); punctuation also goes into the composition area and is converted together with the whole sentence
"""

from __future__ import annotations

import logging
import os
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .. import combos
from ..bopomofo import KEY_TO_SYMBOL, KEY_TO_TONE, keys_to_display
from ..completion import zh_segments
from ..session import PAGE_SIZE, Session
from ..spacing import SpacingPolicy, render, text_lang
from . import icons, phrases
from .modes import ModeMemory
from .settings import Settings
from .spellhint import once_only
from .wordask import WordWatch
from .keys import (
    VK_BACK,
    VK_CAPITAL,
    VK_CONTROL,
    VK_LSHIFT,
    VK_RSHIFT,
    VK_DELETE,
    VK_DOWN,
    VK_END,
    VK_ESCAPE,
    VK_HOME,
    VK_LEFT,
    VK_MENU,
    VK_NEXT,
    VK_PRIOR,
    VK_RETURN,
    VK_RIGHT,
    VK_SHIFT,
    VK_SPACE,
    VK_TAB,
    VK_UP,
    KeyEvent,
)

# Programs with a terminal (the same list as isTerminalProgram in the DLL), and others whose window is one
TERMINALS = frozenset({
    "windowsterminal.exe", "conhost.exe", "openconsole.exe", "cmd.exe", "powershell.exe", "pwsh.exe", "mintty.exe", "alacritty.exe",
    "wezterm-gui.exe", "code.exe", "cursor.exe", "windsurf.exe", "putty.exe", "kitty.exe", "hyper.exe", "tabby.exe", "securecrt.exe",
    "mobaxterm.exe", "wsl.exe", "ssh.exe",
    # macOS: bundle identifiers
    "com.apple.terminal", "com.googlecode.iterm2", "com.mitchellh.ghostty", "net.kovidgoyal.kitty", "org.alacritty", "io.alacritty",
    "com.github.wez.wezterm", "dev.warp.warp-stable", "co.zeit.hyper", "org.tabby", "com.microsoft.vscode", "com.exafunction.windsurf",
    "com.todesktop.230313mzl4w4u92",  # Cursor
})
log = logging.getLogger("monkime.pime")

# Bopomofo keys (Dachen): symbol keys and tone keys (space counts only while composing)
ZH_KEYS = frozenset(KEY_TO_SYMBOL) | (frozenset(KEY_TO_TONE) - {" "})
TONE_MARKS = frozenset("ˉˊˇˋ˙")
# Ctrl+key to enter punctuation (same as Microsoft Bopomofo): (virtual key code, whether Shift is held) -> punctuation
VK_OEM_1, VK_OEM_COMMA, VK_OEM_PERIOD, VK_OEM_2 = 0xBA, 0xBC, 0xBE, 0xBF  # ; , . /
ANSWER_KEYS = {0x70: "bad", 0x71: "ok", 0x72: "mute"}  # auto-question: F1 = very laggy, F2 = fine, F3 = do not ask about this kind again
ON_MAC = sys.platform == "darwin"
MAC_ANSWER_KEYS = {0x31: "bad", 0x32: "ok", 0x33: "mute"}  # with Option
VK_OEM_4, VK_OEM_6, VK_OEM_7 = 0xDB, 0xDD, 0xDE  # [ ] '
CTRL_PUNCT = {
    (VK_OEM_COMMA, False): "，", (VK_OEM_PERIOD, False): "。", (VK_OEM_2, False): "？",
    (VK_OEM_1, False): "；", (VK_OEM_7, False): "、", (VK_OEM_4, False): "「", (VK_OEM_6, False): "」",
    (VK_OEM_COMMA, True): "《", (VK_OEM_PERIOD, True): "》", (VK_OEM_2, True): "？",
    (VK_OEM_1, True): "：", (0x31, True): "！", (VK_OEM_4, True): "『", (VK_OEM_6, True): "』",
}
# right-click menu of the Chinese/English taskbar icon (onMenu): command id -> settings window page
ID_SETTINGS, ID_TUTORIAL, ID_KEYS, ID_UPDATE = 10, 11, 12, 13
MENU_PAGES = {ID_SETTINGS: "", ID_TUTORIAL: "tutorial", ID_KEYS: "keys"}
# Punctuation: these three keys (not Shift-pressed, and not Bopomofo keys) also start composing. The keys go into the composition area as-is; the engine decides from the preceding text whether it becomes 「」、
# or stays half-width (arr[0], don't; engine.FULL_PUNCT).
# Symbols typed with Shift held are output as-is (half-width), like uppercase English; punctuation that must be full-width uses Ctrl+key (CTRL_PUNCT)
# Expanded candidate list (→ while it is open, #4): columns of as many candidates as selection keys (normally 9), GRID_COLS of them side by
# side. Page n of the one-column list is column n of the table, so the highlight stays where it was
GRID_COLS = 6
PUNCT = frozenset("[]'")
_CARET_KEYS = frozenset({VK_LEFT, VK_RIGHT, VK_UP, VK_DOWN, VK_HOME, VK_END, VK_PRIOR, VK_NEXT, VK_DELETE})
LAG = 4  # letters a program may be behind in showing what was typed
TAIL = 64  # characters of the text before the caret that are followed (_typed)


@dataclass
class _Reply:
    data: dict = field(default_factory=dict)


class MonkimeService:
    def __init__(
        self,
        session: Session,
        settings: Settings | None = None,
        icon_dir: str = "",
        app_lookup: Callable[[], str] | None = None,
        on_commit: Callable[[], None] | None = None,
        modes: ModeMemory | None = None,
        custom_dll: bool = True,
        project_lookup: Callable[[], frozenset] | None = None,
    ):
        self.s = session
        # finite-monkime build of the PIME DLL (dll.custom_dll): the official DLL does not replace text, so in English mode it cannot swallow Tab
        self.custom_dll = custom_dll
        self.cfg = settings or Settings()
        self.icon_dir = icon_dir
        self.app_lookup = app_lookup
        self.on_commit = on_commit
        self.modes = modes
        self.practicing: Callable[[], bool] = lambda: False  # typing in the tutorial: nothing is learned
        self.update_ready: Callable[[], str] = lambda: ""  # version of a downloaded newer release (Server.update_ready)
        self.install_update: Callable[[], str] | None = None  # starts its installer (Server.install_update)
        self.announce_update: Callable[[], str] = lambda: ""  # Mac: a downloaded new version not yet told about (Server.announce_update)
        self._announce_checked = float("-inf")  # time.monotonic() of the last look (_update_note)
        self._badge = False  # the mode icon has the "new version" dot (_mode_icon)
        self._badge_checked = float("-inf")  # time.monotonic() of the last look (_check_badge)
        self.window_lookup: Callable[[], object] | None = None  # the window being typed in (how relevant each project is, is kept per window)
        self.project_lookup = project_lookup  # the projects that agents in the foreground window are working on (server.current_projects)
        self.preview: tuple[str, list[int] | None] | None = None  # current composition text and segments (for the trial box)
        from .spellhint import SpellHint

        self.spell = SpellHint(session.engine.speller, session.user, session.engine.en_words)  # spelling hints in English mode (Tab replaces)
        # spelling hints while composing in Chinese mode: current segment (segment text, corrected text); words hinted during this composition (if not accepted at commit, one "not accepted" is recorded)
        self._fix: tuple[str, str] | None = None
        self._complete: str | None = None  # completion: the text Tab would append (completion.py)
        # the DLL draws the completion faint after the caret (init "features"): in the composition (compositionGhost), and in
        # English mode as a composition of its own (ghostHint; the DLL uses spellHint instead in terminals). Otherwise the small window
        self.ghost = False
        self._ghost: str | None = None  # composing: the completion drawn after the composition
        self._ghost_cleared = False  # Shift or Ctrl alone was pressed: the DLL cleared the faint text; shown again at its release
        self._ghost_en = ""  # English mode: the ghostHint sent
        self._en_hint: tuple[str, str, bool] | None = None  # the English hint shown: (word typed, what it becomes, a correction)
        # the Chinese completion shown (Session.chinese_hint): (start keystroke, text now, whole word, reading typed, reading completed)
        self._zh_hint: tuple[int, str, str, str, str, float, int] | None = None
        # every Chinese completion shown while composing and not taken, (start, reading typed) -> (start, typed, completed):
        # learned at the commit (completion.learn_chinese)
        self._zh_shown: dict[tuple[int, str], tuple[int, str, str]] = {}
        # quick phrases (phrases.py): the trigger just typed while composing (start keystroke, as typed, text), in English mode (as typed, text)
        self._phrase: tuple[int, str, str] | None = None
        self._phrase_en: tuple[str, str] | None = None
        self._lead: str | None = None  # English mode: a letter typed right after Chinese, output with a space before it
        self._typed = ""  # English mode: the last characters that went to the program
        self._hinted: dict[str, str] = {}
        self._symbol: tuple[str, str, int, int] | None = None  # symbols offered with Tab (Session.symbol_fix)
        self._offered: dict[str, str] = {}  # those offered during this composition: what was there -> the symbols
        self.english = False
        self.page = 0
        self.expanded = False  # the candidate list is shown as a table (#4)
        self._shift_tap = False
        self._just_committed = False
        self._window = ""  # current use of the candidate window: "" closed, "reading" raw input, "cands" picking
        self._icon_version = self.cfg.version  # settings version the taskbar icon was last sent for (「中」 is in the theme color)
        self._ui_version = -1  # appearance settings version already sent to PIME (resent when the settings file changes)
        self._reading = ""  # raw input shown in the candidate window
        self._reply: dict = {}
        # automatic question (askrate.py): the question currently shown; on_answer(question, answer) is set by Server
        self._ask = None
        self._answer_held: int | None = None  # F1/F2/F3 that answered a question, Esc that closed one or a hint: its auto-repeat and release are eaten too (issue #14)
        self._hint_closed = False  # Esc just closed the hint: not looked for again until the next key
        self._hide_pending = False  # a question has ended: its message is closed with the next reply that is applied (handle)
        self.on_answer: Callable | None = None
        self.on_english_word: Callable[[str], None] | None = None  # a word finished in English mode
        self._watch = WordWatch()
        self._before: str | None = None  # document text before the caret, if the program shows it (sent with characters)
        self._shows = False  # the program has shown text before the caret
        self._deleted = False  # the last key that went to the program was Backspace
        self.open_settings: Callable[[str], None] | None = None  # Server.open_settings
        self.on_words: Callable[[list[str]], None] | None = None  # committed English segments (to ask whether to remember a word not seen before)

    # ---- PIME protocol ----

    def handle(self, msg: dict) -> dict:
        method = msg.get("method")
        self._reply = {}
        ret = None
        success = True
        if method == "filterKeyDown":
            if msg.get("caretMoved"):  # mouse click, another window, a pause in a terminal, a password field: what was typed may not be before the caret any more
                unsure = bool(self.spell.word)  # (a pause in a terminal in the middle of a word)
                self._watch.reset()
                self.spell.reset()
                self._forget_typed()
                self._unsure(unsure)
                if not self.composing:
                    self.s.left_position()
            self._before = msg.get("textBefore")
            if not self.composing and isinstance(self._before, str):
                self._program_shows(self._before)
            ret = self._safe_filter(KeyEvent.from_msg(msg))
        elif method == "onKeyDown":
            if not self.composing and isinstance(msg.get("textBefore"), str) and isinstance(msg.get("textAfter"), str):
                self.s.set_surroundings(msg["textBefore"], msg["textAfter"])
            if not self.composing and not self.s.adjacent and self._typed:  # the program does not tell: what was typed there
                self.s.follow(self._typed)
            ret = self._safely(self.on_key_down, KeyEvent.from_msg(msg))
        elif method == "filterKeyUp":
            if msg.get("mouseClicked"):  # Shift+click (or Ctrl+click) selects text: not a tap (finite-monkime DLL, issue #3)
                self._shift_tap = False
            ret = self.filter_key_up(KeyEvent.from_msg(msg))
        elif method == "onKeyUp":
            ret = self._safely(self.on_key_up, KeyEvent.from_msg(msg))
        elif method == "onActivate":
            self.on_activate()
        elif method == "onDeactivate":
            self.ask_done("ignored")
            self._answer_held = None
            self._abandon()
            self._watch.reset()
            self._forget_typed()
            self.s.left_position()
            self._spell_off()
        elif method == "onKeyboardStatusChanged":
            if not msg.get("opened", True):
                self._abandon()
        elif method == "onCompositionTerminated":
            # the program ended the composition itself (e.g. clicked elsewhere): the text is already left in the document, not learned
            self.s.reset()
            self.s.left_position()
            self._forget_typed()
            self.page = 0
        elif method == "onCommand":
            # clicked the language-bar Chinese/English icon: PIME has no edit session at this point, so text cannot be committed or messages shown
            # (the official DLL crashes, see docs/frontend.md). Do not switch while composing
            cid = msg.get("id")
            if cid == 1 and not self.composing:
                self._toggle_english(notify=False)
            elif cid in MENU_PAGES:
                if self.open_settings is not None:
                    self.open_settings(MENU_PAGES[cid])
            elif cid == ID_UPDATE and self.install_update is not None and self.update_ready():
                self.install_update()
        elif method == "onMenu":
            # right-click on the taskbar Chinese/English icon: the menu
            ret = [
                {"text": "設定… (&S)", "id": ID_SETTINGS},
                {"text": "新手教學 (&T)", "id": ID_TUTORIAL},
                {"text": "快捷鍵 (&K)", "id": ID_KEYS},
                {},
                {"text": "英數模式" if not self.english else "中文模式", "id": 1},
            ]
            if version := self.update_ready():
                ret[:0] = [{"text": f"安裝新版本 {version} (&U)", "id": ID_UPDATE}, {}]
        elif method in ("onPreservedKey", "onCompartmentChanged"):
            ret = False if method == "onPreservedKey" else None
        else:
            success = False
        reply = self._reply
        self._reply = {}
        if self.icon_dir and (self._check_badge() or self._icon_version != self.cfg.version):
            # with whatever is answered first: PIME takes the icon from every reply, also of keys left to the program (filterKeyDown)
            if "addButton" not in reply:
                reply["changeButton"] = [self._mode_button()]
            self._icon_version = self.cfg.version
        if method == "onKeyDown" and "showMessage" not in reply and (note := self._update_note()):
            reply["showMessage"] = {"message": note, "duration": 5}
        if self._hide_pending and (method in ("onKeyDown", "onKeyUp") or method == "filterKeyDown" and not ret and self.custom_dll):
            # the question has ended: its message must be closed. A key taken: with the reply to onKeyDown, which comes next. A key left to the
            # program (Enter sending a chat message) may be the last one: at once; only the official DLL needs a later reply for it.
            # PIME shows first and closes after, so when the same reply carries a new message (thanks for the answer, a new question), do not close it: the new message replaces it anyway
            if "showMessage" not in reply:
                reply["hideMessage"] = True
            self._hide_pending = False
        if ret is not None:
            reply["return"] = ret
        reply["success"] = success
        reply["seqNum"] = msg.get("seqNum", 0)
        return reply

    def _refresh_projects(self) -> None:
        """The current project: words added only for a project are valid only here (learning.UserModel.visible). Looked up once when composition starts and when switching back to this program."""
        s = self.s
        if self.project_lookup is None or s.user is None:
            return
        if self.window_lookup is not None:
            s.user.set_window(self.window_lookup())
        s.user.set_projects(self.project_lookup())
        s.engine.set_project_words(s.user.active_en_words(), s.user.quiet_en_words())

    def _safe_filter(self, ev: KeyEvent) -> bool:
        """PIME ignores everything but yes or no in the reply to filterKeyDown, so after an error while composing only take the key:
        on_key_down gets it next, and what it does reaches the program."""
        try:
            return self.filter_key_down(ev)
        except Exception:
            if not self.composing:
                raise
            log.exception("Filtering a key failed while composing")
            return True

    def _safely(self, act, ev: KeyEvent) -> bool:
        """Handle a key. After an error the composition is as it was before this key; if even that cannot be shown, the typed keys go into the
        document as they are: what was typed is never lost."""
        typed = self.s.typed()
        try:
            return act(ev)
        except Exception:
            if not typed[0]:
                raise  # nothing to lose: the server hands the key back to the program
            log.exception("A key failed while composing; the composition stays as it was")
        text = self._reply.get("commitString")  # committed before the error: send it, once
        self._clean_reply()
        if text is None:
            try:
                self.s.restore(typed)
                return self._update(True)
            except Exception:
                log.exception("The composition cannot be shown; its keys go into the document")
                self._clean_reply()
                text = typed[0]
        self.s.reset()
        self._forget_typed()
        self._reply.update(commitString=text, compositionString="", compositionCursor=0, showCandidates=False)
        return True

    def _clean_reply(self) -> None:
        """Drop what was put into the reply before an error, and have everything shown sent again."""
        self._reply = {k: v for k, v in self._reply.items() if k == "changeButton"}
        self._fix = self._complete = self._symbol = self.preview = self._ghost = self._phrase = None
        self._zh_hint = None
        self._zh_shown = {}
        self._hinted, self._offered = {}, {}
        self.page = 0
        self._window = self._reading = ""
        self._ui_version = -1
        self.spell.shown = self._reply["spellHint"] = ""
        if self.ghost:
            self._ghost_en = self._reply["ghostHint"] = ""

    def _bind(self) -> None:
        """The user model is shared by all windows: count what is typed now for this program, session and project."""
        s = self.s
        if s.user is None:
            return
        if self.app_lookup is not None:
            s.user.set_scope(self.app_lookup())
        s.user.set_session(s.session_id)  # session layer of punctuation habits (in memory only)
        self._refresh_projects()

    def _bind_again(self) -> None:
        """Another window typed while this one was composing."""
        if self.composing and self.s.user is not None and self.s.user.session != self.s.session_id:
            self._bind()

    def on_activate(self) -> None:
        self._spell_off()
        self._refresh_projects()
        self._reply["setSelKeys"] = self.cfg.sel_keys
        self._reply["customizeUI"] = {**self.cfg.ui(), "candUseCursor": True}
        self._ui_version = self.cfg.version
        self._window = ""
        if self.modes is not None and self.app_lookup is not None and not self.composing:
            remembered = self.modes.get(self.app_lookup())  # the mode this program used last time
            self.english = remembered if remembered is not None else self.cfg.default_mode == "en"
        if self.icon_dir:
            self._reply["addButton"] = [{**self._mode_button(), "tooltip": "中英切換（單按 Shift）", "commandId": 1}]

    # ---- keys: filter decides whether to eat them; on actually handles them ----

    @property
    def composing(self) -> bool:
        return bool(self.s.keys)

    def _input_char(self, ev: KeyEvent) -> str:
        """The character this key should put into the composition area; returns an empty string if it is not input."""
        if ev.ctrl and not ev.alt and self.cfg.ctrl_punct:
            return CTRL_PUNCT.get((ev.key_code, ev.shift), "")
        ch = ev.char
        if not ch or ev.ctrl or ev.alt or ev.is_numpad:
            return ""
        if ch in PUNCT:  # passed as-is in the keys; the engine decides from the preceding text whether it is 「」 or half-width (smart punctuation)
            return ch
        if ch == " ":
            return " " if self.composing else ""
        if ch.isascii() and (ch.isalpha() or ch in ZH_KEYS):
            return ch
        return ch if self.composing else ""  # other symbols: passed as-is while composing (output as-is), otherwise left to the program

    # a modifier tapped alone toggles Chinese/English: remembered on press, and it counts only if no other key was pressed before release
    _TAP_VK = {"Shift": VK_SHIFT, "LShift": VK_SHIFT, "RShift": VK_SHIFT, "Ctrl": VK_CONTROL}
    _TAP_SIDE = {"LShift": VK_LSHIFT, "RShift": VK_RSHIFT}
    # navigation keys with no action bound, which must still be eaten while composing (so the cursor does not leave the composition area)
    _SWALLOW = {VK_UP, VK_DOWN, VK_LEFT, VK_RIGHT, VK_HOME, VK_END, VK_DELETE, VK_PRIOR, VK_NEXT, VK_TAB}

    @property
    def keymap(self):
        return self.cfg.keymap()

    def _is_tap_down(self, ev: KeyEvent) -> bool:
        tap = self.keymap.english_tap
        if tap is None or ev.key_code != self._TAP_VK[tap]:
            return False
        side = self._TAP_SIDE.get(tap)
        return side is None or ev.down(side)

    def _context(self) -> str:
        return "cand" if self.s.candidates is not None else "compose"

    def filter_key_down(self, ev: KeyEvent) -> bool:
        km = self.keymap
        if ev.key_code in (VK_SHIFT, VK_CONTROL):
            self._shift_tap = self._is_tap_down(ev)
            self._ghost_cleared = bool(self._ghost_en) and not self.composing
            return False
        self._ghost_cleared = False
        if self._answer_held is not None:
            if ev.key_code == self._answer_held and not ev.fresh:  # auto-repeat of the answer key: the question is gone, but the key must not reach the program
                return True
            self._answer_held = None
        if self._ask is not None:
            if self._ask_key(ev) is not None:
                return True
            if ON_MAC and ev.key_code == VK_MENU and not self.composing:
                return False  # may become Option+1: the question stays
            self.ask_done("ignored")  # another key was pressed (typing continues): counts as no answer; the key is handled as usual
        self._shift_tap = False
        if ev.key_code == self.cfg.pick_key:
            if not km.pick_enabled:
                return False  # "hold to pick" is off: hand it to the program
            log.debug("input method received the pick key press (composing=%s)", self.composing)
            return self.composing or self.s.picking
        if self.s.picking and not ev.down(self.cfg.pick_key):
            self.s.pick_cancel()  # no release received (e.g. Alt+Tab switched away): treat as cancel
        if self.s.picking:
            return True
        g = km.match("global", ev)
        if g == "toggle_english":
            return True
        if not self.composing:
            if g == "undo_learn" and self._just_committed:
                return True
            if self.english or ev.toggled(VK_CAPITAL):
                self._follow_caret(ev)
                self.s.left_position()
                return self._english_key(ev)
            self._spell_off()
            self._phrase_en = None
            if self._input_char(ev):
                return True
            self._track(ev)
            self._follow_caret(ev)
            if ev.key_code == VK_BACK and not (ev.ctrl or ev.alt or ev.shift):
                self.s.deleted_before()
            elif ev.key_code != VK_MENU:  # arrows, Enter, shortcuts...: the caret may be somewhere else now
                self.s.left_position()
            return False
        # composing: Ctrl/Alt combinations are eaten only if they are bound to an action or produce punctuation; others go to the program (Ctrl+C etc.)
        if (ev.ctrl or ev.alt) and not km.match(self._context(), ev) and not self._input_char(ev):
            return False
        return True

    def _follow_caret(self, ev: KeyEvent) -> None:
        """A key goes to the program: follow what it does to the text committed last (aftercommit.py)."""
        recent, k = self.s.recent, ev.key_code
        if k in (VK_SHIFT, VK_CONTROL, VK_MENU, VK_CAPITAL):
            return
        if ev.ctrl or ev.alt:
            recent.lost()
        elif k == VK_BACK:
            recent.backspace()
        elif k == VK_DELETE and not ev.shift:
            recent.delete()
        elif k in (VK_LEFT, VK_RIGHT):
            recent.move(1 if k == VK_RIGHT else -1, select=ev.shift)
        else:
            recent.lost()

    # ---- spelling hints in English mode (see spellhint.py) ----

    def _resume(self) -> None:
        """English mode, before a key is counted: the word being typed may have begun earlier (after a Backspace over the space, a
        commit, a switch of modes, a click): taken from the text before the caret, as the program tells it or as it was typed."""
        sp = self.spell
        if sp.sep or sp.unsure and not self._before:
            return
        word = _last_word(self._typed)
        if not sp.unsure and (word == sp.word or not self._typed):
            return
        sp.resume(word)
        self._watch.word = re.search(r"[^\s.,;:!?)\"]*\Z", self._typed).group()  # type: ignore[union-attr]

    def _program_shows(self, text: str) -> None:
        """The text before the caret as the program has it (DLL: with every character typed while nothing is composed). What was
        followed stays when the program is only some letters behind; otherwise (a click, text changed by the program) it is this."""
        text = text.replace("\xa0", " ").replace("\r", "\n")
        mine = self._typed.replace("\r", "\n")
        if not text:  # an empty field, or a program that does not really tell (it never showed anything)
            if self._shows and len(mine) > 2:
                self._shows = False
                self._forget_typed()
                self.spell.reset()
                self._watch.reset()
            return
        self._shows = True
        for behind in range(min(LAG, len(mine)) + 1):
            for ahead in (0, 1) if self._deleted else (0,):  # (Backspace not shown yet)
                a, b = mine[: len(mine) - behind], text[: len(text) - ahead]
                n = min(len(a), len(b))
                if n and (n > 1 or not behind or a == b) and a[-n:] == b[-n:]:
                    return
        self._typed = text[-TAIL:]

    def _track(self, ev: KeyEvent) -> None:
        """A key goes to the program: follow the text before the caret."""
        if ev.key_code in (VK_SHIFT, VK_CONTROL, VK_MENU, VK_CAPITAL):
            return
        if ev.key_code == VK_BACK and not (ev.ctrl or ev.alt):
            self._typed, self._deleted = self._typed[:-1], True
        else:
            self._deleted = False
            self._typed = (self._typed + ev.char)[-TAIL:] if ev.char and not (ev.ctrl or ev.alt) else ""

    def _unsure(self, unsure: bool) -> None:
        """The caret may be in the middle of a word now: no hints until the next one, rather than wrong ones."""
        if unsure:
            self.spell.unsure = True
            self._watch.word = "\0"  # (not a word: not learned)

    def _forget_typed(self) -> None:
        self._typed, self._phrase_en = "", None

    def _english_key(self, ev: KeyEvent) -> bool:
        """Returns whether the key is taken: Tab, when there is something for it to replace."""
        if self._phrase_en is not None and _is_tab(ev):
            return True
        if ev.key_code in (VK_MENU, VK_CAPITAL):
            return False
        self._resume()
        busy = bool(self.spell.word)
        if self._english_word(ev):  # Tab takes a completion or a correction (on_key_down: _typed_replaced)
            return True
        self._track(ev)
        if self._lead_space(ev):  # 我們 + meeting typed in English mode: 我們 meeting, like the Chinese mode would give
            self._lead = ev.char
            self._typed = self._typed[:-1] + " " + ev.char
            return True
        if ev.key_code == VK_BACK and not self.spell.word and not self.spell.unsure and _last_word(self._typed):
            self._before = None  # (from before this key)
            self._resume()  # the space after a word was deleted: its hint is back
            self._spell_hint()
        if ev.key_code in _CARET_KEYS or busy and (ev.ctrl or ev.alt):
            self._unsure(True)
        self._offer_phrase()
        return False

    def _lead_space(self, ev: KeyEvent) -> bool:
        """English mode: a letter right after Chinese text gets a space before it when spaces are being added at Chinese-English
        boundaries (setting zh_en_space "always", or a clear habit with "auto"); the same rule as the Chinese mode's lead space.
        Needs the text before the caret from the program; digits get none (10分鐘)."""
        ch = ev.char
        if not ch or not (ch.isascii() and ch.isalpha()) or ev.ctrl or ev.alt:
            return False
        if not isinstance(self._before, str) or text_lang(self._before, True) != "zh" or self.s.user is None:
            return False
        return self.s.user.spacing_policy().auto_insert

    def _typed_replaced(self, cmd: dict) -> None:
        """Tab put a completion or a correction in: it may be a trigger now (ema → email)."""
        if self._typed.endswith(cmd["expect"]):
            self._typed = self._typed[: -len(cmd["expect"])] + cmd["text"]
            self._offer_phrase()

    def _phrases(self) -> list[dict]:
        """The user's quick phrases; in the tutorial its own one too."""
        return [phrases.EXAMPLE, *self.cfg.phrases] if self.practicing() else self.cfg.phrases

    def _offer_phrase(self) -> None:
        on = self.custom_dll and self._typed and not self.spell.unsure
        self._phrase_en = phrases.in_text(self._phrases(), self._typed) if on else None
        if self._phrase_en is None and on and self.cfg.symbols and combos.CATEGORY not in self.cfg.symbol_off:
            self._phrase_en = combos.at_end(self._typed)  # -> offers →, replaced the same way as a quick phrase
        if self._phrase_en is not None:  # instead of a completion or a correction
            self.spell.shown = self._reply["spellHint"] = phrases.hint(*self._phrase_en)
            if self.ghost:
                self._ghost_en = self._reply["ghostHint"] = ""

    def _english_word(self, ev: KeyEvent) -> bool:
        if self.cfg.learn_en_words and self.on_english_word is not None and not self.practicing():
            word = self._watch.feed(ev)
            if word and self._ordinary_text(word):
                self.on_english_word(word)
        return self._english_spelling(ev)

    def _ordinary_text(self, word: str) -> bool:
        """Only words that can be read back from the document are learned: a prompt that hides what is typed (passwords) never shows them.
        Terminals are left out altogether: some show a text box of their own that holds even hidden input."""
        if self.app_lookup is not None and self.app_lookup() in TERMINALS:
            return False
        return isinstance(self._before, str) and self._before.endswith(word)

    def _english_spelling(self, ev: KeyEvent) -> bool:
        """English mode: keys go to the program; this only watches the current word, and when there is a correction it eats Tab (replaced in on_key_down)."""
        if not ((self.cfg.spell_tab or self.cfg.complete_en) and self.custom_dll):
            self._spell_off()
            return False
        if self.spell.wants_tab(ev):
            return True
        self.spell.words, self.spell.complete, self.spell.correct = self._complete_words, self.cfg.complete_en, self.cfg.spell_tab
        self.spell.feed(ev)
        self._spell_hint()
        return False

    def _complete_words(self) -> set[str]:
        s = self.s
        words = set(s.engine.project_words)
        if s.user is not None:
            words |= s.user.active_en_words()
        return words

    def _spell_hint(self) -> None:
        text = self.spell.hint_update()
        if self.ghost:
            ghost = self.spell.ghost_text()
            if text is not None or ghost or self._ghost_en:  # sent together: the DLL picks one (spellHint in terminals); again at every key, because it clears the faint text at every key
                self._ghost_en = self._reply["ghostHint"] = ghost
                self._reply["spellHint"] = self.spell.shown
        elif text is not None:
            self._reply["spellHint"] = text

    def _spell_off(self) -> None:
        self.spell.reset()
        self._spell_hint()

    def on_key_down(self, ev: KeyEvent) -> bool:
        s = self.s
        s.learning = not self.practicing()
        self._bind_again()
        km = self.keymap
        k = ev.key_code
        if k == self._answer_held:
            return True
        if self._ask is not None:
            answer = self._ask_key(ev)
            if answer is not None:
                self._answer_held = k
                self.ask_done(answer)
                return True
        if self.composing and self._phrase is not None and s.candidates is None and not s.picking and _is_tab(ev):
            self._put_phrase()
            return self._update(True)
        if not self.composing and self._lead is not None:  # English mode: the letter after Chinese, with its space (_lead_space)
            self._reply["commitString"] = " " + self._lead
            self._lead = None
            return True
        if not self.composing and self._phrase_en is not None and _is_tab(ev):  # English mode: the DLL replaces the trigger
            typed, text = self._phrase_en
            self._reply["replaceBeforeCaret"] = {"expect": typed, "text": text}
            self._forget_typed()
            self._watch.reset()
            self._spell_off()
            return True
        if (self.composing and self._fix is not None and s.candidates is None and not s.picking
                and k == VK_TAB and not (ev.ctrl or ev.alt or ev.shift)):  # composing: Tab accepts the spelling hint
            typed, fixed = self._fix
            self._hinted = {w: f for w, f in self._hinted.items() if f != fixed}
            s.apply_fix(fixed)
            if s.user is not None:
                s.user.spell_ignored.pop(typed.lower(), None)
                self._learn_hint_taken()
            return self._update(True)
        if (self.composing and self._zh_hint is not None and s.candidates is None and not s.picking
                and k == VK_TAB and not (ev.ctrl or ev.alt or ev.shift)):  # composing: Tab accepts the Chinese completion
            start, _, word, typed, completed, _, _ = self._zh_hint
            self._zh_shown.pop((start, typed), None)  # taken: not learned as a hint left alone
            s.apply_zh_completion(start, word)
            if s.user is not None and s.learning:
                s.user.completion.shown(completed, True, completed)  # (as English: not part of the commit's undo)
            self._zh_hint = None
            return self._update(True)
        if (self.composing and self._complete is not None and s.candidates is None and not s.picking
                and k == VK_TAB and not (ev.ctrl or ev.alt or ev.shift)):  # composing: Tab accepts the completion
            s.apply_completion(self._complete)
            self._learn_hint_taken()
            return self._update(True)
        if (self.composing and self._symbol is not None and s.candidates is None and not s.picking
                and k == VK_TAB and not (ev.ctrl or ev.alt or ev.shift)):  # composing: Tab accepts the symbols
            now, text, lo, hi = self._symbol
            self._offered.pop(now, None)
            s.apply_symbol(text, lo, hi)
            if s.user is not None:
                s.user.spell_ignored.pop(now.lower(), None)
            return self._update(True)
        if not self.composing and self.spell.wants_tab(ev):  # English mode: Tab replaces with the correction
            self._reply["replaceBeforeCaret"] = cmd = self.spell.accept()
            self._spell_hint()
            self._typed_replaced(cmd)
            if self.on_commit is not None:
                self.on_commit()
            return True
        if km.pick_enabled and k == self.cfg.pick_key:
            if not s.picking and self.composing:
                s.pick_begin()
                self._set_page_for(s.highlight)
            return self._update(True)
        if s.picking:
            return self._on_pick_key(ev)
        g = km.match("global", ev)
        if g == "toggle_english":
            self._toggle_english()
            return self._update(True)
        if not self.composing and g == "undo_learn":
            text = s.undo_commit()
            self._just_committed = False
            if text:
                self._message(f"已撤銷「{text}」的學習")
                if self.on_commit is not None:  # save it
                    self.on_commit()
            return True
        self._just_committed = False
        if s.candidates is not None and self._on_candidate_key(ev):
            return self._update(True)

        action = km.match("compose", ev)
        if action == "commit":
            self._commit()
        elif action == "cancel":
            if self._offering():  # the first Esc closes only the hint, the next one clears the composition
                self._hint_closed, self._answer_held = True, k
            else:
                s.cancel()
        elif action == "backspace":
            s.backspace()
        elif action == "caret_left":  # the insertion point moves one word at a time; Ctrl moves one character at a time
            s.caret_left()
        elif action == "caret_right":
            s.caret_right()
        elif action == "caret_char_left":
            s.caret_left(word=False)
        elif action == "caret_char_right":
            s.caret_right(word=False)
        elif action == "shrink":
            s.shrink()
        elif action == "extend":
            s.extend()
        elif action == "caret_home":
            s.caret_home()
        elif action == "caret_end":
            s.caret_end()
        elif action == "delete_forward":
            s.delete_forward()
        elif action == "open_candidates":
            s.show_symbols = self.cfg.symbols
            s.symbol_off = frozenset(self.cfg.symbol_off)
            s.show_spelling = self.cfg.spell_candidates
            s.open_candidates()
            self.page = 0
        elif action == "toggle_raw":
            s.toggle_raw()
        elif k in self._SWALLOW or k in (VK_RETURN, VK_ESCAPE, VK_BACK):
            pass  # eaten while composing (a navigation key with no action bound), so the cursor does not leave the composition area
        else:
            ch = self._input_char(ev)
            if ch:
                if not s.keys:
                    self._bind()
                s.type(ch)
        return self._update(True)

    def _on_candidate_key(self, ev: KeyEvent) -> bool:
        """Keys while the candidate list is open; returns False to close the list and handle the key as a normal key."""
        s = self.s
        cands = s.candidates or []
        sel = self.cfg.sel_keys
        ch = ev.char
        if ch and ch in sel and not ev.ctrl:
            i = self._col_start() + sel.index(ch) if self.expanded else self.page * PAGE_SIZE + sel.index(ch)
            if i < len(cands):
                s.select(i)
                self.page = 0
            return True
        action = self.keymap.match("cand", ev)
        size = self._page_size()
        rows = self._rows()
        if action == "cand_left" and not self.expanded:
            action = "page_prev"
        if action == "cand_next":
            s.highlight = min(s.highlight + 1, len(cands) - 1)
        elif action == "cand_prev":
            s.highlight = max(s.highlight - 1, 0)
        elif action == "cand_right":
            if not self.expanded:
                self.expanded = True  # #4: the list becomes a table of columns
            elif self._col_start() + rows < len(cands):
                s.highlight = min(s.highlight + rows, len(cands) - 1)
        elif action == "cand_left":
            if s.highlight < rows:
                self.expanded = False  # in the first column: back to one column
            else:
                s.highlight -= rows
        elif action == "page_next":
            if (self.page + 1) * size < len(cands):
                self.page += 1
                s.highlight = self.page * size
            return True
        elif action == "page_prev":
            if self.page > 0:
                self.page -= 1
                s.highlight = self.page * size
            return True
        elif action == "cand_select":
            s.select(s.highlight)
            self.page = 0
            return True
        elif action == "cand_forget":
            if 0 <= s.highlight < len(cands):
                word = cands[s.highlight].text
                s.forget_candidate(s.highlight)
                self._message(f"已忘記「{word}」")
            return True
        elif action == "cand_close":
            s.close_candidates()
            return True
        else:
            s.close_candidates()
            return False
        self._set_page_for(s.highlight)
        return True

    def _on_pick_key(self, ev: KeyEvent) -> bool:
        s = self.s
        k = ev.key_code
        sel = self.cfg.sel_keys
        ch = chr(k) if 0x30 <= k <= 0x39 or 0x41 <= k <= 0x5A else ""  # while Alt is held, charCode is often 0, so use the key code
        action = self.keymap.match("pick", ev, ignore_alt=True)
        rows, n = self._rows(), len(s.candidates or ())
        if ch and ch.lower() in sel.lower() and action is None:
            base = self._col_start() if self.expanded else self.page * PAGE_SIZE
            s.pick_to(base + sel.lower().index(ch.lower()))
        elif action == "pick_next":
            s.pick_move(1)
        elif action == "pick_prev":
            s.pick_move(-1)
        elif action == "pick_right":  # like → in the candidate list (#4): expand, then the next column
            if not self.expanded:
                self.expanded = True
            elif self._col_start() + rows < n:
                s.pick_move(min(rows, n - 1 - s.highlight))
        elif action == "pick_left":
            if not self.expanded:
                s.pick_move(-1)
            elif s.highlight < rows:
                self.expanded = False
            else:
                s.pick_move(-rows)
        elif action == "pick_cancel":
            s.pick_cancel()
        self._set_page_for(s.highlight)
        return self._update(True)

    def filter_key_up(self, ev: KeyEvent) -> bool:
        if ev.key_code == self._answer_held:
            return True
        if ev.key_code in (VK_SHIFT, VK_CONTROL) and self._shift_tap:
            return True
        if ev.key_code == self.cfg.pick_key and self.s.picking:
            return True  # eat the Alt release, so the menu bar of the launched program does not open
        if ev.key_code in (VK_SHIFT, VK_CONTROL) and self._ghost_cleared and self._ghost_en:
            self._ghost_cleared = False
            self._reply["ghostHint"], self._reply["spellHint"] = self._ghost_en, self.spell.shown
        return False

    def on_key_up(self, ev: KeyEvent) -> bool:
        self._bind_again()
        if ev.key_code == self._answer_held:
            self._answer_held = None
            return True
        if ev.key_code in (VK_SHIFT, VK_CONTROL) and self._shift_tap:
            self._shift_tap = False
            self._toggle_english()
            return self._update(True)
        if ev.key_code == self.cfg.pick_key and self.s.picking:
            self.s.pick_commit()
            self.page = 0
            return self._update(True)
        return False

    # ---- actions ----

    def _learn_hint_taken(self) -> None:
        """Tab took the English hint: learned as accepted (completion.py); a correction also as what the typed word turns into."""
        hint, self._en_hint = self._en_hint, None
        u = self.s.user
        if hint is None or u is None or not self.s.learning:
            return
        typed, word, is_fix = hint
        u.completion.shown(word, True, word)  # (what the typed word became is learned at the commit: _learn_english)

    def _learn_english(self, words: list[str], typed: list[tuple[str, str]] = ()) -> None:
        """After a commit: every English word is learned (completion.py; undone with the commit), a word that was typed as something
        else (a correction taken with Tab or picked from the candidate list: tomor -> tumor), and a hint shown but not taken."""
        u = self.s.user
        if u is None:
            return
        model, lex = u.completion, self.s.engine.en_words
        for raw, final in typed:
            if (raw.isascii() and raw.isalpha() and final.replace("'", "").isalpha() and final.isascii()
                    and not final.lower().startswith(raw.lower())):
                u._undo.append(model.observe_typed(lex, raw, final))
        hint, self._en_hint = self._en_hint, None
        start = len(u._undo)
        for w in words:
            if w.replace("'", "").isalpha() and w.isascii():
                start = len(u._undo)
                u._undo.append(model.observe_word(lex, w, hint is not None and hint[2] and hint[0] == w))
        if hint is not None and hint[1] not in words:
            u._undo.append(model.shown(hint[1], False, words[-1] if words else ""))
            if hint[0] in words:  # kept as typed
                u._undo.append(model.observe_declined(lex, hint[0]))
        u._undo[start:] = [once_only(f) for f in u._undo[start:]]
        self.spell.finished = (words[-1], u._undo[start:]) if words else None  # (it may go on: environ, then ment)

    def _learn_chinese(self, segments: list[tuple[int, list[str] | None]], before: list[str]) -> None:
        """After a commit: what the Chinese completion learns (completion.learn_chinese; undone with the commit), with every
        completion shown and not taken while composing."""
        from ..completion import learn_chinese

        hints, self._zh_shown, self._zh_hint = self._zh_shown, {}, None
        u = self.s.user
        if u is None:
            return
        u._undo.extend(learn_chinese(u.completion, self.s.engine.zh_words, segments, hints.values(), before))

    def _commit(self) -> None:
        if not self.s.keys:
            return
        learn = self.s.learning = not self.practicing()
        if learn:
            self._note_ignored_fixes()
        left = self.s.letters_before()  # an English word begun in the document is one word with what follows
        en = [(left if seg.start == 0 else "", self.s.keys[seg.start:seg.end], seg.text) for seg in self.s.segments() if seg.kind == "en"]
        words = [a + text for a, _, text in en]
        typed = [(a + keys, a + text) for a, keys, text in en]
        zh_before = [b for _, b, _ in self.s.zh_before()]
        zh = zh_segments(self.s.segments())
        text = self.s.text
        try:
            text = self.s.commit()
        except Exception:  # learning or logging failed: the text still goes to the program
            log.exception("Learning from a commit failed")
            self.s.reset()
        self._reply["commitString"] = text
        self._typed = self.s.text_before()[-TAIL:]
        self._just_committed = learn
        self.page = 0
        if not learn:
            self._en_hint = None
            self._zh_shown = {}
            return
        try:
            if left and en and en[0][0]:
                self.spell.take_back(left)
            self._learn_english(words, typed)
            self._learn_chinese(zh, zh_before)
        except Exception:
            log.exception("Learning English words failed")
        try:
            if self.on_commit is not None:
                self.on_commit()
            if words and self.on_words is not None:
                undo, done = self.s.user._undo if self.s.user is not None else [], self.spell.finished
                start = len(undo)
                self.on_words(words)
                if len(words) == 1 and done is not None:  # (how often it was seen: wordask.py)
                    undo[start:] = [once_only(f) for f in undo[start:]]
                    done[1].extend(undo[start:])
        except Exception:
            log.exception("Follow-up of a commit failed")

    def _put_phrase(self) -> None:
        """Tab on a trigger: what was typed before it is committed as usual, and the phrase goes straight to the program."""
        s = self.s
        start, _, text = self._phrase
        s.cut_tail(start)
        if s.keys:
            self._commit()
        else:
            s.reset()
        self._reply["commitString"] = self._reply.get("commitString", "") + text
        self._just_committed = False
        s.left_position()
        self._forget_typed()
        s.recent.lost()  # what was committed before is no longer right before the caret

    # ---- spelling hints during composition ----

    def _ignored(self, word: str) -> bool:
        from .spellhint import IGNORE_LIMIT

        u = self.s.user
        return u is not None and u.spell_ignored.get(word.lower(), 0) >= IGNORE_LIMIT

    def _offering(self) -> bool:
        """Composing: Tab would take a hint (the small window or the faint text)."""
        return any(h is not None for h in (self._fix, self._complete, self._symbol, self._zh_hint, self._phrase))

    def _compose_hint(self) -> None:
        """Update the hint next to the cursor. A failure here only loses the hint: an error that leaves on_key_down makes the server drop the composition."""
        if self._hint_closed:
            self._hint_closed = False
            self._no_hint()
            return
        try:
            self._find_hint()
        except Exception:
            log.exception("The hint next to the cursor failed")
            self._no_hint()

    def _no_hint(self) -> None:
        self._fix = self._complete = self._symbol = self._ghost = self._zh_hint = self._phrase = None  # (_en_hint stays: not taken, which is learned)
        if self.spell.shown:
            self.spell.shown = self._reply["spellHint"] = ""

    def _find_hint(self) -> None:
        """The current segment is a misspelled English word: show "teh → the　Tab" next to the cursor (the DLL's spellHint, the same small window as in English mode)."""
        s = self.s
        self._fix, self._complete, self._symbol, text = None, None, None, ""
        self._en_hint = self._ghost = self._zh_hint = self._phrase = None
        if not s.keys:
            self._zh_shown = {}  # the composition was cleared (Esc, deleted): nothing to learn from its hints
        if self.custom_dll and s.keys and s.candidates is None and s.caret_pos() == len(s.keys) and (ps := self._phrases()):
            self._phrase = phrases.in_composition(ps, s.keys, s.segments())
        if self._phrase is not None:
            text = phrases.hint(*self._phrase[1:])
        elif self.custom_dll and not self.english and s.keys and s.candidates is None:
            seg = s.current_segment()
            # English and Chinese completion (and English correction) are one model (completion.py); corrections inside code snippets as before
            en = s.english_hint(self.cfg.spell_tab, self.cfg.complete_en)
            extra, found = None, None
            if en is not None:
                typed, new, is_fix, whole = en
                last = s.segments()[-1].text
                self._en_hint = (typed, whole, is_fix)  # the word typed, what it becomes
                if is_fix or not new.startswith(last):  # Tab changes what is there: the small window (faint text only adds)
                    found = (last, new)
                else:
                    extra = new[len(last):]
            else:
                # Chinese: the word being typed, by reading (completion.py)
                zh = s.chinese_hint() if self.cfg.complete_zh else None
                if zh is not None:
                    self._zh_hint = zh
                    self._zh_shown[(zh[0], zh[3])] = (-zh[6] if zh[6] else zh[0], zh[3], zh[4])
                    _, shown, word = zh[:3]
                    if word.startswith(shown):
                        extra = word[len(shown):]
                    else:  # Tab changes what is shown (迫不 shown as 破布): the small window
                        text = f"{shown} → {word}　Tab"
                seg_now = s.segments()[-1] if s.segments() else None
                if self.cfg.spell_tab and seg_now is not None and seg_now.kind == "code":
                    found = s.spelling_fix(self._ignored)
            if text:
                pass
            elif extra:
                self._complete = extra
                if self.ghost and s.caret_text_pos() == len(s.text):
                    self._ghost = extra  # drawn faint after the composition (_update)
                else:
                    text = f"{s.segments()[-1].text}{extra}　Tab"
            elif found is not None and seg is not None:
                self._fix = found
                if self._en_hint is None:  # code snippets: a correction not taken twice is not offered again (English words: completion.py learns)
                    self._hinted[found[0]] = found[1]
                text = f"{seg.text} → {found[1]}　Tab"
                if self._en_hint is not None and len(self._en_hint[0]) > len(seg.text):  # begun in the document: the whole word
                    text = f"{self._en_hint[0]} → {self._en_hint[1]}　Tab"
            elif self.cfg.spell_tab:
                s.show_symbols, s.symbol_off = self.cfg.symbols, frozenset(self.cfg.symbol_off)
                self._symbol = s.symbol_fix(self._ignored)
                if self._symbol is not None:
                    now, new = self._symbol[:2]
                    self._offered[now] = new
                    text = f"{new}　Tab"
        elif self.cfg.explain_candidates and self.custom_dll and s.candidates and s.user is not None:
            # candidate explanations (history.py): why the highlighted candidate is ranked here; the DLL places the small window beside the candidate window when picking
            from ..history import explain

            c = s.candidates[min(s.highlight, len(s.candidates) - 1)]
            text = explain(s.user, c.text, s._prev_of(c), c.typo) or ""
        if text != self.spell.shown:
            self.spell.shown = text
            self._reply["spellHint"] = text

    def _note_ignored_fixes(self) -> None:
        """When committed, the misspelled form was still there: record one "not accepted" (if the same word is not accepted twice in a row, no more hints; shared with English mode)."""
        u = self.s.user
        if u is not None and self._hinted:
            words = {m for seg in self.s.segments() for m in re.findall(r"[A-Za-z]+", seg.text)}
            for w in self._hinted:
                if w in words:
                    u.spell_ignored[w.lower()] = u.spell_ignored.get(w.lower(), 0) + 1
        self._hinted = {}
        if u is not None and self._offered:
            out, names = self.s.text, {seg.text for seg in self.s.segments()}
            for now, text in self._offered.items():
                if text not in out and (now in names or now in out):  # committed as it was
                    u.spell_ignored[now.lower()] = u.spell_ignored.get(now.lower(), 0) + 1
        self._offered = {}

    # ---- automatic questions ----

    def ask(self, question) -> None:
        """Show the question next to the cursor (PIME's message window; it disappears by itself after TIMEOUT seconds)."""
        from .askrate import TIMEOUT

        if self._ask is not None:
            self.ask_done("ignored")
        self._ask = question
        self._message(question.text, duration=int(TIMEOUT))

    def _ask_key(self, ev: KeyEvent) -> str | None:
        """F1 / F2 / F3 (without a modifier; on a Mac also Option+1 / 2 / 3) are answers, Esc closes the question ("ignored"); after the time limit they do not count."""
        from .askrate import TIMEOUT

        answers = MAC_ANSWER_KEYS if ON_MAC and ev.alt else {**ANSWER_KEYS, VK_ESCAPE: "ignored"}
        if ev.ctrl or ev.shift or (ev.alt and not ON_MAC) or ev.key_code not in answers:
            return None
        if time.time() - self._ask.asked_at > TIMEOUT + 1:
            return None
        return answers[ev.key_code]

    def ask_done(self, answer: str) -> None:
        q, self._ask = self._ask, None
        if q is None:
            return
        self._hide_pending = True
        if answer != "ignored":
            replies = q.replies or {"bad": "謝謝，會優先改善這類問題", "ok": "謝謝，知道了", "mute": "好，這類不再問"}
            self._message(replies[answer])
        if self.on_answer is not None:
            self.on_answer(q, answer)

    def _abandon(self) -> None:
        """Leaving the input method or closing the keyboard: after composition ends the text stays in the document; not learned (the user did not confirm it)."""
        self.s.reset()
        self._zh_shown = {}
        self._forget_typed()
        self.page = 0

    def _toggle_english(self, notify: bool = True) -> None:
        if self.composing:
            self._commit()
        self.english = not self.english
        self._phrase_en = None
        self._watch.reset()
        self._spell_off()
        if self.modes is not None and self.app_lookup is not None:
            self.modes.set(self.app_lookup(), self.english)
        if notify:
            self._message("英數" if self.english else "中文", 1)
        if self.icon_dir:
            self._reply["changeButton"] = [self._mode_button()]

    def _mode_button(self) -> dict:
        """iconFollows: our DLL changes 「中」 by itself when the theme color changes (icons.publish); English is not followed."""
        return {"id": "windows-mode-icon", "icon": self._mode_icon(), "iconFollows": "" if self.english else icons.followed()}

    def _mode_icon(self) -> str:
        new = "-new" if self._badge else ""  # a downloaded new version is waiting: the same icon with a dot in the top right corner
        if not self.english:
            return icons.mode_icon(os.path.join(self.icon_dir, f"chi{new}.ico"), self.cfg.accent_color)
        # English is an open box: the text color must be the reverse of the taskbar (it is resent on every focus change, so it catches up quickly after a theme change)
        return icons.mode_icon(os.path.join(self.icon_dir, f"eng-{'light' if taskbar_is_light() else 'dark'}{new}.ico"))

    def _check_badge(self) -> bool:
        """Whether the "new version" dot has to appear or go away; looked at once a second at most (it looks for the downloaded file).
        When it changes, chi.txt changes too, so the 「中」 of every program follows (icons.publish)."""
        now = time.monotonic()
        if now - self._badge_checked < 1:
            return False
        self._badge_checked = now
        try:
            badge = bool(self.update_ready())
        except Exception:  # only a dot: never worth failing a keystroke
            log.exception("Checking for a ready update failed")
            return False
        if badge == self._badge:
            return False
        self._badge = badge
        if sys.platform == "win32":
            icons.publish(os.path.join(self.icon_dir, "chi-new.ico" if badge else "chi.ico"), self.cfg.accent_color)
        return True

    def _update_note(self) -> str:
        """Mac has no taskbar icon to put the "new version" dot on: it is said once near the caret instead, after a key that leaves nothing
        composed (something was just committed), when no question is showing. Looked at once a second at most."""
        if self.composing or self._hide_pending or self.practicing():
            return ""
        now = time.monotonic()
        if now - self._announce_checked < 1:
            return ""
        self._announce_checked = now
        try:
            version = self.announce_update()
        except Exception:  # only a note: never worth failing a keystroke
            log.exception("Checking for a ready update failed")
            return ""
        return f"新版本 {version} 已下載，在輸入法選單裡安裝" if version else ""

    def _message(self, text: str, duration: int = 2) -> None:
        self._reply["showMessage"] = {"message": text, "duration": duration}

    def reading(self) -> str:
        """Raw input: shows only the current segment (the one just typed, or where the cursor is); showing the whole sentence would keep growing as you type.

        Chinese segments show the Bopomofo actually typed (including corrected ones); English and everything else is shown as typed.
        """
        keys = self.s.keys
        parts = []
        seg = self.s.current_segment()
        for seg in [seg] if seg is not None else []:
            raw = keys[seg.start : seg.end]
            if seg.kind == "space":
                continue
            if seg.kind in ("en", "raw", "code"):
                parts.append(raw)
            else:  # between syllables (after a tone): break here
                bpmf = keys_to_display(raw)
                parts.append("".join(c + " " if c in TONE_MARKS else c for c in bpmf).strip())
        return " ".join(p for p in parts if p)

    def _set_page_for(self, index: int) -> None:
        self.page = max(index, 0) // self._page_size()

    def _page_size(self) -> int:
        return self._rows() * GRID_COLS if self.expanded else PAGE_SIZE

    def _rows(self) -> int:
        return max(1, len(self.cfg.sel_keys))

    def _col_start(self) -> int:
        """Expanded: the index of the first candidate in the highlighted column (the selection keys pick in this column)."""
        return self.s.highlight - self.s.highlight % self._rows()

    # ---- replies: the full composition state is sent every time ----

    def _update(self, ret: bool) -> bool:
        s = self.s
        if self._ui_version != self.cfg.version:  # settings file changed: resend the appearance, and set the candidate window up again
            self._reply["customizeUI"] = {**self.cfg.ui(), **self._reply.get("customizeUI", {})}
            self._ui_version = self.cfg.version
            self._window = ""
        if not s.keys:
            self.preview = None
            self._reply["compositionString"] = ""
            self._reply["compositionCursor"] = 0
            self._reply["showCandidates"] = False
            self._window = self._reading = ""
            if self._fix is not None or self._complete is not None or self._symbol is not None or self._phrase is not None or (not self.english and self.spell.shown):
                self._hinted, self._offered = {}, {}
                self._compose_hint()  # composition ended: hide the hint
            return ret
        self._compose_hint()
        text = s.text
        segs = s.segments()
        policy = s.spacing_policy()
        idx = s.cursor_index()
        self._reply["compositionString"] = text
        self._reply["compositionCursor"] = s.caret_text_pos()
        if self._ghost:  # the completion, faint after the caret; the DLL never commits it (Tab takes it: _complete)
            self._reply["compositionString"] = text + self._ghost
            self._reply["compositionGhost"] = len(text)
        # current segment (themed background, needs the finite-monkime build of the PIME DLL): the character just typed is also the selected segment
        if segs and s.current_segment() is None and s.selection is None:  # the insertion point at the very start: nothing selected
            self._reply["compositionHighlight"] = [0, 0]
        elif segs:
            first = last = idx
            rng = s.selection  # a range picked with Shift+direction may cover several segments: highlight the whole range
            if rng is not None:
                inside = [i for i, g in enumerate(segs) if g.start >= rng[0] and g.end <= rng[1]]
                if inside:
                    first, last = inside[0], inside[-1]
            start = len(render(segs[:first], s.keys, policy))
            end = len(render(segs[: last + 1], s.keys, policy))
            self._reply["compositionHighlight"] = [min(start, len(text)), min(end, len(text))]
        self.preview = (text, self._reply.get("compositionHighlight"))  # trial box in the settings window (api composition.preview)
        if not s.candidates:
            self.expanded = False
        if s.candidates:
            size = self._page_size()
            self._set_page_for(s.highlight)
            if self.expanded:
                self._window = "grid"  # the selection keys and per_row are sent below, with the table
            elif self._window != "cands":
                self._window_mode(self.cfg.sel_keys, cursor=True, per_row=1)
                self._window = "cands"
            page = s.candidates[self.page * size : (self.page + 1) * size]
            # only mark corrected segments when some typed characters are present (if the whole page is corrections, marking them is just noise)
            mark = any(c.kind == "zh" and not c.typo for c in s.candidates)
            style = self.cfg.typo_mark
            items = [_cand_label(c, s.engine, style) if mark else c.text for c in page]
            shaded = [bool(mark and _corrected(c)) for c in page] if style in ("shade", "shade_plus") else []
            at = max(0, s.highlight - self.page * size)
            if self.expanded:
                items, labels, at, cols, shaded = self._table(items, at, shaded)
                self._window_mode(labels, cursor=True, per_row=cols)
            self._reply["candidateList"] = items
            self._reply["candidateShaded"] = shaded  # drawn on a faint background (finite-monkime DLL)
            self._reply["candidateCursor"] = at
            self._reply["showCandidates"] = True
        elif self.cfg.show_reading and not (s.current_segment() is None and s.selection is None):  # (at the very start: nothing to read)
            reading = self.reading()
            if self._window != "reading" or reading != self._reading:
                if self._window != "reading":
                    self._window_mode(" ", cursor=False, per_row=1)  # the pick key is a space, not highlighted: just display
                self._reply["candidateList"] = [reading]
                self._reply["showCandidates"] = True
                self._window, self._reading = "reading", reading
        else:
            self._reply["showCandidates"] = False
            self._window = ""
        return ret

    def _table(self, items: list[str], at: int, shaded: list[bool]) -> tuple[list[str], str, int, int, list[bool]]:
        """Expanded list: the page goes down the columns, but the window lays items out row by row (candPerRow), so reorder them. Only
        the highlighted column gets selection-key labels; the rest are blank (not drawn). PIME shows only as many items as there are
        labels, so the label string covers every cell. Returns (cells, labels, cursor cell, columns,
        shaded cells)."""
        rows, sel = self._rows(), self.cfg.sel_keys
        cols = max(1, -(-len(items) // rows))
        rows_used = min(rows, len(items))
        hc, hr = divmod(at, rows)
        cells, labels, shade = [], [], []
        for r in range(rows_used):
            for c in range(cols):
                k = c * rows + r
                cells.append(items[k] if k < len(items) else "")
                labels.append(sel[r] if c == hc and k < len(items) else " ")
                shade.append(k < len(shaded) and shaded[k])
        return cells, "".join(labels), hr * cols + hc, cols, (shade if shaded else [])

    def _window_mode(self, sel_keys: str, cursor: bool, per_row: int = 1) -> None:
        self._reply["setSelKeys"] = sel_keys
        ui = self._reply.setdefault("customizeUI", {})
        ui["candUseCursor"] = cursor
        ui["candPerRow"] = per_row


def _last_word(text: str) -> str:
    """The English word at the end of text, as spellhint.SpellHint counts one."""
    m = re.search(r"[A-Za-z][A-Za-z0-9_']*\Z", text)  # not $: it also matches before a new line at the end
    return m.group() if m else ""


def _is_tab(ev: KeyEvent) -> bool:
    return ev.key_code == VK_TAB and not (ev.ctrl or ev.alt or ev.shift)


def _corrected(c) -> bool:
    return bool(c.typo and c.kind == "zh" and c.reading)


def _cand_label(c, engine, style: str = "shade") -> str:
    """Characters shown in the candidate list. Corrected candidates are marked so it is visible that they are not typed as-is
    (setting typo_mark): "shade" only a faint background (candidateShaded), "plus" / "shade_plus" with ⁺ after them (折價⁺), "reading" with
    their reading (「我（ㄨㄛˇ）」, up to 3 syllables), "none" not at all."""
    if not _corrected(c):
        return c.text
    if style in ("plus", "shade_plus"):
        return c.text + "⁺"
    if style == "reading" and len(c.reading) <= 3:
        return f"{c.text}（{''.join(engine.true_reading(c))}）"
    return c.text


def taskbar_is_light() -> bool:
    """Whether the taskbar (system) theme is light; if it cannot be read, treat it as dark (the Windows 11 default)."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "SystemUsesLightTheme")[0] == 1
    except OSError:
        return False
