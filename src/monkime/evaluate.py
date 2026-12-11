"""評測：測試句 -> 反查按鍵 -> 引擎 -> 比對。

用法：
    uv run python -m monkime.evaluate [語料檔 ...] [--no-tone] [--latency] [--errors]

語料格式：一行一句，# 開頭為註解。也可以寫 `句子<TAB>按鍵` 直接指定按鍵。
句中的英文字母與空白照打；中文部分用詞庫反查成大千按鍵。

比對時忽略空白（空白只影響排版），另外單獨計算「語言切換正確率」：
輸出的英文詞序列與正解完全相同的句子比例（只算含英文或輸出了英文的句子）。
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
    note: str = ""  # 例如「無 LM」：印在分數行後面，只看分數也不會漏掉
    sentences: int = 0
    sentence_correct: int = 0
    chars: int = 0
    char_errors: int = 0
    keys: int = 0
    skipped: int = 0
    lang_cases: int = 0
    lang_correct: int = 0
    token_total: int = 0  # 句子裡的程式碼片段數（--tokens）
    token_kept: int = 0  # 其中在輸出裡原樣出現的
    latencies_ms: list[float] = field(default_factory=list)

    def print(self) -> None:
        s = max(self.sentences, 1)
        c = max(self.chars, 1)
        print(f"── {self.name}")
        print(f"句數              {self.sentences}（略過 {self.skipped}）")
        print(f"整句首選正確率    {self.sentence_correct / s:.1%}  ({self.sentence_correct}/{self.sentences}){self.note}")
        print(f"字正確率          {1 - self.char_errors / c:.1%}  (錯 {self.char_errors}/{self.chars} 字)")
        print(f"每字平均按鍵數    {self.keys / c:.2f}")
        if self.lang_cases:
            print(
                f"語言切換正確率    {self.lang_correct / self.lang_cases:.1%}"
                f"  ({self.lang_correct}/{self.lang_cases})"
            )
        if self.token_total:
            print(
                f"片段保留率        {self.token_kept / self.token_total:.1%}  ({self.token_kept}/{self.token_total})"
            )
        if self.latencies_ms:
            lat = sorted(self.latencies_ms)
            p95 = lat[int(len(lat) * 0.95) - 1] if len(lat) >= 20 else lat[-1]
            print(
                f"每鍵延遲 (ms)     平均 {statistics.mean(lat):.1f}  中位 {statistics.median(lat):.1f}"
                f"  p95 {p95:.1f}  最大 {lat[-1]:.1f}"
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
    """句子裡出現的程式碼片段（長的先配、配過的位置不再配）。"""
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
            for tok in toks:  # 輸出裡要原樣出現（每個片段各自消耗一次）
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
            print(f"✗ 正解 {case.sentence}")
            print(f"  輸出 {best.text}")
            print(f"  分段 {' / '.join(f'{s.text}({s.kind})' if s.kind != 'zh' else s.text for s in best.segments)}")
            print(f"  按鍵 {case.keys!r}  {keys_to_display(case.keys)}")
    return report


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="評測整句轉換")
    parser.add_argument("corpus", nargs="*", type=Path, default=DEFAULT_CORPORA)
    parser.add_argument("--no-tone", action="store_true", help="反查按鍵時省略所有聲調")
    parser.add_argument("--latency", action="store_true", help="逐鍵量延遲（每個前綴都轉換一次）")
    parser.add_argument("--errors", action="store_true", help="列出轉錯的句子")
    parser.add_argument("--no-separator", action="store_true", help="英文後接中文時不打分隔空白")
    parser.add_argument("--abbrev", action="store_true", help="簡拼：2 字以上的詞只打每個字的第一個注音符號")
    parser.add_argument("--noise", type=float, default=0.0, help="每個音節打錯的機率（模擬打錯）")
    parser.add_argument("--tokens", type=Path, help="程式碼片段清單（一行一個）；算「片段保留率」")
    parser.add_argument("--no-code", action="store_true", help="關閉程式碼片段邊（比較用）")
    parser.add_argument("--no-typo", action="store_true", help="關閉打錯校正")
    parser.add_argument("--no-lm", action="store_true", help="不用通用語言模型（data/chinese/bigram.tsv）")
    parser.add_argument("--no-rerank", action="store_true", help="不用候選重排模型（data/reranker/）")
    parser.add_argument("--project-words", type=Path, help="掃這個 git 專案的英文詞（projectscan）加進引擎")
    args = parser.parse_args(argv)

    t0 = time.perf_counter()
    d = Dictionary.load()
    en = EnglishLexicon.load()
    print(
        f"載入詞庫 {time.perf_counter() - t0:.2f} 秒："
        f"中文 {sum(len(v) for v in d.by_bases.values())} 條，英文 {len(en)} 詞"
    )
    if not DEFAULT_ENGLISH_FILES[0].exists():
        print(
            "⚠ 找不到英文詞頻表 data/english/words.tsv，只用種子詞表；"
            "執行 uv run scripts/build_english.py 產生，否則數字無法與基準比較"
        )
    print(f"模式：{'簡拼' if args.abbrev else '省略聲調' if args.no_tone else '完整聲調'}")
    from .engine import EngineConfig

    from .lm import BigramLM

    lm = None if args.no_lm else BigramLM.load()
    if lm is None and not args.no_lm:
        print("⚠⚠ 沒有 data/chinese/bigram.tsv：不用通用語言模型，數字不能和有 LM 的基準比較 ⚠⚠")
    from .rerank import Reranker

    rr = None if args.no_rerank else Reranker.load()
    if rr is not None:
        from .rerank import DEFAULT_MODEL

        print(f"（使用候選重排模型 {DEFAULT_MODEL.relative_to(DEFAULT_MODEL.parents[2])}）")
    engine = Engine(d, en, EngineConfig(typo=not args.no_typo, code=not args.no_code), lm=lm, reranker=rr)
    if args.project_words:
        from .projectscan import scan_words

        engine.set_project_words(scan_words(args.project_words))
        print(f"（專案英文詞 {len(engine.project_words)} 個：{args.project_words}）")

    tokens = None
    if args.tokens:
        tokens = [t for t in args.tokens.read_text(encoding="utf-8").splitlines() if t]
    for path in args.corpus:
        cases, skipped = load_cases(
            path, d, with_tones=not args.no_tone, separators=not args.no_separator, abbrev=args.abbrev,
            noise=args.noise,
        )
        for s in skipped:
            print(f"略過：{s}")
        report = run(engine, cases, args.latency, args.errors, tokens)
        report.name = path.name
        report.note = "  ⚠ 無 LM" if lm is None else ""
        report.skipped = len(skipped)
        report.print()


if __name__ == "__main__":
    main()
