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
