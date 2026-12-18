"""Chinese completion on the forum corpus (evaluation only): how often a hint is shown, how often it is right, and how many syllables
accepting the right ones would save (completion.py: the word being typed, by reading, over the dictionary and the user's words).
Until 2026-12-17 it also measured the old completion (collocations the user had typed, complete.py) next to it.

    uv run --extra rerank python scripts/eval_zh_completion.py --users 14 --per-user 300 --jobs 14
    uv run --extra rerank python scripts/eval_zh_completion.py --wiki --users 28 --per-user 300 --jobs 14   (long windows)

Each sentence is typed one syllable at a time; after each one the hints are looked at. A hint is right when the sentence goes on
with it from where it starts. The simulated user accepts a right hint at once (Tab) and sees no more hints until the word is
typed; every hint shown while wrong counts as wrong (it was in the way). Then the sentence is typed again as simulate.py does
(fixed and committed), and the words are learned as the input method learns them.
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from monkime import simulate  # noqa: E402
from monkime.completion import Lexicon, learn_chinese, zh_segments  # noqa: E402
from monkime.learning import UserModel  # noqa: E402
from monkime.reverse import ReverseLookupError, sentence_to_units  # noqa: E402
from monkime.session import Session  # noqa: E402

METHODS = ("new",)  # (the old completion, collocations the user had typed, was folded into this one on 2026-12-17)


OPTIONS = {"declined": True, "chewing_freq": False, "wiki": False, "chars": False}


WIKI = ROOT / "user_data" / "eval" / "wiki_articles.tsv"  # scripts/build_wiki_articles.py


def wiki_articles(fit: bool = False) -> dict[str, list[str]]:
    """The long-window evaluation: each article is typed from start to end in one window (lines as the forum's: board, thread, text).
    fit: the articles for fitting instead (build_wiki_articles.py --fit), not the evaluation's."""
    out: dict[str, list[str]] = {}
    for line in (WIKI.with_name("wiki_articles_fit.tsv") if fit else WIKI).read_text(encoding="utf-8").splitlines():
        title, text = line.split("\t", 1)
        out.setdefault(title, []).append(f"wiki\t{title}\t{text}")
    return out


MIX_ARTICLES = 4  # --mix: articles of one simulated user
MIX_CHUNK = 8  # --mix: lines typed in one article before going to the next


def mixed_articles(fit: bool) -> dict[str, list[str]]:
    """Several documents worked on in turns (--mix): each simulated user types MIX_ARTICLES articles, MIX_CHUNK lines of one, then
    of the next, round and round. A session is an article (a document's window: the session layer); the board and thread are
    the same for all of them (one program), so only the session layer tells the articles apart. Lines: wiki, title, text."""
    arts = list(wiki_articles(fit).items())
    out: dict[str, list[str]] = {}
    for u in range(len(arts) // MIX_ARTICLES):
        group = arts[u * MIX_ARTICLES:(u + 1) * MIX_ARTICLES]
        lines, at = [], [0] * len(group)
        while any(a < len(g[1]) for a, g in zip(at, group)):
            for i, (_, ls) in enumerate(group):
                lines += ls[at[i]:at[i] + MIX_CHUNK]
                at[i] += MIX_CHUNK
        out[f"mix{u}"] = lines
    return out


def run_user(args: tuple[str, int]) -> dict:
    user, per_user = args
    engine, d = simulate._WORKER
    if OPTIONS["chewing_freq"]:  # the word list as before: libchewing's frequencies
        engine.zh_words = Lexicon.from_dictionary(d, counts={})
    if OPTIONS.get("mix"):
        lines = mixed_articles(OPTIONS["mix"] == "fit")[user][:per_user]
    elif OPTIONS["wiki"]:
        lines = wiki_articles()[user][:per_user]
    else:
        lines = user_file(user).read_text(encoding="utf-8").splitlines()[:per_user]
    first = sentences = 0  # conversion: right the first time
    model = UserModel()
    model.completion.session_layer = not OPTIONS.get("no_session")
    steps = record_steps(model.completion, engine.zh_words) if OPTIONS.get("steps_out") else None
    if OPTIONS.get("hint_cost") is not None:
        model.completion.hint_cost = OPTIONS["hint_cost"]
    sittings = None
    if OPTIONS.get("sittings") and not OPTIONS["wiki"]:  # sessions: sittings (build_bahamut_sessions.py)
        sittings = user_file(user).with_suffix(".sessions").read_text(encoding="utf-8").split()
    session = Session(engine, model)
    out = {m: {"shown": 0, "right": 0, "saved": 0, "keys": 0} for m in METHODS}
    detail: dict[str, list[int]] = {}  # new hints by kind (adds / changes what is shown) and P(right): [shown, right]
    syllables = 0
    for n_line, line in enumerate(lines):
        board, thread, text = line.split("\t", 2)
        if sittings is not None:
            model.sitting = ("sitting", sittings[n_line])
        if OPTIONS.get("mix"):  # a session per article, one scope for all
            model.sitting, thread = ("article", "" if OPTIONS.get("one_session") else thread), ""
        try:
            units = sentence_to_units(text, d)
        except ReverseLookupError:
            continue
        model.set_scope(board, thread)
        model.set_window(board)
        session.left_position()
        session.reset()
        unit_at: dict[int, int] = {}
        k = 0
        for i, (_, keys) in enumerate(units):
            unit_at[k] = i
            k += len(keys)
        target = [t for t, _ in units]
        skip = {m: -1 for m in METHODS}
        left: dict[tuple[int, str], tuple[int, str, str]] = {}  # hints shown and not taken (wrong ones)
        for i, (t, keys) in enumerate(units):
            for ch in keys:
                session.type(ch)
            if t.isascii():
                continue
            syllables += 1
            typed = i + 1
            new = None
            h = session.chinese_hint()
            if h is not None:
                start, _, word = h[:3]
                u0 = unit_at.get(start)
                right = u0 is not None and "".join(target[u0:]).startswith(word)
                new = (right, len(word) - (typed - u0) if right else 0, (u0 + len(word)) if right else 0,
                       sum(len(k) for _, k in units[typed:u0 + len(word)]) - 1 if right else 0)  # keys it saves, less the Tab
                if not right:
                    left[(start, h[3])] = (start, h[3], h[4])
                elif i >= skip["new"]:  # the simulated user takes a right hint (Tab): P(Tab | right), calibration
                    model.completion.shown(h[4], True, h[4])
                p = h[5]
                kind = "adds" if word.startswith(h[1]) else "changes"
                n_typed = h[3].count(" ")
                n_rest = h[4].count(" ") - n_typed
                for key in (kind, f"p>={min(int(p * 10), 9) / 10:.1f}", f"{kind} p>={min(int(p * 10), 9) / 10:.1f}",
                            f"typed {min(n_typed, 5)}", f"typed {min(n_typed, 5)} rest {min(n_rest, 4)}",
                            f"typed {min(n_typed, 5)} rest {min(n_rest, 4)} p>={min(int(p * 10), 9) / 10:.1f}"):
                    c = detail.setdefault(key, [0, 0])
                    c[0] += 1
                    c[1] += right
            for m, hint in (("new", new),):
                if hint is None or i < skip[m]:
                    continue
                out[m]["shown"] += 1
                if hint[0]:
                    out[m]["right"] += 1
                    out[m]["saved"] += hint[1]
                    out[m]["keys"] += hint[3]
                    skip[m] = hint[2]
        # typed again, fixed and committed as simulate.py does ...
        session.reset()
        res = simulate.simulate_sentence(session, text, units, chars=OPTIONS["chars"])
        sentences += 1
        first += res.first_correct
        # ... and the completion learns from what was committed, as pime/service.py does
        if session.last_commit is not None:
            learn_chinese(model.completion, engine.zh_words, zh_segments(session.last_commit.segments),
                          left.values() if OPTIONS["declined"] else ())
    if steps is not None:
        (OPTIONS["steps_out"] / f"{user}.json").write_text(json.dumps(steps, ensure_ascii=False), encoding="utf-8")
    return {"user": user, "syllables": syllables, "detail": detail, "first": first, "sentences": sentences,
            "session_ll": list(model.completion.session_ll), "session_w": model.completion.weight(),
            "calib": getattr(model.completion, "calib", {}), **out}


def record_steps(model, lex) -> list:
    """Every (key, outcome, amount, whether it has a word list) the model learns, in order (fit_completion_prior.py)."""
    steps: list = []
    learn = model._learn

    def recording(batch, lx, scope=""):
        assert lx is None or lx is lex
        steps.append([[k, o, a, lx is not None] for k, o, a in batch])
        return learn(batch, lx, scope)

    model._learn = recording
    return steps


def _init(options: dict) -> None:
    OPTIONS.update(options)
    simulate._worker_init()


def user_file(user: str) -> Path:
    """A user's sentences: an evaluation user's (users/) or another's (train_users/)."""
    path = simulate.CORPUS / "users" / f"{user}.tsv"
    return path if path.exists() else simulate.CORPUS / "train_users" / f"{user}.tsv"


def train_users() -> list[str]:
    """The forum's users that are not the evaluation's (for fitting parameters; scripts/build_bahamut_corpus.py --train),
    most text first."""
    files = list((simulate.CORPUS / "train_users").glob("*.tsv"))
    return [f.stem for f in sorted(files, key=lambda f: -f.stat().st_size)]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--users", type=int, default=14)
    ap.add_argument("--per-user", type=int, default=300)
    ap.add_argument("--jobs", type=int, default=14)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--wiki", action="store_true", help="Wikipedia articles, each one long window (build_wiki_articles.py); "
                    "--users is then the number of articles, --per-user the most sentences of each")
    ap.add_argument("--no-declined", action="store_true", help="do not learn from hints left alone (as before)")
    ap.add_argument("--chewing-freq", action="store_true", help="the word list with libchewing's frequencies (as before)")
    ap.add_argument("--chars", action="store_true", help="the simulated user fixes one character at a time (simulate_sentence chars)")
    ap.add_argument("--train", action="store_true", help="the forum's other users, not the evaluation's (for fitting)")
    ap.add_argument("--sittings", action="store_true", help="sessions are sittings (build_bahamut_sessions.py), not threads")
    ap.add_argument("--one-session", action="store_true", help="with --mix: one session for all the articles (a control)")
    ap.add_argument("--mix", choices=["eval", "fit"], help="Wikipedia articles typed in turns, MIX_ARTICLES per user, a session "
                    "per article (mixed_articles): the evaluation's or the ones for fitting")
    ap.add_argument("--no-session", action="store_true", help="without the completion's session layer")
    ap.add_argument("--hint-cost", type=float, help="what a wrong hint costs, in keys (the setting hint_keys)")
    ap.add_argument("--calib-out", type=Path, help="write each user's hint calibration counts here (fit_hint_calibration.py)")
    ap.add_argument("--steps-out", type=Path, help="write what each user's completion learns, in order, into this folder "
                    "(fit_completion_prior.py)")
    ap.add_argument("--session-ll", type=Path, help="write each user's completion session_ll here (fit_session_layer.py --prior)")
    args = ap.parse_args()
    OPTIONS.update(declined=not args.no_declined, chewing_freq=args.chewing_freq, wiki=args.wiki, chars=args.chars,
                   sittings=args.sittings, no_session=args.no_session, mix=args.mix, hint_cost=args.hint_cost, one_session=args.one_session,
                   steps_out=args.steps_out)
    if args.steps_out:
        args.steps_out.mkdir(parents=True, exist_ok=True)
    if args.mix:
        users = list(mixed_articles(args.mix == "fit"))[: args.users]
    elif args.wiki:
        users = list(wiki_articles())[: args.users]
    elif args.train:
        users = train_users()[: args.users]
    else:
        manifest = json.loads((simulate.CORPUS / "manifest.json").read_text(encoding="utf-8"))
        users = [x["user"] for x in sorted(manifest["sim"], key=lambda x: -x["chunks"])][: args.users]
    total = {m: {"shown": 0, "right": 0, "saved": 0, "keys": 0} for m in METHODS}
    syllables = first = sentences = 0
    detail: dict[str, list[int]] = {}
    lls, ws, calibs = {}, [], {}
    with ProcessPoolExecutor(args.jobs, initializer=_init, initargs=(dict(OPTIONS),)) as ex:
        for fut in as_completed([ex.submit(run_user, (u, args.per_user)) for u in users]):
            r = fut.result()
            lls[r["user"]] = r["session_ll"]
            calibs[r["user"]] = r["calib"]
            ws.append(r["session_w"])
            syllables += r["syllables"]
            first += r["first"]
            sentences += r["sentences"]
            for k, (a, b) in r["detail"].items():
                c = detail.setdefault(k, [0, 0])
                c[0] += a
                c[1] += b
            for m in METHODS:
                for k in total[m]:
                    total[m][k] += r[m][k]
    print(f"{len(users)} {'articles' if args.wiki else 'users'}, {sentences} sentences, {syllables} syllables; "
          f"conversion right the first time {100 * first / max(sentences, 1):.1f}%; "
          f"completion session weight median {sorted(ws)[len(ws) // 2]:.2g}")
    if args.session_ll:
        args.session_ll.write_text(json.dumps(lls, indent=1), encoding="utf-8")
    if args.calib_out:
        args.calib_out.write_text(json.dumps(calibs, indent=1), encoding="utf-8")
    print(f"{'':6}{'shown':>8}{'right':>8}{'right%':>8}{'wrong/100':>11}{'saved/100':>11}")
    for m in METHODS:
        t = total[m]
        wrong = t["shown"] - t["right"]
        print(f"{m:6}{t['shown']:8}{t['right']:8}{100 * t['right'] / max(t['shown'], 1):7.1f}%"
              f"{100 * wrong / max(syllables, 1):11.2f}{100 * t['saved'] / max(syllables, 1):11.2f}"
              f"  keys saved/100 {100 * t['keys'] / max(syllables, 1):.2f}")
    print("new, each hint as it is shown (also after a wrong one):")
    for k in sorted(detail):
        a, b = detail[k]
        print(f"  {k:16}{a:7}{100 * b / max(a, 1):7.1f}%")
    if args.json:
        args.json.write_text(json.dumps({"syllables": syllables, "first": first, "sentences": sentences, **total},
                                        ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
