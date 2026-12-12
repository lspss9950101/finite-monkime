"""MCP bridge (stdio): lets an agent teach the input method the terms used in a project.

    claude mcp add --scope user monkime -- <repo>\\.venv\\Scripts\\python.exe -m monkime.mcp

(Codex and Gemini CLI: see settings_ui.JsApi.mcp_commands, shown on the settings window's Agent page.)

An agent starts this program in the project folder (the working directory is the project); it passes requests through the local API (named pipe) to the input method's backend.
The input method's settings must have "allow agent calls" (mcp_enabled) turned on, or the backend will refuse.

The master copy of the project terms is in the project folder, in git: .monkime/index.md lists the categories, .monkime/terms/<category>.txt has
the terms of one category and other ways to say them, .monkime/terms.txt those without a category (format: termfiles.py). The agent sees
the index when it connects and reads a category only when it needs it; the input method always gets everything, because it judges from what is
typed which project and which category are relevant (topics.py).

- English words can also go in the files (no reading needed); each sync also scans the git-tracked file names, folder names and the names defined in the code
  (projectscan.py) and adds them to this project's terms. Words such as pime or monkime that are not in the word list are then not converted to Bopomofo when typed in Chinese text
- At startup (and before each tool call, if no sync has succeeded yet) the file is synced to the input method: terms in the file are added, and terms removed from the files are removed
  (only words added because of this project are removed; words you learned yourself are left alone)
- add_terms writes to both the file and the input method; if the input method is not running it still writes to the file, which is synced next time
- Sync also registers with the input method (agent.attach: the project and the chain of parent processes), so the input method knows which window's agent is working on this project,
  and words added only for the project are valid only there (pime/agents.py); it registers again on each tool call (so it reconnects even if the input method was restarted)

Protocol: JSON-RPC 2.0, one message per line (MCP stdio transport). Only initialize, ping, tools/list and tools/call are implemented.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

from . import __version__, crashlog, pipe
from .termfiles import FOLDER, INDEX, MAX_TERMS, Term, TermFiles

log = logging.getLogger("monkime.mcp")
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
TOOLS = [
    {
        "name": "add_terms",
        "description": (
            "Teach the user's Bopomofo input method (finite-monkime) terms used in this project, so the user "
            "can type them correctly in prompts. Mainly project-specific Chinese words (feature names, domain "
            "terms, Chinese names of modules) that a general dictionary may not have; English words that are "
            "not in the repository (product or tool names) also work. File names, directory names and "
            "identifiers defined in the git-tracked code are added automatically. Group them into categories by the part of the "
            "project they belong to, and give other ways the user says the same thing as aliases instead of separate terms. "
            "The user may have picked a wrong homophone: check against the code and documents, and add the correct form. "
            "Adding a term again extends it. Saved in .monkime/ in the project and sent to the input method."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "terms": {
                    "type": "array",
                    "description": "Terms to add: 2-12 Chinese characters, or an English word of 2-24 letters/digits.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "word": {"type": "string", "description": "The term, e.g. 候選視窗 or pytorch"},
                            "aliases": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Optional: other ways to say exactly the same thing, e.g. 選字窗 or rerank for 重排模型.",
                            },
                            "reading": {
                                "type": "string",
                                "description": "Chinese terms only, optional: Zhuyin reading, syllables "
                                               "separated by spaces (e.g. ㄏㄡˊ ㄗ˙). Omit to look it up in the dictionary.",
                            },
                        },
                        "required": ["word"],
                    },
                },
                "category": {
                    "type": "string",
                    "description": "The category these terms belong to (see list_terms): letters, digits, _ and -, e.g. 選字. Omit for none.",
                },
                "category_description": {
                    "type": "string",
                    "description": "Required for a new category: one line on when its terms are used.",
                },
            },
            "required": ["terms"],
        },
    },
    {
        "name": "remove_terms",
        "description": (
            "Remove terms (with their aliases) or single aliases from this project: wrong characters, names no longer used. "
            "Words the user has learned by typing are not affected."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"words": {"type": "array", "items": {"type": "string"}}},
            "required": ["words"],
        },
    },
    {
        "name": "list_terms",
        "description": "Without arguments: the categories of this project's terms and what they are for. With a category: its terms and aliases.",
        "inputSchema": {
            "type": "object",
            "properties": {"category": {"type": "string", "description": "A category from the list, or \"\" for the terms without one."}},
        },
    },
    {
        "name": "sync_terms",
        "description": "Re-read the files in .monkime/ (after they were edited by hand) and sync them to the input method.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def find_project(start: Path) -> Path:
    """Search upward for .monkime or .git; if neither exists, use the working directory."""
    for d in (start, *start.parents):
        if (d / ".monkime").is_dir() or (d / ".git").exists():
            return d
    return start


def _plain(word: str) -> bool:
    """Nothing in it that means something in the files."""
    word = word.strip()
    return bool(word) and not word.startswith("#") and not any(c in word for c in "=\t\r\n,，、")


class Bridge:
    def __init__(self, project: Path, call=None, chain=None):
        self.project = project
        self.files = TermFiles(project)
        self.call = call or self._call
        self.synced = False
        self._chain = chain  # for tests; None means look it up at registration time (pime.winctx.process_chain)

    def attach(self) -> None:
        """Register with the input method: which processes the project's agent runs under."""
        chain = self._chain
        if chain is None:
            from .pime.winctx import process_chain

            chain = process_chain(os.getpid())
        if chain:
            self.call("agent.attach", project=self.project_id, pid=chain[0][0], chain=[list(c) for c in chain])

    def try_attach(self) -> None:
        try:
            self.attach()
        except Exception:
            pass  # if registration fails we only don't know the window; the words still sync as usual

    @staticmethod
    def _call(method: str, **params):
        with pipe.Client(origin="mcp") as c:
            return c.call(method, **params)

    @property
    def project_id(self) -> str:
        return str(self.project)

    def sync(self) -> str:
        from .projectscan import scan_words

        terms = self.files.request()
        have = {t["word"].lower() for t in terms}
        found = [{"word": w} for w in scan_words(self.project) if w not in have]
        terms += found[: max(0, MAX_TERMS - len(terms))]  # the terms in the files come first; of the scanned words the most frequent ones
        r = self.call("terms.sync", project=self.project_id, terms=terms)
        self.synced = True
        self.try_attach()
        parts = [f"輸入法已同步 {len(r['added']) + len(r['exists'])} 個詞（含專案檔名、函式名等英文詞）"]
        if r["added"]:
            parts.append("新加：" + _some(r["added"]))
        if r.get("removed"):
            parts.append("移除：" + _some(r["removed"]))
        if r["errors"]:
            parts.append("有問題：" + "；".join(r["errors"]))
        return "。".join(parts)

    def try_sync(self) -> str | None:
        """Return an error description (None on success)."""
        try:
            self.sync()
            return None
        except Exception as e:
            if not isinstance(e, RuntimeError):  # RuntimeError: the input method is not running or refused; not an error of this process
                log.exception("Sync failed")
            return describe_error(e)

    # ---- Tools ----

    def add_terms(self, terms: object, category: object = None, description: object = None) -> tuple[str, bool]:
        category = category.strip() if isinstance(category, str) else ""
        description = description.strip() if isinstance(description, str) else ""
        clean: list[Term] = []
        for t in terms if isinstance(terms, list) else []:
            if isinstance(t, str):
                t = {"word": t}
            if isinstance(t, dict) and isinstance(t.get("word"), str) and _plain(t["word"]):
                reading = t.get("reading") if isinstance(t.get("reading"), str) else ""
                aliases = t.get("aliases") if isinstance(t.get("aliases"), list) else []
                word = t["word"].strip()
                clean.append(Term(word, " ".join(reading.split()),
                                  [a for a in dict.fromkeys(x.strip() for x in aliases if isinstance(x, str) and _plain(x)) if a != word]))
        if not clean:
            return "沒有可以加的詞", True
        index = self.files.index()
        try:
            self.files.path(category)
        except ValueError as e:
            return str(e), True
        if category and category not in index and not description:
            known = "、".join(index) or "（還沒有）"
            return f"沒有「{category}」這個分類。現有：{known}。要新增的話，請在 category_description 說明什麼時候會用到", True

        # what the files would contain, in the form the input method takes; only the terms of this call
        words = {w for t in clean for w in (t.word, *t.aliases)}
        rows = [r for r in self.files.request() if r["word"] in words]
        have = {r["word"]: r for r in rows}
        for t in clean:
            for w in (t.word, *t.aliases):
                r = have.get(w)
                if r is None:
                    r = have[w] = {"word": w, "categories": []}
                    rows.append(r)
                    if w != t.word:
                        r["alias_of"] = t.word
                if category not in r["categories"]:
                    r["categories"].append(category)
            have[t.word].pop("alias_of", None)
            if t.reading:
                have[t.word]["reading"] = t.reading
        try:
            res, offline = self.call("terms.add", project=self.project_id, terms=rows), None
        except Exception as e:
            res, offline = {}, describe_error(e)
        bad = set(res.get("rejected", ()))
        good = [Term(t.word, t.reading, [a for a in t.aliases if a not in bad]) for t in clean if t.word not in bad]
        written = self.files.add(category, good) if good else 0
        if good and category and (description or category not in index):
            self.files.describe(category, description)
        where = self.files.path(category).relative_to(self.project).as_posix()
        if offline is not None:
            return f"已寫進 {where}（{written} 行），但沒有送到輸入法：{offline}", True
        msg = [f"輸入法新學 {len(res['added'])} 個詞" + (f"：{'、'.join(res['added'])}" if res["added"] else "")]
        if res["exists"]:
            msg.append(f"本來就會：{'、'.join(res['exists'])}")
        if res["errors"]:
            msg.append("沒加：" + "；".join(res["errors"]))
        for new, old in res.get("similar", ()):
            msg.append(f"注意：「{new}」和這個專案的「{old}」同音，如果是選錯字，請用 remove_terms 移除錯的")
        msg.append(f"{where} 改了 {written} 行")
        return "。".join(msg), bool(res["errors"]) and not (res["added"] or res["exists"])

    def remove_terms(self, words: object) -> tuple[str, bool]:
        words = [w.strip() for w in words if isinstance(w, str) and w.strip()] if isinstance(words, list) else []
        gone = self.files.remove(words)
        if not gone:
            return "這些詞不在專案的用詞檔裡（檔名、函式名是自動加的，不能個別移除）", True
        err = self.try_sync()
        text = f"已從專案移除：{'、'.join(gone)}"
        return (f"{text}。但沒有送到輸入法：{err}", True) if err else (text, False)

    def list_terms(self, category: object = None) -> tuple[str, bool]:
        index = self.files.index()
        plain = self.files.read("")
        if not index and not plain:
            return f"這個專案還沒有用詞（{FOLDER.as_posix()} 裡沒有檔案）", False
        if category is None and index:
            lines = [f"- {c}：{d or '（索引裡沒有說明，請補上）'}" for c, d in index.items()]
            if plain:
                lines.append(f"（另有 {len(plain)} 個詞沒有分類，用 category \"\" 查看）")
            return f"{INDEX.as_posix()} 的分類：\n" + "\n".join(lines), False
        category = category.strip() if isinstance(category, str) else ""
        if category and category not in index:
            return f"沒有「{category}」這個分類。現有：{'、'.join(index)}", True
        terms = self.files.read(category)
        where = self.files.path(category).relative_to(self.project).as_posix()
        lines = [t.word + (f"（{t.reading}）" if t.reading else "") + (f" = {'、'.join(t.aliases)}" if t.aliases else "") for t in terms]
        return f"{where} 共 {len(terms)} 個詞：\n" + "\n".join(lines), False

    def instructions(self) -> str:
        text = (
            "The user types Chinese with the finite-monkime Bopomofo input method. When this project "
            "uses terms a general dictionary may lack (mostly Chinese), teach them with add_terms. "
            "Keep the list up to date as you work, without asking (the files are in the project, so the user sees the changes in git): "
            "when the user mentions a name of something in this project that is not on the list, add it; if it is another way to say "
            "a term on the list, add it as an alias of that term; if it is a typing mistake, do not add it; when something is renamed "
            "or removed, remove its old name. Only names particular to this project: no everyday words, nothing private, no whole sentences."
        )
        try:
            index = self.files.index()
        except (OSError, UnicodeDecodeError):
            index = {}
        if index:
            rows = [f"- {c}: {d[:80]}" for c, d in list(index.items())[:40]]
            text += " Categories of this project's terms (list_terms shows the terms of one):\n" + "\n".join(rows)
        return text

    def sync_terms(self) -> tuple[str, bool]:
        try:
            return self.sync(), False
        except Exception as e:
            return describe_error(e), True

    # ---- JSON-RPC ----

    def handle(self, msg: dict) -> dict | None:
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:  # notifications (notifications/initialized etc.) get no reply
            return None
        try:
            if method == "initialize":
                asked = (msg.get("params") or {}).get("protocolVersion")
                result = {
                    "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "finite-monkime", "version": __version__},
                    "instructions": self.instructions(),
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                params = msg.get("params") or {}
                name, args = params.get("name"), params.get("arguments") or {}
                if not self.synced:
                    self.try_sync()
                else:
                    self.try_attach()
                if name == "add_terms":
                    text, err = self.add_terms(args.get("terms"), args.get("category"), args.get("category_description"))
                elif name == "list_terms":
                    text, err = self.list_terms(args.get("category"))
                elif name == "remove_terms":
                    text, err = self.remove_terms(args.get("words"))
                elif name == "sync_terms":
                    text, err = self.sync_terms()
                else:
                    return _error(mid, -32602, f"沒有這個工具：{name}")
                result = {"content": [{"type": "text", "text": text}], "isError": err}
            else:
                return _error(mid, -32601, f"不支援：{method}")
        except Exception as e:  # a single request must not crash the whole bridge
            log.exception("Request failed: %s", method)
            if method == "tools/call":  # the agent should read why (a link to outside the project, a file that is not UTF-8)
                return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": describe_error(e)}], "isError": True}}
            return _error(mid, -32603, f"內部錯誤：{e}")
        return {"jsonrpc": "2.0", "id": mid, "result": result}


def _some(words: list[str], n: int = 20) -> str:
    return "、".join(words[:n]) + (f"…等 {len(words)} 個" if len(words) > n else "")


def describe_error(e: Exception) -> str:
    if isinstance(e, pipe.BackendNotRunning):
        return "輸入法還沒啟動（用一下有限猴子輸入法就會啟動）"
    text = str(e)
    if "MCP 沒有開啟" in text:
        return "使用者還沒允許 agent 呼叫輸入法：請使用者在有限猴子輸入法設定的「Agent」頁打開"
    return text


def _error(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def serve(bridge: Bridge, stdin, stdout) -> None:
    for raw in stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            reply = _error(None, -32700, "JSON 格式錯誤")
        else:
            reply = bridge.handle(msg) if isinstance(msg, dict) else _error(None, -32600, "要是 JSON 物件")
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()


def main() -> None:
    stdin = open(sys.stdin.fileno(), encoding="utf-8", errors="replace", closefd=False)
    stdout = open(sys.stdout.fileno(), "w", encoding="utf-8", newline="\n", closefd=False)
    sys.stdout = sys.stderr  # the protocol uses the original stdout only
    crashlog.setup(Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "finite-monkime", "mcp", shared=True)
    project = Path(os.environ.get("MONKIME_PROJECT") or os.getcwd()).resolve()
    bridge = Bridge(find_project(project))
    bridge.try_sync()
    serve(bridge, stdin, stdout)


if __name__ == "__main__":
    main()
