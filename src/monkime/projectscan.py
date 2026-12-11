"""專案的英文詞：從 git 追蹤的檔案讀出檔名、資料夾名，以及程式裡定義的名稱（函式、類別…）。

給輸入法當英文詞（Engine.set_project_words）：pime、monkime、typinglog 這種詞表沒有的專案用詞，
接著中文打（`pime的dll`）也不會被轉成注音。只取英文字母開頭、3–24 個字元的詞；
snake_case／camelCase 拆成各段（askrate、typo、scale），完整的識別字本來就會被認成程式碼。

只在本機讀檔，詞只送給本機的輸入法（存在 %APPDATA%\\finite-monkime\\project_words.json）。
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
MAX_FILES = 3000
MAX_BYTES = 200_000


def split_identifier(name: str) -> list[str]:
    """askRate_v2Scale → ask、rate、v2、scale；全小寫的整個也算一個（typinglog）。"""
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
    """依出現次數排序的專案英文詞（最多 limit 個）。不是 git 專案就回傳空的。"""
    counts: Counter[str] = Counter()
    files = git_files(project)[:MAX_FILES]
    for rel in files:
        path = Path(rel)
        for part in path.parts:
            for w in split_identifier(Path(part).stem if part == path.name else part):
                counts[w] += 1
        if path.suffix.lower() in CODE_EXTS:
            try:
                with open(project / path, "rb") as f:
                    text = f.read(MAX_BYTES).decode("utf-8", errors="ignore")
            except OSError:
                continue
            for name in DEF.findall(text):
                for w in split_identifier(name):
                    counts[w] += 1
    words = [w for w, _ in counts.most_common() if WORD.match(w)]
    return words[:limit]
