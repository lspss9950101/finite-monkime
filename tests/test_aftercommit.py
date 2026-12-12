"""Words deleted after the commit and typed again (aftercommit.py)."""

import sqlite3

import pytest

from monkime.aftercommit import Recent, cells_of
from monkime.engine import Segment
from monkime.learning import UserModel
from monkime.pime.keys import VK_BACK, VK_LEFT, VK_RETURN, VK_SHIFT
from monkime.session import Committed, Session
from monkime.typinglog import TypingLog
from test_pime import engine, ev, press, svc, type_keys  # noqa: F401


def zh(start, text, reading):
    reading = tuple(reading.split())
    return Segment(start, start + 2 * len(text), text, "zh", reading, 0.0)


def record(*words, prev=None, model=None, manual=()):
    segs, at = [], 0
    for text, reading in words:
        segs.append(zh(at, text, reading))
        at = segs[-1].end
    r = Committed("".join(s.text for s in segs), segs, set(manual), [], prev, keys="x" * at)
    if model is not None:
        model.observe_commit(segs, r.manual, prev=prev)
        r.journal = model.last_journal
    return r


WRONG = (("今天", "ㄐㄧㄣ ㄊㄧㄢ"), ("天汽", "ㄊㄧㄢ ㄑㄧˋ"), ("很好", "ㄏㄣˇ ㄏㄠˇ"))


def known(word):
    return word in {"天氣", "很好", "今天"}


def test_rest_of_the_sentence_typed_again():
    u = UserModel()
    old = record(*WRONG, model=u)
    r = Recent()
    r.commit(old)
    for _ in range(3):
        r.backspace()
    assert "".join(c.char for c in r.removed) == "汽很好"
    fix, n = r.compare(record(("氣", "ㄑㄧˋ"), ("很好", "ㄏㄣˇ ㄏㄠˇ"), prev="天"), known)
    assert n == 3 and fix.prev == "今天" and [s.text for s in fix.segments] == ["天氣", "很好"] and fix.manual == {0}
    assert [(p, s.text) for p, s in fix.rejected] == [("今天", "天汽")] and fix.changes[0][:2] == ("天汽", "天氣")
    u.observe_commit(fix.segments, fix.manual, fix.rejected, prev=fix.prev, take_back=fix.take_back, following=fix.following)
    assert u._effective(u.uni, "天汽") == 0 and u._effective(u.neg_uni, "天汽") > 0
    assert u._effective(u.bi, ("今天", "天氣")) > 0 and u._effective(u.bi, ("今天", "天汽")) == 0
    once = UserModel()
    record(("很好", "ㄏㄣˇ ㄏㄠˇ"), model=once)
    assert u._effective(u.uni, "很好") == pytest.approx(once._effective(once.uni, "很好"), rel=0.01)  # not counted twice
    u.undo_last_commit()  # the correction is undone: the first commit's learning is back
    assert u._effective(u.uni, "天汽") > 0 and u._effective(u.neg_uni, "天汽") == 0 and not u._effective(u.uni, "天氣")


def test_one_word_replaced_in_the_middle():
    r = Recent()
    r.commit(record(*WRONG))
    r.move(-1), r.move(-1)
    r.move(-1, select=True), r.move(-1, select=True)
    r.cut_selection()
    new = record(("天氣", "ㄊㄧㄢ ㄑㄧˋ"))
    fix, n = r.compare(new, known)
    assert n == 2 and fix.following == "很好" and fix.manual == {0} and fix.prev == "今天"
    r.commit(new, n)
    assert "".join(c.char for c in r.cells) == "今天天氣很好" and not r.removed


def test_first_character_of_a_word_replaced():
    r = Recent()
    r.commit(record(("添氣", "ㄊㄧㄢ ㄑㄧˋ"), ("很好", "ㄏㄣˇ ㄏㄠˇ")))
    r.move(-1), r.move(-1), r.move(-1), r.backspace()
    fix, _ = r.compare(record(("天", "ㄊㄧㄢ")), known)
    assert [s.text for s in fix.segments] == ["天氣"] and fix.following == "很好"


def test_other_wording_teaches_nothing():
    r = Recent()
    r.commit(record(*WRONG))
    for _ in range(3):
        r.backspace()
    assert r.compare(record(("猴子", "ㄏㄡˊ ㄗ˙")), known) == (None, 0)
    # one syllable that happens to be the same
    assert r.compare(record(("器", "ㄑㄧˋ"), ("材", "ㄘㄞˊ")), known) == (None, 0)


@pytest.mark.parametrize("before, after, removed, caret", [
    ("昨天說今天天", "很好", "汽", 3),
    ("昨天說今天", "", "天汽很好", 2),
    ("昨天說今天天汽", "很好", "", 4),
    ("完全不同的文章", "別的", None, None),
])
def test_caret_found_from_the_document(before, after, removed, caret):
    r = Recent()
    r.commit(record(*WRONG))
    r.lost()
    r.locate(before, after)
    assert r.caret == caret
    if removed is not None:
        assert "".join(c.char for c in r.removed) == removed
    r.lost()
    r.locate("", "")  # a terminal
    assert r.caret is None


def test_spaces_added_on_output_are_not_part_of_a_word():
    rec = Committed("用 git 好", [zh(0, "用", "ㄩㄥˋ"), Segment(2, 5, "git", "en"), zh(5, "好", "ㄏㄠˇ")], set(), [], None)
    assert [(c.char, c.seg) for c in cells_of(rec)] == [("用", 0), (" ", None), ("g", 1), ("i", 1), ("t", 1), (" ", None), ("好", 2)]


# ---- With the real engine ----


