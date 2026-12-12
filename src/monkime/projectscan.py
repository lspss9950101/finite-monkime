"""Project English words: read from the git-tracked files: file names, folder names, and the names defined in the code (functions, classes, ...).

Fed to the input method as English words (Engine.set_project_words). Project words that are not in the word list (pime, monkime, typinglog) then also stay unconverted when typed in Chinese text (`pime的dll`). Only words that start with an English letter and are 3-24 characters long are taken.
snake_case / camelCase names are split into parts (askrate, typo, scale), since complete identifiers are already recognized as code.

Files are read only locally, and the words go only to the local input method (stored in %APPDATA%\\finite-monkime\\project_words.json).
"""

from __future__ import annotations

import re
import subprocess
from collections import Counter
from pathlib import Path

CODE_EXTS = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".rs", ".go", ".java", ".kt", ".cs", ".cpp", ".cc", ".c", ".h", ".hpp",
    ".rb", ".php", ".swift", ".scala", ".lua", ".sh", ".ps1",
}
DEF = re.compile(
    r"\b(?:def|class|function|fn|func|struct|enum|interface|trait|type|impl|module|namespace)\s+([A-Za-z_][A-Za-z0-9_]*)"
)
WORD = re.compile(r"^[a-z][a-z0-9]{2,23}$")
# Everyday words (save, user, text; most names in code are made of them) are left out: without them the conversion is the same, and
# completion offers a wrong word less than half as often. -log P in the English word list; rarer ones (dll, syllable) and unlisted ones stay
COMMON_COST = 12.0
MAX_FILES = 3000
MAX_BYTES = 200_000


def split_identifier(name: str) -> list[str]:
    """askRate_v2Scale -> ask, rate, v2, scale. An all-lowercase name is also kept as one word (typinglog)."""
    parts: list[str] = []
    for chunk in re.split(r"[^A-Za-z0-9]+", name):
        if not chunk:
            continue
        parts += re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+", chunk)
        if chunk.islower() or chunk.isupper():
            parts.append(chunk)
    return [p.lower() for p in parts]


def git_files(project: Path) -> list[str]:
    try:
        out = subprocess.run(
            ["git", "ls-files"], cwd=project, capture_output=True, text=True, encoding="utf-8", timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return out.stdout.splitlines() if out.returncode == 0 else []


def scan_words(project: Path, limit: int = 2000) -> list[str]:
    """Project English words sorted by occurrence count (at most limit), without everyday words. Returns an empty list if this is not a git project."""
    counts: Counter[str] = Counter()
    files = git_files(project)[:MAX_FILES]
    root = project.resolve()
    for rel in files:
        path = Path(rel)
        for part in path.parts:
            for w in split_identifier(Path(part).stem if part == path.name else part):
                counts[w] += 1
        if path.suffix.lower() in CODE_EXTS and (project / path).resolve().is_relative_to(root):  # not through a link to outside the project
            try:
                with open(project / path, "rb") as f:
                    text = f.read(MAX_BYTES).decode("utf-8", errors="ignore")
            except OSError:
                continue
            for name in DEF.findall(text):
                for w in split_identifier(name):
                    counts[w] += 1
    if not counts:
        return []
    from .english import EnglishLexicon

    english = EnglishLexicon.load()
    words = [w for w, _ in counts.most_common() if WORD.match(w) and ((cost := english.cost(w)) is None or cost > COMMON_COST)]
    return words[:limit]
