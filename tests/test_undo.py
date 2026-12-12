"""Undo (Ctrl+Backspace, learning history) and forget leave nothing behind."""

import json

import pytest

from monkime.engine import Segment
from monkime.history import describe
from monkime.learning import UserModel
from monkime.session import Session
from monkime.store import UserStore
from test_session import engine  # noqa: F401


def state(u: UserModel) -> dict:
    d = json.loads(json.dumps(u.to_json()))  # a copy: to_json shares some lists with the model
    d.pop("clock")
    d["tables"] = {n: [r for r in rows if r[1]] for n, rows in d["tables"].items()}
    return d


def type_(s: Session, keys: str) -> Session:
    for c in keys:
        s.type(c)
    return s


def seg(i, text, reading):
    return Segment(i, i + 1, text, "zh", (reading,), 0.0)


def wan(char, *picked):
    return [seg(0, "改", "ㄍㄞˇ"), seg(1, char, "ㄨㄢˊ")], set(picked)


@pytest.fixture
def pair(engine):  # noqa: F811
    u = UserModel()
    engine.lexicon = u
    return Session(engine, u), u


def test_ctrl_enter_word_is_undone(pair):
    s, u = pair
    before = state(u)
    type_(s, "su3cl3").commit(learn_phrase=True)
    assert u.has_word("你好")
    assert s.undo_commit() == "你好"
    assert not u.has_word("你好") and state(u) == before


def test_undo_returns_an_automatic_word_to_automatic(pair):
    s, u = pair
    u.add_word("你好", ("ㄋㄧˇ", "ㄏㄠˇ"), explicit=False)
    before = state(u)
    type_(s, "su3cl3").commit(learn_phrase=True)
    assert "你好" not in u.auto_words
    s.undo_commit()
    assert "你好" in u.auto_words and state(u) == before


def test_a_word_the_user_already_had_stays(pair):
    s, u = pair
    u.add_word("你好", ("ㄋㄧˇ", "ㄏㄠˇ"))
    type_(s, "su3cl3").commit(learn_phrase=True)
    s.undo_commit()
    assert u.has_word("你好")


def test_undone_text_is_still_in_the_document(pair):
    s, u = pair
    before = state(u)
    type_(s, "su3cl3").commit()
    s.undo_commit()
    assert state(u) == before
    assert s.context_text.endswith("你好")
    s.recent.backspace()
    s.recent.backspace()
    assert s.recent.deleted()  # still followed
    type_(s, "ji3ap").commit()
    u2 = UserModel()
    s2 = Session(s.engine, u2)
    type_(s2, "ji3ap").commit()
    assert u.uni.data.keys() == u2.uni.data.keys()  # what was undone is not taken back a second time


def test_symbol_pick_is_undone():
    u = UserModel()
    sym = Segment(0, 1, "→", "sym", (), 0.0)
    u.observe_commit([sym], {0})
    u.observe_commit([sym], {0})
    u.undo_last_commit()
    assert u.symbol_picks == {"→": 1} and u.symbol_stats["symbol"] == [0, 1]


def test_fragment_scores_are_restored_exactly():
    u = UserModel()
    u.observe_commit(*wan("完", 0, 1))
    before = state(u)["fragments"]
    u.observe_commit(*wan("玩", 1))  # the same sounds, other characters: counts against 改完
    assert state(u)["fragments"] != before
    u.undo_last_commit()
    assert state(u)["fragments"] == before


def test_forget_also_clears_penalties():
    u = UserModel()
    u.observe_commit(*wan("完", 1), rejected=[("改", seg(1, "玩", "ㄨㄢˊ"))])
    assert u.neg_uni.data and u.neg_bi.data
    u.forget("玩")
    assert not any(u.neg_uni.data.values()) and not any(u.neg_bi.data.values())


def test_undo_after_forget_does_not_go_negative():
    u = UserModel()
    u.observe_commit(*wan("完", 1))
    u.forget("完")
    u.undo_last_commit()
    assert all(v[0] > 0 for t in (u.uni, u.bi) for cells in t.data.values() for v in cells.values())
    assert u.adjust("改", seg(1, "完", "ㄨㄢˊ")) == 0


def test_undo_does_not_touch_another_windows_commit(engine):  # noqa: F811
    u = UserModel()
    engine.lexicon = u
    a, b = Session(engine, u), Session(engine, u)
    type_(a, "su3cl3").commit()
    type_(b, "ji3").commit()
    before = state(u)
    assert a.undo_commit() is None and state(u) == before
    assert b.undo_commit() is not None


def test_undo_also_marks_the_history(tmp_path):
    u, store = UserModel(), UserStore(tmp_path / "u.sqlite")
    u.history_on = True
    u.observe_commit(*wan("完", 1))
    u.undo_last_commit()
    assert not u.history_new  # not saved yet: no entry at all
    u.observe_commit(*wan("完", 1))
    store.save(u)
    u.undo_last_commit()
    store.save(u)
    assert [e["undone"] for e in store.history()] == [True] and not u.history_undone


def test_ctrl_enter_word_in_history():
    u = UserModel()
    u.history_on = True
    u.observe_commit([seg(0, "改", "ㄍㄞˇ")], phrase=("改完", ("ㄍㄞˇ", "ㄨㄢˊ")))
    (e,) = u.history_new
    assert "加入詞「改完」" in describe(e)
    u.undo_items(e["items"], e["words"])
    assert not u.has_word("改完")


def test_english_word_count_is_undone(engine):  # noqa: F811
    from monkime.pime.wordask import WordAsk

    u = UserModel()
    asker = WordAsk(u, engine)
    for i in range(3):
        u.observe_commit([Segment(0, 1, "zorbex", "en", (), 0.0)])
        asker.consider(["zorbex"])
    assert "zorbex" in u.en_words
    u.undo_last_commit()
    assert "zorbex" not in u.en_words and u.word_ask["seen"] == {"zorbex": 2}
