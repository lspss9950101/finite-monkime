"""MCP 橋接（stdio）：讓 agent 教輸入法專案裡的用詞。

    claude mcp add --scope user monkime -- <repo>\\.venv\\Scripts\\python.exe -m monkime.mcp

agent 在專案資料夾啟動這個程式（工作目錄就是專案）；它透過本機 API（named pipe）轉給輸入法的後端。
輸入法的設定裡要打開「允許 agent 呼叫輸入法」（mcp_enabled），不然後端會拒絕。

專案用詞的正本是專案裡的 .monkime/terms.txt（跟著 git 走，隊友也能用；不想進版控就加進 .gitignore）：

    # 一行一個詞；讀音可省略（從詞庫反查），要給的話用 Tab 隔開，音節之間空白
    候選視窗
    組字區
    猴子	ㄏㄡˊ ㄗ˙

- 英文詞也可以放進檔案（不用讀音）；另外每次同步都會掃 git 追蹤的檔名、資料夾名與程式裡定義的名稱
  （projectscan.py），一起當成這個專案的用詞——pime、monkime 這種詞表沒有的詞接著中文打也不會被轉成注音
- 啟動時（和每次呼叫工具前，如果還沒成功過）把檔案同步給輸入法：檔案裡有的加入，檔案拿掉的移除
  （只移除因為這個專案才加的詞；你自己學到的不動）
- add_terms 同時寫進檔案和輸入法；輸入法沒在跑也會寫進檔案，下次同步
- 同步時也向輸入法報到（agent.attach：專案與往上的行程鏈），輸入法就知道哪個視窗裡的 agent 在做這個專案，
  因專案才加的詞只在那裡有效（pime/agents.py）；每次呼叫工具時再報到一次（輸入法重開過也接得上）

協定：JSON-RPC 2.0，一行一個訊息（MCP stdio transport）。只實作 initialize、ping、tools/list、tools/call。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import pipe

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
TERMS_FILE = Path(".monkime") / "terms.txt"
HEADER = (
    "# finite-monkime 專案用詞：一行一個詞；讀音可省略，要給的話用 Tab 隔開，音節之間空白（例：猴子\tㄏㄡˊ ㄗ˙）\n"
)

TOOLS = [
    {
        "name": "add_terms",
        "description": (
            "Teach the user's Bopomofo input method (finite-monkime) terms used in this project, so the user "
            "can type them correctly in prompts. Mainly project-specific Chinese words (feature names, domain "
            "terms, Chinese names of modules) that a general dictionary may not have; English words that are "
            "not in the repository (product or tool names) also work. File names, directory names and "
            "identifiers defined in the git-tracked code are added automatically. Terms are saved to "
            ".monkime/terms.txt in the project and sent to the input method."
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
                            "reading": {
                                "type": "string",
                                "description": "Chinese terms only, optional: Zhuyin reading, syllables "
                                               "separated by spaces (e.g. ㄏㄡˊ ㄗ˙). Omit to look it up in the dictionary.",
                            },
                        },
                        "required": ["word"],
                    },
                },
            },
            "required": ["terms"],
        },
    },
    {
        "name": "list_terms",
        "description": "List the Chinese terms this project has taught the input method (.monkime/terms.txt).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "sync_terms",
        "description": "Re-read .monkime/terms.txt (after it was edited by hand) and sync it to the input method.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def find_project(start: Path) -> Path:
    """往上找 .monkime 或 .git；都沒有就用工作目錄。"""
    for d in (start, *start.parents):
        if (d / ".monkime").is_dir() or (d / ".git").exists():
            return d
    return start


def read_terms(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out, seen = [], set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        word, _, reading = line.partition("\t")
        word = word.strip()
        if word and word not in seen:
            seen.add(word)
            out.append({"word": word, **({"reading": reading.strip()} if reading.strip() else {})})
    return out


def append_terms(path: Path, terms: list[dict]) -> list[str]:
    """加進檔案（已經有的不重複）；回傳真的新加的詞。"""
    have = {t["word"] for t in read_terms(path)}
    new = [t for t in terms if t["word"] not in have]
    if not new:
        return []
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.exists() else HEADER
    if text and not text.endswith("\n"):
        text += "\n"
    text += "".join(t["word"] + (f"\t{t['reading']}" if t.get("reading") else "") + "\n" for t in new)
    path.write_text(text, encoding="utf-8")
    return [t["word"] for t in new]


class Bridge:
    def __init__(self, project: Path, call=None, chain=None):
        self.project = project
        self.terms_path = project / TERMS_FILE
        self.call = call or self._call
        self.synced = False
        self._chain = chain  # 測試用；None 就在報到時查（pime.winctx.process_chain）

    def attach(self) -> None:
        """向輸入法報到：這個專案的 agent 跑在哪些行程底下。"""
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
            pass  # 報到失敗只是不知道視窗，詞照常同步

    @staticmethod
    def _call(method: str, **params):
        with pipe.Client(origin="mcp") as c:
            return c.call(method, **params)

    @property
    def project_id(self) -> str:
        return str(self.project)

    def sync(self) -> str:
        from .projectscan import scan_words

        terms = read_terms(self.terms_path)
        have = {t["word"].lower() for t in terms}
        terms += [{"word": w} for w in scan_words(self.project) if w not in have]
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
        """回傳錯誤說明（成功就 None）。"""
        try:
            self.sync()
            return None
        except Exception as e:
            return describe_error(e)

    # ---- 工具 ----

    def add_terms(self, terms: list) -> tuple[str, bool]:
        clean = []
        for t in terms if isinstance(terms, list) else []:
            if isinstance(t, str):
                t = {"word": t}
            if isinstance(t, dict) and isinstance(t.get("word"), str) and t["word"].strip():
                item = {"word": t["word"].strip()}
                if isinstance(t.get("reading"), str) and t["reading"].strip():
                    item["reading"] = " ".join(t["reading"].split())
                clean.append(item)
        if not clean:
            return "沒有可以加的詞", True
        try:
            r = self.call("terms.add", project=self.project_id, terms=clean)
        except Exception as e:
            written = append_terms(self.terms_path, clean)
            return (f"已寫進 {TERMS_FILE.as_posix()}（{len(written)} 個新詞），但沒有送到輸入法：{describe_error(e)}", True)
        bad = {e.split("」")[0].lstrip("「") for e in r["errors"]}
        written = append_terms(self.terms_path, [t for t in clean if t["word"] not in bad])
        msg = [f"輸入法新學 {len(r['added'])} 個詞" + (f"：{'、'.join(r['added'])}" if r["added"] else "")]
        if r["exists"]:
            msg.append(f"本來就會：{'、'.join(r['exists'])}")
        if r["errors"]:
            msg.append("沒加：" + "；".join(r["errors"]))
        msg.append(f"{TERMS_FILE.as_posix()} 新增 {len(written)} 行")
        return "。".join(msg), bool(r["errors"]) and not (r["added"] or r["exists"])

    def list_terms(self) -> tuple[str, bool]:
        terms = read_terms(self.terms_path)
        if not terms:
            return f"這個專案還沒有用詞（{TERMS_FILE.as_posix()} 不存在或是空的）", False
        lines = [t["word"] + (f"（{t['reading']}）" if t.get("reading") else "") for t in terms]
        return f"{TERMS_FILE.as_posix()} 共 {len(terms)} 個詞：\n" + "\n".join(lines), False

    def sync_terms(self) -> tuple[str, bool]:
        try:
            return self.sync(), False
        except Exception as e:
            return describe_error(e), True

    # ---- JSON-RPC ----

    def handle(self, msg: dict) -> dict | None:
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:  # 通知（notifications/initialized 等）不回
            return None
        try:
            if method == "initialize":
                asked = (msg.get("params") or {}).get("protocolVersion")
                result = {
                    "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "finite-monkime", "version": "0.1.0"},
                    "instructions": (
                        "The user types Chinese with the finite-monkime Bopomofo input method. When this project "
                        "uses terms a general dictionary may lack (mostly Chinese), teach them with add_terms."
                    ),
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
                    text, err = self.add_terms(args.get("terms"))
                elif name == "list_terms":
                    text, err = self.list_terms()
                elif name == "sync_terms":
                    text, err = self.sync_terms()
                else:
                    return _error(mid, -32602, f"沒有這個工具：{name}")
                result = {"content": [{"type": "text", "text": text}], "isError": err}
            else:
                return _error(mid, -32601, f"不支援：{method}")
        except Exception as e:  # 不讓單一請求弄掛整個橋接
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
    sys.stdout = sys.stderr  # 協定只用原本的 stdout
    project = Path(os.environ.get("MONKIME_PROJECT") or os.getcwd()).resolve()
    bridge = Bridge(find_project(project))
    bridge.try_sync()
    serve(bridge, stdin, stdout)


if __name__ == "__main__":
    main()
