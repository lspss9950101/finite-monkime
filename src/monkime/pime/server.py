"""PIME backend main program: python -m monkime.pime.server

Protocol (PIMELauncher, Windows only):
- request: one per line, "<client_id>|<JSON>"
- reply: one per line, "PIME_MSG|<client_id>|<JSON>"
- the first request is {"method": "init", "id": <input method GUID>, ...}; {"method": "close"} means the client is leaving

On macOS there is no PIMELauncher: the shell (InputMethodKit) instead connects to a Unix domain socket (SocketServer below,
one connection per client) and sends the same messages, framed like pipe.py (4-byte length + JSON) instead of lines; no
client_id is needed on the wire there, since the connection itself identifies the client. Either way, the actual decision
making (Server.handle_msg, MonkimeService.handle) is exactly the same code.

One Session per client (each program that loads the input method); the engine and the user model are shared.
The user model is stored in the platform's app data folder as user_model.sqlite (see store.py and data_dir() below; after a
commit, only changed items are written, within 10 seconds at most; one backup is kept per day).
The log file is pime.log in the platform's log folder (see log_dir()).
Local API (for the settings window and the MCP bridge): named pipe on Windows, Unix domain socket elsewhere; see monkime/pipe.py and api.py.
"""

from __future__ import annotations

import gc
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import crashlog, pipe, snapshot
from ..dictionary import Dictionary
from ..engine import Engine
from ..english import EnglishLexicon
from ..learning import UserModel
from ..lm import BigramLM
from ..session import Session
from ..store import UserStore, open_user_model
from . import icons, phrases, winctx
from .agents import AgentRegistry
from .askrate import CONSENT
from .althook import VK_F24, AltHook
from .dll import BUNDLE
from .service import MonkimeService
from .modes import ModeMemory
from .settings import Settings, SettingsFile, update_file

log = logging.getLogger("monkime.pime")
SAVE_INTERVAL = 10.0
MAX_RETRY = 600.0  # seconds between tries while saving keeps failing (disk full)
# Development only: let command-line tools (python -m monkime.pipe) use the whole local API. Never in an installed version
DEV_API = BUNDLE is None and os.environ.get("MONKIME_DEV_API") == "1"


def data_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "finite-monkime"
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "finite-monkime"


def log_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Logs" / "finite-monkime"
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "finite-monkime"


