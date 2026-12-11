"""依程式記住中英模式：在某個程式切換過模式，下次在這個程式打字就從那個模式開始。

存在 %APPDATA%\\finite-monkime\\app_modes.json（{"程式執行檔名稱": "en" | "zh"}），只記執行檔名稱。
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
                log.warning("中英模式記錄讀取失敗，從頭開始：%s", e)

    def get(self, app: str) -> bool | None:
        """這個程式上次的模式：True 英數、False 中文、None 沒記錄。"""
        mode = self.modes.get(app)
        return None if mode is None else mode == "en"

    def set(self, app: str, english: bool) -> None:
        if not app or self.modes.get(app) == ("en" if english else "zh"):
            return
        self.modes[app] = "en" if english else "zh"
        self._save()

    def remove(self, app: str) -> bool:
        """忘記這個程式的模式；回傳原本有沒有記錄。"""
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
            log.warning("中英模式記錄存檔失敗：%s", e)
