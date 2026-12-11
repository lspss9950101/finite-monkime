"""程式碼片段偵測：路徑、網址、識別字、旗標、版本號……原樣保留，不轉成注音。

大千鍵盤裡字母、數字和 `, . / ; -` 都是注音鍵，所以 `origin/main` 會被讀成 ㄛㄖ…ㄥ…。
這裡只在「證據很強」時才認定是程式碼；每個模式有自己的成本（越小越有把握），
成本要比拿同一段按鍵去轉注音便宜，又不能便宜到吃掉正常的注音輸入（su3cl3、ji3ap、2k7meeting）。

證據來源：
- 注音沒有的字元：`_ @ ~ ` \\ ://`（出現在合法的片段結構裡就幾乎確定是程式碼）
- 注音裡不會出現的結構：`/` 在字首（ㄥ 不能當聲母）、`--` 接字母、`HEAD~1`
- 檔名＋常見副檔名、snake_case／camelCase、有兩段以上字母的路徑

分辨的關鍵：片段的每個「元件」（路徑的一段、識別字的一節）必須長得像單字——英文字母，
後面最多接數字（`python3`、`regsvr32`、`beta6`）；注音按鍵串（`6ru6g6yji4tj`、`xu/3au32`）數字夾在
字母中間，過不了這一關。這樣片段才不會把旁邊的中文按鍵一起吞掉。

`code_spans(keys, start)` 回傳從 start 起所有「合理的片段終點」與成本：
片段後面直接接中文（不打空白）時，終點可能在這段 ASCII 串的中間，所以列出每個合格的前綴，
由 lattice 決定切在哪。為了在 `--tokens刻`（--tokensdk）這種情形選對，最後一個英文詞
不在英文詞表時（engine 依 tail 加成本）會被加懲罰。
"""

from __future__ import annotations

import re
from collections.abc import Callable

EXTS = (
    "py md json toml yaml yml txt js ts tsx rs cpp h c cs go java sh ps1 dll exe lock cfg ini html css csv "
    "patch ico png jpg gif svg xml log bat sql tsv zip"
).split()

# 各模式的成本（越小越有把握）
COST_BACKTICK = 2.0  # 反引號包住的整段
COST_URL = 3.0
COST_AT = 3.0  # @ 開頭或 email
COST_FLAG = 4.0  # --flag
COST_SLASH_CMD = 4.0  # /review（ㄥ 不能當聲母，字首的 / 不會是注音）
COST_SNAKE = 4.0
COST_GITREF = 4.0  # HEAD~1
COST_CAMEL = 5.0
COST_FILE = 5.0  # session.py
COST_PATH = 5.0  # 三段以上，或最後一段有副檔名
COST_PATH2 = 6.0  # origin/main
COST_VERSION_V = 6.0  # v2.0.0-beta6
COST_VERSION = 9.0  # 3.13（數字開頭，最容易和注音混淆）
COST_TONE_END = 3.0  # 結尾是「字母＋聲調鍵數字」（origin/mainji3 的 3）：很可能吞了後面的注音

_EXT = "|".join(EXTS)
# 元件：純字母；字母＋尾端數字（字母至少 4 個：python3、regsvr32、beta6——數字 0 1 2 5 8 9 也是注音鍵，
# 短的 wu0、ga8 很可能是注音）；v2、rc1；純數字
_C = r"(?:[A-Za-z]+|[A-Za-z]{4,}\d+|(?:v|rc)\d+|\d+)"
_W = rf"\.?_*{_C}(?:[-_.]+{_C})*_*"  # 一段（檔名、識別字、旗標名）

