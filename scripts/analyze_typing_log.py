"""Analyze the typing log (%APPDATA%\\finite-monkime\\typing_log.sqlite) and output a Markdown report.

    uv run python scripts/analyze_typing_log.py              # print the report
    uv run python scripts/analyze_typing_log.py --out r.md   # save to a file
    uv run python scripts/analyze_typing_log.py --json x.json   # a file exported from the settings window's 打字狀況 page

Report contents:
- first-candidate direct commit rate per version, and corrections per sentence (compared before and after each version)
- problems sorted by "count × severity": never-seen typos and giving up are the most serious (the input method cannot help at all),
  typos not corrected correctly, corrections that got replaced, and wrong segmentation come next; a candidate ranked too far back is the lightest
- the top few of each kind of problem, with examples

The log is kept only on this computer; the report includes the keys and characters of the short piece where a problem happened, so check it yourself before sharing.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from monkime.typinglog import KIND_NAMES, TypingLog  # noqa: E402

SEVERITY = {
    "retype_unknown": 3.0,
    "abandon": 3.0,
    "retype_known": 2.0,
    "reverted_correction": 2.0,
    "resegment": 2.0,
    "pick_far": 1.5,
}


def default_db() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "finite-monkime" / "typing_log.sqlite"


def pct(x) -> str:
    return "—" if x is None else f"{x * 100:.1f}%"


def num(x, d: int = 2) -> str:
    return "—" if x is None else f"{x:.{d}f}"


def describe(p: dict) -> str:
    s = p["sample"]
    k = p["kind"]
    if k in ("retype_unknown", "retype_known"):
        extra = f", correction: {s['typo']}" if s.get("typo") else ""
        return f"{s.get('typed')} → {s.get('fixed')} (ended as 「{s.get('final')}」{extra})"
    if k == "pick_far":
        return f"{s.get('reading')}: {s.get('auto')} → {s.get('final')} (candidate #{s.get('rank')})"
    if k == "reverted_correction":
        return f"{s.get('reading')}: corrected to 「{s.get('auto')}」 → replaced with 「{s.get('final')}」 ({s.get('typo')})"
    if k == "resegment":
        return f"{s.get('auto')} → {s.get('final')}（{s.get('reading')}）"
    if k == "abandon":
        return f"{s.get('reading')} (at the time it was 「{s.get('auto')}」)"
    return p["sig"]


def report(log: TypingLog, top: int = 10) -> str:
    sm = log.summary(days=30)
    probs = log.problems(limit=2000)
    out = ["# Typing log analysis", ""]
    w, a = sm["totals"].get("week", {}), sm["totals"].get("all", {})
    out += [
        f"current version: `{sm['version']}`",
        "",
        "| range | sentences | first candidate committed directly | corrections per sentence | keys per character | picks | segment changes | deleted and retyped | gave up | undone |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, r in (("last 7 days", w), ("all", a)):
        if r:
            out.append(
                f"| {name} | {r['sentences']} | {pct(r['first_ok_rate'])} | {num(r['edits_per_sentence'])} | "
                f"{num(r['keys_per_char'])} | {r['picks']} | {r['resizes']} | {r['retypes'] + r['mid_deletes']} | "
                f"{r['cancels']} | {r['undos']} |"
            )
    out += ["", "## Per version", "", "| version | period | sentences | first candidate committed directly | corrections per sentence | keys per character |", "|---|---|---|---|---|---|"]
    for v in sm["versions"]:
        span = v["first_day"] if v["first_day"] == v["last_day"] else f"{v['first_day']}～{v['last_day']}"
        out.append(f"| `{v['key']}` | {span} | {v['sentences']} | {pct(v['first_ok_rate'])} | "
                   f"{num(v['edits_per_sentence'])} | {num(v['keys_per_char'])} |")
    out += ["", "Differences between versions are unreliable when there are few sentences (< 200).", ""]

    ratings = sm.get("ratings", {})
    feel = {}  # "very laggy" share per kind (Beta(1,1) smoothing) → severity × 0.5～1.5
    for kind, a in ratings.items():
        feel[kind] = 0.5 + (a["bad"] + 1) / (a["bad"] + a["ok"] + 2)
        if a.get("mute"):
            feel[kind] = min(feel[kind], 0.75)  # asked us not to ask: probably does not care much

    def weight(p: dict) -> float:
        return p["count"] * SEVERITY.get(p["kind"], 1.0) * feel.get(p["kind"], 1.0)

    ranked = sorted(probs, key=lambda p: -weight(p))
    out += ["## Fix these first (count × severity × user feeling)", "", "| score | kind | count | example |", "|---|---|---|---|"]
    for p in ranked[:top]:
        out.append(f"| {weight(p):.1f} | {p['name']} | {p['count']} | {describe(p)} |")
    out.append("")
    if ratings:
        out += ["## Answers to questions", "", "| kind | laggy | fine | do not ask | no answer |", "|---|---|---|---|---|"]
        for kind, a in ratings.items():
            out.append(f"| {KIND_NAMES.get(kind, kind)} | {a['bad']} | {a['ok']} | {a['mute']} | {a['ignored']} |")
        out.append("")

    by_kind: dict[str, list[dict]] = {}
    for p in probs:
        by_kind.setdefault(p["kind"], []).append(p)
    out += ["## Problems by kind", ""]
    for kind, name in KIND_NAMES.items():
        items = by_kind.get(kind, [])
        total = sum(p["count"] for p in items)
        out.append(f"### {name} ({len(items)} kinds, {total} in total)")
        out.append("")
        for p in items[:top]:
            out.append(f"- ×{p['count']}　{describe(p)}　(last {p['last_seen'][:10]}, `{p['version']}`)")
        if not items:
            out.append("- (none)")
        out.append("")
    return "\n".join(out)


class Exported:
    """A file exported from the settings window (TypingLog.export), read like a TypingLog. Without samples there are no problems to list."""

    def __init__(self, path: Path):
        import json

        self.data = json.loads(path.read_text(encoding="utf-8"))
        if self.data.get("format") != "finite-monkime-typing-log":
            sys.exit(f"{path} is not an exported typing log")

    def summary(self, days: int = 30) -> dict:
        return self.data["summary"]

    def problems(self, limit: int = 2000, kind: str | None = None) -> list[dict]:
        return [p for p in self.data.get("problems", []) if kind is None or p["kind"] == kind][:limit]

    def close(self) -> None:
        pass


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=default_db())
    ap.add_argument("--top", type=int, default=10, help="how many to list per kind")
    ap.add_argument("--out", type=Path, help="save to a file (default: print)")
    ap.add_argument("--json", type=Path, help="read a file exported from the settings window instead of the database")
    args = ap.parse_args()
    if args.json:
        log = Exported(args.json)
        text = report(log, args.top)
        kinds = log.data.get("problem_kinds", {})
        if kinds and "problems" not in log.data:
            text += "\n\n## Problems per kind (exported without examples)\n\n| kind | different | total |\n|---|---|---|\n"
            text += "\n".join(f"| {v['name']} | {v['kinds']} | {v['total']} |" for v in sorted(kinds.values(), key=lambda v: -v["total"]))
        if args.out:
            args.out.write_text(text + "\n", encoding="utf-8")
            print(f"Wrote {args.out}")
        else:
            print(text)
        return
    if not args.db.exists():
        sys.exit(f"Cannot find {args.db}: the input method has not recorded anything yet, or 「記錄打字狀況」 is turned off in the settings")
    log = TypingLog(args.db)
    text = report(log, args.top)
    log.close()
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
        print(f"Wrote {args.out}")
    else:
        print(text)


if __name__ == "__main__":
    main()