class Shared:
    """Shared by all clients: engine, user model, saving."""

    def __init__(self, engine: Engine, user: UserModel, store: UserStore | None):
        from ..typinglog import TypingLog, version_tag

        self.engine = engine
        self.user = user
        self.store = store
        # typing log (statistics and problems worth analyzing); main() replaces it with one that saves
        self.typing_log = TypingLog(None, version_tag(lm=engine.lm is not None, rerank=engine.reranker is not None))
        self._asker = None
        self.dirty = False
        self.rewrite = False  # the next save has to write everything (the model was replaced)
        self.undone: set[int] = set()  # history entries taken back, not yet saved
        self.last_save = time.monotonic()
        self.unreadable = False  # the database exists but could not be read at the start (store.open_user_model)
        self._failed = 0  # saves that failed in a row
        self._timer: threading.Timer | None = None  # saves what was learned last when nothing is typed after it
        # shared by key handling (main thread) and the local API (pipe threads); RLock: the API calls mark_dirty and similar again
        self.lock = threading.RLock()
        self.sync_words()

    def sync_words(self) -> None:
        """User and project English words handed to the engine (Chinese words the engine looks up directly in the user model); words added only for a project count only for the current project."""
        self.engine.set_project_words(self.user.active_en_words(), self.user.quiet_en_words())

    @property
    def asker(self):
        """Strategy for automatic questions (state is stored in typing_log; rebuilt when typing_log is replaced)."""
        from .askrate import AskPolicy

        if self._asker is None or self._asker.log is not self.typing_log:
            self._asker = AskPolicy(self.typing_log)
        return self._asker

    def replace_user(self, new: UserModel) -> None:
        """Replace the whole user model (import, restore, reset). Contents are replaced in place: all Sessions hold the same object."""
        version = self.user.version + 1 + new.version  # always increases, so the engine cache is invalidated
        scope, history_on, general = self.user.scope, self.user.history_on, self.user.general
        self.user.__dict__.update(new.__dict__)
        self.user.version = version
        self.user.general = general
        self.sync_words()
        self.user.scope, self.user.history_on = scope, history_on
        self.undone.clear()
        self.dirty = self.rewrite = True
        self.maybe_save(force=True)

    @classmethod
    def load(cls, db_path: Path | None = None, legacy_json: Path | None = None) -> Shared:
        t = time.perf_counter()

        def load_reranker():
            try:
                from ..rerank import Reranker

                return Reranker.load()
            except Exception:
                log.exception("Failed to load the reranking model; reranking is disabled")
                return None

        def load_lm():
            try:
                return BigramLM.load()
            except Exception:
                log.exception("Failed to load the language model; context is disabled")
                return None

        # no typing until loading finishes: the language model and the reranking model (Rust, onnxruntime; these release the GIL) load in parallel with the dictionary
        with ThreadPoolExecutor(2) as pool:
            lm_job, rr_job = pool.submit(load_lm), pool.submit(load_reranker)
            d, zh_words = snapshot.load() or (Dictionary.load(), None)  # the installers come with a snapshot
            engine = Engine(d, EnglishLexicon.load(), zh_words=zh_words)
            engine.lm, engine.reranker = lm, reranker = lm_job.result(), rr_job.result()
        store, user = (None, UserModel()) if db_path is None else open_user_model(db_path, legacy_json)
        log.info(
            "engine loaded in %.1f s (general language model: %s, reranking: %s)",
            time.perf_counter() - t, lm is not None, reranker is not None,
        )
        if lm is None:
            log.warning("data/chinese/bigram.tsv not found: no context, candidates are chosen by unigram frequency only. Run scripts/build_bigram.py to generate it")
        shared = cls(engine, user, store)
        shared.unreadable = db_path is not None and store is None
        if user.uni.dirty:  # migrated, but it could not be written
            shared.mark_dirty()
        return shared

    def mark_dirty(self) -> None:
        self.dirty = True
        self.maybe_save()
        if self.dirty:
            self._save_later()

    def _save_later(self) -> None:
        """Nothing may be typed any more: save by itself when the interval is over (tried again until it succeeds)."""
        if self._timer is not None or self.store is None:
            return

        def run() -> None:
            with self.lock:
                self._timer = None
                self.maybe_save(force=True)

        self._timer = threading.Timer(min(MAX_RETRY, SAVE_INTERVAL * 2 ** min(self._failed, 10)), run)
        self._timer.daemon = True
        self._timer.start()

    def maybe_save(self, force: bool = False) -> bool:
        """Returns False when saving failed: everything stays pending and is tried again later. Never raises: typing must not depend on the disk."""
        if not self.dirty or self.store is None:
            return True
        if not force and time.monotonic() - self.last_save < SAVE_INTERVAL:
            return True
        try:
            self.typing_log.flush()
        except Exception:
            log.exception("Failed to write the typing log")
        t = time.perf_counter()
        try:
            self.store.daily_backup()  # keep one backup before the first save of each day
        except Exception:
            log.exception("Daily backup failed")
        self.last_save = time.monotonic()
        try:
            n = self.store.save(self.user, full=self.rewrite, undone=self.undone)
        except Exception:
            log.exception("Saving the learning data failed; will try again")
            self._failed += 1
            self._save_later()
            return False
        self.dirty = self.rewrite = False
        self._failed = 0
        self.undone.clear()
        log.debug("saved %d keys, %.1f ms", n, (time.perf_counter() - t) * 1000)
        return True