_URL = re.compile(rf"[A-Za-z][A-Za-z+.-]*://{_W}(?::\d+)?(?:/{_W})*/?(?:[?#][\w=&%./-]*\w)?")
_FLAG = re.compile(rf"--{_C}(?:-{_C})*")
_SLASH_CMD = re.compile(r"/[A-Za-z]+(?:[-_][A-Za-z]+)*")
_AT = re.compile(rf"(?:{_W})?@{_W}(?:/{_W})*")
_GITREF = re.compile(rf"{_W}(?:/{_W})*[~^]\d+")
_CAMEL = re.compile(r"(?:([a-z]+)[A-Z][a-z]+[A-Za-z]*|[A-Z][a-z]+[A-Z][A-Za-z]*)\d*")
_WORD = re.compile(_W)
_PATH = re.compile(rf"(?:\.{{0,2}}/|~/)?{_W}(?:/{_W})+/?(?::\d+)*")
_VERSION_V = re.compile(rf"v\d+(?:\.\d+)+(?:-{_C}(?:[.-]{_C})*)?")
_VERSION = re.compile(rf"\d+(?:\.\d+)+(?:-{_C}(?:[.-]{_C})*)?")
_DOTFILE = re.compile(r"\.(?:git\w*|env\w*|claude)")
_EXT_END = re.compile(rf".*\.(?:{_EXT})", re.I)

# 起點前面是這些鍵（聲調）時，才允許片段「直接黏在中文後面」；其餘只允許空白／句首／非 ASCII 之後
_TONE_KEYS = "3467"
_SHORT_PREFIX = {"is", "on", "to", "as", "do", "my", "un"}  # isValid、onClick 這類兩個字母的 camelCase 開頭
# 一串 ASCII 非空白字元最長看到哪裡
_RUN_MAX = 120


def _has_letter(s: str) -> bool:
    return any(c.isascii() and c.isalpha() for c in s)


def _tail_word(s: str) -> str:
    """最後一個英文詞（snake／camel 的最後一節）；結尾是副檔名之類不需要檢查的回傳空字串。"""
    m = re.search(r"([A-Za-z]+)\d*$", s)
    if not m or _EXT_END.fullmatch(s):
        return ""
    w = m.group(1)
    parts = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", w)
    return (parts[-1] if parts else w).lower()


def _all_known(s: str, known: Callable[[str], bool]) -> bool:
    """s 裡每一個純字母的節（以 / . _ - 與數字分開）都是英文詞（至少 3 個字母；
    詞表裡有太多兩個字母的雜訊，fu、ru、jo 這類注音鍵串都在裡面）。"""
    parts = [p for p in re.split(r"[^A-Za-z]+", s) if p]
    return bool(parts) and all(len(p) >= 3 and known(p.lower()) for p in parts)


def _file_ok(name: str, ext: str, known: Callable[[str], bool]) -> bool:
    """檔名（name.ext）像不像真的：名稱太短的（ek.go）很像注音。

    一個字母的副檔名（.c .h）名稱要是英文詞；兩個字母名稱 4 字元；三個字母 3 字元；
    四個字母以上（uv.lock）2 字元。"""
    if len(ext) == 1:
        return len(name) >= 3 and _all_known(name, known)
    return len(name) >= (4 if len(ext) == 2 else 3 if len(ext) == 3 else 2)


