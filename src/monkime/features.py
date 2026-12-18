"""The engine's cost as a log-linear model: cost = Σ weight × feature (docs/roadmap.md, "統一成 log-linear").

Nothing here changes how the engine decodes. It names every weight (WEIGHTS: where the current value lives) and takes the cost of any
candidate apart into features (explain), so that sum(weight × feature) gives back the engine's cost. That is what learning the weights
needs; tests/test_features.py checks that the sum matches the engine exactly.

Features whose weight is fixed at 1 (FIXED) are already log probabilities, or composites whose own parameters are inside them
(the user model's Bayesian gain, code snippet patterns, smart punctuation); they are taken apart further later.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from .bopomofo import format_syllable
from .engine import (
    _HAN_ONLY, _SMART_TEXTS, ASCII_FULL, FULL_PUNCT, FULL_RUN, PUNCT_FINALS, Candidate, Constraint, Engine, Segment,
    _LETTERS_END, _LETTERS_START, _is_letter,
)


@dataclass(frozen=True)
class Weight:
    owner: str  # "engine" (EngineConfig) | "typo" (TypoConfig) | "lm" (LMConfig) | "rerank" (Reranker) | "learn" (LearnConfig)
    attr: str
    layer: str  # "channel" (keys given the text) | "general" | "user" | "session" | "context"
    note: str


# feature -> where its weight lives
WEIGHTS: dict[str, Weight] = {
    # channel: how the keys were typed
    "toneless": Weight("engine", "toneless_penalty", "channel", "syllable typed without a tone"),
    "order": Weight("engine", "order_cost", "channel", "symbols of a syllable typed in another order"),
    "order_split": Weight("engine", "order_split_cost", "channel", "...and the typed order alone splits into two syllables"),
    "typo_neighbor": Weight("typo", "neighbor", "channel", "neighbouring key (× typo_scale)"),
    "typo_fuzzy": Weight("typo", "fuzzy", "channel", "fuzzy sound (× typo_scale)"),
    "typo_delete": Weight("typo", "delete", "channel", "dropped symbol (× typo_scale)"),
    "typo_insert": Weight("typo", "insert", "channel", "extra symbol (× typo_scale)"),
    "typo_swap": Weight("typo", "swap", "channel", "two symbols swapped (× typo_scale)"),
    "typo_overwrite": Weight("typo", "overwrite", "channel", "a symbol of the same slot typed first (× typo_scale)"),
    "typo_overwrite_syllable": Weight("typo", "overwrite_syllable", "channel", "...ㄓㄔㄕㄖㄗㄘㄙ that are syllables themselves (× typo_scale)"),
    "typo_tone": Weight("typo", "tone", "channel", "wrong tone (× typo_scale)"),
    "typo_valid": Weight("engine", "typo_valid_extra", "channel", "the mistyped keys are a legal syllable themselves (× typo_scale)"),
    "typo_neutral": Weight("engine", "neutral_tone_cost", "channel", "neutral tone mixed up with another (× typo_scale)"),
    "typo_untoned_drop": Weight("engine", "typo_untoned_drop", "channel", "extra/overwritten key in a syllable without a tone"),
    "abbrev": Weight("engine", "abbrev_penalty", "channel", "syllable typed as its initial only"),
    "en": Weight("engine", "en_penalty", "channel", "an English word (switching language)"),
    "en_split_case": Weight("engine", "en_split_case", "channel", "letters split at upper→lower case (YT｜g)"),
    "en_split_known": Weight("engine", "en_split_known", "channel", "letters split after a known word"),
    "en_split_upper_oov": Weight("engine", "en_split_upper_oov", "channel", "letters split after an unknown word with capitals"),
    "en_hyphen": Weight("engine", "en_hyphen_cost", "channel", "hyphen inside an English compound"),
    "en_apostrophe": Weight("engine", "en_apostrophe_cost", "channel", "apostrophe of a contraction"),
    "raw": Weight("engine", "raw_cost", "channel", "a key output as typed"),
    "literal": Weight("engine", "literal_cost", "channel", "non-ASCII character or full-width punctuation as typed"),
    "space": Weight("engine", "space_cost", "channel", "a space that is not tone 1"),
    "space_after_toneless": Weight("engine", "space_after_toneless", "channel", "...right after a syllable without a tone"),
    "punct_half": Weight("engine", "punct_half_cost", "channel", "[ ] ' kept half-width"),
    "punct_run": Weight("engine", "run_cost", "channel", "punctuation typed in a row (.. // --)"),
    "punct_run_full": Weight("engine", "run_full_extra", "channel", "...turned full-width (……)"),
    "punct_run_before_zh": Weight("engine", "run_before_zh", "channel", "...followed by keys that are not English"),
    # general language
    "en_upper": Weight("engine", "en_upper_base", "general", "English with capitals, not in the list (or cheaper than it)"),
    "en_project": Weight("engine", "en_project_cost", "general", "project / user English word"),
    "en_oov": Weight("engine", "en_oov_base", "general", "English not in the list"),
    "en_oov_char": Weight("engine", "en_oov_per_char", "general", "...per letter"),
    "en_dict": Weight("engine", "en_dict_cost", "general", "in the spelling dictionary only"),
    "en_compound": Weight("engine", "en_compound", "general", "two listed words stuck together"),
    "lm_bigram": Weight("lm", "weight", "general", "−log P(w|prev)/P(w), Wikipedia bigram (clipped)"),
    "punct_final": Weight("engine", "punct_final_bonus", "general", "？！ after a matching particle (value −1)"),
    # user
    "user_neg_bi": Weight("learn", "neg_bi_scale", "user", "log(1 + times rejected after this word)"),
    "user_neg_uni": Weight("learn", "neg_uni_scale", "user", "log(1 + times rejected)"),
    "user_punct_form": Weight("learn", "punct_scale", "user", "full/half-width habit"),
    "user_punct_bi": Weight("learn", "bi_scale", "user", "punctuation after this word"),
    # context: this conversion only
    "join": Weight("engine", "join_weight", "context", "forms a word with the text after the composition (value −saving)"),
    "en_join": Weight("engine", "en_join_weight", "context", "English letters that form a word with the letters next to the composition (value −saving)"),
    "avoid": Weight("engine", "avoid_cost", "context", "the text just deleted, typed again"),
    "rerank": Weight("rerank", "weight", "context", "−student LM log-probability given the text before (N-best only)"),
}

# weight 1, not learned (yet)
FIXED = {
    "lex": "−log P(w), dictionary (libchewing; user words use their own frequency)",
    "en_lex": "−log P(w), English word list",
    "user_gain": "−log P_user(w|prev)/P(w): Bayesian, prior_words / prior_after inside",
    "user_typo_habit": "−offset of a correction the user often makes (clipped to its cost)",
    "code": "code snippet / number pattern (costs in code.py, number.py; code_split, code_unknown_tail)",
    "begun": "the rest of a word begun in the document: what the whole word costs more than the text there (Engine.joined)",
    "smart_punct": "smart punctuation adjustment (Engine._smart_punct)",
    "const": "constant offsets written into the code (e.g. a quoted 'word' costs literal − 0.5)",
    "forced": "cost of a segment fixed by a constraint that matched no edge",
}


def weights(engine: Engine, user=None) -> dict[str, float]:
    """The current weights, read from where they live."""
    out = {name: 1.0 for name in FIXED}
    for name, w in WEIGHTS.items():
        obj = _owner(engine, user, w.owner)
        out[name] = getattr(obj, w.attr) if obj is not None else 0.0
    return out


def set_weights(engine: Engine, new: dict[str, float], user=None) -> None:
    """Write weights back to where they live (for learning them). The typo costs are baked into the TypoTable, so it is rebuilt;
    the engine's per-keys cache is dropped. Weights in FIXED cannot be set."""
    from .typo import TypoTable

    typo: dict[str, float] = {}
    for name, value in new.items():
        w = WEIGHTS[name]
        if w.owner == "typo":
            typo[w.attr] = value
            continue
        obj = _owner(engine, user, w.owner)
        if obj is None:
            raise ValueError(f"{name}: there is no {w.owner}")
        setattr(obj, w.attr, value)
    if typo:
        engine.typos = TypoTable(engine.dict.syllables, replace(engine.typos.config, **typo), engine._popularity)
    engine._memo_keys = None


