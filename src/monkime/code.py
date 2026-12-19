"""Code-snippet detection: paths, URLs, identifiers, flags, version numbers, ... are kept as they are and not converted to Bopomofo.

In the Dachen keyboard, letters, digits and `, . / ; -` are all Bopomofo keys, so `origin/main` would be read as ㄛㄖ…ㄥ….
A snippet is recognized as code here only when the evidence is very strong. Each pattern has its own cost (the smaller, the more confident),
and the cost must be cheaper than converting the same keystrokes to Bopomofo, but not so cheap that it swallows normal Bopomofo input (su3cl3, ji3ap, 2k7meeting).

Sources of evidence:
- characters Bopomofo does not have: `_ @ ~ ` \\ ://` (appearing in a legal snippet structure makes it almost certainly code)
- structures that never occur in Bopomofo: `/` at the start (ㄥ cannot be an initial), `--` followed by a letter, `HEAD~1`
- a file name with a common extension, snake_case / camelCase, paths with two or more alphabetic segments

What tells them apart: each component of a snippet (a segment of a path, a section of an identifier) must look like a word: English letters, followed by at most digits (`python3`, `regsvr32`, `beta6`).
Bopomofo key strings (`6ru6g6yji4tj`, `xu/3au32`) have digits sitting between letters, so they fail this check. That way a snippet does not swallow the Chinese keystrokes beside it.

`code_spans(keys, start)` returns all reasonable end points and costs for snippets starting at start:
when a snippet is directly followed by Chinese (no space), the end point may fall in the middle of this ASCII run, so every valid prefix is listed,
and the lattice decides where to cut. To choose correctly in cases like `--tokens刻` (--tokensdk), the last English word
is penalized when it is not in the English word list (the engine adds the cost according to the tail).
"""

from __future__ import annotations

import re
from collections.abc import Callable

EXTS = (
    "py md json toml yaml yml txt js ts tsx rs cpp h c cs go java sh ps1 dll exe lock cfg ini html css csv "
    "patch ico png jpg gif svg xml log bat sql tsv zip"
).split()
# everyday files (documents, pictures, sound, video, archives): also after a Chinese name (報價單.xlsx), where the extension is all there is
DOC_EXTS = (
    "pdf doc docx xls xlsx ppt pptx odt ods odp rtf epub mobi txt csv jpg jpeg png gif heic webp bmp tif tiff svg "
    "mp3 mp4 m4a wav flac aac ogg mov avi mkv webm zip rar 7z apk dmg iso"
).split()
EXTS += [x for x in DOC_EXTS if x not in EXTS]
# top-level domains of addresses typed without https:// (shopee.tw, bit.ly/3abc, example.com.tw)
TLDS = "com net org edu gov io co me ly be tw jp hk cn uk us cc tv app dev ai info biz xyz gg so to fm".split()
# these are Bopomofo keys too (com ㄏㄟㄩ, so ㄋㄟ, fm ㄑㄩ): toneless Bopomofo ending in .so is not an address unless more says so
_TLD_READS = frozenset("com io co ly jp hk uk app ai info gg so to fm".split())

# costs per pattern (the smaller, the more confident)
COST_BACKTICK = 2.0  # the whole span wrapped in backticks
COST_URL = 3.0
COST_AT = 3.0  # starts with @, or an email address
COST_FLAG = 4.0  # --flag
COST_SLASH_CMD = 4.0  # /review (ㄥ cannot be an initial, so a leading / is never Bopomofo)
COST_SNAKE = 4.0
COST_GITREF = 4.0  # HEAD~1
COST_CAMEL = 5.0
COST_FILE = 5.0  # session.py
COST_PATH = 5.0  # three or more segments, or the last segment has an extension
COST_PATH2 = 6.0  # origin/main
COST_VERSION_V = 6.0  # v2.0.0-beta6
COST_VERSION = 9.0  # 3.13 (starts with a digit, the most easily confused with Bopomofo)
COST_TONE_END = 3.0  # ends with "letters + a tone-key digit" (the 3 in origin/mainji3): probably swallowed the Bopomofo that follows

_EXT = "|".join(EXTS)
# components: pure letters; letters plus trailing digits (at least 4 letters: python3, regsvr32, beta6; the digits 0 1 2 5 8 9 are also Bopomofo keys,
# so short ones such as wu0 and ga8 are probably Bopomofo); v2, rc1; pure digits
_C = r"(?:[A-Za-z]+|[A-Za-z]{4,}\d+|(?:v|rc)\d+|\d+)"
_W = rf"\.?_*{_C}(?:[-_.]+{_C})*_*"  # one segment (file name, identifier, flag name)

