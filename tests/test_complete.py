from monkime import Dictionary, Engine, EnglishLexicon
from monkime.complete import complete_en, complete_zh, edit_distance, en_prefix, prefer_completion
from monkime.learning import UserModel
from monkime.pime.keys import VK_TAB
from monkime.pime.service import MonkimeService
from monkime.reverse import sentence_to_keys
from monkime.session import Session

import pytest

from test_pime import char_ev, ev, press, type_keys


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine(Dictionary.load(), EnglishLexicon.load())


def test_en_prefix():
    assert en_prefix("src/monkime/eng") == "eng"  # path: take the last segment
    assert en_prefix("看 set_pro") == "set_pro"
    assert en_prefix("中文") == ""


def test_complete_en_nearest():
    words = {"set_project_words", "set_projects", "engine", "composing", "composer"}
    assert complete_en("set_pro", words) == "set_projects"  # the shortest (completes the fewest characters)
    assert complete_en("set_project_w", words) == "set_project_words"
    assert complete_en("compos", words) == "composer"  # composer is shorter than composing
    assert complete_en("compos", {"composer", "composed"}) is None  # two equally short ones
    assert complete_en("eng", words) == "engine"
    assert complete_en("eng", words | {"eng"}) is None  # typed exactly a remembered word
    assert complete_en("en", words) is None  # too short
    assert complete_en("engin", words) is None  # one letter more is not worth it
    assert complete_en("Eng", {"engine", "Engine"}) == "Engine"  # the same word in different case counts as one


def test_completion_vs_fix_nearest():
    assert edit_distance("compos", "compose") == 1 and edit_distance("Teh", "the") == 2
    assert not prefer_completion("compos", "composing", "compose")  # 3 > 1
    assert prefer_completion("bop", "bopomofo", None)
    assert prefer_completion("candidat", "candidate", "candidate")  # equally close: a remembered word
    assert not prefer_completion("teh", None, "the")


def test_complete_zh_thresholds():
    nxt = {"天賦": [("樹", 5.0)], "樹": [("系統", 4.0), ("木", 0.5)], "系統": []}
    assert complete_zh("天賦", lambda w: nxt.get(w, [])) == "樹系統"  # can continue several times in a row
    assert complete_zh("天賦", lambda w: [("樹", 5.0)] if w == "天賦" else []) is None  # completing only one character is not worth it
    assert complete_zh("吃", lambda w: [("舊的", 5.0)]) is None  # what follows a single character is too varied
    assert complete_zh("天賦", lambda w: [("樹木", 2.0)]) is None  # not enough counts
    assert complete_zh("天賦", lambda w: [("樹木", 5.0), ("點數", 3.0)]) is None  # not one-sided enough
    assert complete_zh("hello", lambda w: [("樹木", 5.0)]) is None


def test_session_zh_completion_types_keys(engine):
    u = UserModel()
    s = Session(engine, u)
    for _ in range(3):
        s.type(sentence_to_keys("天賦系統", engine.dict))
        s.commit()
    s.type(sentence_to_keys("天賦", engine.dict))
    assert s.completion() == "系統"
    assert s.completion(zh=False) is None
    s.apply_completion("系統")
    assert s.text == "天賦系統" and s.keys == sentence_to_keys("天賦系統", engine.dict)


def test_session_en_completion(engine):
    engine.set_project_words(["set_project_words"])
    try:
        s = Session(engine, UserModel())
        s.type("set_pro")
        assert s.completion() == "ject_words"
        assert s.completion(en=False) is None
        s.apply_completion("ject_words")
        assert s.text == "set_project_words"
    finally:
        engine.set_project_words([])


def test_service_tab_accepts_completion(engine):
    engine.set_project_words(["set_project_words"])
    try:
        svc = MonkimeService(Session(engine, UserModel()), app_lookup=lambda: "test.exe")
        type_keys(svc, "set_pro")
        assert svc.spell.shown == "set_project_words　Tab"  # the hint is sent only when it changes; it appears once "set" has been typed
        eaten, r = press(svc, ev(VK_TAB))
        assert eaten and r["compositionString"] == "set_project_words" and r["spellHint"] == ""
        svc.cfg.complete_en = False
        press(svc, ev(0x1B))  # Esc
        type_keys(svc, "set_pro")
        assert svc.spell.shown == ""
    finally:
        engine.set_project_words([])