class Server:
    def __init__(self, shared: Shared, icon_dir: str = "", settings: Settings | None = None):
        self.shared = shared
        self.icon_dir = icon_dir
        self.settings = settings or Settings()
        self.clients: dict[str, MonkimeService | None] = {}
        self.focus: MonkimeService | None = None  # the last client that handled a keystroke
        self.hook: AltHook | None = None
        self.settings_file: SettingsFile | None = None
        self._owed: dict[str, dict] = {}  # reply to onActivate for clients that connected while loading (see adopt)
        self.modes = ModeMemory()  # main() replaces it with one that saves
        self.practice_pid = 0  # settings window whose tutorial box has the focus (Api.practice)
        self.focus_hwnd = 0  # the foreground window at that time
        self.pipe = None  # local API (monkime.pipe.PipeServer)
        self._consent = None  # askrate.Consent
        self._windows: list[subprocess.Popen] = []  # settings windows we started
        self.mcp_pending: list[str] = []  # MCP permissions switched on in the file by something else, not applied
        self._mcp_told = True
        self.custom_dll = True  # main() replaces it with the actual detection result (dll.custom_dll)
        self.agents = AgentRegistry()  # which windows have an agent (MCP registration); main() replaces it with one that saves
        self.updater = None  # updater.Updater (main() makes it; none in tests unless set)
        self._announced = ""  # the new version already told about (announce_update)
        self._announce_lock = threading.Lock()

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
        svc.on_english_word = self._english_word
        svc.open_settings = self.open_settings
        svc.window_lookup = winctx.foreground_window
        svc.practicing = lambda: self.practice_pid != 0 and winctx.foreground_pid() == self.practice_pid
        svc.update_ready = self.update_ready
        svc.install_update = self.install_update
        if sys.platform == "darwin":  # Windows puts a dot on the 中/英 icon instead
            svc.announce_update = self.announce_update
        return svc

    # ---- Updates (updater.py) ----

    def update_ready(self) -> str:
        """Version of a downloaded, verified newer release, or ""."""
        rel = self.updater.ready() if self.updater is not None and self.settings.check_updates else None
        return rel.version if rel else ""

    def announce_update(self) -> str:
        """A downloaded new version to tell about, once for all programs (Mac), or ""."""
        version = self.update_ready()
        with self._announce_lock:
            if not version or version == self._announced:
                return ""
            self._announced = version
        return version

    def install_update(self) -> str:
        """Start the installer (it stops this backend); "" or why not."""
        if self.updater is None:
            return "沒有更新功能"
        with self.shared.lock:
            self.shared.maybe_save(force=True)  # the installer asks the backend to save too; this way nothing depends on it
        return self.updater.install()

    # ---- Settings window and permissions ----

    def open_settings(self, page: str = "") -> None:
        """Open the settings window (in another process; if it is already open, it comes to the front). Uses pythonw so no console window appears.
        The process is kept: only windows started here may use the whole local API."""
        exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if not os.path.exists(exe):
            exe = sys.executable
        args = [exe, "-X", "utf8", "-m", "monkime.pime.settings_ui", "--from-backend"] + (["--page", page] if page else [])
        self._windows = [p for p in self._windows if p.poll() is None]
        try:
            self._windows.append(subprocess.Popen(args, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), close_fds=True))
        except OSError:
            log.exception("Could not open the settings window")

    def trusts(self, pid: int) -> bool:
        """Is this process a settings window started by open_settings? (Popen holds the process open, so its id cannot be reused by another one.)"""
        if DEV_API:
            return True
        if not pid:
            return False
        ours = {p.pid for p in self._windows if p.poll() is None}
        if pid in ours:
            return True
        # development: the python.exe of a venv only starts the real one as its child
        return sys.prefix != sys.base_prefix and any(p in ours for p, _ in winctx.process_chain(pid)[1:2])

    def guard_mcp(self, settings: Settings) -> None:
        """After reading settings.json: MCP permissions that were not switched on in the settings window are not applied until they are confirmed there."""
        try:
            self._guard_mcp(settings)
        except Exception:  # the database cannot be used right now: off until it can be checked
            log.exception("Checking the MCP permissions failed; they stay off for now")
            settings.mcp_enabled = settings.mcp_read = False
            self.settings_file.retry()

    def _guard_mcp(self, settings: Settings) -> None:
        store = self.shared.store
        if self.shared.unreadable:  # what was confirmed is not known: off
            settings.mcp_enabled = settings.mcp_read = False
        if store is None:
            return
        now = {"mcp_enabled": settings.mcp_enabled, "mcp_read": settings.mcp_read}
        ok = store.get_note("mcp")
        if ok is None:  # first start with this version: keep what is set
            store.set_note("mcp", now)
            ok = now
        pending = [k for k, v in now.items() if v and not ok.get(k)]
        for k in pending:
            setattr(settings, k, False)
        if pending and pending != self.mcp_pending:
            log.warning("settings.json turned on %s from outside the settings window; waiting for confirmation", ", ".join(pending))
            self._mcp_told = False
        self.mcp_pending = pending
        if not pending and now != ok:
            store.set_note("mcp", now)

    def approve_mcp(self, values: dict) -> None:
        """The settings window changed these values."""
        changed = {k: bool(values[k]) for k in ("mcp_enabled", "mcp_read") if k in values}
        if changed and self.shared.store is not None:
            self.shared.store.set_note("mcp", {**(self.shared.store.get_note("mcp") or {}), **changed})

    def current_projects(self) -> frozenset[str]:
        """Projects that agents in the foreground window are working on (pime.agents)."""
        return self.agents.projects_for(winctx.foreground_pid())

    def sync_engine(self) -> None:
        """The settings that affect the engine (typo correction details); if unchanged, nothing is done."""
        s = self.settings
        self.shared.engine.set_typo_options(s.typo_off, s.fuzzy_off)
        phrases.add_to_words(self.shared.engine, self.shared.user, s.phrases)
        self.shared.user.history_on = s.learn_history  # learning history (history.py)
        self.shared.user.spacing_mode = s.zh_en_space  # spaces at Chinese-English boundaries (spacing.py)
        self.shared.user.completion.hint_cost = float(s.hint_keys)  # what a wrong hint costs (completion.py)
        engine, online = self.shared.engine, self.shared.user.online
        if self.updater is not None:
            self.updater.channel = s.update_channel
        if self.icon_dir and sys.platform == "win32":
            chi = "chi-new.ico" if self.update_ready() else "chi.ico"  # with the "new version" dot (MonkimeService._check_badge)
            icons.publish(os.path.join(self.icon_dir, chi), s.accent_color)  # the taskbar's 「中」 follows it at once
        if s.online_weights and online.engine is not engine:
            online.attach(engine)
        elif not s.online_weights and online.engine is not None:
            online.detach()

    def _report(self, rep, svc=None) -> None:
        """Typing log for Session commit and abandon; not recorded when the setting is off. When a problem is serious and the feeling about it is still unclear, ask automatically."""
        sh = self.shared
        if svc is not None and self.mcp_pending and not self._mcp_told:
            self._mcp_told = True
            svc._message("有程式想開啟 agent 的權限，還沒套用。請到設定視窗「Agent」頁確認", 6)
        elif svc is not None and rep.committed and self.updater is not None and self.settings.check_updates:
            rel = self.updater.announce()  # once per version, right after a commit (not in the middle of typing)
            if rel is not None:
                svc._message(f"有新版本 {rel.version}，已下載好。語言列「中／英」圖示按右鍵可以安裝", 6)
        if not self.settings.typing_log_on:
            if svc is not None and rep.committed and self.settings.typing_log and not self.settings.typing_log_asked:
                self._ask_consent(svc)
            return
        sh.typing_log.add(rep)
        if svc is None or not self.settings.ask_rating:
            return
        try:
            q = sh.asker.consider(rep)
        except Exception:
            log.exception("Automatic question failed")
            return
        if q is not None:
            svc.ask(q)

    def _ask_consent(self, svc) -> None:
        from .askrate import Consent

        try:
            log_ = self.shared.typing_log
            if self._consent is None or self._consent.log is not log_:
                self._consent = Consent(log_)
            q = self._consent.consider()
        except Exception:
            log.exception("Asking about the typing log failed")
            return
        if q is not None:
            svc.ask(q)

    def _set_typing_log(self, on: bool) -> None:
        """The consent question was answered: stored in the settings file, like the switch in the settings window."""
        sf = self.settings_file
        if sf is not None:
            update_file(sf.path, {"typing_log": on})
            sf.refresh(force=True)
        self.settings.typing_log, self.settings.typing_log_asked = on, True

    def _answer(self, q, answer: str) -> None:
        try:
            if q.kind == CONSENT:
                if answer != "ignored":
                    self._set_typing_log(answer == "bad")
            elif q.kind == "learn_word":
                self.word_ask.answer(q, answer)
                if answer == "bad":
                    self.shared.sync_words()
                self.shared.mark_dirty()
            else:
                self.shared.asker.answer(q, answer)
        except Exception:
            log.exception("Recording the answer to the question failed")

    @property
    def word_ask(self):
        from .wordask import WordAsk

        sh = self.shared
        if getattr(self, "_word_ask", None) is None or self._word_ask.user is not sh.user:
            self._word_ask = WordAsk(sh.user, sh.engine)
        return self._word_ask

    def _english_word(self, word: str) -> None:
        """A word finished in English mode."""
        asker = self.word_ask
        asker.auto = self.settings.learn_en_words
        try:
            if asker.typed(word):
                self.shared.sync_words()
                self.shared.mark_dirty()
        except Exception:
            log.exception("Learning an English word failed")

    def _new_words(self, words: list[str], svc) -> None:
        """Committed English segments: when a word not seen before appears a second time, ask whether to remember it (setting ask_words)."""
        if not self.settings.ask_words and not self.settings.learn_en_words:
            return
        asker = self.word_ask
        asker.auto = self.settings.learn_en_words
        asker.ask = self.settings.ask_words and svc._ask is None  # already asking something: do not ask twice
        try:
            q = asker.consider(words)
            if asker.learned:
                self.shared.sync_words()
        except Exception:
            log.exception("Asking about an English word failed")
            return
        self.shared.mark_dirty()  # counts must be saved
        if q is not None:
            svc.ask(q)

    def composing_in_foreground(self) -> bool:
        """For the Alt hook (called on another thread; reads state only): the foreground window is exactly where the last typing happened, and composition is in progress."""
        svc = self.focus
        if svc is None or not (svc.composing or svc.s.picking) or not self.settings.keymap().pick_enabled:
            return False  # with "hold to pick" off, do not intercept Alt
        return winctx.foreground_window() == self.focus_hwnd

    def describe_focus(self) -> str:
        svc = self.focus
        if svc is None:
            return "沒有打字中的程式"
        return (
            f"組字中={svc.composing}，選字中={svc.s.picking}，"
            f"前景視窗={winctx.foreground_window():#x}，打字的視窗={self.focus_hwnd:#x}"
        )

    def note_program(self, msg: dict) -> None:
        """The macOS shell says with every request which program is being typed in. One value for all clients is enough: a request is
        handled from here to its reply under shared.lock (Starter.handle_msg)."""
        if isinstance(msg.get("app"), str):
            winctx.told(msg["app"], int(msg.get("pid") or 0))

    def handle_msg(self, client_id: str, msg: dict) -> dict:
        """Core request handling, independent of how the message arrived: the stdin/stdout line protocol (Windows,
        PIMELauncher) and SocketServer's Unix domain socket (macOS) both parse their own framing and call this."""
        method = msg.get("method")
        try:
            self.note_program(msg)
            if msg.get("ghostNote"):  # finite-monkime DLL: what went wrong drawing the completion after the caret (diagnostics)
                log.info("Ghost, client %s (%s): %s", client_id, winctx.foreground_app(), str(msg.pop("ghostNote"))[:600])
            if method == "close":
                self._owed.pop(client_id, None)
                if self.focus is self.clients.pop(client_id, None):
                    self.focus = None
                self.shared.maybe_save(force=True)
                reply = {"success": True}
            elif client_id not in self.clients or self.clients[client_id] is None:
                if method == "init":
                    if msg.get("reconnectReason"):  # set by the DLL when it had to rebuild the connection
                        log.warning("Client %s reconnected: %s", client_id, str(msg["reconnectReason"])[:80])
                    log.info("Client %s connected (program in front: %s)", client_id, winctx.foreground_app())
                    if msg.get("menuNote"):  # the icon was clicked before there was a connection
                        log.info("Icon menu before connecting: %s", str(msg["menuNote"])[:200])
                    svc = self.clients[client_id] = self._new_service()
                    # what this DLL can show (finite-monkime DLL): "ghost" = completion drawn faint after the caret (compositionGhost, ghostHint)
                    svc.ghost = "ghost" in (msg.get("features") or ())
                    reply = {"success": True}
                else:
                    reply = {"success": False}
            elif method == "menuShown":  # how showing the icon's menu went (finite-monkime DLL)
                log.info("Icon menu, client %s: %s", client_id, str(msg.get("note"))[:200])
                reply = {"success": True, "seqNum": msg.get("seqNum", 0)}
            else:
                svc = self.clients[client_id]
                if method == "onKeyboardStatusChanged" and not msg.get("opened", True):
                    log.info("Client %s: the keyboard was closed (keys go to the program)", client_id)
                reply = svc.handle(msg)  # type: ignore[union-attr]
                if client_id in self._owed and not str(method).startswith("filter"):  # PIME ignores the rest of a filter reply
                    reply = {**self._owed.pop(client_id), **reply}
                if method in ("onKeyDown", "onKeyUp"):
                    self.focus = svc
                    self.focus_hwnd = winctx.foreground_window()
                if method == "filterKeyDown" and self.hook is not None:
                    self.hook.check_alive()
                if method in ("filterKeyDown", "onActivate") and self.settings_file is not None:
                    self.settings_file.refresh()  # look at the file at most every 2 seconds to see whether it changed
                    self.sync_engine()
        except Exception:
            # only the method: the request holds the keys the user typed
            log.exception("Request handling failed: %s", method)
            # on error, clear this client's composition state and hand the keys back to the program, so nothing gets stuck
            svc = self.clients.get(client_id)
            if svc is not None:
                try:
                    svc.s.reset()
                except Exception:
                    pass
            reply = {"success": False, "return": False, "compositionString": "", "showCandidates": False}
        if "seqNum" in msg:
            reply["seqNum"] = msg["seqNum"]
        return reply

    def handle_line(self, line: str) -> str | None:
        line = line.strip()
        if not line:
            return None
        client_id, sep, text = line.partition("|")
        if not sep:
            log.error("Malformed request (%d characters)", len(line))
            return None
        try:
            msg = json.loads(text)
            if not isinstance(msg, dict):
                raise ValueError("not a JSON object")
        except ValueError:
            log.error("Malformed JSON request (%d characters)", len(text))  # not the text: it holds the keys the user typed
            reply = {"success": False, "return": False, "compositionString": "", "showCandidates": False}
        else:
            reply = self.handle_msg(client_id, msg)
        return "PIME_MSG|" + client_id + "|" + json.dumps(reply, ensure_ascii=False)

    def adopt(self, client_id: str) -> None:
        """A client whose init and onActivate were answered by Starter while the engine was loading."""
        svc = self.clients[client_id] = self._new_service()
        self._owed[client_id] = {k: v for k, v in svc.handle({"method": "onActivate"}).items() if k not in ("success", "return")}