_URL = re.compile(rf"[A-Za-z][A-Za-z+.-]*://{_W}(?::\d+)?(?:/{_W})*/?(?:[?#][\w=&%./-]*\w)?")
_URL_HEAD = re.compile(r"(?:https?|ftp|file|ssh|wss?):/")  # https://… typed this far
_DRIVE = re.compile(rf"[A-Za-z]:(?:[/\\]{{1,2}}{_W})*[/\\]{{0,2}}")  # C:/Users/ (: is no Bopomofo key)
_FLAG = re.compile(rf"--(?=[A-Za-z]){_C}(?:-{_C})*")  # a letter right after --: --1 is -- plus the Bopomofo ㄅ, not a flag
_SLASH_CMD = re.compile(r"/[A-Za-z]+(?:[-_][A-Za-z]+)*")
_AT = re.compile(rf"(?:{_W})?@{_W}(?:/{_W})*")
_GITREF = re.compile(rf"{_W}(?:/{_W})*[~^]\d+")
_CAMEL = re.compile(r"(?:([a-z]+)[A-Z][a-z]+[A-Za-z]*|[A-Z][a-z]+[A-Z][A-Za-z]*)\d*")
_WORD = re.compile(_W)
_PATH = re.compile(rf"(?:(?:\.{{1,2}}/)+|~?/)?{_W}(?:/{_W})+/?(?::\d+)*")
_HERE_FILE = re.compile(rf"(?:\.{{1,2}}/)+({_W})\.({'|'.join(EXTS)})")  # ./run.sh
_VERSION_V = re.compile(rf"v\d+(?:\.\d+)+(?:-{_C}(?:[.-]{_C})*)?")
_VERSION = re.compile(rf"\d+(?:\.\d+)+(?:-{_C}(?:[.-]{_C})*)?")
_DOTFILE = re.compile(r"\.(?:git\w*|env\w*|claude)")
_DOMAIN = re.compile(rf"(?:www\.)?[A-Za-z0-9][A-Za-z0-9-]*(?:\.[A-Za-z0-9][A-Za-z0-9-]*)*\.(?:{'|'.join(TLDS)})(?:\.(?:tw|hk|jp|uk|cn))?"
                     r"(?:/[A-Za-z0-9._~%+=&?#-]*)*")
_LONE_EXT = re.compile(rf"\.(?:{'|'.join(DOC_EXTS)})")  # .xlsx right after a Chinese name; lowercase only (.Doc is a word)
_HOME = re.compile(rf"~/{_W}(?:/{_W})*/?")  # ~/Downloads: ~ is no Bopomofo key
_FOLDER = re.compile(r"[A-Z][a-z]{2,}/")  # Desktop/ before a Chinese name: a capital is never a Bopomofo key
_CAPS_DASH = re.compile(r"[A-Z]{2,}[A-Za-z]*(?:-[A-Za-z0-9]+)+")  # COVID-19, USB-C: capitals are never Bopomofo keys
_EXT_END = re.compile(rf".*\.(?:{_EXT})", re.I)

# A snippet is allowed to stick directly to preceding Chinese only when the character before its start is one of these keys (tones); otherwise only after a space, at the start of a line, or after non-ASCII
_TONE_KEYS = "3467"
_SHORT_PREFIX = {"is", "on", "to", "as", "do", "my", "un"}  # two-letter camelCase starts such as isValid, onClick
# how far a run of non-space ASCII characters extends
_RUN_MAX = 120


def _has_letter(s: str) -> bool:
    return any(c.isascii() and c.isalpha() for c in s)


def _tail_word(s: str) -> str:
    """The last English word (the last section of a snake_case or camelCase name); returns an empty string when the ending (such as a file extension) needs no check."""
    m = re.search(r"([A-Za-z]+)\d*$", s)
    if not m or _EXT_END.fullmatch(s):
        return ""
    w = m.group(1)
    parts = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", w)
    return (parts[-1] if parts else w).lower()


def _all_known(s: str, known: Callable[[str], bool]) -> bool:
    """Every pure-letter section of s (split by / . _ - and digits) is an English word (at least 3 letters;
    the word list has too much two-letter noise: letter strings such as fu, ru, jo are all in it)."""
    parts = [p for p in re.split(r"[^A-Za-z]+", s) if p]
    return bool(parts) and all(len(p) >= 3 and known(p.lower()) for p in parts)


