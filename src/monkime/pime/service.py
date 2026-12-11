"""按鍵 -> Session 動作，產生 PIME 回覆。

每個 PIME client（每個載入輸入法的程式）一個 MonkimeService、一個 Session；引擎與使用者模型由 server 共用。
這裡不做任何 I/O，可以直接用假的按鍵事件測試（tests/test_pime.py）。

按鍵對應（DESIGN.md「快捷鍵」）：
- 組字中：Enter 送出、Ctrl+Enter 送出並存成使用者詞、Esc 關閉候選／清空、Backspace、
  ←/→ 在分段間移動、Shift+←/→ 以插入點前的字為一端往左／右選一段（第一下先縮成那個字）、↓ 開啟候選、
  Tab 中文 <-> 原始英文；目前分段是打錯的英文時，游標旁顯示修正、Tab 採用（拼字提示，設定 spell_tab）
- 候選中：1–9 選字、↑/↓ 移動反白、←/→ 或 PageUp/PageDown 換頁、Enter／空白 選反白的、
  Ctrl+Delete 忘記這個學到的詞、其他字元：關閉候選後照常輸入
- 按住 Alt（組字中）：跳出目前分段的候選；按住時 1–9／方向鍵移動反白，放開即確定（沒移動過 = 取消）
- 剛送出後 Ctrl+Backspace：撤銷這次的學習（文字由使用者自己刪）
- 單按 Shift：中文 <-> 英數（組字中會先送出）；Caps Lock 開著時新輸入直接當英數
- Ctrl+標點：全形標點（，。？；、「」，加 Shift：《》：！『』）；[ ] ' 在中文裡是「」、，接在英文／程式碼後面是半形
  （聰明標點，見 engine.FULL_PUNCT）；標點也進組字區，跟著整句一起轉換
"""

from __future__ import annotations

import logging
import os
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from ..bopomofo import KEY_TO_SYMBOL, KEY_TO_TONE, keys_to_display
from ..session import PAGE_SIZE, Session
from ..spacing import SpacingPolicy, render
from .modes import ModeMemory
from .settings import Settings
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

log = logging.getLogger("monkime.pime")

