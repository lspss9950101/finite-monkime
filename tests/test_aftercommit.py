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
