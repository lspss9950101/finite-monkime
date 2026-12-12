"""Learning words from corrections (wordscore.py), and joining with the text before the composition area."""

from __future__ import annotations

import pytest

from monkime import Dictionary, Engine, EnglishLexicon
from monkime.engine import Segment
from monkime.learning import UserModel
from monkime.session import Session
from monkime.wordscore import LIMIT, WordScore


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine(Dictionary.load(), EnglishLexicon.load())


R = {"改": "ㄍㄞˇ", "完": "ㄨㄢˊ", "玩": "ㄨㄢˊ", "我": "ㄨㄛˇ", "剛": "ㄍㄤ", "是": "ㄕˋ", "不": "ㄅㄨˋ", "可": "ㄎㄜˇ", "以": "ㄧˇ",
     "你": "ㄋㄧˇ", "他": "ㄊㄚ", "去": "ㄑㄩˋ", "買": "ㄇㄞˇ", "看": "ㄎㄢˋ", "用": "ㄩㄥˋ", "這": "ㄓㄜˋ", "那": "ㄋㄚˋ", "就": "ㄐㄧㄡˋ",
     "再": "ㄗㄞˋ", "說": "ㄕㄨㄛ", "沒": "ㄇㄟˊ", "圖": "ㄊㄨˊ"}


def segs(text: str) -> list[Segment]:
    """"剛 改 完": one segment per part."""
    out, pos = [], 0
    for w in text.split():
        out.append(Segment(pos, pos + len(w), w, "zh", tuple(R[c] for c in w)))
        pos += len(w)
    return out


def feed(score: WordScore, texts: list[tuple[str, int]], start: int = 1) -> list[str]:
    learned = []
    for clock, (text, picked) in enumerate(texts, start):
        learned += [w for w, _ in score.observe(segs(text), {picked}, float(clock))]
    return learned


def test_learns_the_word_not_its_surroundings():
    learned = feed(WordScore(), [("我 改 完", 2), ("剛 改 完 就", 2), ("圖 改 完 再", 2), ("沒 改 完 說", 2)])
    assert learned and set(learned) == {"改完"}


def test_cut_off_fragment_is_never_learned():
    """是不是可 is always followed by 以, so it is part of something longer even if neither word is known."""
    heads, tails = "你他我這那", "去買用看說"
    texts = [(f"{h} 是 不 是 可 以 {t}", 3) for h, t in zip(heads * 4, tails * 4)]
    learned = feed(WordScore(), texts)
    assert "是不是可" not in learned and "不是可" not in learned and "是可" not in learned


def test_does_not_cut_known_words():
    s = WordScore()
    s.observe(segs("我 可以 改 完"), {3}, 1.0)
    assert not any(k[0] in ("以改", "以改完") for k in s.table)
    assert ("可以改", ("ㄎㄜ", "ㄧ", "ㄍㄞ")) not in s.table  # nothing corrected inside


def test_other_characters_for_the_same_sounds_lower_the_score():
    s = WordScore()
    feed(s, [("剛 改 完 就", 2), ("圖 改 完 再", 2)])
    key = ("改完", ("ㄍㄞ", "ㄨㄢ"))
    before = s.score(key, 2.0)
    s.observe(segs("剛 改 玩 就"), {2}, 3.0)
    assert s.score(key, 3.0) < before


def test_undo_and_limit():
    s = WordScore()
    s.observe(segs("剛 改 完 就"), {2}, 1.0)
    assert s.table
    s.undo()
    assert not s.table and not s._by_sound
    import itertools

    chars = list(R)
    for n, (a, b, c) in enumerate(itertools.permutations(chars, 3)):
        s.observe(segs(f"{a} {b} {c}"), {0, 1, 2}, float(n))
    assert len(s.table) <= LIMIT


def test_roundtrip_json_and_sqlite(tmp_path):
    from monkime.store import UserStore

    u = UserModel()
    u.observe_commit(segs("剛 改 完 就"), {2})
    again = UserModel.from_json(u.to_json())
    assert again.fragments.dump() == u.fragments.dump() != []
    st = UserStore(tmp_path / "u.sqlite")
    st.save(u, full=True)
    assert st.load().fragments.dump() == u.fragments.dump()
    st.close()


# ---- The text directly before ----


def test_joins_with_committed_text(engine):
    # 電 is committed, then 腦: one word typed in two parts
    plain = engine.convert("s;3", n=5)
    joined = engine.convert("s;3", n=5, before="電")
    assert "腦" not in [c.text for c in plain][:1] or joined[0].text == "腦"
    cost = lambda cands: {c.text: c.cost for c in engine.convert("sl3", n=8, before=cands)}  # noqa: E731
    assert cost("電")["腦"] < cost("")["腦"] and cost("電")["惱"] == cost("")["惱"]


def test_after_text(engine):
    cost = lambda after: {c.text: c.cost for c in engine.convert("2u04", n=8, after=after)}  # noqa: E731
    assert cost("腦")["電"] < cost("")["電"] and cost("腦")["店"] == cost("")["店"]


def test_adjacent_only_until_the_caret_moves(engine):
    s = Session(engine, UserModel())
    for k in "2u04":
        s.type(k)
    s.commit()
    assert s.adjacent
    s.deleted_before()
    assert not s.adjacent and s.context_text == ""
    for k in "su3cl3":
        s.type(k)
    s.commit()
    s.deleted_before()
    assert s.adjacent and s.context_text == "你"
    s.left_position()
    assert not s.adjacent and s.context_text == "你"  # still useful as a topic for the reranker


def test_keys_passed_to_the_program_end_adjacency(engine):
    from test_pime import ev, press, type_keys

    from monkime.pime.keys import VK_RETURN
    from monkime.pime.service import MonkimeService

    svc = MonkimeService(Session(engine, UserModel()))
    type_keys(svc, "su3cl3")
    press(svc, ev(VK_RETURN))
    assert svc.s.adjacent
    assert press(svc, ev(VK_RETURN))[0] is False
    assert not svc.s.adjacent


def test_surroundings_from_the_program(engine):
    s = Session(engine, UserModel())
    s.set_surroundings("我的電", "")
    assert s.adjacent and s.prev_context == "電"
    for k in "sl3":
        s.type(k)
    assert s.text == "腦"
    s.commit()
    s.set_surroundings("", "")  # a terminal: nothing to read, what was committed still counts
    assert s.adjacent and s.context_text.endswith("腦")
    s.left_position()
    s.set_surroundings("第一行\n", "腦")
    assert s.after_text == "腦" and s.prev_context is None
    for k in "2u04":
        s.type(k)
    assert s.text == "電"


def test_service_reads_surroundings_only_at_the_start(engine):
    from test_pime import char_ev

    from monkime.pime.service import MonkimeService

    svc = MonkimeService(Session(engine, UserModel()))
    for n, c in enumerate("2u04"):
        svc.handle({"method": "filterKeyDown", **char_ev(c)})
        svc.handle({"method": "onKeyDown", **char_ev(c), "textBefore": "", "textAfter": "腦" if n == 0 else "不會讀"})
    assert svc.s.after_text == "腦" and svc.s.text == "電"
