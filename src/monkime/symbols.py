"""特殊符號：打符號的名稱（中文或英文），選字清單裡就會出現符號。

表的格式見 symbols.txt（內建）；使用者可以在資料夾放自己的 symbols.txt，排在內建的前面。
名稱比對不分大小寫，也接受加了「符號／號／標」或英文複數的說法（「箭頭符號」、「arrows」）。
符號只出現在選字清單，不會被自動選成首選。
"""

from __future__ import annotations

from pathlib import Path

BUILTIN = Path(__file__).with_name("symbols.txt")
_ZH_SUFFIXES = ("符號", "記號", "號", "標記", "標誌")


def _norm(name: str) -> str:
    return " ".join(name.lower().split())


class SymbolTable:
    def __init__(self, entries: list[tuple[str, list[str]]] | None = None):
        self.by_name: dict[str, list[str]] = {}
        self.all_symbols: set[str] = {sym for sym, _ in entries or []}
        for sym, names in entries or []:
            for n in names:
                lst = self.by_name.setdefault(_norm(n), [])
                if sym not in lst:
                    lst.append(sym)

    @staticmethod
    def parse(text: str) -> list[tuple[str, list[str]]]:
        out = []
        for line in text.splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            sym, sep, names = line.partition("\t")
            sym = sym.strip()
            if not sep or not sym:
                continue
            out.append((sym, [n.strip() for n in names.split(",") if n.strip()]))
        return out

    @classmethod
    def load(cls, user_file: Path | None = None) -> SymbolTable:
        t = cls()
        t.user_file = user_file
        t._mtime = None
        t.refresh()
        return t

    def refresh(self) -> None:
        """使用者的表改了就重新讀（每次開選字清單時呼叫，只看檔案時間）。"""
        path = getattr(self, "user_file", None)
        try:
            mtime = path.stat().st_mtime if path is not None else None
        except OSError:
            mtime = None
        if getattr(self, "_loaded", False) and mtime == self._mtime:
            return
        entries = []
        if mtime is not None:
            try:
                entries += self.parse(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                pass
        entries += self.parse(BUILTIN.read_text(encoding="utf-8"))
        fresh = SymbolTable(entries)
        self.by_name, self.all_symbols = fresh.by_name, fresh.all_symbols
        self._mtime, self._loaded = mtime, True

    def lookup(self, name: str) -> list[str]:
        n = _norm(name)
        if not n:
            return []
        hit = self.by_name.get(n)
        if hit:
            return hit
        for suf in _ZH_SUFFIXES:  # 「箭頭符號」→「箭頭」
            if n.endswith(suf) and len(n) > len(suf) and (hit := self.by_name.get(n[: -len(suf)])):
                return hit
        if n.isascii() and n.endswith("s") and len(n) > 3:  # arrows → arrow
            return self.by_name.get(n[:-1], [])
        return []

    def for_names(self, names) -> list[str]:
        out: list[str] = []
        for name in names:
            for s in self.lookup(name):
                if s not in out:
                    out.append(s)
        return out
