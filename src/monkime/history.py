"""Learning history and candidate explanations (docs/roadmap.md differentiation direction 4; both are optional features, off by default).

Learning history (setting learn_history): each commit records one entry of what was learned. The settings window's learning-history page lists them, and each entry can be undone.
- Only what was learned is recorded: words you picked yourself, automatic results you changed, typo habits, and new words promoted. Automatic results accepted as-is are not recorded:
  listed in order they would amount to the whole sentence (only what was learned is stored, not the sentence); accepted-as-is items also carry little weight, so undoing them has little point
- One entry = {"time", "app", "items": [[table, key, app, context, amount, clock]], "words": [promoted new words]}; stored in the history table of user_model.sqlite (store.py), kept for KEEP_DAYS days
- Undoing subtracts the decayed amounts back (UserModel.undo_items), down to 0 at most

Candidate explanations (setting explain_candidates): why the highlighted candidate is ranked where it is (how many times you typed it, what often follows the previous word, which program it is usually typed in, typos you often make, words you added). Only learning data is used; candidates with nothing learned are not explained.
"""

from __future__ import annotations

import time

from .learning import TABLE_NAMES, Decayed, UserModel, _enc

KEEP_DAYS = 30
_TYPO_TABLES = ("typo_pat", "typo_word", "neg_typo_word")


def entry_from_journal(m: UserModel, journal: list[tuple], promoted: list[str]) -> dict | None:
    """A journal of one commit (recorded by UserModel._add) -> one history entry; None when nothing worth recording was learned."""
    names = {id(getattr(m, n)): n for n in TABLE_NAMES}
    manual = m.config.manual_weight - 1e-9
    items = []
    for table, key, scope, amount, clock in journal:
        name = "phrase" if table == "phrase" else names.get(id(table))
        keep = (
            (name in ("uni", "bi", "tri") and amount >= manual)  # picked by the user (direct accepts are not recorded)
            or name in ("neg_uni", "neg_bi", "phrase")
            or name in _TYPO_TABLES
        )
        if keep:
            items.append([name, _enc(key), scope[0], scope[1], amount, clock])
    if not items and not promoted:
        return None
    return {"time": time.time(), "app": m.scope[0], "items": items, "words": list(promoted)}


def describe_typo(d) -> str:
    """Error description (typo.py) -> for people to read, e.g. 「ㄣ 打成 ㄥ」 ("ㄣ typed as ㄥ")."""
    kind, a, b = d
    if kind == "sub":
        return f"{a} 打成 {b}"
    if kind == "del":
        return f"漏打 {a}"
    if kind == "ins":
        return f"多打 {b}"
    if kind == "swap" and len(a) == 2:
        return f"{a} 打成 {a[::-1]}"
    if kind == "over":
        return f"{a} 前面多打 {b}"
    if kind == "tone":
        return f"{a} 聲打成 {b} 聲"
    return f"{kind} {a} {b}".strip()


def describe(entry: dict) -> list[str]:
    """What one entry learned (shown in the settings window)."""
    out: list[str] = []
    seen: set[str] = set()

    def add(s: str) -> None:
        if s not in seen:
            seen.add(s)
            out.append(s)

    for name, key, *_ in entry["items"]:
        if name == "bi":
            add(f"選了「{key[1]}」（前面是「{key[0]}」）")
        elif name == "uni" and not any(n == "bi" and k[1] == key for n, k, *_ in entry["items"]):
            add(f"選了「{key}」")
        elif name == "neg_uni":
            add(f"改掉「{key}」")
        elif name == "typo_pat":
            add(f"打錯習慣：{describe_typo(key)}")
        elif name == "phrase":
            add(f"加入詞「{key}」")
        elif name == "neg_typo_word":
            add(f"「{key[0]}」不要這樣校正")
    for w in entry.get("words", []):
        add(f"學到新詞「{w}」")
    return out


def _times(m: UserModel, table: Decayed, key: object, once: float) -> float:
    return m._effective(table, key) / once


def explain(m: UserModel, text: str, prev: str | None = None, typo=()) -> str | None:
    """Why candidate text is ranked here (the learned-data part only): gives only the single main reason, as short as possible (the small window covers the content); None if there is none.
    Order: typo habit -> often follows the previous word -> project word / own word -> typed N times -> was changed before."""
    cfg = m.config
    once = cfg.accept_weight * (1.0 + cfg.ctx_weight)  # one direct accept (the same context counts double again) = 1 count
    for d in typo:
        n = m._effective(m.typo_pat, d) / (1.0 + cfg.ctx_weight)
        if n >= 1:
            return f"常{describe_typo(d)}"
    if prev:
        n = _times(m, m.bi, (prev, text), once)
        if n >= 1:
            return f"接在「{prev}」後 {n:.0f} 次"
    if text in m.term_sources:
        return "專案用詞"
    if m._has_word(text):
        return "學到的新詞" if text in m.auto_words else "你加的詞"
    n = _times(m, m.uni, text, once)
    if n >= 1:
        return f"打過 {n:.0f} 次"
    n = m._effective(m.neg_uni, text) / (cfg.reject_weight * (1.0 + cfg.ctx_weight))
    if n >= 1:
        return f"被改掉過 {n:.0f} 次"
    return None