def test_session_learns_from_the_document(engine):  # noqa: F811
    u = UserModel()
    s = Session(engine, u)
    reports = []
    s.report_sink = reports.append
    for k in "ji3":
        s.type(k)
    wrong = s.text
    s.commit()
    s.recent.backspace()
    s.deleted_before()
    for k in "ji3":
        s.type(k)
    s.open_candidates()
    i = next(i for i, c in enumerate(s.candidates) if c.text != wrong and len(c.text) == 1 and c.end == 3)
    right = s.candidates[i].text
    s.select(i)
    s.commit()
    assert u._effective(u.uni, wrong) == 0 < u._effective(u.uni, right) and u._effective(u.neg_uni, wrong) > 0
    assert (reports[0].first_ok, reports[1].after_fixes, reports[1].not_ok) == (True, 1, 1)
    assert [p["sig"] for p in reports[1].problems if p["kind"] == "after_commit"] == [f"{wrong}→{right}"]


def test_deleted_text_is_not_offered_first_again(engine):  # noqa: F811
    s = Session(engine, UserModel())

    def typed(keys):
        for k in keys:
            s.type(k)
        return s.text

    wrong = typed("w8 ")  # 他, 她, 它
    s.commit()
    s.recent.backspace()
    assert typed("w8 ") != wrong
    s.open_candidates()
    assert wrong in [c.text for c in s.candidates]  # it can still be picked
    s.cancel(), s.cancel()
    s.recent.lost()
    assert typed("w8 ") == wrong
    # only the same text as a whole: the right beginning of a reworded sentence stays
    s.cancel()
    both = typed("ji3ap6u.3")
    s.commit()
    for _ in both:
        s.recent.backspace()
    assert typed("ji3ap6") == both[:2]


def test_keys_that_go_to_the_program(svc):  # noqa: F811
    r = svc.s.recent
    type_keys(svc, "ji3ji3")
    press(svc, ev(VK_RETURN))
    n = len(r.cells)
    assert n == 2 == r.caret
    press(svc, ev(VK_SHIFT))
    press(svc, ev(VK_BACK))
    assert r.caret == 1 and len(r.removed) == 1
    press(svc, ev(VK_LEFT))
    assert r.caret == 0 and not r.removed
    press(svc, ev(VK_RETURN))  # sent
    assert r.caret is None


def test_old_typing_log_gets_the_new_counter(tmp_path):
    path = tmp_path / "log.sqlite"
    TypingLog(path).close()
    db = sqlite3.connect(path)
    db.execute("ALTER TABLE daily DROP COLUMN after_fixes")
    db.commit(), db.close()
    log = TypingLog(path)
    assert log.summary()["totals"]["all"]["after_fixes"] == 0
    log.close()


# ---- Looked up in the candidate list, not there, any taken, deleted ----


def typed(s, keys):
    for k in keys:
        s.type(k)
    return s.text


def take_any(s):
    """Take the second candidate of the current word."""
    s.open_candidates()
    i = next(i for i, c in enumerate(s.candidates) if i and c.kind == "zh" and c.end == s.candidates[0].end)
    text = s.candidates[i].text
    s.select(i)
    return text


@pytest.mark.parametrize("at_once", [True, False])
def test_picked_and_deleted_in_the_middle_of_a_sentence(engine, at_once):  # noqa: F811
    u = UserModel()
    s = Session(engine, u)
    reports = []
    s.report_sink = reports.append
    typed(s, "w8 cp3cl3")  # 他/她/它 很好
    s._set_caret(3)
    seg = s.segments()[0]
    assert (seg.start, seg.end) == (0, 3)
    s.cursor = 0
    picked = take_any(s)
    if at_once:
        assert s.caret == 3
        s.backspace()
        assert s.keys == "cp3cl3"
    else:  # the whole sentence is deleted from the end
        s._set_caret(9)
        while s.keys:
            s.backspace()
    assert [d.text for d in s.dropped] == [picked] and not s.rejected
    typed(s, "w8 " if at_once else "w8 cp3cl3")
    assert s.text[0] not in (picked, seg.text) and s.text[1:] == "很好"
    s.commit()
    assert u._effective(u.uni, picked) == 0 < u._effective(u.neg_uni, seg.text)
    assert [p["kind"] for p in reports[0].problems if p["kind"] == "not_found"] == ["not_found"]


def test_picked_then_deleted_and_something_else_typed(engine):  # noqa: F811
    u = UserModel()
    s = Session(engine, u)
    auto = typed(s, "w8 ")
    picked = take_any(s)
    s.backspace()
    typed(s, "cl3")  # other sounds
    s.commit()
    assert not u._effective(u.neg_uni, auto) and not u._effective(u.uni, picked)


def test_picked_sent_and_deleted(engine):  # noqa: F811
    for again in ("w8 ", "cl3"):
        u = UserModel()
        s = Session(engine, u)
        auto = typed(s, "w8 ")
        picked = take_any(s)
        s.commit()
        assert u._effective(u.uni, picked) > 0
        s.recent.backspace()
        s.deleted_before()
        assert typed(s, again) not in (auto, picked)
        s.commit()
        assert u._effective(u.uni, picked) == 0
        assert (u._effective(u.neg_uni, auto) > 0) == (again == "w8 ")


def test_longer_word_is_not_avoided(engine):  # noqa: F811
    s = Session(engine, UserModel())
    first = typed(s, "fu4")  # ㄑㄧˋ
    s.commit()
    s.recent.backspace()
    plain = typed(Session(engine, UserModel()), "fu4tk ")  # ㄑㄧˋ ㄔㄜ
    assert typed(s, "fu4tk ") == plain == "汽車" and first != "汽車"