# 注音鍵（大千）：符號鍵、聲調鍵（空白只在組字中才算）
ZH_KEYS = frozenset(KEY_TO_SYMBOL) | (frozenset(KEY_TO_TONE) - {" "})
TONE_MARKS = frozenset("ˉˊˇˋ˙")
# Ctrl+按鍵輸入標點（同微軟注音）：(虛擬鍵碼, 是否按 Shift) -> 標點
VK_OEM_1, VK_OEM_COMMA, VK_OEM_PERIOD, VK_OEM_2 = 0xBA, 0xBC, 0xBE, 0xBF  # ; , . /
ANSWER_KEYS = {0x70: "bad", 0x71: "ok", 0x72: "mute"}  # 自動提問：F1 很卡、F2 還好、F3 這類別再問
VK_OEM_4, VK_OEM_6, VK_OEM_7 = 0xDB, 0xDD, 0xDE  # [ ] '
CTRL_PUNCT = {
    (VK_OEM_COMMA, False): "，", (VK_OEM_PERIOD, False): "。", (VK_OEM_2, False): "？",
    (VK_OEM_1, False): "；", (VK_OEM_7, False): "、", (VK_OEM_4, False): "「", (VK_OEM_6, False): "」",
    (VK_OEM_COMMA, True): "《", (VK_OEM_PERIOD, True): "》", (VK_OEM_2, True): "？",
    (VK_OEM_1, True): "：", (0x31, True): "！", (VK_OEM_4, True): "『", (VK_OEM_6, True): "』",
}
# 工作列中英圖示的右鍵選單（onMenu）：命令 id -> 設定視窗的頁面
ID_SETTINGS, ID_TUTORIAL, ID_KEYS = 10, 11, 12
MENU_PAGES = {ID_SETTINGS: "", ID_TUTORIAL: "tutorial", ID_KEYS: "keys"}
# 標點：不按 Shift、又不是注音鍵的這三個也會開始組字。按鍵照原樣放進組字區，引擎依前文轉成「」、
# 或保留半形（arr[0]、don't；engine.FULL_PUNCT）。
# 按住 Shift 打的符號跟大寫英文一樣照原樣（半形），一定要全形的標點用 Ctrl+按鍵（CTRL_PUNCT）
PUNCT = frozenset("[]'")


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
        # finite-monkime 版 PIME DLL（dll.custom_dll）：官方 DLL 不會替換文字，英數模式就不能吃掉 Tab
        self.custom_dll = custom_dll
        self.cfg = settings or Settings()
        self.icon_dir = icon_dir
        self.app_lookup = app_lookup
        self.on_commit = on_commit
        self.modes = modes
        self.project_lookup = project_lookup  # 前景視窗裡 agent 在做的專案（server.current_projects）
        self.preview: tuple[str, list[int] | None] | None = None  # 目前的組字文字與目前分段（試打區用）
        from .spellhint import SpellHint

        self.spell = SpellHint(session.engine.speller, session.user)  # 英數模式的拼字提示（Tab 替換）
        # 中文模式組字中的拼字提示：目前分段 (分段文字, 修正後)；這次組字提示過的字（送出時沒採用的記一次「沒接受」）
        self._fix: tuple[str, str] | None = None
        self._complete: str | None = None  # 補完：Tab 接在後面的文字（見 complete.py）
        self._hinted: dict[str, str] = {}
        self.english = False
        self.page = 0
        self._shift_tap = False
        self._just_committed = False
        self._window = ""  # 候選視窗目前的用途："" 沒開、"reading" 原始輸入、"cands" 選字
        self._ui_version = -1  # 已經送給 PIME 的外觀設定版本（設定檔改了就重送）
        self._reading = ""  # 候選視窗顯示中的原始輸入
        self._reply: dict = {}
        # 自動提問（askrate.py）：顯示中的問題；on_answer(問題, 回答) 由 Server 設定
        self._ask = None
        self._hide_pending = False  # filterKeyDown 的回覆 PIME 不套用：關訊息要等下一個會套用的回覆
        self.on_answer: Callable | None = None
        self.on_words: Callable[[list[str]], None] | None = None  # 送出的英文分段（問要不要記住沒見過的字）

    # ---- PIME 協定 ----

    def handle(self, msg: dict) -> dict:
        method = msg.get("method")
        self._reply = {}
        ret = None
        success = True
        if method == "filterKeyDown":
            ret = self.filter_key_down(KeyEvent.from_msg(msg))
        elif method == "onKeyDown":
            ret = self.on_key_down(KeyEvent.from_msg(msg))
        elif method == "filterKeyUp":
            ret = self.filter_key_up(KeyEvent.from_msg(msg))
        elif method == "onKeyUp":
            ret = self.on_key_up(KeyEvent.from_msg(msg))
        elif method == "onActivate":
            self.on_activate()
        elif method == "onDeactivate":
            self.ask_done("ignored")
            self._abandon()
            self._spell_off()
        elif method == "onKeyboardStatusChanged":
            if not msg.get("opened", True):
                self._abandon()
        elif method == "onCompositionTerminated":
            # 程式自己結束組字（例如點了別的地方）：文字已留在文件裡，不學習
            self.s.reset()
            self.page = 0
        elif method == "onCommand":
            # 點語言列的中英圖示：PIME 這時沒有編輯工作階段，不能送出文字或顯示訊息
            # （官方 DLL 會當掉，見 DESIGN.md）。組字中就不切換
            cid = msg.get("id")
            if cid == 1 and not self.composing:
                self._toggle_english(notify=False)
            elif cid in MENU_PAGES:
                self.open_settings(MENU_PAGES[cid])
        elif method == "onMenu":
            # 在工作列的中英圖示按右鍵：選單
            ret = [
                {"text": "設定… (&S)", "id": ID_SETTINGS},
                {"text": "新手教學 (&T)", "id": ID_TUTORIAL},
                {"text": "快捷鍵 (&K)", "id": ID_KEYS},
                {},
                {"text": "英數模式" if not self.english else "中文模式", "id": 1},
            ]
        elif method in ("onPreservedKey", "onCompartmentChanged"):
            ret = False if method == "onPreservedKey" else None
        else:
            success = False
        reply = self._reply
        self._reply = {}
        if self._hide_pending and method in ("onKeyDown", "onKeyUp"):
            # 提問結束要關訊息。filterKeyDown 的回覆 PIME 不套用，所以等到 on 的回覆；
            # PIME 先顯示再關閉，同一個回覆有新訊息（回答的謝謝、新的提問）時不能關，新訊息本來就會取代
            if "showMessage" not in reply:
                reply["hideMessage"] = True
            self._hide_pending = False
        if ret is not None:
            reply["return"] = ret
        reply["success"] = success
        reply["seqNum"] = msg.get("seqNum", 0)
        return reply

    @staticmethod
    def open_settings(page: str = "") -> None:
        """開設定視窗（另一個行程；已經開著就叫到前面）。用 pythonw 才不會跳出主控台視窗。"""
        import subprocess
        import sys

        exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if not os.path.exists(exe):
            exe = sys.executable
        args = [exe, "-m", "monkime.pime.settings_ui"] + (["--page", page] if page else [])
        try:
            subprocess.Popen(args, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), close_fds=True)
        except OSError:
            log.exception("開不了設定視窗")

    def _refresh_projects(self) -> None:
        """目前的專案：因專案才加的詞只在這裡有效（learning.UserModel.visible）。開始組字、切回這個程式時查一次。"""
        s = self.s
        if self.project_lookup is None or s.user is None:
            return
        s.user.set_projects(self.project_lookup())
        s.engine.set_project_words(s.user.active_en_words())

    def on_activate(self) -> None:
        self._spell_off()
        self._refresh_projects()
        self._reply["setSelKeys"] = self.cfg.sel_keys
        self._reply["customizeUI"] = {**self.cfg.ui(), "candUseCursor": True}
        self._ui_version = self.cfg.version
        self._window = ""
        if self.modes is not None and self.app_lookup is not None and not self.composing:
            remembered = self.modes.get(self.app_lookup())  # 這個程式上次用的模式
            self.english = remembered if remembered is not None else self.cfg.default_mode == "en"
        if self.icon_dir:
            self._reply["addButton"] = [{
                "id": "windows-mode-icon", "icon": self._mode_icon(), "tooltip": "中英切換（單按 Shift）", "commandId": 1,
            }]

    # ---- 按鍵：filter 決定要不要吃，on 真的處理 ----

    @property
    def composing(self) -> bool:
        return bool(self.s.keys)

    def _input_char(self, ev: KeyEvent) -> str:
        """這個按鍵要放進組字區的字元；不是輸入就回傳空字串。"""
        if ev.ctrl and not ev.alt and self.cfg.ctrl_punct:
            return CTRL_PUNCT.get((ev.key_code, ev.shift), "")
        ch = ev.char
        if not ch or ev.ctrl or ev.alt or ev.is_numpad:
            return ""
        if ch in PUNCT:  # 照原樣放進按鍵，引擎看前文決定是「」、還是半形（聰明標點）
            return ch
        if ch == " ":
            return " " if self.composing else ""
        if ch.isascii() and (ch.isalpha() or ch in ZH_KEYS):
            return ch
        return ch if self.composing else ""  # 其他符號：組字中照放（原樣輸出），否則交給程式

    # 修飾鍵「單按」切換中英：在按下時記住，放開時沒按過別的鍵才算
    _TAP_VK = {"Shift": VK_SHIFT, "LShift": VK_SHIFT, "RShift": VK_SHIFT, "Ctrl": VK_CONTROL}
    _TAP_SIDE = {"LShift": VK_LSHIFT, "RShift": VK_RSHIFT}
    # 組字中沒有綁動作也要吃掉的導覽鍵（避免游標跑到組字區外）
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
            return False
        if self._ask is not None:
            if self._ask_key(ev) is not None:
                return True
            self.ask_done("ignored")  # 按了別的鍵（繼續打字）：算沒回答，按鍵照常處理
        self._shift_tap = False
        if ev.key_code == self.cfg.pick_key:
            if not km.pick_enabled:
                return False  # 關掉「按住選字」：交給程式
            log.debug("輸入法收到選字鍵按下（組字中=%s）", self.composing)
            return self.composing or self.s.picking
        if self.s.picking and not ev.down(self.cfg.pick_key):
            self.s.pick_cancel()  # 沒收到放開（例如 Alt+Tab 切走了）：當作取消
        if self.s.picking:
            return True
        g = km.match("global", ev)
        if g == "toggle_english":
            return True
        if not self.composing:
            if g == "undo_learn" and self._just_committed:
                return True
            if self.english or ev.toggled(VK_CAPITAL):
                return self._english_key(ev)
            self._spell_off()
            return bool(self._input_char(ev))
        # 組字中：Ctrl／Alt 組合只吃有綁動作或會打出標點的，其他交給程式（Ctrl+C 等）
        if (ev.ctrl or ev.alt) and not km.match(self._context(), ev) and not self._input_char(ev):
            return False
        return True

    # ---- 英數模式的拼字提示（見 spellhint.py）----

    def _english_key(self, ev: KeyEvent) -> bool:
        """英數模式：按鍵交給程式，只旁觀目前的字；有修正時吃掉 Tab（on_key_down 替換）。"""
        if not (self.cfg.spell_tab and self.custom_dll):
            self._spell_off()
            return False
        if self.spell.wants_tab(ev):
            return True
        self.spell.words, self.spell.complete = self._complete_words, self.cfg.complete_en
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
        if text is not None:
            self._reply["spellHint"] = text

    def _spell_off(self) -> None:
        self.spell.reset()
        self._spell_hint()

    def on_key_down(self, ev: KeyEvent) -> bool:
        s = self.s
        km = self.keymap
        k = ev.key_code
        if self._ask is not None:
            answer = self._ask_key(ev)
            if answer is not None:
                self.ask_done(answer)
                return True
        if (self.composing and self._fix is not None and s.candidates is None and not s.picking
                and k == VK_TAB and not (ev.ctrl or ev.alt or ev.shift)):  # 組字中：Tab 採用拼字提示
            typed, fixed = self._fix
            self._hinted = {w: f for w, f in self._hinted.items() if f != fixed}
            s.apply_fix(fixed)
            if s.user is not None:
                s.user.spell_ignored.pop(typed.lower(), None)
            return self._update(True)
        if (self.composing and self._complete is not None and s.candidates is None and not s.picking
                and k == VK_TAB and not (ev.ctrl or ev.alt or ev.shift)):  # 組字中：Tab 採用補完
            s.apply_completion(self._complete)
            return self._update(True)
        if not self.composing and self.spell.wants_tab(ev):  # 英數模式：Tab 換成修正
            self._reply["replaceBeforeCaret"] = self.spell.accept()
            self._spell_hint()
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
            return True
        self._just_committed = False
        if s.candidates is not None and self._on_candidate_key(ev):
            return self._update(True)

        action = km.match("compose", ev)
        if action == "commit":
            self._commit()
        elif action == "commit_learn":
            self._commit(learn_phrase=True)
        elif action == "cancel":
            s.cancel()
        elif action == "backspace":
            s.backspace()
        elif action == "caret_left":  # 插入點一次移一個詞；Ctrl 一次一個字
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
            pass  # 組字中吃掉（沒綁動作的導覽鍵），避免游標跑到組字區外
        else:
            ch = self._input_char(ev)
            if ch:
                if not s.keys and s.user is not None:
                    if self.app_lookup is not None:
                        s.user.set_scope(self.app_lookup())
                    s.user.set_session(s.session_id)  # 標點習慣的 session 層（只在記憶體）
                    self._refresh_projects()
                s.type(ch)
        return self._update(True)

    def _on_candidate_key(self, ev: KeyEvent) -> bool:
        """候選開著時的按鍵；回傳 False 表示關閉候選後照一般按鍵處理。"""
        s = self.s
        cands = s.candidates or []
        sel = self.cfg.sel_keys
        ch = ev.char
        if ch and ch in sel and not ev.ctrl:
            i = self.page * PAGE_SIZE + sel.index(ch)
            if i < len(cands):
                s.select(i)
                self.page = 0
            return True
        action = self.keymap.match("cand", ev)
        if action == "cand_next":
            s.highlight = min(s.highlight + 1, len(cands) - 1)
        elif action == "cand_prev":
            s.highlight = max(s.highlight - 1, 0)
        elif action == "page_next":
            if (self.page + 1) * PAGE_SIZE < len(cands):
                self.page += 1
                s.highlight = self.page * PAGE_SIZE
            return True
        elif action == "page_prev":
            if self.page > 0:
                self.page -= 1
                s.highlight = self.page * PAGE_SIZE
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
        ch = chr(k) if 0x30 <= k <= 0x39 or 0x41 <= k <= 0x5A else ""  # Alt 按著時 charCode 常是 0，用鍵碼
        action = self.keymap.match("pick", ev, ignore_alt=True)
        if ch and ch.lower() in sel.lower() and action is None:
            s.pick_to(self.page * PAGE_SIZE + sel.lower().index(ch.lower()))
        elif action == "pick_next":
            s.pick_move(1)
        elif action == "pick_prev":
            s.pick_move(-1)
        elif action == "pick_cancel":
            s.pick_cancel()
        self._set_page_for(s.highlight)
        return self._update(True)

    def filter_key_up(self, ev: KeyEvent) -> bool:
        if ev.key_code in (VK_SHIFT, VK_CONTROL) and self._shift_tap:
            return True
        if ev.key_code == self.cfg.pick_key and self.s.picking:
            return True  # 吃掉 Alt 放開，避免啟動程式的選單列
        return False

    def on_key_up(self, ev: KeyEvent) -> bool:
        if ev.key_code in (VK_SHIFT, VK_CONTROL) and self._shift_tap:
            self._shift_tap = False
            self._toggle_english()
            return self._update(True)
        if ev.key_code == self.cfg.pick_key and self.s.picking:
            self.s.pick_commit()
            self.page = 0
            return self._update(True)
        return False

    # ---- 動作 ----

    def _commit(self, learn_phrase: bool = False) -> None:
        if not self.s.keys:
            return
        self._note_ignored_fixes()
        words = [seg.text for seg in self.s.segments() if seg.kind == "en"]
        text = self.s.commit(learn_phrase=learn_phrase)
        self._reply["commitString"] = text
        self._just_committed = True
        self.page = 0
        if learn_phrase:
            self._message(f"已加入「{text}」")
        if self.on_commit is not None:
            self.on_commit()
        if words and self.on_words is not None and self._ask is None:  # 已經在問感受就不再問
            self.on_words(words)

    # ---- 組字中的拼字提示 ----

    def _ignored(self, word: str) -> bool:
        from .spellhint import IGNORE_LIMIT

        u = self.s.user
        return u is not None and u.spell_ignored.get(word.lower(), 0) >= IGNORE_LIMIT

    def _compose_hint(self) -> None:
        """目前分段是打錯的英文：游標旁顯示「teh → the　Tab」（DLL 的 spellHint，跟英數模式同一個小視窗）。"""
        s = self.s
        self._fix, self._complete, text = None, None, ""
        if self.custom_dll and not self.english and s.keys and s.candidates is None:
            seg = s.current_segment()
            # 補完和拼字修正比誰離打的字近，一樣近時補完優先（兩個都用 Tab；見 complete.py）
            extra = s.completion(en=self.cfg.complete_en, zh=self.cfg.complete_zh)
            found = s.spelling_fix(self._ignored) if self.cfg.spell_tab else None
            if extra and found is not None and seg is not None:
                last = s.segments()[-1].text
                if not prefer_completion(seg.text, last + extra if seg.text == last else None, found[1]):
                    extra = None
            if extra:
                self._complete = extra
                text = f"{s.segments()[-1].text}{extra}　Tab"
            elif found is not None and seg is not None:
                self._fix = found
                self._hinted[found[0]] = found[1]
                text = f"{seg.text} → {found[1]}　Tab"
        elif self.cfg.explain_candidates and self.custom_dll and s.candidates and s.user is not None:
            # 候選說明（history.py）：反白的候選為什麼排在這裡；DLL 選字時把小視窗放在候選視窗旁邊
            from ..history import explain

            c = s.candidates[min(s.highlight, len(s.candidates) - 1)]
            text = explain(s.user, c.text, s._prev_of(c), c.typo) or ""
        if text != self.spell.shown:
            self.spell.shown = text
            self._reply["spellHint"] = text

    def _note_ignored_fixes(self) -> None:
        """送出時還留著打錯的寫法：記一次「沒接受」（同一個字連續兩次就不再提示，跟英數模式共用）。"""
        u = self.s.user
        if u is not None and self._hinted:
            words = {m for seg in self.s.segments() for m in re.findall(r"[A-Za-z]+", seg.text)}
            for w in self._hinted:
                if w in words:
                    u.spell_ignored[w.lower()] = u.spell_ignored.get(w.lower(), 0) + 1
        self._hinted = {}

    # ---- 自動提問 ----

    def ask(self, question) -> None:
        """在游標旁顯示問題（PIME 的訊息視窗，TIMEOUT 秒後自己消失）。"""
        from .askrate import TIMEOUT

        if self._ask is not None:
            self.ask_done("ignored")
        self._ask = question
        self._message(question.text, duration=int(TIMEOUT))

    def _ask_key(self, ev: KeyEvent) -> str | None:
        """F1／F2／F3（不按修飾鍵）是回答；過了時間就不算。"""
        from .askrate import TIMEOUT

        if ev.ctrl or ev.alt or ev.shift or ev.key_code not in ANSWER_KEYS:
            return None
        if time.time() - self._ask.asked_at > TIMEOUT + 1:
            return None
        return ANSWER_KEYS[ev.key_code]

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
        """離開輸入法、關閉鍵盤：組字結束後文字會留在文件裡；不學習（使用者沒有確認過）。"""
        self.s.reset()
        self.page = 0

    def _toggle_english(self, notify: bool = True) -> None:
        if self.composing:
            self._commit()
        self.english = not self.english
        self._spell_off()
        if self.modes is not None and self.app_lookup is not None:
            self.modes.set(self.app_lookup(), self.english)
        if notify:
            self._message("英數" if self.english else "中文", 1)
        if self.icon_dir:
            self._reply["changeButton"] = [{"id": "windows-mode-icon", "icon": self._mode_icon()}]

    def _mode_icon(self) -> str:
        if not self.english:
            return os.path.join(self.icon_dir, "chi.ico")
        # 英數是空心框：字的顏色要跟工作列深淺相反（每次換焦點都會重送，所以換佈景主題後很快就跟上）
        return os.path.join(self.icon_dir, "eng-light.ico" if taskbar_is_light() else "eng-dark.ico")

    def _message(self, text: str, duration: int = 2) -> None:
        self._reply["showMessage"] = {"message": text, "duration": duration}

    def reading(self) -> str:
        """原始輸入：只顯示目前分段（剛打的或游標所在的那段），整句都顯示的話越打越長。

        中文段顯示實際打的注音（含被校正的段），英文與其他照打的顯示。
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
            else:  # 音節之間（聲調後面）斷開
                bpmf = keys_to_display(raw)
                parts.append("".join(c + " " if c in TONE_MARKS else c for c in bpmf).strip())
        return " ".join(p for p in parts if p)

    def _set_page_for(self, index: int) -> None:
        self.page = max(index, 0) // PAGE_SIZE

    # ---- 回覆：每次都送完整的組字狀態 ----

    def _update(self, ret: bool) -> bool:
        s = self.s
        if self._ui_version != self.cfg.version:  # 設定檔改了：重送外觀，候選視窗也重新設定一次
            self._reply["customizeUI"] = {**self.cfg.ui(), **self._reply.get("customizeUI", {})}
            self._ui_version = self.cfg.version
            self._window = ""
        if not s.keys:
            self.preview = None
            self._reply["compositionString"] = ""
            self._reply["compositionCursor"] = 0
            self._reply["showCandidates"] = False
            self._window = self._reading = ""
            if self._fix is not None or self._complete is not None or (not self.english and self.spell.shown):
                self._hinted = {}
                self._compose_hint()  # 組字結束：關掉提示
            return ret
        self._compose_hint()
        text = s.text
        segs = s.segments()
        policy = s.user.spacing_policy() if s.user is not None else SpacingPolicy()
        idx = s.cursor_index()
        self._reply["compositionString"] = text
        self._reply["compositionCursor"] = s.caret_text_pos()
        # 目前分段（主題色底，需要 finite-monkime 版的 PIME DLL）：剛打的字也是被選著的那段
        if segs:
            first = last = idx
            rng = s.selection  # Shift+方向選的範圍可能是好幾個分段：整段反白
            if rng is not None:
                inside = [i for i, g in enumerate(segs) if g.start >= rng[0] and g.end <= rng[1]]
                if inside:
                    first, last = inside[0], inside[-1]
            start = len(render(segs[:first], s.keys, policy))
            end = len(render(segs[: last + 1], s.keys, policy))
            self._reply["compositionHighlight"] = [min(start, len(text)), min(end, len(text))]
        self.preview = (text, self._reply.get("compositionHighlight"))  # 設定視窗的試打區（api composition.preview）
        if s.candidates:
            if self._window != "cands":
                self._window_mode(self.cfg.sel_keys, cursor=True)
                self._window = "cands"
            page = s.candidates[self.page * PAGE_SIZE : (self.page + 1) * PAGE_SIZE]
            # 有照打的字時才標出校正過的（整頁都是校正時標了只是雜訊）
            mark = any(c.kind == "zh" and not c.typo for c in s.candidates)
            self._reply["candidateList"] = [_cand_label(c, s.engine) if mark else c.text for c in page]
            self._reply["candidateCursor"] = max(0, s.highlight - self.page * PAGE_SIZE)
            self._reply["showCandidates"] = True
        elif self.cfg.show_reading:
            reading = self.reading()
            if self._window != "reading" or reading != self._reading:
                if self._window != "reading":
                    self._window_mode(" ", cursor=False)  # 選字鍵空白、不反白：只是顯示
                self._reply["candidateList"] = [reading]
                self._reply["showCandidates"] = True
                self._window, self._reading = "reading", reading
        else:
            self._reply["showCandidates"] = False
            self._window = ""
        return ret

    def _window_mode(self, sel_keys: str, cursor: bool) -> None:
        self._reply["setSelKeys"] = sel_keys
        self._reply.setdefault("customizeUI", {})["candUseCursor"] = cursor


def _cand_label(c, engine) -> str:
    """選字清單上顯示的字：校正過的候選附上正確讀音（「我（ㄨㄛˇ）」），看得出不是照打的。"""
    if not (c.typo and c.kind == "zh" and c.reading and len(c.reading) <= 3):
        return c.text
    return f"{c.text}（{''.join(engine.true_reading(c))}）"


def taskbar_is_light() -> bool:
    """工作列（系統）是不是淺色；讀不到就當深色（Windows 11 預設）。"""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "SystemUsesLightTheme")[0] == 1
    except OSError:
        return False