def _owner(engine: Engine, user, owner: str):
    return {"engine": engine.config, "typo": engine.typos.config, "lm": getattr(engine.lm, "config", None),
            "rerank": engine.reranker, "learn": getattr(user, "config", None)}[owner]


def total(w: dict[str, float], feats: dict[str, float]) -> float:
    return sum(w[k] * v for k, v in feats.items())


def _add(out: dict[str, float], parts: dict[str, float]) -> None:
    for k, v in parts.items():
        if v:
            out[k] = out.get(k, 0.0) + v


# ---- segments ----

def segment_features(engine: Engine, keys: str, seg: Segment, scorer=None) -> dict[str, float]:
    """seg.cost as it comes out of the lattice (before neighbours and avoid). A segment fixed by a constraint that matches no
    edge (a symbol, a user's word picked from elsewhere) has its own cost: "forced"."""
    kind = seg.kind
    if kind == "zh":
        try:
            return _zh(engine, keys, seg, scorer)
        except ValueError:
            return {"forced": seg.cost}
    if kind == "code":
        return {"code": seg.cost}
    f = {"abbrev": _abbrev, "en": _en_segment, "raw": _raw, "space": _raw}.get(kind)
    try:
        out = f(engine, keys, seg) if f is not None else None
    except (ValueError, KeyError, IndexError):
        out = None
    if out is None or abs(total(weights(engine), out) - seg.cost) > 1e-9:
        if kind == "raw" and seg.cost == engine.config.raw_cost:  # a forced span nothing covers: the keys as typed
            return {"raw": 1}
        return {"forced": seg.cost} if seg.cost else {}
    return out


