"""Which windows have an agent and which project it is working on: the MCP bridge registers when it starts (agent.attach); the input method checks the foreground window when typing.

- What registration contains: the project, the bridge program's own process, and the chain of parent processes (claude.exe -> shell -> WindowsTerminal.exe / Code.exe ...)
- When typing: if the process owning the foreground window appears in someone's process chain, that someone's project is the "current project" (there may be several)
- The bridge program ends with the agent; when a lookup finds that the process is gone, the entry is removed (no separate notification needed)
- Saved as agents.json, so it is remembered after the input method restarts (PIMELauncher restart); on load, entries whose processes are gone are removed the same way

If it cannot be determined (ssh, an agent inside WSL that cannot reach the named pipe, an agent without MCP), there is simply no project, as before.
Limitation: the input method only knows the process of the foreground window, not the tabs. Windows Terminal often has several windows in one process,
so the projects of all agents in the same terminal process count together.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("monkime.pime")
PRUNE_INTERVAL = 5.0  # check at most every this many seconds whether the bridge program is still running


@dataclass
class Agent:
    project: str
    pid: int  # bridge program
    chain: list[tuple[int, str]] = field(default_factory=list)  # parent processes upward (including itself)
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
        """Return whether this is a new registration."""
        chain = [(int(p), str(n)) for p, n in chain]
        old = self.agents.get(pid)
        if old is not None and old.project == project and old.chain == chain:
            return False
        self.agents[pid] = Agent(project, pid, chain, time.time())
        log.info("agent registered: %s (process %d, %s)", project, pid, " <- ".join(n for _, n in chain[1:5]))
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
            log.info("agent ended: %s (process %d)", self.agents[pid].project, pid)
            del self.agents[pid]
        if gone:
            self._save()

    def projects_for(self, window_pid: int) -> frozenset[str]:
        """The projects of the agents in the foreground window's process."""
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

    # ---- Saving ----

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            for d in json.loads(self.path.read_text(encoding="utf-8")):
                a = Agent(d["project"], int(d["pid"]), [(int(p), n) for p, n in d["chain"]], d.get("since", 0.0))
                self.agents[a.pid] = a
        except Exception:
            log.exception("Could not read agents.json; treating it as no agents")
            self.agents = {}
        self.prune(force=True)

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            data = [{"project": a.project, "pid": a.pid, "chain": a.chain, "since": a.since} for a in self.agents.values()]
            self.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except Exception:
            log.exception("Could not write agents.json")
