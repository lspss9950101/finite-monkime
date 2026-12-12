"""Evaluation: test sentence -> reverse-looked-up keystrokes -> engine -> comparison.

Usage:
    uv run python -m monkime.evaluate [corpus file ...] [--no-tone] [--latency] [--errors]

Corpus format: one sentence per line; lines starting with # are comments. You can also write `sentence<TAB>keys` to give the keystrokes directly.
English letters and spaces in a sentence are typed as they are; the Chinese part is reverse-looked-up in the dictionary to Dachen keystrokes.

Spaces are ignored when comparing (they only affect layout). The 「language switch accuracy」 is calculated separately:
the share of sentences whose output English word sequence exactly matches the reference (only sentences that contain English or output English are counted).
"""

from __future__ import annotations

import argparse
import re
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path

from .bopomofo import keys_to_display
from .dictionary import Dictionary
from .engine import Engine
from .english import DEFAULT_FILES as DEFAULT_ENGLISH_FILES
from .english import EnglishLexicon
from .reverse import ReverseLookupError, sentence_to_units

EVAL_DIR = Path(__file__).resolve().parents[2] / "eval"
DEFAULT_CORPORA = [EVAL_DIR / "sentences.txt", EVAL_DIR / "mixed.txt"]

_EN_WORD = re.compile(r"[A-Za-z]+")


def edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def normalize(text: str) -> str:
    return text.replace(" ", "")


def english_words(text: str) -> list[str]:
    return _EN_WORD.findall(text)


@dataclass
class Case:
    sentence: str
    keys: str


@dataclass
class Report:
    name: str = ""
    note: str = ""  # e.g. "no LM": printed after the score line, so it is not missed when only the scores are read
    sentences: int = 0
    sentence_correct: int = 0
    chars: int = 0
    char_errors: int = 0
    keys: int = 0
    skipped: int = 0
    lang_cases: int = 0
    lang_correct: int = 0
    token_total: int = 0  # number of code snippets in the sentence (--tokens)
    token_kept: int = 0  # of those, how many appear in the output as-is
    latencies_ms: list[float] = field(default_factory=list)

    def print(self) -> None:
        s = max(self.sentences, 1)
        c = max(self.chars, 1)
        print(f"── {self.name}")
        print(f"sentences         {self.sentences} (skipped {self.skipped})")
        print(f"sentence top-1 acc. {self.sentence_correct / s:.1%}  ({self.sentence_correct}/{self.sentences}){self.note}")
        print(f"char accuracy     {1 - self.char_errors / c:.1%}  (wrong {self.char_errors}/{self.chars} chars)")
        print(f"keys per char     {self.keys / c:.2f}")
        if self.lang_cases:
            print(
                f"language switch acc. {self.lang_correct / self.lang_cases:.1%}"
                f"  ({self.lang_correct}/{self.lang_cases})"
            )
        if self.token_total:
            print(
                f"snippet retention {self.token_kept / self.token_total:.1%}  ({self.token_kept}/{self.token_total})"
            )
        if self.latencies_ms:
            lat = sorted(self.latencies_ms)
            p95 = lat[int(len(lat) * 0.95) - 1] if len(lat) >= 20 else lat[-1]
            print(
                f"latency per key (ms)  avg {statistics.mean(lat):.1f}  median {statistics.median(lat):.1f}"
                f"  p95 {p95:.1f}  max {lat[-1]:.1f}"
            )