_TYPO_KINDS = {
    "sub": ("typo_neighbor", "typo_fuzzy"),
    "del": ("typo_delete",),
    "ins": ("typo_insert",),
    "swap": ("typo_swap",),
    "over": ("typo_overwrite", "typo_overwrite_syllable"),
}


def _typo_kind(engine: Engine, desc: tuple, cost: float) -> str:
    """The error kind whose weight is the edge's cost (a correction keeps its cheapest way, so the cost says which one it was)."""
    for k in _TYPO_KINDS[desc[0]]:
        if getattr(engine.typos.config, WEIGHTS[k].attr) == cost:
            return k
    raise ValueError(f"no typo weight is {cost} for {desc}")


def _zh(engine: Engine, keys: str, seg: Segment, scorer) -> dict[str, float]:
    """Find the syllable path and the dictionary entry the lattice used, and price them the way _compute_words_from does.
    (Single-character corrections from single_typo_candidates price the same, except that they never add typo_untoned_drop.)"""
    cfg = engine.config
    scale = engine.typo_scale
    syl = engine.syllable_edges(keys)
    descs = tuple(d for d in seg.typo if d[0] != "tone")
    n = len(seg.reading)
    paths: list[tuple] = []

    def walk(pos: int, path: tuple) -> None:
        if len(path) == n:
            if pos == seg.end:
                paths.append(path)
            return
        if pos >= len(keys):
            return
        for e in syl[pos]:
            if format_syllable(e[1], e[2]) == seg.reading[len(path)]:
                walk(e[0], path + (e,))

    walk(seg.start, ())
    bases = tuple(r.rstrip("ˊˇˋ˙") for r in seg.reading)
    if not paths and n == 1:  # single_typo_candidates: the reading has the corrected tone
        paths = [(e,) for e in syl[seg.start] if e[0] == seg.end and e[1] == bases[0]]
    entries = [e for e in engine.dict.by_bases.get(bases, []) if e.word == seg.text]
    entries += [e for e in (getattr(scorer, "words", None) or {}).get(bases, ()) if e.word == seg.text]
    w = weights(engine)
    for path in paths:
        if tuple(e[4] for e in path if e[4] is not None) != descs:
            continue
        f: dict[str, float] = {}
        toneless = sum(e[2] is None for e in path)
        if toneless:
            f["toneless"] = toneless
        drops = 0
        for e in path:
            if e[4] is None:
                if e[3]:  # symbols typed in another order
                    _add(f, {"order": 1})
                    if e[3] != cfg.order_cost:
                        _add(f, {"order_split": 1})
                continue
            _add(f, {_typo_kind(engine, e[4], e[3]): scale})
            if e[5]:
                _add(f, {"typo_valid": scale})
            if e[2] is None and e[4][0] in ("over", "ins"):
                drops += 1
        tones_in = [e[2] for e in path]
        for entry in entries:
            wrong = [(et, t) for t, et in zip(tones_in, entry.tones) if t is not None and et and t != et]
            if n == 1 and not wrong and seg.typo and seg.typo[-1][0] == "tone":  # single_typo_candidates
                wrong = [seg.typo[-1][1:]]
            k = scale * len(wrong)
            # the lattice prices a neutral-tone mix-up as typo_neutral, single_typo_candidates as an ordinary tone typo: try both
            tone_ways = [{}] if not wrong else [{"typo_tone": k, "typo_valid": k}]
            if wrong and cfg.neutral_tone_single and all("5" in map(str, pair) for pair in wrong):
                tone_ways.insert(0, {"typo_neutral": k})
            for drop in ([{"typo_untoned_drop": drops}, {}] if drops else [{}]):
                for tw in tone_ways:
                    g = dict(f)
                    _add(g, drop)
                    _add(g, tw)
                    g["lex"] = engine.dict.cost(entry.freq)
                    if abs(total(w, g) - seg.cost) < 1e-9:
                        return g
    raise ValueError(f"cannot take apart {seg}")