class Starter:
    """Reads requests from the first moment while the engine loads in another thread. The launcher kills a backend that leaves a
    request unanswered for 15 seconds, so on a slow computer (cold disk after sign-in) it would be restarted over and over.
    Requests wait for the engine until HOLD seconds after the start; after that they are answered at once: keys go to the program."""

    HOLD = 10.0

    def __init__(self, build, on_error=None):
        self.server: Server | None = None
        self._build = build
        self._on_error = on_error or (lambda: os._exit(1))  # the launcher starts a new backend
        self._ready = threading.Event()
        self._deadline = time.monotonic() + self.HOLD
        self._waiting: set[str] = set()
        threading.Thread(target=self._load, name="load", daemon=True).start()

    def _load(self) -> None:
        try:
            self.server = self._build()
        except BaseException:
            log.critical("Backend could not start", exc_info=True)
            logging.shutdown()
            self._on_error()
            return
        self._ready.set()

    def handle_msg(self, client_id: str, msg: dict) -> dict:
        """Same role as handle_line, for a transport that already has a parsed message (SocketServer, macOS)."""
        if not self._ready.wait(max(0.0, self._deadline - time.monotonic())):
            return self._busy_msg(client_id, msg)
        server = self.server
        with server.shared.lock:
            if client_id in self._waiting:
                self._waiting.discard(client_id)
                server.note_program(msg)  # adopt activates the client: for its own program
                server.adopt(client_id)
            return server.handle_msg(client_id, msg)

    def _busy_msg(self, client_id: str, msg: dict) -> dict:
        method = msg.get("method")
        if method == "init":
            log.warning("Still loading after %.0f s: client %s gets no conversion yet", self.HOLD, client_id)
            self._waiting.add(client_id)
        elif method == "close":
            self._waiting.discard(client_id)
        reply = {"success": True, "return": False}
        if "seqNum" in msg:
            reply["seqNum"] = msg["seqNum"]
        return reply

    def handle_line(self, line: str) -> str | None:
        client_id, _, text = line.strip().partition("|")
        if not self._ready.wait(max(0.0, self._deadline - time.monotonic())):
            return self._busy(client_id, text)
        server = self.server
        with server.shared.lock:
            if client_id in self._waiting:
                self._waiting.discard(client_id)
                server.adopt(client_id)
            return server.handle_line(line)

    def _busy(self, client_id: str, text: str) -> str | None:
        try:
            reply = self._busy_msg(client_id, json.loads(text))
        except (ValueError, AttributeError):
            return None
        return "PIME_MSG|" + client_id + "|" + json.dumps(reply)

    def run(self, stdin, stdout) -> None:
        for line in stdin:
            out = self.handle_line(line)
            if out is not None:
                stdout.write(out + "\n")
                stdout.flush()
        if self._ready.is_set():
            with self.server.shared.lock:
                self.server.shared.maybe_save(force=True)