def load_cases(
    path: Path, d: Dictionary, with_tones: bool, separators: bool = True, abbrev: bool = False,
    noise: float = 0.0, seed: int = 0,
) -> tuple[list[Case], list[str]]:
    from .typo import Typist

    typist = Typist(noise, seed=seed) if noise else None
    cases, skipped = [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if "\t" in line:
            sentence, keys = line.split("\t", 1)
            cases.append(Case(sentence.strip(), keys))
            continue
        sentence = line.strip()
        try:
            units = sentence_to_units(sentence, d, with_tones, separators, abbrev, typist)
            cases.append(Case(sentence, "".join(k for _, k in units)))
        except ReverseLookupError as e:
            skipped.append(f"{sentence}  ({e})")
    return cases, skipped


def sentence_tokens(sentence: str, tokens: list[str]) -> list[str]:
    """Code snippets appearing in the sentence (long ones are matched first; a position that has been matched is not matched again)."""
    found, mask = [], sentence
    for tok in sorted(tokens, key=len, reverse=True):
        while tok in mask:
            found.append(tok)
            mask = mask.replace(tok, "\0" * len(tok), 1)
    return found


def run(
    engine: Engine, cases: list[Case], latency: bool = False, show_errors: bool = False,
    tokens: list[str] | None = None,
) -> Report:
    report = Report()
    for case in cases:
        if latency:
            for k in range(1, len(case.keys) + 1):
                t0 = time.perf_counter()
                engine.convert(case.keys[:k], n=1, context="")
                report.latencies_ms.append((time.perf_counter() - t0) * 1000)
        best = engine.convert(case.keys, n=1, context="")[0]
        ref, hyp = normalize(case.sentence), normalize(best.text)
        report.sentences += 1
        report.sentence_correct += hyp == ref
        report.chars += len(ref)
        report.char_errors += min(edit_distance(ref, hyp), len(ref))
        report.keys += len(case.keys)
        kept = None
        if tokens:
            toks = sentence_tokens(case.sentence, tokens)
            hyp_mask = best.text
            kept = 0
            for tok in toks:  # must appear as-is in the output (each snippet uses up one occurrence)
                if tok in hyp_mask:
                    kept += 1
                    hyp_mask = hyp_mask.replace(tok, "\0", 1)
            report.token_total += len(toks)
            report.token_kept += kept
            kept = kept == len(toks)
        ref_en, hyp_en = english_words(case.sentence), english_words(best.text)
        lang_ok = ref_en == hyp_en
        if ref_en or hyp_en:
            report.lang_cases += 1
            report.lang_correct += lang_ok
        if show_errors and (hyp != ref or not lang_ok or kept is False):
            print(f"✗ reference {case.sentence}")
            print(f"  output {best.text}")
            print(f"  segments {' / '.join(f'{s.text}({s.kind})' if s.kind != 'zh' else s.text for s in best.segments)}")
            print(f"  keys {case.keys!r}  {keys_to_display(case.keys)}")
    return report


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Evaluate whole-sentence conversion")
    parser.add_argument("corpus", nargs="*", type=Path, default=DEFAULT_CORPORA)
    parser.add_argument("--no-tone", action="store_true", help="omit all tones when reverse-looking up keystrokes")
    parser.add_argument("--latency", action="store_true", help="measure latency key by key (convert each prefix)")
    parser.add_argument("--errors", action="store_true", help="list the sentences that were converted wrongly")
    parser.add_argument("--no-separator", action="store_true", help="do not type a separating space when English is followed by Chinese")
    parser.add_argument("--abbrev", action="store_true", help="abbreviated input: for words of 2+ characters, type only the first Bopomofo symbol of each character")
    parser.add_argument("--noise", type=float, default=0.0, help="probability that each syllable is mistyped (simulated typos)")
    parser.add_argument("--tokens", type=Path, help="list of code snippets (one per line); computes the snippet retention rate")
    parser.add_argument("--no-code", action="store_true", help="turn off code-snippet edges (for comparison)")
    parser.add_argument("--no-typo", action="store_true", help="turn off typo correction")
    parser.add_argument("--no-lm", action="store_true", help="do not use the general language model (data/chinese/bigram.tsv)")
    parser.add_argument("--no-rerank", action="store_true", help="do not use the candidate reranking model (data/reranker/)")
    parser.add_argument("--project-words", type=Path, help="scan the English words of this git project (projectscan) and add them to the engine")
    args = parser.parse_args(argv)

    t0 = time.perf_counter()
    d = Dictionary.load()
    en = EnglishLexicon.load()
    print(
        f"loaded dictionary in {time.perf_counter() - t0:.2f} s: "
        f"Chinese {sum(len(v) for v in d.by_bases.values())} entries, English {len(en)} words"
    )
    if not DEFAULT_ENGLISH_FILES[0].exists():
        print(
            "⚠ English frequency table data/english/words.tsv not found; using only the seed word list; "
            "run uv run scripts/build_english.py to generate it, otherwise the numbers cannot be compared with the baseline"
        )
    print(f"mode: {'abbreviated' if args.abbrev else 'tones omitted' if args.no_tone else 'full tones'}")
    from .engine import EngineConfig

    from .lm import BigramLM

    lm = None if args.no_lm else BigramLM.load()
    if lm is None and not args.no_lm:
        print("⚠⚠ no data/chinese/bigram.tsv: not using the general language model; the numbers cannot be compared with runs that use the LM ⚠⚠")
    from .rerank import Reranker

    rr = None if args.no_rerank else Reranker.load()
    if rr is not None:
        from .rerank import DEFAULT_MODEL

        print(f"(using candidate reranking model {DEFAULT_MODEL.relative_to(DEFAULT_MODEL.parents[2])})")
    engine = Engine(d, en, EngineConfig(typo=not args.no_typo, code=not args.no_code), lm=lm, reranker=rr)
    if args.project_words:
        from .projectscan import scan_words

        engine.set_project_words(scan_words(args.project_words))
        print(f"(project English words {len(engine.project_words)}: {args.project_words})")

    tokens = None
    if args.tokens:
        tokens = [t for t in args.tokens.read_text(encoding="utf-8").splitlines() if t]
    for path in args.corpus:
        cases, skipped = load_cases(
            path, d, with_tones=not args.no_tone, separators=not args.no_separator, abbrev=args.abbrev,
            noise=args.noise,
        )
        for s in skipped:
            print(f"skipped: {s}")
        report = run(engine, cases, args.latency, args.errors, tokens)
        report.name = path.name
        report.note = "  ⚠ no LM" if lm is None else ""
        report.skipped = len(skipped)
        report.print()


if __name__ == "__main__":
    main()
