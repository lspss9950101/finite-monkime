"""PIME 後端主程式：python -m monkime.pime.server

協定（PIMELauncher）：
- 請求：一行一個 "<client_id>|<JSON>"
- 回覆：一行一個 "PIME_MSG|<client_id>|<JSON>"
- 第一個請求是 {"method": "init", "id": <輸入法 GUID>, ...}；{"method": "close"} 表示 client 離開

每個 client（每個載入輸入法的程式）一個 Session；引擎與使用者模型共用。
使用者模型存在 %APPDATA%\\finite-monkime\\user_model.sqlite（見 store.py；送出後最多 10 秒內只寫變動的項目，每天留一份備份）。
記錄檔在 %LOCALAPPDATA%\\finite-monkime\\pime.log。
本機 API（設定視窗、MCP 橋接用）：named pipe，見 monkime/pipe.py 與 api.py。
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import sys
import threading
import time
import traceback
from pathlib import Path

from ..dictionary import Dictionary
from ..engine import Engine
from ..english import EnglishLexicon
from ..learning import UserModel
from ..lm import BigramLM
from ..session import Session
from ..store import UserStore, open_user_model
from . import winctx
from .agents import AgentRegistry
from .althook import VK_F24, AltHook
from .service import MonkimeService
from .modes import ModeMemory
from .settings import Settings, SettingsFile

log = logging.getLogger("monkime.pime")
SAVE_INTERVAL = 10.0


def data_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "finite-monkime"


def log_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "finite-monkime"


class Shared:
    """所有 client 共用：引擎、使用者模型、存檔。"""

    def __init__(self, engine: Engine, user: UserModel, store: UserStore | None):
        from ..typinglog import TypingLog, version_tag

        self.engine = engine
        self.user = user
        self.store = store
        # 打字紀錄（統計與值得分析的問題）；main() 換成有存檔的
        self.typing_log = TypingLog(None, version_tag(lm=engine.lm is not None, rerank=engine.reranker is not None))
        self._asker = None
        self.dirty = False
        self.last_save = time.monotonic()
        # 按鍵處理（主執行緒）與本機 API（pipe 的執行緒）共用；RLock：API 裡會再呼叫 mark_dirty 等
        self.lock = threading.RLock()
        self.sync_words()

    def sync_words(self) -> None:
        """使用者／專案的英文詞交給引擎（中文詞引擎直接從使用者模型查）；因專案才加的只算目前專案的。"""
        self.engine.set_project_words(self.user.active_en_words())

    @property
    def asker(self):
        """自動提問的策略（狀態存在 typing_log；換了 typing_log 就重建）。"""
        from .askrate import AskPolicy

        if self._asker is None or self._asker.log is not self.typing_log:
            self._asker = AskPolicy(self.typing_log)
        return self._asker

    def replace_user(self, new: UserModel) -> None:
        """整份換掉使用者模型（匯入、還原、重設）。原地換內容：所有 Session 拿的是同一個物件。"""
        version = self.user.version + 1 + new.version  # 一定變大，引擎快取才會失效
        scope, history_on = self.user.scope, self.user.history_on
        self.user.__dict__.update(new.__dict__)
        self.user.version = version
        self.sync_words()
        self.user.scope, self.user.history_on = scope, history_on
        if self.store is not None:
            self.store.save(self.user, full=True)
        self.dirty = False
        self.last_save = time.monotonic()

    @classmethod
    def load(cls, db_path: Path | None = None, legacy_json: Path | None = None) -> Shared:
        t = time.perf_counter()
        d = Dictionary.load()
        lm = BigramLM.load()
        reranker = None
        try:
            from ..rerank import Reranker

            reranker = Reranker.load()
        except Exception:
            log.exception("載入重排模型失敗，不用重排")
        engine = Engine(d, EnglishLexicon.load(), lm=lm, reranker=reranker)
        store, user = (None, UserModel()) if db_path is None else open_user_model(db_path, legacy_json)
        log.info(
            "引擎載入 %.1f 秒（通用語言模型：%s，重排：%s）",
            time.perf_counter() - t, lm is not None, reranker is not None,
        )
        if lm is None:
            log.warning("找不到 data/chinese/bigram.tsv：沒有上下文，選字只看單詞頻率。執行 scripts/build_bigram.py 產生")
        return cls(engine, user, store)

    def mark_dirty(self) -> None:
        self.dirty = True
        self.maybe_save()

    def maybe_save(self, force: bool = False) -> None:
        if not self.dirty or self.store is None:
            return
        if not force and time.monotonic() - self.last_save < SAVE_INTERVAL:
            return
        try:
            self.typing_log.flush()
        except Exception:
            log.exception("打字紀錄寫入失敗")
        t = time.perf_counter()
        try:
            self.store.daily_backup()  # 每天第一次存檔前留一份
        except Exception:
            log.exception("每日備份失敗")
        n = self.store.save(self.user)
        self.dirty = False
        self.last_save = time.monotonic()
        log.debug("存檔 %d 個鍵，%.1f ms", n, (time.perf_counter() - t) * 1000)


class Server:
    def __init__(self, shared: Shared, icon_dir: str = "", settings: Settings | None = None):
        self.shared = shared
        self.icon_dir = icon_dir
        self.settings = settings or Settings()
        self.clients: dict[str, MonkimeService | None] = {}
        self.focus: MonkimeService | None = None  # 最後處理按鍵的 client
        self.hook: AltHook | None = None
        self.settings_file: SettingsFile | None = None
        self.modes = ModeMemory()  # main() 換成有存檔的
        self.focus_hwnd = 0  # 當時的前景視窗
        self.pipe = None  # 本機 API（monkime.pipe.PipeServer）
        self.custom_dll = True  # main() 換成實際偵測的結果（dll.custom_dll）
        self.agents = AgentRegistry()  # 哪些視窗裡有 agent（MCP 報到）；main() 換成有存檔的

    def _new_service(self) -> MonkimeService:
        sh = self.shared
        svc = MonkimeService(
            Session(sh.engine, sh.user),
            settings=self.settings,
            icon_dir=self.icon_dir,
            app_lookup=winctx.foreground_app,
            on_commit=sh.mark_dirty,
            modes=self.modes,
            custom_dll=self.custom_dll,
            project_lookup=self.current_projects,
        )
        svc.s.report_sink = lambda rep: self._report(rep, svc)
        svc.on_answer = self._answer
        svc.on_words = lambda words: self._new_words(words, svc)
        return svc

    def current_projects(self) -> frozenset[str]:
        """前景視窗裡 agent 在做的專案（pime.agents）。"""
        return self.agents.projects_for(winctx.foreground_pid())

    def sync_engine(self) -> None:
        """設定裡影響引擎的部分（打錯校正細項）；沒變就不動。"""
        s = self.settings
        self.shared.engine.set_typo_options(s.typo_off, s.fuzzy_off)
        self.shared.user.history_on = s.learn_history  # 學習紀錄（history.py）

    def _report(self, rep, svc=None) -> None:
        """Session 送出／放棄時的打字紀錄；設定關掉就不記。問題嚴重而且還不確定感受時，自動問一下。"""
        if not self.settings.typing_log:
            return
        sh = self.shared
        sh.typing_log.add(rep)
        if svc is None or not self.settings.ask_rating:
            return
        try:
            q = sh.asker.consider(rep)
        except Exception:
            log.exception("自動提問出錯")
            return
        if q is not None:
            svc.ask(q)

    def _answer(self, q, answer: str) -> None:
        try:
            if q.kind == "learn_word":
                self.word_ask.answer(q, answer)
                if answer == "bad":
                    self.shared.sync_words()
                self.shared.mark_dirty()
            else:
                self.shared.asker.answer(q, answer)
        except Exception:
            log.exception("記錄提問的回答出錯")

    @property
    def word_ask(self):
        from .wordask import WordAsk

        sh = self.shared
        if getattr(self, "_word_ask", None) is None or self._word_ask.user is not sh.user:
            self._word_ask = WordAsk(sh.user, sh.engine)
        return self._word_ask

    def _new_words(self, words: list[str], svc) -> None:
        """送出的英文分段：沒見過的字第二次出現時問要不要記住（設定 ask_words）。"""
        if not self.settings.ask_words:
            return
        try:
            q = self.word_ask.consider(words)
        except Exception:
            log.exception("問英文字出錯")
            return
        self.shared.mark_dirty()  # 次數要存
        if q is not None:
            svc.ask(q)

    def composing_in_foreground(self) -> bool:
        """給 Alt 攔截用（在另一個執行緒呼叫，只讀狀態）：前景視窗正是最後打字的地方，而且正在組字。"""
        svc = self.focus
        if svc is None or not (svc.composing or svc.s.picking) or not self.settings.keymap().pick_enabled:
            return False  # 關掉「按住選字」時不攔 Alt
        return winctx.foreground_window() == self.focus_hwnd

    def describe_focus(self) -> str:
        svc = self.focus
        if svc is None:
            return "沒有打字中的程式"
        return (
            f"組字中={svc.composing}，選字中={svc.s.picking}，"
            f"前景視窗={winctx.foreground_window():#x}，打字的視窗={self.focus_hwnd:#x}"
        )

    def handle_line(self, line: str) -> str | None:
        line = line.strip()
        if not line:
            return None
        client_id, sep, text = line.partition("|")
        if not sep:
            log.error("格式錯誤的請求：%r", line[:200])
            return None
        msg: dict = {}
        try:
            msg = json.loads(text)
            method = msg.get("method")
            if method == "close":
                if self.focus is self.clients.pop(client_id, None):
                    self.focus = None
                self.shared.maybe_save(force=True)
                reply = {"success": True}
            elif client_id not in self.clients or self.clients[client_id] is None:
                if method == "init":
                    self.clients[client_id] = self._new_service()
                    reply = {"success": True}
                else:
                    reply = {"success": False}
            else:
                svc = self.clients[client_id]
                reply = svc.handle(msg)  # type: ignore[union-attr]
                if method in ("onKeyDown", "onKeyUp"):
                    self.focus = svc
                    self.focus_hwnd = winctx.foreground_window()
                if method == "filterKeyDown" and self.hook is not None:
                    self.hook.check_alive()
                if method in ("filterKeyDown", "onActivate") and self.settings_file is not None:
                    self.settings_file.refresh()  # 最多每 2 秒看一次檔案有沒有變
                    self.sync_engine()
        except Exception:
            log.error("處理請求失敗：%s\n%s", line[:500], traceback.format_exc())
            # 出錯時清掉這個 client 的組字狀態，並讓按鍵交還給程式，避免卡住
            svc = self.clients.get(client_id)
            if svc is not None:
                try:
                    svc.s.reset()
                except Exception:
                    pass
            reply = {"success": False, "return": False, "compositionString": "", "showCandidates": False}
        if "seqNum" in msg:
            reply["seqNum"] = msg["seqNum"]
        return "PIME_MSG|" + client_id + "|" + json.dumps(reply, ensure_ascii=False)

    def run(self, stdin, stdout) -> None:
        for line in stdin:
            with self.shared.lock:
                out = self.handle_line(line)
            if out is not None:
                stdout.write(out + "\n")
                stdout.flush()
        with self.shared.lock:
            self.shared.maybe_save(force=True)


def start_api(server: Server) -> None:
    """開本機 API（named pipe）；失敗只記錄，不影響打字。"""
    from ..pipe import PipeServer
    from .api import Api

    try:
        api = Api(server, data_dir(), log_dir() / "pime.log")
        server.pipe = PipeServer(api.dispatch)
        server.pipe.start()
    except Exception:
        log.exception("本機 API 沒有開成（設定視窗、MCP 不能用；打字不受影響）")


def main() -> None:
    ldir = log_dir()
    ldir.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        ldir / "pime.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8"
    )
    logging.basicConfig(level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(message)s")
    # 協定只用原本的 stdout；其他輸出（程式庫的 print）導到 stderr，不能混進協定
    stdin = open(sys.stdin.fileno(), encoding="utf-8", errors="replace", closefd=False)
    stdout = open(sys.stdout.fileno(), "w", encoding="utf-8", closefd=False)
    sys.stdout = sys.stderr
    icon_dir = os.path.abspath(os.path.join("input_methods", "monkime"))  # 工作目錄是 PIME\monkime
    try:
        shared = Shared.load(data_dir() / "user_model.sqlite", legacy_json=data_dir() / "user_model.json")
        from ..symbols import SymbolTable

        shared.engine.symbols = SymbolTable.load(data_dir() / "symbols.txt")
        settings = Settings()
        server = Server(shared, icon_dir if os.path.isdir(icon_dir) else "", settings)
        server.settings_file = SettingsFile(data_dir() / "settings.json", settings)
        from ..typo import TypoRate

        shared.engine.typo_rate = TypoRate()  # 依最近的打錯率調整校正成本（只在記憶體，重開從 1 開始）
        try:
            from ..typinglog import TypingLog

            shared.typing_log = TypingLog(data_dir() / "typing_log.sqlite", shared.typing_log.version)
        except Exception:
            log.exception("打字紀錄開不起來（只影響統計頁）")
        server.modes = ModeMemory(data_dir() / "app_modes.json")
        server.agents = AgentRegistry(data_dir() / "agents.json")
        server.settings_file.refresh(force=True)
        server.sync_engine()
        if sys.platform == "win32":
            # TSF 不送 Alt：組字中把 Alt 換成 F24 送給輸入法（見 althook.py）
            settings.pick_key = VK_F24
            server.hook = AltHook(server.composing_in_foreground, server.describe_focus)
            server.hook.start()
            start_api(server)
            from .dll import custom_dll

            server.custom_dll = custom_dll()
            if not server.custom_dll:
                log.info("PIME 是官方 DLL：外觀設定與英數模式的 Tab 替換不會生效")
        server.run(stdin, stdout)
    except Exception:
        log.critical("後端結束：\n%s", traceback.format_exc())
        raise


if __name__ == "__main__":
    main()
