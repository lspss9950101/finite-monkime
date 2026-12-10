"""評測：測試句 -> 反查按鍵 -> 引擎 -> 比對。

用法：
    uv run python -m monkime.evaluate [語料檔 ...] [--no-tone] [--latency] [--errors]

語料格式：一行一句，# 開頭為註解。也可以寫 `句子<TAB>按鍵` 直接指定按鍵。
"""

from __future__ import annotations

import argparse
import statistics
import time
from dataclasses import dataclass
from pathlib import Path

from .bopomofo import keys_to_display
from .dictionary import Dictionary
from .engine import Engine
from .reverse import ReverseLookupError, sentence_to_keys

DEFAULT_CORPUS = Path(__file__).resolve().parents[2] / "eval" / "sentences.txt"


def edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


@dataclass
class Case:
    sentence: str
    keys: str


@dataclass
class Report:
    sentences: int = 0
    sentence_correct: int = 0
    chars: int = 0
    char_errors: int = 0
    keys: int = 0
    skipped: int = 0
    latencies_ms: list[float] | None = None

    def print(self) -> None:
        s = max(self.sentences, 1)
        c = max(self.chars, 1)
        print(f"句數              {self.sentences}（略過 {self.skipped}）")
        print(f"整句首選正確率    {self.sentence_correct / s:.1%}  ({self.sentence_correct}/{self.sentences})")
        print(f"字正確率          {1 - self.char_errors / c:.1%}  (錯 {self.char_errors}/{self.chars} 字)")
        print(f"每字平均按鍵數    {self.keys / c:.2f}")
        if self.latencies_ms:
            lat = sorted(self.latencies_ms)
            p95 = lat[int(len(lat) * 0.95) - 1] if len(lat) >= 20 else lat[-1]
            print(
                f"每鍵延遲 (ms)     平均 {statistics.mean(lat):.1f}  中位 {statistics.median(lat):.1f}"
                f"  p95 {p95:.1f}  最大 {lat[-1]:.1f}"
            )


def load_cases(paths: list[Path], d: Dictionary, with_tones: bool) -> tuple[list[Case], list[str]]:
    cases, skipped = [], []
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip("\r\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if "\t" in line:
                sentence, keys = line.split("\t", 1)
                cases.append(Case(sentence.strip(), keys))
                continue
            sentence = line.strip()
            try:
                cases.append(Case(sentence, sentence_to_keys(sentence, d, with_tones)))
            except ReverseLookupError as e:
                skipped.append(f"{sentence}  ({e})")
    return cases, skipped


def run(engine: Engine, cases: list[Case], latency: bool, show_errors: bool) -> Report:
    report = Report(latencies_ms=[] if latency else None)
    for case in cases:
        if latency:
            for k in range(1, len(case.keys) + 1):
                t0 = time.perf_counter()
                engine.convert(case.keys[:k], n=1)
                report.latencies_ms.append((time.perf_counter() - t0) * 1000)  # type: ignore[union-attr]
        best = engine.convert(case.keys, n=1)[0]
        dist = edit_distance(case.sentence, best.text)
        report.sentences += 1
        report.sentence_correct += best.text == case.sentence
        report.chars += len(case.sentence)
        report.char_errors += min(dist, len(case.sentence))
        report.keys += len(case.keys)
        if show_errors and best.text != case.sentence:
            print(f"✗ 正解 {case.sentence}")
            print(f"  輸出 {best.text}")
            print(f"  分段 {' / '.join(s.text for s in best.segments)}")
            print(f"  按鍵 {case.keys!r}  {keys_to_display(case.keys)}")
    return report


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="評測整句轉換")
    parser.add_argument("corpus", nargs="*", type=Path, default=[DEFAULT_CORPUS])
    parser.add_argument("--no-tone", action="store_true", help="反查按鍵時省略所有聲調")
    parser.add_argument("--latency", action="store_true", help="逐鍵量延遲（每個前綴都轉換一次）")
    parser.add_argument("--errors", action="store_true", help="列出轉錯的句子")
    args = parser.parse_args(argv)

    t0 = time.perf_counter()
    d = Dictionary.load()
    print(f"載入詞庫 {time.perf_counter() - t0:.2f} 秒，{sum(len(v) for v in d.by_bases.values())} 條")

    cases, skipped = load_cases(args.corpus, d, with_tones=not args.no_tone)
    for s in skipped:
        print(f"略過：{s}")
    report = run(Engine(d), cases, args.latency, args.errors)
    report.skipped = len(skipped)
    print(f"模式              {'省略聲調' if args.no_tone else '完整聲調'}")
    report.print()


if __name__ == "__main__":
    main()
