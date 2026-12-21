"""The dictionary and the Chinese completion list, computed once and saved: data/snapshot.bin.

    python -m monkime.snapshot        write it (the installers do, with the Python they ship)

Reading the word lists and building the indexes from them is most of the start; reading the result back takes a fifth of that.
The file is only a cache. It names what it was made from (stamp): the word lists, the code that reads them and the Python version
(marshal's format is Python's own). When any of these differ, or the file is missing or damaged, load() returns None and the
dictionary is built from the word lists as before, so changing a word list or the code needs no other step.
"""

from __future__ import annotations

import logging
import marshal
import os
import sys
import time
import zlib
from pathlib import Path

from . import bopomofo, completion, dictionary
from .completion import Lexicon
from .dictionary import Dictionary

log = logging.getLogger(__name__)

DEFAULT_SNAPSHOT = Path(__file__).resolve().parents[2] / "data" / "snapshot.bin"
MAGIC = b"monkime snapshot 1\n"
# Of a longer file only the size and this much from its start are compared: the bigram file is 90 MB, and only its first rows
# (the word counts, completion.word_counts) are used here
HEAD = 8 << 20


def sources() -> list[Path]:
    """The files the snapshot is computed from: data and code."""
    return [
        dictionary.DEFAULT_TSI, dictionary.DEFAULT_CHAR_FREQ, dictionary.DEFAULT_WIKI_WORDS, dictionary.DEFAULT_FORUM_WORDS,
        dictionary.DEFAULT_OFFICIAL_WORDS, dictionary.DEFAULT_CORPUS_WORDS, completion.DEFAULT_COUNTS, completion.DEFAULT_PAIRS,
        *(Path(m.__file__) for m in (bopomofo, completion, dictionary)), Path(__file__),
    ]


def _fingerprint(path: Path) -> str:
    try:
        with open(path, "rb") as f:
            return f"{path.name} {os.fstat(f.fileno()).st_size} {zlib.crc32(f.read(HEAD)):08x}"
    except FileNotFoundError:
        return f"{path.name} -"


def stamp() -> bytes:
    return "; ".join([sys.implementation.cache_tag or "", sys.version.split()[0], *map(_fingerprint, sources())]).encode()


def save(path: Path | None = None) -> Path:
    """Compute both from the word lists and write the file."""
    path = path or DEFAULT_SNAPSHOT
    made_from = stamp()
    d = Dictionary.load()
    body = marshal.dumps((d.state(), Lexicon.from_dictionary(d).state()))
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(MAGIC + made_from + b"\n" + b"%08x\n" % zlib.crc32(body))
        f.write(body)
    os.replace(tmp, path)
    return path


def load(path: Path | None = None) -> tuple[Dictionary, Lexicon] | None:
    """(the dictionary, its completion list); None when there is no snapshot of the word lists as they are now."""
    path = path or DEFAULT_SNAPSHOT
    t = time.perf_counter()
    try:
        with open(path, "rb") as f:
            if f.readline() != MAGIC or f.readline() != stamp() + b"\n":
                log.info("The dictionary snapshot was made from something else; not used")
                return None
            crc, body = f.readline(), f.read()
        if crc != b"%08x\n" % zlib.crc32(body):  # (marshal must not be given damaged data)
            log.warning("The dictionary snapshot is damaged; not used")
            return None
        words, completions = marshal.loads(body)
        out = Dictionary.from_state(words), Lexicon.from_state(completions)
    except FileNotFoundError:
        return None
    except Exception:
        log.exception("The dictionary snapshot could not be read; not used")
        return None
    log.info("dictionary snapshot read in %.2f s", time.perf_counter() - t)
    return out


if __name__ == "__main__":
    written = save()
    print(f"{written}: {written.stat().st_size / 1e6:.0f} MB")
