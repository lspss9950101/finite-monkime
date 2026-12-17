"""New words (evaluation): how well the input method learns words its dictionary lacks, from the user's own typing.

    uv run --extra rerank python scripts/eval_new_words.py --users 14 --per-user 1000 --jobs 14 [--tone-drop 0.5] [--noise 0.05]

The forum word list (data/chinese/forum_words.tsv: spoken and gaming words, 魔物, 顯卡; counted on the forum's other users) is
taken out of the dictionary: to the users simulated these are words to learn, as they would be for an input method without it.
Each user's sentences are typed, fixed and committed as simulate.py does, with learning on. Reported:
- sentences right the first time, and actions per sentence, as simulate.py
- for every place one of those words comes in a sentence: whether the first conversion already has it right, by how many times
  the user had typed that word before (the first time it cannot be known; from then on it can be learned)
--full keeps the word list in the dictionary (what knowing the words in advance would give); --no-learn turns learning off.
--train runs the forum's other users (eval_zh_completion.train_users), for fitting.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

from monkime import simulate  # noqa: E402
from monkime.dictionary import DEFAULT_FORUM_WORDS, Dictionary  # noqa: E402
from monkime.engine import Engine  # noqa: E402
from monkime.english import EnglishLexicon  # noqa: E402
from monkime.learning import UserModel  # noqa: E402
from monkime.reverse import ReverseLookupError, sentence_to_units  # noqa: E402
from monkime.session import Session  # noqa: E402
from monkime.typo import Typist  # noqa: E402

BUCKETS = ("1st", "2nd", "3rd", "4-5th", "6-10th", "11th+")
OPTIONS: dict = {}


def bucket(seen: int) -> str:
    return BUCKETS[min(seen, 3)] if seen < 3 else "4-5th" if seen < 5 else "6-10th" if seen < 10 else "11th+"


def new_words() -> set[str]:
    out = set()
    for line in DEFAULT_FORUM_WORDS.read_text(encoding="utf-8").splitlines():
        if not line.startswith("#"):
            out.add(line.split("\t")[0])
    return out


def _init(options: dict) -> None:
    OPTIONS.update(options)
    simulate._worker_init()
    if not OPTIONS["full"]:
        d = Dictionary.load(forum_words=None)
        simulate._WORKER = (Engine(d, EnglishLexicon.load()), d)
    engine = simulate._WORKER[0]
    engine.lm, engine.reranker = simulate._LM, simulate._RR
    OPTIONS["words"] = new_words() - set(Dictionary.load(forum_words=None).word_freq)  # (the same with --full)


def run_user(user: str, settings: tuple | None = None) -> dict:
    """settings: LearnConfig fields to set ((name, value), ...), for --grid."""
    engine, d = simulate._WORKER
    words = OPTIONS["words"]
    from eval_zh_completion import user_file

    if OPTIONS.get("mix"):  # articles in turns (eval_zh_completion.mixed_articles)
        from eval_zh_completion import mixed_articles

        lines = mixed_articles(OPTIONS["mix"] == "fit")[user][: OPTIONS["per_user"]]
    elif OPTIONS.get("wiki"):  # an article is a user and one session (board wiki, thread its title)
        from eval_zh_completion import wiki_articles

        lines = wiki_articles(OPTIONS["wiki"] == "fit")[user][: OPTIONS["per_user"]]
    else:
        lines = user_file(user).read_text(encoding="utf-8").splitlines()[: OPTIONS["per_user"]]
    sittings = None
    if OPTIONS.get("sittings") and not OPTIONS.get("wiki"):  # sessions of the session layer: sittings (scripts/build_bahamut_sessions.py)
        sittings = user_file(user).with_suffix(".sessions").read_text(encoding="utf-8").split()
    model = UserModel() if OPTIONS["learn"] else None
    if model is not None:
        for name, value in (settings if settings is not None else OPTIONS["set"]):
            setattr(model.config, name, value)
    session = Session(engine, model)
    typist = Typist(OPTIONS["noise"], 0, seed=user) if OPTIONS["noise"] else None
    drop = random.Random(f"{user}-tone-drop")
    seen: dict[str, int] = {}
    out = {"sentences": 0, "first": 0, "actions": 0, "words": {b: [0, 0] for b in BUCKETS}}
    for n_line, line in enumerate(lines):
        board, thread, text = line.split("\t", 2)
        if model is not None and sittings is not None:
            model.sitting = ("sitting", sittings[n_line])
        if model is not None and OPTIONS.get("mix"):  # a session per article, one scope for all
            model.sitting, thread = ("article", "" if OPTIONS.get("one_session") else thread), ""
        try:
            units = sentence_to_units(text, d, typist=typist)
        except ReverseLookupError:
            continue
        if OPTIONS["tone_drop"]:
            units = [(t, k[:-1]) if simulate._is_toned(t, k) and drop.random() < OPTIONS["tone_drop"] else (t, k)
                     for t, k in units]
        if model is not None:
            model.set_scope(board, thread)
            model.set_window(board)
        session.left_position()
        session.reset()
        keys = "".join(k for _, k in units)
        for k in keys:
            session.type(k)
        first = session.best.text.replace(" ", "")
        ref = text.replace(" ", "")
        if len(first) == len(ref):  # places of the new words in the sentence (only when the lengths line up)
            for w in words:
                at = ref.find(w)
                while at >= 0:
                    c = out["words"][bucket(seen.get(w, 0))]
                    c[0] += 1
                    c[1] += first[at : at + len(w)] == w
                    if os.environ.get("MONKIME_SHOW_MISSES") and seen.get(w, 0) and first[at : at + len(w)] != w:
                        print(f"MISS {user} {w} seen={seen[w]} typed={first[at:at + len(w)]} | {ref} -> {first}", flush=True)
                    seen[w] = seen.get(w, 0) + 1
                    at = ref.find(w, at + len(w))
        session.reset()
        r = simulate.simulate_sentence(session, text, units, chars=OPTIONS["chars"])
        out["sentences"] += 1
        out["first"] += r.first_correct
        out["actions"] += r.actions
    if model is not None:
        out["session_ll"] = list(model.session_ll)  # (fit_session_layer.py --prior)
        out["session_w"] = model.session_weights()[0]
    out["user"] = user
    return out


def parse_set(items: list[str]) -> tuple:
    """["grow_words=false", "x=1.5"] -> (("grow_words", False), ("x", 1.5))."""
    out = []
    for item in items:
        name, value = item.split("=", 1)
        v: object = {"true": True, "false": False}.get(value.lower(), value)
        if isinstance(v, str):
            try:
                v = float(v) if "." in v else int(v)
            except ValueError:
                pass
        out.append((name, v))
    return tuple(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--users", type=int, default=14)
    ap.add_argument("--per-user", type=int, default=1000)
    ap.add_argument("--jobs", type=int, default=14)
    ap.add_argument("--tone-drop", type=float, default=0.0)
    ap.add_argument("--noise", type=float, default=0.0)
    ap.add_argument("--full", action="store_true", help="keep the forum words in the dictionary")
    ap.add_argument("--no-learn", action="store_true")
    ap.add_argument("--train", action="store_true", help="the forum's other users, not the evaluation's")
    ap.add_argument("--set", nargs="+", default=[], metavar="FIELD=VALUE", help="LearnConfig fields (e.g. grow_words=false)")
    ap.add_argument("--grid", nargs="+", metavar="FIELD=VALUE[,FIELD=VALUE]",
                    help="several LearnConfig settings at once in one pool (base = as configured), one line each")
    ap.add_argument("--chars", action="store_true", help="the simulated user fixes one character at a time (simulate_sentence chars)")
    ap.add_argument("--wiki", choices=["eval", "fit"], help="Wikipedia articles, each one user and one session: the evaluation's "
                    "(build_wiki_articles.py) or the ones for fitting (--fit)")
    ap.add_argument("--one-session", action="store_true", help="with --mix: one session for all the articles (a control)")
    ap.add_argument("--mix", choices=["eval", "fit"], help="Wikipedia articles typed in turns, a session per article "
                    "(eval_zh_completion.mixed_articles)")
    ap.add_argument("--sittings", action="store_true", help="sessions of the session layer are sittings (build_bahamut_sessions.py), "
                    "not the thread and board")
    ap.add_argument("--json", type=Path)
    ap.add_argument("--session-ll", type=Path, help="write each user's session_ll (base setting) here, for fit_session_layer.py --prior")
    args = ap.parse_args()
    options = {"per_user": args.per_user, "tone_drop": args.tone_drop, "noise": args.noise, "full": args.full,
               "learn": not args.no_learn, "set": parse_set(args.set), "chars": args.chars,
               "sittings": args.sittings, "wiki": args.wiki, "mix": args.mix, "one_session": args.one_session}
    if args.train:
        from eval_zh_completion import train_users

        users = train_users()[: args.users]
    elif args.mix:
        from eval_zh_completion import mixed_articles

        users = list(mixed_articles(args.mix == "fit"))[: args.users]
    elif args.wiki:
        from eval_zh_completion import wiki_articles

        users = list(wiki_articles(args.wiki == "fit"))[: args.users]
    else:
        manifest = json.loads((simulate.CORPUS / "manifest.json").read_text(encoding="utf-8"))
        users = [x["user"] for x in sorted(manifest["sim"], key=lambda x: -x["chunks"])][: args.users]
    if args.grid:
        settings = {g: () if g == "base" else parse_set(g.split(",")) for g in args.grid}
        totals = {g: {"sentences": 0, "first": 0, "actions": 0, "later": [0, 0], "w": []} for g in settings}
        with ProcessPoolExecutor(args.jobs, initializer=_init, initargs=(options,)) as ex:
            futs = {ex.submit(run_user, u, sp): g for u in users for g, sp in settings.items()}
            for fut in as_completed(futs):
                r, t = fut.result(), totals[futs[fut]]
                for k in ("sentences", "first", "actions"):
                    t[k] += r[k]
                t["w"].append(r.get("session_w", 0.0))
                for b, (c, ok) in r["words"].items():
                    if b != "1st":
                        t["later"][0] += c
                        t["later"][1] += ok
        for g, t in totals.items():
            n = max(t["sentences"], 1)
            print(f"{g:10} first {100 * t['first'] / n:6.2f}%  actions {t['actions'] / n:6.3f}  "
                  f"later {100 * t['later'][1] / max(t['later'][0], 1):5.1f}% of {t['later'][0]}  "
                  f"session weight median {sorted(t['w'])[len(t['w']) // 2]:.2g}", flush=True)
        return
    total = {"sentences": 0, "first": 0, "actions": 0, "words": {b: [0, 0] for b in BUCKETS}}
    lls = {}
    with ProcessPoolExecutor(args.jobs, initializer=_init, initargs=(options,)) as ex:
        for fut in as_completed([ex.submit(run_user, u) for u in users]):
            r = fut.result()
            if "session_ll" in r:
                lls[r["user"]] = r["session_ll"]
            for k in ("sentences", "first", "actions"):
                total[k] += r[k]
            for b, (n, ok) in r["words"].items():
                total["words"][b][0] += n
                total["words"][b][1] += ok
    n = max(total["sentences"], 1)
    print(f"{len(users)} users, {total['sentences']} sentences: right the first time {100 * total['first'] / n:.2f}%, "
          f"actions per sentence {total['actions'] / n:.3f}")
    print("new words right in the first conversion, by times typed before:")
    later = [0, 0]
    for b in BUCKETS:
        c, ok = total["words"][b]
        if b != "1st":
            later[0] += c
            later[1] += ok
        print(f"  {b:7}{c:7}{100 * ok / max(c, 1):7.1f}%")
    print(f"  {'later':7}{later[0]:7}{100 * later[1] / max(later[0], 1):7.1f}%")
    if args.session_ll:
        args.session_ll.write_text(json.dumps(lls, indent=1), encoding="utf-8")
    if args.json:
        args.json.write_text(json.dumps(total, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