class SocketServer:
    """Real-time engine protocol over a Unix domain socket (macOS: the InputMethodKit shell connects here instead of
    PIMELauncher spawning this process with piped stdin/stdout). One connection per client; messages are framed like
    pipe.py's local API (4-byte length + JSON), one request per message, in order. No client_id is sent on the wire:
    the connection itself identifies the client, so one is made up here and handed to Starter.handle_msg/Server.handle_msg
    exactly as the stdin/stdout path hands it the one PIMELauncher embeds in each line."""

    def __init__(self, starter: Starter, path: Path):
        self.starter = starter
        self.path = path
        self._next_id = 0
        self._id_lock = threading.Lock()

    def _client_id(self) -> str:
        with self._id_lock:
            self._next_id += 1
            return f"mac-{self._next_id}"

    def serve_forever(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        sock = pipe.listen(self.path)
        log.info("Engine socket: %s", self.path)
        try:
            while True:
                conn, _ = sock.accept()
                threading.Thread(target=self._serve, args=(conn,), name="monkime-engine-conn", daemon=True).start()
        finally:
            sock.close()
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass

    def _serve(self, conn: socket.socket) -> None:
        client_id = self._client_id()
        try:
            while True:
                try:
                    msg = pipe.read_message_sock(conn)
                except (ValueError, UnicodeDecodeError):
                    log.exception("Malformed engine request, client %s", client_id)
                    return
                if msg is None:
                    return
                pipe.write_message_sock(conn, self.starter.handle_msg(client_id, msg))
        except OSError as e:
            log.debug("Engine connection ended: %s", e)
        finally:
            try:
                self.starter.handle_msg(client_id, {"method": "close"})  # clean up even if the shell did not send it (crash, force-quit)
            except Exception:
                log.exception("Cleaning up client %s failed", client_id)
            conn.close()


def start_api(server: Server) -> None:
    """Open the local API (named pipe); on failure only log it; typing is not affected."""
    from ..pipe import PipeServer
    from .api import Api

    try:
        api = Api(server, data_dir(), log_dir() / "pime.log")
        server.pipe = PipeServer(api.dispatch)
        server.pipe.start()
    except Exception:
        log.exception("The local API did not open (the settings window and MCP will not work; typing is not affected)")


def take_stdin():
    """The requests from the launcher, on a handle of their own; standard input itself becomes empty.
    Windows makes every other call on a pipe wait while it is being read, and DLLs look at standard input when they load: the engine
    (loaded in another thread, see Starter) would not finish loading before the first request arrives."""
    fd = sys.stdin.fileno()
    own = os.dup(fd)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, fd)
    os.close(null)
    return open(own, encoding="utf-8", errors="replace")