def _abbrev(engine: Engine, keys: str, seg: Segment) -> dict[str, float]:
    initials = tuple(b[0] for b in seg.reading)
    for word, bases, freq in engine.dict.by_initials.get(initials, ()):
        if word == seg.text and bases == seg.reading:
            return {"lex": engine.dict.cost(freq), "abbrev": len(bases)}
    raise ValueError(f"cannot take apart {seg}")


def en_cost_features(engine: Engine, word: str) -> dict[str, float]:
    """Engine._en_cost taken apart (each branch of its min)."""
    cfg = engine.config
    known = engine.english.cost(word)
    if any(c.isupper() for c in word):
        if known is None or known >= cfg.en_upper_base:
            return {"en_upper": 1}
        return {"en_lex": known}
    if word in engine.project_words or word in engine.quiet_words:
        if known is not None and known <= cfg.en_project_cost:
            return {"en_lex": known}
        return {"en_project": 1}
    if known is not None:
        return {"en_lex": known}
    oov_f = {"en_oov": 1, "en_oov_char": len(word)}
    oov = cfg.en_oov_base + cfg.en_oov_per_char * len(word)
    if engine.speller.has_dict and word in engine.speller.words:
        return oov_f if oov <= cfg.en_dict_cost else {"en_dict": 1}
    if len(word) >= 5:
        best = None
        for i in range(2, len(word) - 1):
            a, b = engine.english.cost(word[:i]), engine.english.cost(word[i:])
            if a is not None and b is not None and min(i, len(word) - i) >= 3:
                c = a + b + cfg.en_compound
                if best is None or c < best[0]:
                    best = (c, {"en_lex": a + b, "en_compound": 1})
        if best is not None and best[0] < oov:
            return best[1]
    return oov_f