def _classify(s: str, strict: bool, known: Callable[[str], bool]) -> tuple[float, bool] | None:
    """整段 s 是不是一個程式碼片段；是的話回傳 (成本, 要不要檢查結尾英文詞)。

    strict：起點前面是空白／句首／非 ASCII。
    """
    if len(s) < 2:
        return None
    if s[0] == "/" and _SLASH_CMD.fullmatch(s):  # 字首的 /：前面是聲調鍵也成立（ㄥ 不能接在聲調後面）
        return (COST_SLASH_CMD, True) if len(s) >= 4 else None
    if not strict and s[0] in "/.~" and not _DOTFILE.fullmatch(s):  # 黏在中文後面時，開頭的 . ~ 多半是注音
        return None
    if _URL.fullmatch(s):
        return COST_URL, True
    if _FLAG.fullmatch(s):
        return COST_FLAG, True
    if _AT.fullmatch(s):
        return COST_AT, True
    if _GITREF.fullmatch(s):
        return COST_GITREF, False
    if _VERSION_V.fullmatch(s):
        return COST_VERSION_V, False
    # 純數字的版本號最容易和注音混淆（5.4 = ㄓㄡˋ）：開頭是聲調鍵（不可能是音節開頭），或有三段以上
    if (strict or s[0] in _TONE_KEYS) and _VERSION.fullmatch(s) and (s[0] in _TONE_KEYS or s.count(".") >= 2):
        return COST_VERSION, False
    if _DOTFILE.fullmatch(s):
        return COST_FILE, False
    if "_" in s and _WORD.fullmatch(s) and _has_letter(s):
        return COST_SNAKE, True
    if "/" in s and _PATH.fullmatch(s):
        segs = [x for x in re.split(r"[/:]", s.lstrip("./~")) if x]
        last = segs[-1]
        if "." in last and not _EXT_END.fullmatch(last):  # README.mdru84：不是已知副檔名，多半吞了注音
            return None
        if sum(1 for x in segs if _has_letter(x)) >= 2 and len(s) >= 5:
            has_ext = bool(_EXT_END.fullmatch(last))
            if has_ext and len(segs) == 2:  # 三段以上的路徑證據夠強（src/monkime/lm.py）
                name, _, ext = last.rpartition(".")
                if not _file_ok(name, ext, known):
                    return None
            # 純字母、沒有副檔名的路徑（origin/main）和省略聲調的注音（jiapau/wu）長得一樣：
            # 每一節都要是英文詞才算
            if not has_ext and not _all_known(s, known):
                return None
            return (COST_PATH if len(segs) >= 3 or has_ext else COST_PATH2), True
        return None
    if "." in s and _WORD.fullmatch(s) and _EXT_END.fullmatch(s):
        name, _, ext = s.rpartition(".")
        return (COST_FILE, False) if _file_ok(name, ext, known) else None
    m = _CAMEL.fullmatch(s) if len(s) >= 4 else None
    # camelCase 開頭的小寫部分要是英文詞（set、min），否則可能是注音鍵黏著英文專有名詞（gmSteam）
    if m and (m.group(1) is None or (m.group(1) in _SHORT_PREFIX or len(m.group(1)) >= 3 and known(m.group(1)))):
        return COST_CAMEL, True
    return None


def _backtick_end(keys: str, i: int) -> int | None:
    """keys[i] 是反引號時，配對的結尾反引號位置 + 1；找不到、或中間有換行就 None。"""
    j = keys.find("`", i + 1, i + 1 + 160)
    if j <= i + 1 or "\n" in keys[i:j]:
        return None
    return j + 1


def code_spans(keys: str, start: int, known: Callable[[str], bool] = lambda w: True) -> list[tuple[int, float, bool, str]]:
    """從 start 起的程式碼片段：[(終點, 成本, 後面是不是直接黏著英數字, 結尾英文詞)]。

    known：英文詞表查詢（小寫）；沒有純字母證據的路徑和 camelCase 要靠它。
    結尾英文詞非空時，engine 會檢查它在不在英文詞表，不在就加懲罰（見 EngineConfig.code_unknown_tail）。
    起點限制：前面是句首／空白／非 ASCII（strict），或聲調鍵（片段直接黏在中文後面）。
    """
    n = len(keys)
    prev = keys[start - 1] if start > 0 else ""
    strict = prev == "" or prev == " " or not prev.isascii() or prev == "\n"
    if not strict and prev not in _TONE_KEYS and prev != "`":
        return []
    ch = keys[start]
    if ch == "`":
        end = _backtick_end(keys, start)
        return [(end, COST_BACKTICK, False, "")] if end else []
    if not (ch.isascii() and not ch.isspace()):
        return []
    end = start
    limit = min(n, start + _RUN_MAX)
    while end < limit and keys[end].isascii() and not keys[end].isspace():
        end += 1
    run = keys[start:end]
    # 快速篩選：沒有任何「程式碼結構」的跡象就不用逐一試
    if not any(c in run for c in "/_@~.:-") and not any(
        a.islower() and b.isupper() for a, b in zip(run, run[1:])
    ):
        return []
    out: list[tuple[int, float, bool, str]] = []
    for k in range(start + 2, end + 1):
        s = keys[start:k]
        if not (s[-1].isalnum() or s.endswith("__")):  # 結尾要是英數字（dunder 的 __ 例外）
            continue
        r = _classify(s, strict, known)
        if r is None:
            continue
        cost, check_tail = r
        if s[-1] in _TONE_KEYS and len(s) > 1 and s[-2].isalpha() and check_tail:
            cost += COST_TONE_END
        nxt = keys[k] if k < n else ""
        glued = nxt.isascii() and nxt.isalnum() and nxt != ""
        out.append((k, cost, glued, _tail_word(s) if check_tail else ""))
    return out