def leave_with_parent(starter: Starter) -> None:
    """macOS: the shell holds the other end of standard input; when that closes, the shell is gone. Save and leave too."""
    while os.read(0, 4096):
        pass
    server = starter.server
    if server is not None:
        with server.shared.lock:
            server.shared.maybe_save(force=True)
    log.info("The shell is gone; leaving")
    logging.shutdown()
    os._exit(0)


def main() -> None:
    crashlog.setup(log_dir(), "pime", logging.INFO)
    if sys.platform != "darwin":  # before the engine starts loading (Starter), see take_stdin
        # the protocol uses the original stdout only; other output (print calls from libraries) goes to stderr so it cannot mix into the protocol
        stdin = take_stdin()
        stdout = open(sys.stdout.fileno(), "w", encoding="utf-8", closefd=False)
        sys.stdout = sys.stderr
    icon_dir = os.path.abspath(os.path.join("input_methods", "monkime"))  # the working directory is PIME\monkime (Windows only)

    def build() -> Server:
        # Loading makes millions of objects that all stay: collecting garbage in between took a fifth of the time. They are not looked at
        # later either (freeze): a full collection, now and then while typing, took 0.4 s
        gc.disable()
        try:
            return build_server()
        finally:
            gc.freeze()
            gc.enable()

    def build_server() -> Server:
        shared = Shared.load(data_dir() / "user_model.sqlite", legacy_json=data_dir() / "user_model.json")
        from ..symbols import SymbolTable

        shared.engine.symbols = SymbolTable.load(data_dir() / "symbols.txt")
        settings = Settings()
        server = Server(shared, icon_dir if os.path.isdir(icon_dir) else "", settings)
        server.settings_file = SettingsFile(data_dir() / "settings.json", settings, server.guard_mcp)
        from ..typo import TypoRate

        shared.engine.typo_rate = TypoRate()  # adjust correction cost from the recent typo rate (in memory only; starts at 1 after a restart)
        try:
            from ..typinglog import TypingLog

            shared.typing_log = TypingLog(data_dir() / "typing_log.sqlite", shared.typing_log.version)
        except Exception:
            log.exception("Typing log failed to open (affects only the statistics page)")
        server.modes = ModeMemory(data_dir() / "app_modes.json")
        server.agents = AgentRegistry(data_dir() / "agents.json")
        from .. import __version__
        from .updater import Updater

        server.updater = Updater(__version__, data_dir() / "updates")
        server.settings_file.refresh(force=True)
        server.sync_engine()
        server.updater.start(lambda: server.settings.check_updates)
        if sys.platform == "win32":
            # TSF does not send Alt: while composing, Alt is swapped for F24 and sent to the input method (see althook.py)
            settings.pick_key = VK_F24
            server.hook = AltHook(server.composing_in_foreground, server.describe_focus)
            server.hook.start()
            start_api(server)
            from .dll import custom_dll

            server.custom_dll = custom_dll()
            if not server.custom_dll:
                log.info("PIME is the official DLL: appearance settings and Tab replacement in English mode will not take effect")
        elif sys.platform == "darwin":
            start_api(server)  # settings window / MCP bridge: same local API, over a Unix domain socket (see pipe.py)
        return server

    starter = Starter(build)
    if sys.platform == "darwin":
        if "--with-parent" in sys.argv[1:]:
            threading.Thread(target=leave_with_parent, args=(starter,), name="parent", daemon=True).start()
        # the InputMethodKit shell connects to this socket instead of PIMELauncher spawning this process with piped stdin/stdout
        SocketServer(starter, data_dir() / "engine.sock").serve_forever()  # an error that ends it is logged by crashlog
        return
    starter.run(stdin, stdout)  # an error that ends it is logged by crashlog


if __name__ == "__main__":
    main()