def _en_segment(engine: Engine, keys: str, seg: Segment) -> dict[str, float]:
    text = keys[seg.start : seg.end]
    out = {"en": 1.0}
    if "'" in text:
        word = text[: text.index("'")]
        _add(out, en_cost_features(engine, word))
        out["en_apostrophe"] = 1
        return out
    if "-" in text:
        parts = text.split("-")
        for p in parts:
            _add(out, en_cost_features(engine, p))
        out["en_hyphen"] = len(parts) - 1
        return out
    _add(out, en_cost_features(engine, text))
    split = seg.end < len(keys) and _is_letter(keys[seg.end]) and _is_letter(keys[seg.end - 1])
    if split:
        k = seg.end
        if keys[k - 1].isupper() and keys[k].islower() and text.isupper():
            out["en_split_case"] = 1
        elif text in engine.english:
            out["en_split_known"] = 1
        else:
            out["en_split_upper_oov"] = 1
    return out


def _raw(engine: Engine, keys: str, seg: Segment) -> dict[str, float]:
    cfg = engine.config
    t = seg.text
    ch = keys[seg.start]
    if seg.kind == "space":
        return {"space": 1} if seg.cost == cfg.space_cost else {"space": 1, "space_after_toneless": 1}
    if seg.end - seg.start > 1:  # _run_edges
        f = {"punct_run": 1.0}
        rest = seg.cost - cfg.run_cost
        if t in FULL_RUN.values():
            f["punct_run_full"] = 1
            rest -= cfg.run_full_extra
        if rest:
            f["punct_run_before_zh"] = 1
        return f
    if ch in FULL_PUNCT:
        if t == FULL_PUNCT[ch]:
            return {"literal": 1}
        return {"punct_half": 1} if seg.cost == cfg.punct_half_cost else {"literal": 1, "const": -0.5}
    if ch in ASCII_FULL and t == ASCII_FULL[ch]:
        return {"raw": 1}
    return {"literal": 1} if ord(ch) > 127 else {"raw": 1}


# ---- whole candidates ----

def explain(
    engine: Engine,
    keys: str,
    cand: Candidate,
    scorer=None,
    prev: str | None = None,
    before: str = "",
    after: str = "",
    avoid: tuple[tuple[int, str], ...] = (),
    constraints: tuple[Constraint, ...] = (),
) -> dict[str, float]:
    """The features of one candidate of Engine.convert (called with the same arguments and context=None): total(weights, explain) == cand.cost."""
    cfg = engine.config
    forced = {c.start for c in constraints if c.whole}
    size = len(keys)
    lm = engine.lm
    out: dict[str, float] = {}
    text = ""
    p = prev
    head = None
    begun = engine.joined(keys, before, scorer, prev) if before else {}
    rivals = {end for end, _ in begun} if prev else set()
    for seg in cand.segments:
        # neighbours and avoid are already in seg.cost (Engine.convert replaces the segment): take them out to find the lattice's own cost
        own = seg.cost
        whole = begun.get((seg.end, seg.text)) if seg.start == 0 and seg.kind == "zh" else None
        if seg.kind == "zh":
            j = _join_gain(engine, seg, after, scorer) if seg.end == size else 0.0
            if j:
                out["join"] = out.get("join", 0.0) - j
                own += cfg.join_weight * j
        elif seg.kind == "en":
            j = _en_join_gain(engine, seg, before if seg.start == 0 else "", after if seg.end == size else "")
            if j:
                out["en_join"] = out.get("en_join", 0.0) - j
                own += cfg.en_join_weight * j
        if seg.start not in forced and (seg.start, seg.text) in avoid:
            out["avoid"] = out.get("avoid", 0.0) + 1
            own -= cfg.avoid_cost
        if whole is not None and abs(own - whole.cost) < 1e-9:
            out["begun"] = out.get("begun", 0.0) + own
        else:
            if whole is None and seg.start == 0 and seg.kind == "zh" and seg.end in rivals and lm is not None:
                r = lm.log_ratio(prev, seg.text, cfg.join_rival_floor, 0.0)
                out["lm_bigram"] = out.get("lm_bigram", 0.0) - r
                own += lm.config.weight * r
            _add(out, segment_features(engine, keys, replace(seg, cost=own) if own != seg.cost else seg, scorer))
        if scorer is not None or lm is not None or seg.text in PUNCT_FINALS:
            if scorer is not None:
                _add(out, scorer.adjust_parts(p, seg))
            if lm is not None and seg.kind in ("zh", "abbrev"):
                out["lm_bigram"] = out.get("lm_bigram", 0.0) - lm.log_ratio(p, seg.text)
            if engine._punct_bonus(p, seg):
                out["punct_final"] = out.get("punct_final", 0.0) - 1
        if cfg.smart_punct and seg.kind == "raw" and seg.text in _SMART_TEXTS:
            v = engine._smart_punct(keys, head, seg, text)
            if v:
                out["smart_punct"] = out.get("smart_punct", 0.0) + v
        text += seg.text
        p = seg.text
        head = seg
    if avoid and _repeats(cand.segments, avoid):
        out["avoid"] = out.get("avoid", 0.0) + 1
    return out


