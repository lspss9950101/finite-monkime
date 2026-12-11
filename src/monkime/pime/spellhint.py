"""英數模式的拼字提示：打錯的英文字在小視窗顯示修正，Tab 直接替換。

英數模式的按鍵直接交給程式（不組字），所以這裡只「旁觀」：記下目前這個字打了什麼。
- 打錯（spell.Speller.correction 有把握）就送 spellHint 給 DLL，在游標旁顯示「teh → the　Tab」
- 這時按 Tab：吃掉 Tab，送 replaceBeforeCaret {expect, text}；DLL 先確認游標前面真的是 expect 才換
  （點到別的地方、游標移走時文字對不起來，就什麼都不做，不會刪錯字）
- 不理它（打空白、標點繼續打）：記一次「沒接受」；同一個字連續兩次沒接受，以後就不提示（使用者自己的寫法）
- 打到一半的字是專案用詞或使用者英文詞的開頭：一樣顯示、Tab 補完（complete.py；設定 complete_en）。
  跟拼字修正比誰離打的字近，一樣近時補完優先

需要 finite-monkime 版的 PIME DLL：官方 DLL 不認得 spellHint、replaceBeforeCaret，吃掉的 Tab 就白吃了，
所以偵測到官方 DLL 時整個關掉（service.custom_dll，見 dll.py），Tab 照常交給程式。
"""

from __future__ import annotations

from ..complete import complete_en, prefer_completion
from ..learning import UserModel
from ..spell import Speller
from .keys import VK_BACK, VK_DELETE, VK_TAB, KeyEvent

IGNORE_LIMIT = 2  # 同一個字沒接受幾次就不再提示


class SpellHint:
    def __init__(self, speller: Speller, user: UserModel | None):
        self.speller = speller
        self.user = user
        self.word = ""
        self.fix: str | None = None
        self.shown = ""  # 目前顯示的提示（"" 沒顯示）
        self.completing = False  # fix 是補完（不是修正）：沒接受不記
        self.words = None  # 補完的來源：() -> 專案用詞＋使用者英文詞
        self.complete = False  # 設定 complete_en

    def reset(self) -> None:
        self.word, self.fix, self.completing = "", None, False

    def wants_tab(self, ev: KeyEvent) -> bool:
        return ev.key_code == VK_TAB and self.fix is not None and not (ev.ctrl or ev.alt or ev.shift)

    def feed(self, ev: KeyEvent) -> None:
        """英數模式下每個按下的鍵（要交給程式的）都送進來。"""
        ch = ev.char
        if ev.ctrl or ev.alt:
            self.reset()  # Ctrl+Backspace、Ctrl+←、快捷鍵：不知道文字變怎樣了
        elif ev.key_code == VK_BACK:
            self.word = self.word[:-1]
        elif ch and ch.isascii() and (ch.isalpha() or (ch in "'_" and self.word) or (ch.isdigit() and self.word)):
            self.word += ch
        elif ev.key_code == VK_DELETE or ch or ev.key_code:
            self._finish()
        self.fix = self._suggest()

    def _finish(self) -> None:
        if self.fix is not None and not self.completing and self.user is not None:  # 提示了但沒接受
            w = self.word.lower()
            self.user.spell_ignored[w] = self.user.spell_ignored.get(w, 0) + 1
        self.reset()

    def _suggest(self) -> str | None:
        self.completing = False
        w = self.word.rstrip("'")
        if len(w) < 2 or w != self.word:
            return None
        done = complete_en(w, self.words()) if self.complete and self.words is not None else None
        fix = None
        if w.isalpha() and not (self.user is not None and self.user.spell_ignored.get(w.lower(), 0) >= IGNORE_LIMIT):
            fix = self.speller.correction(w)
        if prefer_completion(w, done, fix):  # 離打的字近的優先，一樣近時記過的詞優先
            self.completing = True
            return w + done[len(w):]  # 打了的部分照打的大小寫
        return fix

    def accept(self) -> dict:
        """按了 Tab：回傳給 DLL 的替換指令。"""
        cmd = {"expect": self.word, "text": self.fix}
        if self.user is not None and not self.completing:
            self.user.spell_ignored.pop(self.word.lower(), None)
        self.reset()
        return cmd

    def hint_update(self) -> str | None:
        """提示有變才回傳新的內容（"" 表示關掉）。"""
        text = "" if not self.fix else f"{self.fix}　Tab" if self.completing else f"{self.word} → {self.fix}　Tab"
        if text == self.shown:
            return None
        self.shown = text
        return text