def test_complete_zh_two_words_before():
    two = {("我", "覺得"): [("應該", 4.0), ("", 0.5)], ("他", "覺得"): [("", 5.0)]}
    one = {"覺得": [("很好", 5.0)]}
    f = lambda before: complete_zh("覺得", lambda w: one.get(w, []), before, lambda a, b: two.get((a, b), []))  # noqa: E731
    assert f("我") == "應該"
    assert f("他") is None  # usually ends here
    assert f("你") == "很好"  # nothing known after these two: the last word alone


def test_common_phrases_need_everyone_or_the_user():
    from monkime.complete import Phrases

    p = Phrases([("冷卻", "時間", 0.9), ("想請問", "一下", 0.5)])
    assert complete_zh("冷卻", lambda w: [], common=p) == "時間"
    assert complete_zh("請問", lambda w: [], "想", common=p) is None
    assert complete_zh("請問", lambda w: [("一下", 1.0)], "想", common=p) == "一下"


def test_phrase_table_learned_undone_and_forgotten(engine):
    from monkime.engine import Segment

    def segs(*ws):
        return [Segment(i, i + 1, w, "zh" if not w.isdigit() else "raw", (), 0.0) for i, w in enumerate(ws)]

    u = UserModel()
    u.observe_commit(segs("我", "覺得", "應該", "123", "可以", "了"))
    assert set(u.tri.data) == {("我", "覺得", "應該"), ("覺得", "應該", ""), ("可以", "了", "")}
    assert u.next_after_two("我", "覺得")[0][0] == "應該"
    u.undo_last_commit()
    assert u.next_after_two("我", "覺得") == []
    u.observe_commit(segs("我", "覺得", "應該"))
    u.forget("覺得")
    assert not any(u.tri.data.values())


# ---- Tab turns the segment into symbols (Session.symbol_fix) ----

def service(engine, **picks):
    user = UserModel()
    user.symbol_picks.update(picks.get("picks", {}))
    return MonkimeService(Session(engine, user), app_lookup=lambda: "test.exe")


def test_tab_offers_punctuation_read_as_chinese(engine):
    svc = service(engine)
    type_keys(svc, "a..b")
    assert svc.s.text != "a..b" and svc.spell.shown == "a..b　Tab"
    eaten, r = press(svc, ev(VK_TAB))
    assert eaten and r["compositionString"] == "a..b" and r["spellHint"] == ""
    svc = service(engine)
    type_keys(svc, "5..")
    assert svc.spell.shown == "..　Tab"
    press(svc, ev(VK_TAB))
    assert svc.s.text.endswith("..")


@pytest.mark.parametrize("keys", ["..", "...", "su3cl3..", "5j/", "5.", "y.3", "su3cl3"])
def test_no_symbol_hint_when_nothing_to_change(engine, keys):
    svc = service(engine)
    type_keys(svc, keys)
    assert svc.spell.shown == ""


def test_tab_offers_an_emoji_the_user_picks(engine):
    keys = sentence_to_keys("讚", engine.dict)
    for n, shown in ((0, ""), (1, ""), (2, "👍　Tab")):
        svc = service(engine, picks={"👍": n} if n else {})
        type_keys(svc, keys)
        assert svc.s.text == "讚" and svc.spell.shown == shown
    press(svc, ev(VK_TAB))
    assert svc.s.text == "👍" and svc.spell.shown == ""
    svc.cfg.symbols = False
    press(svc, ev(0x1B))
    type_keys(svc, keys)
    assert svc.spell.shown == ""


def test_symbol_hint_stops_after_two_refusals(engine):
    svc = service(engine, picks={"👍": 3})
    keys = sentence_to_keys("讚", engine.dict)
    for shown in ("👍　Tab", "👍　Tab", ""):
        type_keys(svc, keys)
        assert svc.spell.shown == shown
        press(svc, ev(0x0D))  # Enter: committed as it was
        assert svc.spell.shown == ""


def test_completion_and_fix_at_the_same_time(engine):
    """termina: terminal is both the completion (a word the user typed before) and the spelling correction."""
    svc = service(engine)
    svc.s.user.add_en_word("terminal")
    keys = sentence_to_keys("在", engine.dict)
    type_keys(svc, keys)
    for k in "terminal":
        type_keys(svc, k)
        assert svc.s.text.startswith("在")
    assert svc.s.text == "在terminal"


def test_a_failing_hint_does_not_touch_the_composition(engine, monkeypatch):
    svc = service(engine)
    monkeypatch.setattr(svc.s, "completion", lambda **kw: 1 / 0)
    type_keys(svc, "su3cl3")
    assert svc.s.text == "你好" and svc.spell.shown == ""
