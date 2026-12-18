"""Stage 6 one-click pipeline: on a machine with a GPU, from downloading the corpus to exporting the ONNX reranking model.

Usage (inside train/):
    uv run python pipeline.py                     # all steps; finished steps are skipped automatically
    uv run python pipeline.py --from teacher      # start from a given step (earlier steps are treated as done)
    uv run python pipeline.py --only student      # run only one step
    uv run python pipeline.py --jobs 32 --examples 3000000 --teacher Qwen/Qwen2.5-7B

Steps (outputs are in the repo's user_data/, data/, train/out/, not in version control):
    english     English word frequency table data/english/words.tsv (wordfreq)
    charfreq    Chinese character frequency data/chinese/char_freq.tsv (wordfreq)
    wiki        Wikipedia -> Taiwanese Traditional sentences user_data/wiki/sentences.txt (HF wikimedia/wikipedia)
    newwords    new word discovery data/chinese/wiki_words.tsv (words not in the dictionary, e.g. 賽季、聲優)
    bigram      word bigrams data/chinese/bigram_wiki.tsv
    mix         + spoken text from the Legislative Yuan Gazette -> data/chinese/bigram.tsv
    data        simulated typing + the engine's top-K candidates user_data/rerank/
    teacher     teacher scoring user_data/rerank_teacher/
    student     training the student train/out/student.pt
    export      ONNX train/out/reranker*.onnx

Files to bring back to the development machine: data/chinese/wiki_words.tsv, data/chinese/bigram.tsv, train/out/reranker.int8.onnx, train/out/vocab.json
Use the same commit on both machines (candidates come from the engine, so the engine version must match).
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

TRAIN = Path(__file__).resolve().parent
ROOT = TRAIN.parent
UV = shutil.which("uv") or "uv"


def done_if(*paths: Path):
    return lambda: all(p.exists() and (p.is_file() or any(p.iterdir())) for p in paths)


def steps(args) -> list[tuple[str, list[str], Path, object]]:
    py = sys.executable
    j = str(args.jobs)
    return [
        ("english", [UV, "run", "scripts/build_english.py", "--top", "50000"], ROOT,
         done_if(ROOT / "data/english/words.tsv")),
        ("charfreq", [UV, "run", "scripts/build_zh_freq.py"], ROOT,
         done_if(ROOT / "data/chinese/char_freq.tsv")),
        ("wiki", [UV, "run", "scripts/build_wiki_corpus.py", "--jobs", j], ROOT,
         done_if(ROOT / "user_data/wiki/sentences.txt")),
        ("newwords", [py, "scripts/build_new_words.py", "--jobs", j, "--max-chars", str(args.newword_chars)], ROOT,
         done_if(ROOT / "data/chinese/wiki_words.tsv")),
        ("bigram", [py, "scripts/build_bigram.py", "--jobs", j, "--max-chars", str(args.bigram_chars)], ROOT,
         done_if(ROOT / "data/chinese/bigram_wiki.tsv")),
        # needs the gazette corpus (scripts/fetch_ly_gazette.py, build_ly_corpus.py)
        ("mix", [py, "scripts/mix_bigram.py", "write", "--jobs", j], ROOT,
         done_if(ROOT / "data/chinese/bigram.tsv")),
        ("data", [py, "scripts/build_rerank_data.py", "--jobs", j, "--examples", str(args.examples)], ROOT,
         done_if(ROOT / "user_data/rerank")),
        ("teacher", [py, "teacher_score.py", "--teacher", args.teacher, "--batch", str(args.teacher_batch)]
         + (["--8bit"] if args.eight_bit else []), TRAIN,
         lambda: _all_scored()),
        ("student", [py, "train_student.py", "--epochs", str(args.epochs)], TRAIN,
         done_if(TRAIN / "out/student.pt")),
        ("export", [py, "export_onnx.py"], TRAIN, done_if(TRAIN / "out/reranker.int8.onnx")),
    ]


def _all_scored() -> bool:
    src = sorted((ROOT / "user_data/rerank").glob("data-*.jsonl"))
    dst = ROOT / "user_data/rerank_teacher"
    return bool(src) and all((dst / p.name).exists() for p in src)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    names = [s[0] for s in steps(argparse.Namespace(jobs=1, newword_chars=0, bigram_chars=0, examples=0, teacher="", teacher_batch=0,
                                                    eight_bit=False, epochs=0))]
    ap.add_argument("--from", dest="start", choices=names)
    ap.add_argument("--only", choices=names)
    ap.add_argument("--force", action="store_true", help="rerun even if the output already exists")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    ap.add_argument("--newword-chars", type=int, default=300_000_000)
    ap.add_argument("--bigram-chars", type=int, default=400_000_000)
    ap.add_argument("--examples", type=int, default=2_000_000)
    ap.add_argument("--teacher", default="Qwen/Qwen2.5-7B")
    ap.add_argument("--teacher-batch", type=int, default=64)
    ap.add_argument("--8bit", dest="eight_bit", action="store_true", help="the teacher loads in 8-bit (fits the 7B model in 16 GB of GPU memory)")
    ap.add_argument("--epochs", type=int, default=2)
    args = ap.parse_args()

    active = args.start is None
    for name, cmd, cwd, is_done in steps(args):
        if args.only and name != args.only:
            continue
        if not args.only:
            active = active or name == args.start
            if not active:
                continue
        if is_done() and not args.force:  # type: ignore[operator]
            print(f"== {name}: already done, skipped", flush=True)
            continue
        print(f"== {name}：{' '.join(cmd)}", flush=True)
        t0 = time.perf_counter()
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
        r = subprocess.run(cmd, cwd=cwd, env=env)
        if r.returncode != 0:
            sys.exit(f"{name} failed (exit {r.returncode})")
        print(f"== {name}: done, {(time.perf_counter() - t0) / 60:.1f} min", flush=True)
    print("\nBring back to the development machine: data/chinese/wiki_words.tsv, data/chinese/bigram.tsv, train/out/reranker.int8.onnx, train/out/vocab.json")


if __name__ == "__main__":
    main()