def _en_join_gain(engine: Engine, seg: Segment, before: str, after: str) -> float:
    """What Engine._join_english took off this segment, divided by en_join_weight."""
    m, n = _LETTERS_END.search(before), _LETTERS_START.match(after)
    a, b = (m.group() if m else ""), (n.group() if n else "")
    return engine._en_join_gain(a, seg.text, b) if a or b else 0.0


def _join_gain(engine: Engine, seg: Segment, after: str, scorer) -> float:
    """What Engine._join_neighbours took off the last segment for the text after it, divided by join_weight."""
    parts = [q for q in (after[:k] for k in range(1, min(3, len(after)) + 1)) if _HAN_ONLY.match(q)]
    return max((engine._join_gain(seg.text, q, scorer) for q in parts), default=0.0)


def _repeats(segs: list[Segment], avoid) -> bool:
    """Engine._avoided: the avoided text made of several segments."""
    if any((s.start, s.text) in avoid for s in segs):
        return False
    for start, text in avoid:
        at = next((i for i, s in enumerate(segs) if s.start == start), len(segs))
        made = ""
        for s in segs[at:]:
            made += s.text
            if made == text:
                return True
            if len(made) >= len(text):
                break
    return False


def rerank_features(engine: Engine, context: str, cands: list[Candidate]) -> list[dict[str, float]]:
    """What Reranker.rerank adds to each candidate of the N-best (sorted by cost, before reranking): {"rerank": −(score + bonus)} for
    the ones it scores, {} for the rest. Returned in the order of cands."""
    from .rerank import _common_prefix

    rr = engine.reranker
    out: list[dict[str, float]] = [{} for _ in cands]
    if rr is None or len(cands) < 2:
        return out
    head = list(range(min(rr.top_k, len(cands))))
    if rr.margin is not None:
        head = [i for i in head if cands[i].cost <= cands[0].cost + rr.margin]
        if len(head) < 2:
            return out
    texts = [cands[i].text for i in head]
    ctx = context
    if rr.share_prefix:
        n = len(_common_prefix(texts))
        if 0 < n:
            ctx, texts = ctx + texts[0][:n], [t[n:] for t in texts]
    s = [0.0] * len(texts)
    scored = [i for i, t in enumerate(texts) if t]
    if scored:
        for i, sc in zip(scored, rr.scores(ctx, [texts[i] for i in scored])):
            s[i] = sc
    for i, sc, bonus in zip(head, s, rr.length_bonus(texts)):
        out[i] = {"rerank": -(sc + bonus)}
    return out