def _long_path(segs: list[str], known: Callable[[str], bool]) -> bool:
    """Three or more folders of at least 3 letters, the first of them English words: src/monkime/pime."""
    return (len(segs) >= 3 and all(len(x) >= 3 and x.isalpha() for x in segs) and known(segs[0].lower()))


def _file_ok(name: str, ext: str, known: Callable[[str], bool]) -> bool:
    """Whether the file name (name.ext) looks real: names that are too short (ek.go) look like Bopomofo.

    A one-letter extension (.c .h) needs an English word as its name; a two-letter name needs 4 characters; a three-letter one needs 3 characters;
    four letters or more (uv.lock): 2 characters."""
    if len(ext) == 1:
        return len(name) >= 3 and _all_known(name, known)
    return len(name) >= (4 if len(ext) == 2 else 3 if len(ext) == 3 else 2)


def _classify(s: str, strict: bool, known: Callable[[str], bool]) -> tuple[float, bool] | None:
    """Whether all of s is one code snippet; if so, returns (cost, whether the ending English word should be checked).

    strict: the character before the start is a space, the start of a line, or non-ASCII.
    """
    if len(s) < 2:
        return None
    if s[0] == "/" and _SLASH_CMD.fullmatch(s):  # a leading /: also valid when a tone key comes before it (ㄥ cannot follow a tone)
        return (COST_SLASH_CMD, True) if len(s) >= 4 else None
    if not strict and s[0] in "/.~" and not _DOTFILE.fullmatch(s) and not _LONE_EXT.fullmatch(s):  # when stuck to preceding Chinese, a leading . or ~ is usually Bopomofo
        return None
    if _URL.fullmatch(s):
        return COST_URL, True
    if strict and _HOME.fullmatch(s):
        return COST_PATH, False
    if strict and _FOLDER.fullmatch(s) and known(s[:-1].lower()):
        return COST_PATH2, False
    if _URL_HEAD.fullmatch(s):
        return COST_URL, False
    if strict and len(s) > 2 and _DRIVE.fullmatch(s):
        return COST_URL, True
    if _FLAG.fullmatch(s):
        return COST_FLAG, True
    if strict and _domain_ok(s, known):
        return COST_PATH, False
    if _LONE_EXT.fullmatch(s):
        return COST_FILE, False
    if _CAPS_DASH.fullmatch(s):
        return COST_SNAKE, False
    if _AT.fullmatch(s):
        return COST_AT, True
    if _GITREF.fullmatch(s):
        return COST_GITREF, False
    if _VERSION_V.fullmatch(s):
        return COST_VERSION_V, False
    # A pure-digit version number is the most easily confused with Bopomofo (5.4 = ㄓㄡˋ): it counts only if it starts with a tone key (which cannot start a syllable), or has three or more segments
    if (strict or s[0] in _TONE_KEYS) and _VERSION.fullmatch(s) and (s[0] in _TONE_KEYS or s.count(".") >= 2):
        return COST_VERSION, False
    if _DOTFILE.fullmatch(s):
        return COST_FILE, False
    if "_" in s and _WORD.fullmatch(s) and _has_letter(s):
        return COST_SNAKE, True
    if (m := _HERE_FILE.fullmatch(s)) and (_all_known(m.group(1), known) or _file_ok(m.group(1), m.group(2), known)):
        return COST_PATH, False
    if "/" in s and _PATH.fullmatch(s):
        segs = [x for x in re.split(r"[/:]", s.lstrip("./~")) if x]
        last = segs[-1]
        if "." in last and not _EXT_END.fullmatch(last):  # README.mdru84: not a known extension, probably swallowed Bopomofo
            return None
        if sum(1 for x in segs if _has_letter(x)) >= 2 and len(s) >= 5:
            has_ext = bool(_EXT_END.fullmatch(last))
            if has_ext and len(segs) == 2:  # a path with three or more segments is strong evidence on its own (src/monkime/lm.py)
                name, _, ext = last.rpartition(".")
                if not _file_ok(name, ext, known):
                    return None
            # A pure-letter path with no extension (origin/main) looks the same as Bopomofo with the tones left out (jiapau/wu):
            # every section must be an English word for it to count
            # or most of them in a long path (src/monkime/pime/)
            if not has_ext and not _all_known(s, known) and not _long_path(segs, known):
                return None
            return (COST_PATH if len(segs) >= 3 or has_ext else COST_PATH2), True
        return None
    if "." in s and _WORD.fullmatch(s) and _EXT_END.fullmatch(s):
        name, _, ext = s.rpartition(".")
        return (COST_FILE, False) if _file_ok(name, ext, known) else None
    m = _CAMEL.fullmatch(s) if len(s) >= 4 else None
    # the lowercase part after a camelCase start must be an English word (set, min); otherwise it may be Bopomofo keys stuck to an English proper noun (gmSteam)
    if m and (m.group(1) is None or (m.group(1) in _SHORT_PREFIX or len(m.group(1)) >= 3 and known(m.group(1)))):
        return COST_CAMEL, True
    return None


