"""Learning history (undo one by one) and candidate explanations."""

from monkime import Dictionary, Engine, EnglishLexicon
from monkime.history import describe, describe_typo, entry_from_journal, explain
from monkime.learning import UserModel
from monkime.reverse import sentence_to_keys
from monkime.session import Session

import pytest

from test_api import api, call, ok  # noqa: F401


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine(Dictionary.load(), EnglishLexicon.load())


def pick_commit(engine, user, keys, want):
    """Type keys, replace the first segment with want (picked by hand), then commit."""
    s = Session(engine, user)
    s.type(keys)
    s.cursor = 0
    s.open_candidates()
    s.select(next(i for i, c in enumerate(s.candidates) if c.text == want))
    return s.commit()


def test_only_meaningful_learning_is_recorded(engine):
    u = UserModel()
    u.history_on = True
    s = Session(engine, u)
    s.type(sentence_to_keys("我們", engine.dict))
    s.commit()  # accepted directly: not recorded (listed in order, it equals the whole sentence)
    assert u.history_new == []
    pick_commit(engine, u, sentence_to_keys("是", engine.dict), "事")
    assert len(u.history_new) == 1
    e = u.history_new[0]
    assert {it[0] for it in e["items"]} <= {"uni", "bi", "neg_uni", "neg_bi", "typo_pat", "typo_word", "neg_typo_word"}
    assert any("選了「事」" in line for line in describe(e))


def test_history_off_records_nothing(engine):
    u = UserModel()
    pick_commit(engine, u, sentence_to_keys("是", engine.dict), "事")
    assert u.history_new == []


def test_undo_items_removes_learning(engine):
    u = UserModel()
    u.history_on = True
    pick_commit(engine, u, sentence_to_keys("是", engine.dict), "事")
    before = u._effective(u.uni, "事")
    assert before > 0
    for _ in range(5):  # typed something else afterward: undo deducts with time decay
        s = Session(engine, u)
        s.type(sentence_to_keys("我們", engine.dict))
        s.commit()
    e = u.history_new[0]
    u.undo_items(e["items"], e["words"])
    assert u._effective(u.uni, "事") == pytest.approx(0, abs=1e-6)
    u.undo_items(e["items"], e["words"])  # undoing again does not make it negative
    assert u._effective(u.uni, "事") >= 0


def test_entry_from_journal_skips_accepts():
    u = UserModel()
    j = [(u.uni, "我們", ("a", ""), u.config.accept_weight, 1.0), (u.volume, "", ("a", ""), 2.0, 1.0)]
    assert entry_from_journal(u, j, []) is None
    assert entry_from_journal(u, j, ["新詞"])["words"] == ["新詞"]


def test_describe_typo():
    assert describe_typo(("sub", "ㄣ", "ㄥ")) == "ㄣ 打成 ㄥ"
    assert describe_typo(["del", "ㄛ", ""]) == "漏打 ㄛ"


def test_explain_uses_learning_only():
    u = UserModel()
    assert explain(u, "四") is None
    u.set_scope("code.exe", "")
    for _ in range(5):
        u._add(u.uni, "天賦", u.config.accept_weight)
        u._add(u.bi, ("異界", "天賦"), u.config.accept_weight)
    assert explain(u, "天賦", "異界") == "接在「異界」後 5 次"  # only the main one is given
    assert explain(u, "天賦") == "打過 5 次"


def test_api_history_list_undo_clear(api):
    u = api.shared.user
    u.history_on = True
    u._journal = []
    u._add(u.uni, "四", u.config.manual_weight)
    entry = entry_from_journal(u, u._journal, [])
    u._journal = None
    u.history_new.append(entry)
    listed = ok(api, "history.list")
    assert len(listed) == 1 and listed[0]["learned"] == ["選了「四」"] and not listed[0]["undone"]
    ok(api, "history.undo", id=listed[0]["id"])
    assert u._effective(u.uni, "事") == pytest.approx(0, abs=1e-6)
    assert ok(api, "history.list")[0]["undone"]
    assert not call(api, "history.undo", id=9999)["ok"]
    ok(api, "history.clear")
    assert ok(api, "history.list") == []


def test_settings_toggle_turns_recording_on(api):
    assert api.shared.user.history_on is False
    ok(api, "settings.set", values={"learn_history": True})
    assert api.shared.user.history_on is True


def test_service_explains_highlighted_candidate(engine):
    from monkime.pime.keys import VK_DOWN
    from monkime.pime.service import MonkimeService

    from test_pime import ev, press, type_keys

    u = UserModel()
    for _ in range(5):
        u._add(u.uni, "我們", u.config.accept_weight)
    svc = MonkimeService(Session(engine, u), app_lookup=lambda: "test.exe")
    type_keys(svc, "ji3ap")
    press(svc, ev(VK_DOWN))
    assert svc.spell.shown == ""  # off by default
    svc.cfg.explain_candidates = True
    svc._update(True)  # highlight is on "我們": learned
    assert svc.spell.shown.startswith("打過 ")  # learned in another program: count discounted
