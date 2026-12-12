"""Interactive test: uv run python -m monkime [keys]

With no arguments, starts interactive mode: one key sequence per line.
"""

from __future__ import annotations

import sys
import time

from .bopomofo import keys_to_display
from .dictionary import Dictionary
from .engine import Engine
from .english import EnglishLexicon


def show(engine: Engine, keys: str) -> None:
    t0 = time.perf_counter()
    cands = engine.convert(keys, n=5)
    ms = (time.perf_counter() - t0) * 1000
    print(f"注音：{keys_to_display(keys)}  ({ms:.1f} ms)")
    for i, c in enumerate(cands, 1):
        segs = " / ".join(s.text for s in c.segments)
        print(f"  {i}. {c.text}    [{segs}]  cost={c.cost:.1f}")


def main() -> None:
    from .lm import BigramLM

    engine = Engine(Dictionary.load(), EnglishLexicon.load(), lm=BigramLM.load())
    if len(sys.argv) > 1:
        for keys in sys.argv[1:]:
            show(engine, keys)
        return
    try:
        while True:
            keys = input("> ")
            if keys:
                show(engine, keys)
    except (EOFError, KeyboardInterrupt):
        pass


if __name__ == "__main__":
    main()
