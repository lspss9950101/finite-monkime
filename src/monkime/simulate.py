"""模擬使用者：依序重播語料，錯了就用 action 修正，送出後讓模型學習。

評測方式是「先預測、再學習」（prequential）：每一句都先用當下的模型轉換、計分，
修正並送出後才學。所以模型永遠是在預測沒看過的句子；真實使用者重複打同樣的話是
正常行為，重複句子算進去是公平的。

用法：
    uv run python -m monkime.simulate [--split sim|holdout] [--users N] [--per-user K] [--no-learn]

語料：user_data/corpus/bahamut/（scripts/build_bahamut_corpus.py 產生）。
users/<代號>.tsv 每行 `看板<TAB>串<TAB>片段`：看板當「程式」、串當「情境」，模擬分層學習。
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path

from .dictionary import Dictionary
from .engine import Engine, Segment
from .english import EnglishLexicon
from .learning import LearnConfig, UserModel
from .reverse import ReverseLookupError, sentence_to_units
from .bopomofo import KEY_TO_TONE
from .typo import Typist
from .session import PAGE_SIZE, Session

CORPUS = Path(__file__).resolve().parents[2] / "user_data" / "corpus" / "bahamut"


@dataclass
class SentenceResult:
    first_correct: bool
    final_correct: bool
    char_errors: int
    chars: int
    keys: int
    actions: int
    gave_up: bool
    space_boundaries: int = 0  # 中英交界數（只算最後修正正確的句子）
    space_match: int = 0  # 其中空白與原文一致的
    syllables: int = 0  # 中文音節數
    tones_typed: int = 0  # 其中打了聲調的


def _ref_spans(units: list[tuple[str, str]]) -> tuple[dict[int, int], dict[tuple[int, int], str]]:
    """單位邊界：start -> 該單位的 end；以及任一 [start, end)（對齊單位邊界）的正解文字。"""
    bounds = []
    pos = 0
    for text, keys in units:
        bounds.append((pos, pos + len(keys), text))
        pos += len(keys)
    unit_end = {s: e for s, e, _ in bounds}
    ref: dict[tuple[int, int], str] = {}
    for i, (s, _, _) in enumerate(bounds):
        acc = ""
        for _, e, t in bounds[i:]:
            acc += t
            ref[(s, e)] = acc
    return unit_end, ref


def _first_wrong(segs: list[Segment], ref: dict[tuple[int, int], str]) -> int | None:
    for i, s in enumerate(segs):
        if ref.get((s.start, s.end)) != s.text:
            return i
    return None


def _space_pattern(text: str) -> list[bool]:
    """去掉空白後，每個中英交界在原文中有沒有空白（依交界出現順序）。"""
    out = []
    prev_ch, gap = "", False
    for ch in text:
        if ch == " ":
            gap = True
            continue
        if prev_ch and _script(prev_ch) and _script(ch) and _script(prev_ch) != _script(ch):
            out.append(gap)
        prev_ch, gap = ch, False
    return out


def _script(ch: str) -> str | None:
    if ch.isascii() and ch.isalpha():
        return "en"
    if "\u4e00" <= ch <= "\u9fff":
        return "zh"
    return None


def _edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _select_span(session: Session, start: int, end: int) -> int | None:
    """模擬 Shift+← 選 [start, end)：回傳按了幾下；選不到就 None（範圍還原成沒選）。"""
    session._end_selection()
    session._set_caret(end)
    for presses in range(1, 40):
        session.shrink()
        sel = session.selection
        if sel == (start, end):
            return presses
        if sel is None or sel[0] < start or sel[1] != end:
            break
    return None


def _is_toned(text: str, keys: str) -> bool:
    """中文單位而且最後一個鍵是聲調鍵（沒打聲調的音節不會以聲調鍵結尾：3 4 6 7 空白都不是注音符號）。"""
    return not text.isascii() and bool(keys) and keys[-1] in KEY_TO_TONE


def _type_lazy(session: Session, units: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """看結果決定要不要打聲調：每個音節先不打，組字區到目前為止不對才補打聲調。回傳實際打的單位。"""
    typed: list[tuple[str, str]] = []
    want = ""
    for text, keys in units:
        want += text.replace(" ", "")
        if not _is_toned(text, keys):
            for k in keys:
                session.type(k)
            typed.append((text, keys))
            continue
        for k in keys[:-1]:
            session.type(k)
        if session.text.replace(" ", "") == want:
            typed.append((text, keys[:-1]))
        else:
            session.type(keys[-1])
            typed.append((text, keys))
    return typed


def simulate_sentence(session: Session, sentence: str, units: list[tuple[str, str]], lazy_tone: bool = False) -> SentenceResult:
    if lazy_tone:
        units = _type_lazy(session, units)
        keys = "".join(k for _, k in units)
    else:
        keys = "".join(k for _, k in units)
        for k in keys:
            session.type(k)
    syllables = sum(not t.isascii() for t, _ in units)
    tones_typed = sum(_is_toned(t, k) for t, k in units)
    unit_end, ref = _ref_spans(units)
    first = session.best.text
    norm_ref = sentence.replace(" ", "")
    actions = 0
    gave_up = False

    for _ in range(2 * len(units) + 4):
        segs = session.segments()
        i = _first_wrong(segs, ref)
        if i is None:
            break
        seg = segs[i]
        actions += abs(session.cursor_index() - i)  # ← / → 移過去
        session.cursor = seg.start
        if seg.start not in unit_end:  # 前面的分段已對，這裡不會發生；保險起見
            gave_up = True
            break
        # 正解可以落在哪些長度：從 seg.start 起、對齊單位邊界的每個終點，優先長的
        options = sorted((e for (s, e) in ref if s == seg.start), reverse=True)
        cands_all = session.engine.span_candidates(session.keys, seg.start, scorer=session.user)
        available = {(c.end, c.text) for c in cands_all}
        for e in options:  # 單字的校正候選（只在選字清單，見 Session.open_candidates）
            available.update((c.end, c.text) for c in session.engine.single_typo_candidates(session.keys, seg.start, e))
        target_end = next((e for e in options if (e, ref[(seg.start, e)]) in available), None)
        if target_end is None:
            gave_up = True
            break
        if target_end != seg.end:
            # 插入點放在正解那段後面，Shift+← 從最後一個字往左選到開頭（見 Session._select_move）
            presses = _select_span(session, seg.start, target_end)
            if presses is None:  # 字邊界對不上（理論上不會）：直接調整，照每個可能終點一下算
                ends = session._boundaries_after(seg.start)
                lo, hi = sorted((seg.end, target_end))
                presses = max(1, sum(1 for e in ends if lo < e <= hi))
                session._resize(target_end)
            actions += presses
            session.cursor = seg.start
        session.open_candidates()
        actions += 1  # ↓ 打開
        want = ref[(seg.start, target_end)]
        idx = next((j for j, c in enumerate(session.candidates or []) if c.end == target_end and c.text == want), None)
        if idx is None:
            gave_up = True
            session.close_candidates()
            break
        actions += idx // PAGE_SIZE + 1  # 翻頁 + 選
        session.select(idx)

    final = session.text  # 依空白習慣輸出的文字
    session.commit()
    return SentenceResult(
        first_correct=first.replace(" ", "") == norm_ref,
        final_correct=final.replace(" ", "") == norm_ref,
        char_errors=min(_edit_distance(norm_ref, first.replace(" ", "")), len(norm_ref)),
        chars=len(norm_ref),
        keys=len(keys),
        actions=actions,
        gave_up=gave_up,
        syllables=syllables,
        tones_typed=tones_typed,
        **_space_score(sentence, final),
    )


def _space_score(ref: str, hyp: str) -> dict:
    if ref.replace(" ", "") != hyp.replace(" ", ""):
        return {}
    r, h = _space_pattern(ref), _space_pattern(hyp)
    return {"space_boundaries": len(r), "space_match": sum(a == b for a, b in zip(r, h))}


@dataclass
class Totals:
    sentences: int = 0
    first_correct: int = 0
    final_correct: int = 0
    char_errors: int = 0
    chars: int = 0
    keys: int = 0
    actions: int = 0
    gave_up: int = 0
    space_boundaries: int = 0
    space_match: int = 0
    syllables: int = 0
    tones_typed: int = 0
    curve: list[list[bool]] = field(default_factory=list)  # 每個使用者的 first_correct 序列

    def add(self, r: SentenceResult) -> None:
        self.sentences += 1
        self.first_correct += r.first_correct
        self.final_correct += r.final_correct
        self.char_errors += r.char_errors
        self.chars += r.chars
        self.keys += r.keys
        self.actions += r.actions
        self.gave_up += r.gave_up
        self.space_boundaries += r.space_boundaries
        self.space_match += r.space_match
        self.syllables += r.syllables
        self.tones_typed += r.tones_typed

    def summary(self) -> dict:
        s, c = max(self.sentences, 1), max(self.chars, 1)
        return {
            "sentences": self.sentences,
            "first_choice_sentence_acc": self.first_correct / s,
            "first_choice_char_acc": 1 - self.char_errors / c,
            "actions_per_sentence": self.actions / s,
            "keys_per_char": self.keys / c,
            "keys_plus_actions_per_char": (self.keys + self.actions) / c,
            "final_correct": self.final_correct / s,
            "gave_up": self.gave_up,
            "space_match": self.space_match / max(self.space_boundaries, 1),
            "space_boundaries": self.space_boundaries,
            "tone_rate": self.tones_typed / max(self.syllables, 1),
        }

    def curve_deciles(self) -> list[float]:
        """把每個使用者的序列切成 10 段，各段首選正確率（跨使用者平均）。"""
        buckets: list[list[float]] = [[] for _ in range(10)]
        for seq in self.curve:
            n = len(seq)
            if n < 10:
                continue
            for b in range(10):
                part = seq[b * n // 10 : (b + 1) * n // 10]
                buckets[b].append(sum(part) / len(part))
        return [statistics.mean(b) if b else float("nan") for b in buckets]


@dataclass
class SimOptions:
    learn: bool = True
    per_user: int = 0
    separators: bool = True
    abbrev: bool = False
    config: LearnConfig | None = None
    noise: float = 0.0  # 每個音節隨機打錯的機率
    habits: int = 0  # 每位使用者固定的錯誤習慣數（見 typo.Typist）
    typo: bool = True  # 引擎打錯校正
    lm: bool = True  # 通用語言模型（有 data/chinese/bigram.tsv 時）
    rerank: bool = True  # 候選重排模型（有 data/reranker/ 時）
    typo_scale: float = 1.0  # 固定的校正成本倍數
    adapt: bool = False  # 依最近的打錯率自動調整倍數（typo.TypoRate）
    project_words: tuple = ()  # 專案英文詞（projectscan）
    no_tone: bool = False  # 省略所有聲調
    tone_drop: float = 0.0  # 每個音節漏打聲調的機率
    lazy_tone: bool = False  # 看結果決定要不要打聲調（組字區到目前為止不對才補打）
    context: bool = True  # 學習的情境層用討論串（False：只有看板＝程式層）
    overrides: tuple = ()  # 掃參數用：(("engine" | "rerank", 欄位, 值), …)，見 --set


def simulate_user(engine: Engine, d: Dictionary, user: str, opts: SimOptions) -> tuple[Totals, list[bool], float]:
    totals = Totals()
    lines = (CORPUS / "users" / f"{user}.tsv").read_text(encoding="utf-8").splitlines()
    if opts.per_user:
        lines = lines[: opts.per_user]
    model = UserModel(opts.config) if opts.learn else None
    for target, key, value in opts.overrides:
        if target == "learn" and model is not None:
            if not hasattr(model.config, key):
                raise ValueError(f"learn 沒有 {key}")
            setattr(model.config, key, value)
    typist = Typist(opts.noise, opts.habits, seed=user) if (opts.noise or opts.habits) else None
    _apply_overrides(engine, opts.overrides)
    engine.config.typo = opts.typo
    engine.lm = _LM if opts.lm else None
    engine.reranker = _RR if opts.rerank else None
    engine._memo_keys = None
    engine.config.typo_scale = opts.typo_scale
    from .typo import TypoRate

    engine.typo_rate = TypoRate() if opts.adapt else None
    engine.set_project_words(opts.project_words)
    session = Session(engine, model)
    for target, key, value in opts.overrides:
        if target == "session":
            if not hasattr(session, key):
                raise ValueError(f"session 沒有 {key}")
            setattr(session, key, value)
    import random

    drop = random.Random(f"{user}-tone-drop")
    seq = []
    t0 = time.perf_counter()
    for line in lines:
        board, thread, text = line.split("	", 2)
        try:
            units = sentence_to_units(text, d, with_tones=not opts.no_tone, separators=opts.separators,
                                      abbrev=opts.abbrev, typist=typist)
        except ReverseLookupError:
            continue
        if opts.tone_drop:
            units = [(t, k[:-1]) if _is_toned(t, k) and drop.random() < opts.tone_drop else (t, k) for t, k in units]
        if model is not None:
            model.set_scope(board, thread if opts.context else "")
        r = simulate_sentence(session, text, units, lazy_tone=opts.lazy_tone)
        totals.add(r)
        seq.append(r.first_correct)
    return totals, seq, time.perf_counter() - t0


_WORKER: tuple[Engine, Dictionary] | None = None
_BASE: tuple[dict, dict] | None = None  # 引擎設定與重排模型參數的預設值（每位使用者先還原再套 overrides）
_RR_FIELDS = ("top_k", "margin", "weight", "cjk_bonus")


def _apply_overrides(engine: Engine, overrides: tuple) -> None:
    global _BASE
    if _BASE is None:
        from dataclasses import fields

        cfg = {f.name: getattr(engine.config, f.name) for f in fields(engine.config)}
        _BASE = (cfg, {k: getattr(_RR, k) for k in _RR_FIELDS} if _RR is not None else {})
    for k, v in _BASE[0].items():
        setattr(engine.config, k, v)
    for k, v in _BASE[1].items():
        setattr(_RR, k, v)
    for target, key, value in overrides:
        if target in ("session", "learn"):
            continue  # simulate_user 建好 Session／使用者模型之後再設
        obj = engine.config if target == "engine" else _RR
        if obj is None:
            continue
        if not hasattr(obj, key):
            raise ValueError(f"{target} 沒有 {key}")
        setattr(obj, key, value)
    engine._memo_keys = None


def parse_override(text: str) -> tuple[str, str, object]:
    """engine.toneless_penalty=3、rerank.top_k=16、rerank.margin=null"""
    name, _, raw = text.partition("=")
    target, _, key = name.partition(".")
    if target not in ("engine", "rerank", "session", "learn") or not key or not raw:
        raise argparse.ArgumentTypeError(f"格式是 engine.欄位=值、rerank.欄位=值、session.欄位=值 或 learn.欄位=值：{text}")
    try:
        value = json.loads(raw)
    except ValueError:
        value = raw
    return target, key, value


_LM = None
_RR = None


def _worker_init() -> None:
    global _WORKER, _LM, _RR
    from .lm import BigramLM

    _LM = BigramLM.load()
    from .rerank import Reranker

    _RR = Reranker.load()
    d = Dictionary.load()
    _WORKER = (Engine(d, EnglishLexicon.load()), d)


def _worker_run(args: tuple[str, SimOptions]) -> tuple[str, Totals, list[bool], float]:
    assert _WORKER is not None
    user, opts = args
    t, seq, secs = simulate_user(_WORKER[0], _WORKER[1], user, opts)
    return user, t, seq, secs


def run_many(users: list[str], runs: list[SimOptions], jobs: int = 1, verbose: bool = True) -> list[Totals]:
    """多組設定 × 多位使用者全部丟進同一個平行池；各使用者彼此獨立。"""
    tasks = [(i, u, o) for i, o in enumerate(runs) for u in users]
    totals = [Totals() for _ in runs]

    def collect(i: int, user: str, t: Totals, seq: list[bool], secs: float) -> None:
        tot = totals[i]
        for f in ("sentences", "first_correct", "final_correct", "char_errors", "chars", "keys", "actions",
                  "gave_up", "space_boundaries", "space_match", "syllables", "tones_typed"):
            setattr(tot, f, getattr(tot, f) + getattr(t, f))
        tot.curve.append(seq)
        if verbose:
            acc = sum(seq) / max(len(seq), 1)
            print(f"  [{i}] {user}: {len(seq)} 句，首選正確 {acc:.1%}（{secs:.0f} 秒）", flush=True)

    if jobs <= 1:
        _worker_init()
        for i, u, o in tasks:
            collect(i, *_worker_run((u, o)))
    else:
        from concurrent.futures import ProcessPoolExecutor, as_completed

        with ProcessPoolExecutor(max_workers=jobs, initializer=_worker_init) as pool:
            futs = {pool.submit(_worker_run, (u, o)): i for i, u, o in tasks}
            for fut in as_completed(futs):
                collect(futs[fut], *fut.result())
    return totals


def run_users(users: list[str], opts: SimOptions, jobs: int = 1, verbose: bool = True) -> Totals:
    return run_many(users, [opts], jobs, verbose)[0]


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="模擬使用者評測（學習曲線）")
    ap.add_argument("--split", choices=["sim", "holdout"], default="sim")
    ap.add_argument("--users", type=int, default=0, help="只跑前 N 位（0 = 全部）")
    ap.add_argument("--per-user", type=int, default=0, help="每位只跑前 K 句（0 = 全部）")
    ap.add_argument("--quick", action="store_true", help="開發用：每位最多 1000 句")
    ap.add_argument("--no-learn", action="store_true", help="關閉學習（基準）")
    ap.add_argument("--compare", action="store_true", help="同時跑關閉學習的基準並比較")
    ap.add_argument("--json", type=Path, help="把結果存成 JSON")
    ap.add_argument("--no-separator", action="store_true", help="英文後接中文時不打分隔空白")
    ap.add_argument("--no-tone", action="store_true", help="省略所有聲調")
    ap.add_argument("--tone-drop", type=float, default=0.0, help="每個音節漏打聲調的機率")
    ap.add_argument("--no-context", action="store_true", help="學習不分討論串（情境層），只分看板（程式層）")
    ap.add_argument("--lazy-tone", action="store_true", help="看結果決定要不要打聲調：組字區到目前為止不對才補打")
    ap.add_argument("--abbrev", action="store_true", help="簡拼：2 字以上的詞只打每個字的第一個注音符號")
    ap.add_argument("--noise", type=float, default=0.0, help="每個音節隨機打錯的機率")
    ap.add_argument("--habits", type=int, default=0, help="每位使用者固定的錯誤習慣數")
    ap.add_argument("--no-typo", action="store_true", help="關閉引擎的打錯校正")
    ap.add_argument("--no-lm", action="store_true", help="不用通用語言模型")
    ap.add_argument("--no-rerank", action="store_true", help="不用候選重排模型")
    ap.add_argument("--typo-scale", type=float, default=1.0, help="固定的校正成本倍數")
    ap.add_argument("--adapt", action="store_true", help="依最近的打錯率自動調整校正成本")
    ap.add_argument("--project-words", type=Path, help="掃這個 git 專案的英文詞加進引擎")
    ap.add_argument("--set", dest="overrides", type=parse_override, action="append", default=[],
                    help="改引擎或重排參數（可重複）：engine.toneless_penalty=3、rerank.top_k=16")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 2), help="平行行程數")
    args = ap.parse_args(argv)

    manifest = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
    # 句子最多的先排，避免平行時被最後才開始的大使用者拖住
    users = [x["user"] for x in sorted(manifest[args.split], key=lambda x: -x["chunks"])]
    if args.users:
        users = users[: args.users]
    runs = [("學習", True)] if not args.no_learn else [("不學習", False)]
    if args.compare and not args.no_learn:
        runs.insert(0, ("不學習", False))
    per_user = args.per_user or (1000 if args.quick else 0)
    print(f"{args.split}：{len(users)} 人" + (f"，每人最多 {per_user} 句" if per_user else "") + "；" + "、".join(n for n, _ in runs))
    from .projectscan import scan_words

    project_words = tuple(scan_words(args.project_words)) if args.project_words else ()
    opts = [
        SimOptions(learn, per_user, not args.no_separator, args.abbrev, None, args.noise, args.habits, not args.no_typo,
                   not args.no_lm, not args.no_rerank, args.typo_scale, args.adapt, project_words, args.no_tone,
                   overrides=tuple(args.overrides), tone_drop=args.tone_drop, lazy_tone=args.lazy_tone,
                   context=not args.no_context)
        for _, learn in runs
    ]
    totals = run_many(users, opts, jobs=args.jobs)
    results = {name: {**t.summary(), "curve": t.curve_deciles()} for (name, _), t in zip(runs, totals)}

    print()
    keys = ["sentences", "first_choice_sentence_acc", "first_choice_char_acc", "actions_per_sentence",
            "keys_per_char", "keys_plus_actions_per_char", "final_correct", "gave_up",
            "space_boundaries", "space_match", "tone_rate"]
    labels = ["句數", "整句首選正確率", "字正確率", "每句修正動作", "每字按鍵", "每字按鍵＋修正", "修正後正確", "放棄修正",
              "中英交界數", "中英空白符合率", "打聲調的音節"]
    print(f"{'':16}" + "".join(f"{n:>12}" for n in results))
    for k, lab in zip(keys, labels):
        row = "".join(
            f"{v[k]:>12.1%}" if isinstance(v[k], float) and k.endswith(("acc", "correct", "match", "rate")) else
            f"{v[k]:>12.2f}" if isinstance(v[k], float) else f"{v[k]:>12}"
            for v in results.values()
        )
        print(f"{lab:16}{row}")
    for name, v in results.items():
        print(f"學習曲線（{name}，十等分首選正確率）：" + " ".join(f"{x:.0%}" for x in v["curve"]))
    if args.json:
        args.json.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