def _domain_ok(s: str, known: Callable[[str], bool]) -> bool:
    """A web address without https:// (shopee.tw, line.me/ti/p/abc): the name before the domain has two letters at least, so
    Bopomofo stuck together with a dot (ㄡ) is not taken for one (gov.tw needs a space or the start of a line before it).
    A domain that is Bopomofo keys too (.com, .so) needs more: www., a path, a second-level domain (.com.tw) or a name that is an English word."""
    if not _DOMAIN.fullmatch(s) or s.endswith("."):
        return False
    host, slash, _ = s.partition("/")
    labels = host.removeprefix("www.").split(".")
    if sum(c.isalpha() for c in labels[0]) < 2:
        return False
    if labels[-1] not in _TLD_READS or host.startswith("www.") or slash or len(labels) > 2 and labels[-2] in TLDS:
        return True
    return known(labels[0].lower())


def _backtick_end(keys: str, i: int) -> int | None:
    """If keys[i] is a backtick, the position of the closing backtick + 1; None if there is none or there is a newline in between."""
    j = keys.find("`", i + 1, i + 1 + 160)
    if j <= i + 1 or "\n" in keys[i:j]:
        return None
    return j + 1


def code_spans(keys: str, start: int, known: Callable[[str], bool] = lambda w: True) -> list[tuple[int, float, bool, str]]:
    """Code snippets from start: [(end point, cost, whether an English letter or digit sticks directly after it, ending English word)].

    known: English word list lookup (lowercase); paths without pure-letter evidence and camelCase rely on it.
    If the ending English word is non-empty, the engine checks whether it is in the English word list and adds a penalty if it is not (see EngineConfig.code_unknown_tail).
    Start restriction: the character before is the start of a line, a space, or non-ASCII (strict), or a tone key (the snippet sticks directly to Chinese).
    """
    n = len(keys)
    prev = keys[start - 1] if start > 0 else ""
    strict = prev == "" or prev == " " or not prev.isascii() or prev == "\n"
    if not strict and prev not in _TONE_KEYS and prev != "`":
        # 報價單.xlsx: the extension right after a Chinese name typed without its last tone
        m = _LONE_EXT.match(keys, start)
        if m and not keys[m.end() : m.end() + 1].isalnum():
            return [(m.end(), COST_FILE, False, "")]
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
    # quick filter: if there is no sign of code structure at all, do not try them one by one
    if not any(c in run for c in "/_@~.:-\\") and not any(
        a.islower() and b.isupper() for a, b in zip(run, run[1:])
    ):
        return []
    out: list[tuple[int, float, bool, str]] = []
    for k in range(start + 2, end + 1):
        s = keys[start:k]
        # the ending must be alphanumeric, the __ of a dunder, or the / of a URL or a folder (https://github.com/, src/main/:
        # left out, it would be a syllable of its own, ㄥ 鞥)
        # A dot right after a URL with nothing after it yet: the URL goes on, or the sentence ends (ㄡ 偶 cannot be told from it)
        dot = s[-1] == "." and (k == n or keys[k] == " ") and _URL.fullmatch(s[:-1])
        if not (s[-1].isalnum() or s.endswith("__") or s[-1] in "/\\" or dot):
            continue
        r = _classify(s[:-1] if dot else s, strict, known)
        if r is None:
            continue
        cost, check_tail = r
        if s[-1] in _TONE_KEYS and len(s) > 1 and s[-2].isalpha() and check_tail:
            cost += COST_TONE_END
        nxt = keys[k] if k < n else ""
        glued = nxt.isascii() and nxt.isalnum() and nxt != ""
        out.append((k, cost, glued, _tail_word(s.rstrip("/\\.")) if check_tail else ""))
    return out
