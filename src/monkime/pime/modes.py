"""Remembers the Chinese/English mode per program: after switching modes in a program, the next time you type in that program it starts in that mode.

Stored in %APPDATA%\\finite-monkime\\app_modes.json ({"program executable name": "en" | "zh"}); only executable names are recorded.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

log = logging.getLogger("monkime.pime")


class ModeMemory:
    def __init__(self, path: Path | None = None):
        self.path = path
        self.modes: dict[str, str] = {}
        if path is not None and path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self.modes = {k: v for k, v in data.items() if isinstance(k, str) and v in ("en", "zh")}
            except Exception as e:
                log.warning("Failed to read the mode memory, starting fresh: %s", e)

    def get(self, app: str) -> bool | None:
        """This program's last mode: True = English, False = Chinese, None = nothing recorded."""
        mode = self.modes.get(app)
        return None if mode is None else mode == "en"

    def set(self, app: str, english: bool) -> None:
        if not app or self.modes.get(app) == ("en" if english else "zh"):
            return
        self.modes[app] = "en" if english else "zh"
        self._save()

    def remove(self, app: str) -> bool:
        """Forget this program's mode; returns whether a record existed."""
        if self.modes.pop(app, None) is None:
            return False
        self._save()
        return True

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.modes, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("Failed to save the mode memory: %s", e)
