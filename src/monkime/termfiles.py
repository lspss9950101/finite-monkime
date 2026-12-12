"""The term files of a project (.monkime in the project folder, kept in git with it):

    .monkime/index.md          one line per category: "- 選字：候選清單、組字與改字操作" (what an agent reads first)
    .monkime/terms/選字.txt     the terms of that category
    .monkime/terms.txt         terms without a category (the only file there was before)

A term file has one term per line; a reading may follow after a Tab (otherwise it is looked up), other ways to say the same thing after "=":

    候選視窗 = 選字窗, 候選窗
    猴子	ㄏㄡˊ ㄗ˙
    # a comment

Index and files may disagree (edited by hand, a merge): a file the index does not mention is read all the same, a category without a file is empty.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

FOLDER = Path(".monkime")
INDEX = FOLDER / "index.md"
PLAIN = FOLDER / "terms.txt"
MAX_TERMS = 2000  # in one request to the input method
HEADER = "# finite-monkime 專案用詞：一行一個詞；讀音可省略，要給的話用 Tab 隔開（例：猴子\tㄏㄡˊ ㄗ˙）；同一個東西的其他說法寫在 = 後面，用逗號分開\n"
INDEX_HEADER = "# 專案用詞的分類（finite-monkime）\n\n每個分類的詞在 terms/<分類>.txt。一行一個分類：「- 分類：什麼時候會用到這些詞」\n\n"
_LINE = re.compile(r"^\s*[-*]\s*(.+?)\s*[：:]\s*(.*?)\s*$")
_NAME = re.compile(r"^[\w\-]{1,24}$")  # letters (also Chinese), digits, _ and -: always a safe file name
_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)$", re.I)
_COMMA = re.compile(r"[,，、]")


def valid_category(name: object) -> bool:
    return isinstance(name, str) and bool(_NAME.match(name)) and not _RESERVED.match(name)


@dataclass
class Term:
    word: str
    reading: str = ""
    aliases: list[str] = field(default_factory=list)

    def line(self) -> str:
        return self.word + (f"\t{self.reading}" if self.reading else "") + (f" = {', '.join(self.aliases)}" if self.aliases else "")


def parse_term(line: str) -> Term | None:
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    main, _, others = line.partition("=")
    word, _, reading = main.partition("\t")
    word = word.strip()
    if not word:
        return None
    aliases = [a for a in dict.fromkeys(x.strip() for x in _COMMA.split(others)) if a and a != word]
    return Term(word, " ".join(reading.split()), aliases)


class TermFiles:
    def __init__(self, project: Path):
        self.project = project

    def _inside(self, path: Path) -> Path:
        """A cloned project can contain links: never read or write outside of it."""
        if not path.resolve().is_relative_to(self.project.resolve()):
            raise PermissionError(f"{path.relative_to(self.project).as_posix()} 是指到專案外面的連結，所以不讀也不寫")
        return path

    def _read(self, path: Path) -> str:
        return self._inside(path).read_text(encoding="utf-8-sig") if path.exists() else ""

    def _write(self, path: Path, text: str) -> None:
        self._inside(path).parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def path(self, category: str) -> Path:
        if not category:
            return self.project / PLAIN
        if not valid_category(category):
            raise ValueError(f"分類名稱只能用文字、數字、_ 和 -，最多 24 個字：{category}")
        return self.project / FOLDER / "terms" / f"{category}.txt"

    def index(self) -> dict[str, str]:
        """Category -> description; categories that only have a file come last, without one."""
        out = {m[1]: m[2] for line in self._read(self.project / INDEX).splitlines() if (m := _LINE.match(line)) and valid_category(m[1])}
        folder = self._inside(self.project / FOLDER / "terms")
        for f in sorted(folder.glob("*.txt")) if folder.is_dir() else ():
            if valid_category(f.stem):
                out.setdefault(f.stem, "")
        return out

    def read(self, category: str) -> list[Term]:
        found: dict[str, Term] = {}
        for line in self._read(self.path(category)).splitlines():
            t = parse_term(line)
            if t is None:
                continue
            old = found.setdefault(t.word, t)
            if old is not t:
                old.reading = old.reading or t.reading
                old.aliases = list(dict.fromkeys([*old.aliases, *t.aliases]))
        return list(found.values())

    def all(self) -> dict[str, list[Term]]:
        out = {c: self.read(c) for c in self.index()}
        plain = self.read("")
        return {"": plain, **out} if plain else out

    def request(self) -> list[dict]:
        """Everything in the form the input method takes (terms.sync): one row per word; aliases are terms of their own."""
        rows: dict[str, dict] = {}

        def row(word: str, category: str) -> dict:
            r = rows.setdefault(word, {"word": word, "categories": []})
            if category not in r["categories"]:
                r["categories"].append(category)
            return r

        everything = self.all()
        for category, terms in everything.items():
            for t in terms:
                r = row(t.word, category)
                if t.reading:
                    r["reading"] = t.reading
        own = set(rows)
        for category, terms in everything.items():
            for t in terms:
                for a in t.aliases:
                    r = row(a, category)
                    if a not in own:  # a term of its own somewhere: then it is not just another name
                        r.setdefault("alias_of", t.word)
        return list(rows.values())

    # ---- Changes ----

    def describe(self, category: str, text: str) -> None:
        """Add a category to the index or change its description; everything else in the file stays."""
        self.path(category)  # checks the name
        line = f"- {category}：{' '.join(text.split())}"
        lines = (self._read(self.project / INDEX) or INDEX_HEADER).splitlines()
        for i, old in enumerate(lines):
            m = _LINE.match(old)
            if m and m[1] == category:
                lines[i] = line
                break
        else:
            lines.append(line)
        self._write(self.project / INDEX, "\n".join(lines) + "\n")

    def add(self, category: str, terms: list[Term]) -> int:
        """Returns how many lines were added or changed."""
        path = self.path(category)
        lines = (self._read(path) or HEADER).splitlines()
        at = {t.word: i for i, line in enumerate(lines) if (t := parse_term(line))}
        n = 0
        for t in terms:
            if t.word not in at:
                at[t.word] = len(lines)
                lines.append(t.line())
                n += 1
                continue
            old = parse_term(lines[at[t.word]])
            assert old is not None
            new = Term(old.word, t.reading or old.reading, list(dict.fromkeys([*old.aliases, *t.aliases])))
            if new != old:
                lines[at[t.word]] = new.line()
                n += 1
        if n:
            self._write(path, "\n".join(lines) + "\n")
        return n

    def remove(self, words: list[str]) -> list[str]:
        """Remove terms (with their aliases) or single aliases, in every category; returns what was found."""
        gone, done = set(words), []
        for category in ["", *self.index()]:
            path = self.path(category)
            if not path.exists():
                continue
            out, changed = [], False
            for line in self._read(path).splitlines():
                t = parse_term(line)
                if t is not None and t.word in gone:
                    done.append(t.word)
                    changed = True
                    continue
                if t is not None and gone.intersection(t.aliases):
                    done += [a for a in t.aliases if a in gone]
                    t.aliases = [a for a in t.aliases if a not in gone]
                    line, changed = t.line(), True
                out.append(line)
            if changed:
                self._write(path, "\n".join(out) + "\n")
        return list(dict.fromkeys(done))
