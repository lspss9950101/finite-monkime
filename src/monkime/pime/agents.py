"""哪些視窗裡有 agent、在做哪個專案：MCP 橋接程式啟動時報到（agent.attach），輸入法打字時對前景視窗。

- 報到內容：專案、橋接程式自己的行程、往上的行程鏈（claude.exe → shell → WindowsTerminal.exe／Code.exe…）
- 打字時：前景視窗所屬的行程出現在誰的行程鏈裡，誰的專案就是「目前的專案」（可能好幾個）
- 橋接程式隨 agent 結束；查的時候發現行程不在了就拿掉（不用另外通知）
- 存成 agents.json：輸入法重開（PIMELauncher 重啟）後還記得；載入時一樣先拿掉不在的

判斷不到（ssh、WSL 裡的 agent 連不到 named pipe、沒有 MCP 的 agent）就是沒有專案，跟以前一樣。
限制：輸入法只知道前景「視窗的行程」，看不到分頁；Windows Terminal 好幾個視窗也常是同一個行程，
所以同一個終端機行程裡所有 agent 的專案會一起算數。
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("monkime.pime")
PRUNE_INTERVAL = 5.0  # 最多每幾秒檢查一次橋接程式還在不在


@dataclass
class Agent:
    project: str
    pid: int  # 橋接程式
    chain: list[tuple[int, str]] = field(default_factory=list)  # 往上的行程（含自己）
    since: float = 0.0


class AgentRegistry:
    def __init__(self, path: Path | None = None, alive: Callable[[int, str], bool] | None = None, clock=time.monotonic):
        from . import winctx

        self.path = path
        self.alive = alive or winctx.process_alive
        self.clock = clock
        self.agents: dict[int, Agent] = {}
        self._pruned = float("-inf")
        self._load()

    def attach(self, project: str, pid: int, chain: list) -> bool:
        """回傳是不是新報到的。"""
        chain = [(int(p), str(n)) for p, n in chain]
        old = self.agents.get(pid)
        if old is not None and old.project == project and old.chain == chain:
            return False
        self.agents[pid] = Agent(project, pid, chain, time.time())
        log.info("agent 報到：%s（行程 %d，%s）", project, pid, " ← ".join(n for _, n in chain[1:5]))
        self._save()
        return True

    def detach(self, pid: int) -> None:
        if self.agents.pop(pid, None) is not None:
            self._save()

    def prune(self, force: bool = False) -> None:
        now = self.clock()
        if not force and now - self._pruned < PRUNE_INTERVAL:
            return
        self._pruned = now
        gone = [pid for pid, a in self.agents.items() if not self.alive(pid, a.chain[0][1] if a.chain else "")]
        for pid in gone:
            log.info("agent 結束：%s（行程 %d）", self.agents[pid].project, pid)
            del self.agents[pid]
        if gone:
            self._save()

    def projects_for(self, window_pid: int) -> frozenset[str]:
        """前景視窗的行程裡有哪些 agent 的專案。"""
        if not window_pid or not self.agents:
            return frozenset()
        self.prune()
        return frozenset(a.project for a in self.agents.values() if any(p == window_pid for p, _ in a.chain[1:]))

    def describe(self) -> list[dict]:
        self.prune(force=True)
        return [
            {"project": a.project, "pid": a.pid, "host": [n for _, n in a.chain[1:]], "since": a.since}
            for a in self.agents.values()
        ]

    # ---- 存檔 ----

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            for d in json.loads(self.path.read_text(encoding="utf-8")):
                a = Agent(d["project"], int(d["pid"]), [(int(p), n) for p, n in d["chain"]], d.get("since", 0.0))
                self.agents[a.pid] = a
        except Exception:
            log.exception("agents.json 讀不了，當作沒有 agent")
            self.agents = {}
        self.prune(force=True)

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            data = [{"project": a.project, "pid": a.pid, "chain": a.chain, "since": a.since} for a in self.agents.values()]
            self.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except Exception:
            log.exception("agents.json 寫不了")
