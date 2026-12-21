"""An unseen English word: asks whether to remember it on the second commit."""

import sys
from pathlib import Path

import pytest

from monkime import Dictionary, Engine, EnglishLexicon
from monkime.learning import UserModel
from monkime.pime.askrate import ANSWER_NAMES
from monkime.pime.wordask import WordAsk

sys.path.insert(0, str(Path(__file__).resolve().parent))


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine(Dictionary.load(), EnglishLexicon.load())


def test_unknown_words(engine):
    wa = WordAsk(UserModel(), engine)
    assert wa.unknown("Zorbex") and wa.unknown("monkime")
    assert not wa.unknown("the") and not wa.unknown("json")  # recognized words
    assert not wa.unknown("teh")  # looks like a typo: goes to the spelling hint
    assert not wa.unknown("ab") and not wa.unknown("x2")  # too short


def test_ask_on_second_time_and_answers(engine):
    t = [1000.0]
    u = UserModel()
    wa = WordAsk(u, engine, clock=lambda: t[0])
    wa.auto = False
    assert wa.consider(["Zorbex"]) is None  # the first time only counts occurrences
    q = wa.consider(["Zorbex", "the"])
    assert q is not None and q.sig == "Zorbex" and f"{ANSWER_NAMES[0]} 記住" in q.text
    wa.answer(q, "bad")
    assert "zorbex" in u.en_words and not wa.unknown("Zorbex")
    # said no: do not ask about this word again
    wa.consider(["Quuxly"])
    t[0] += 100
    q = wa.consider(["Quuxly"])
    wa.answer(q, "ok")
    t[0] += 100
    assert wa.consider(["Quuxly"]) is None and wa.consider(["Quuxly"]) is None
    # too soon to ask (counts are still recorded; asked next time)
    wa.consider(["Frobnic"])
    assert wa.consider(["Frobnic"]) is not None
    wa.consider(["Plorbit"])
    assert wa.consider(["Plorbit"]) is None
    t[0] += 100
    assert wa.consider(["Plorbit"]) is not None
    # F3: do not ask again from now on
    wa.answer(wa.consider(["Plorbit"]) or q, "mute")
    t[0] += 100
    wa.consider(["Snarfle"])
    assert wa.consider(["Snarfle"]) is None


def test_state_persists(engine, tmp_path):
    from monkime.store import UserStore

    u = UserModel()
    wa = WordAsk(u, engine)
    wa.consider(["Zorbex"])
    store = UserStore(tmp_path / "u.sqlite")
    store.save(u)
    u2 = store.load()
    assert u2.word_ask["seen"] == {"zorbex": 1}


def test_ask_word_in_service(engine):
    from test_pime import ev, press, type_keys

    from monkime.pime.keys import VK_RETURN
    from monkime.pime.server import Server, Shared
    from monkime.pime.settings import Settings

    shared = Shared(engine, UserModel(), None)
    server = Server(shared, settings=Settings())
    svc = server._new_service()
    for i in range(2):
        type_keys(svc, "Zorbex")
        _, r = press(svc, ev(VK_RETURN))
        assert r["commitString"] == "Zorbex"
        if i == 0:
            press(svc, ev(VK_RETURN))  # to the program: the next one is not typed on to it
    assert "記住英文字「Zorbex」" in r["showMessage"]["message"]
    eaten, r = press(svc, ev(0x70))  # F1 remember
    assert eaten and r["showMessage"]["message"] == "記住了"
    assert "zorbex" in shared.user.en_words and "zorbex" in engine.project_words
    server.settings.ask_words = False
    for i in range(2):
        type_keys(svc, "Quuxly")
        _, r = press(svc, ev(VK_RETURN))
    assert "showMessage" not in r
    engine.set_project_words(())


def _service(engine, **settings):
    from monkime.pime.server import Server, Shared
    from monkime.pime.settings import Settings

    shared = Shared(engine, UserModel(), None)
    srv = Server(shared, settings=Settings(**settings))
    svc = srv._new_service()
    svc.app_lookup = lambda: "x.exe"
    svc.shown = ""  # what the document shows before the caret
    return svc, shared.user


def _english(svc, text: str, hidden: bool = False):
    from test_pime import char_ev

    from monkime.pime.keys import KeyEvent

    for c in text:
        svc._before = svc.shown if not c.isalnum() else None
        svc._english_key(KeyEvent.from_msg(char_ev(c)))
        svc.shown += c if not hidden else ""


def test_learned_without_asking_in_chinese_mode(engine):
    u = UserModel()
    wa = WordAsk(u, engine)
    wa.ask = False
    for _ in range(3):
        assert wa.consider(["Zorbex", "kubectl", "the"]) is None
    assert {"zorbex", "kubectl"} <= u.en_words and "the" not in u.en_words


def test_declined_word_is_not_learned(engine):
    u = UserModel()
    wa = WordAsk(u, engine)
    wa.consider(["Zorbex"])
    wa.answer(wa.consider(["Zorbex"]), "ok")
    for _ in range(5):
        wa.consider(["Zorbex"])
        wa.typed("Zorbex")
    assert "zorbex" not in u.en_words


def test_english_mode_learns(engine):
    svc, user = _service(engine)
    _english(svc, "zorbex zorbex, ")
    assert "zorbex" not in user.en_words
    assert "zorbex" not in str(user.word_ask)  # counts of English mode stay in memory
    _english(svc, "zorbex. ")
    assert "zorbex" in user.en_words


def test_english_mode_skips_possible_passwords(engine):
    from test_pime import ev

    from monkime.pime.keys import VK_RETURN, KeyEvent

    svc, user = _service(engine)
    for _ in range(5):
        _english(svc, "hunterzq")
        svc._english_key(KeyEvent.from_msg(ev(VK_RETURN)))
        _english(svc, "zorb3xq ")
    assert not user.en_words


def test_english_mode_setting_off(engine):
    svc, user = _service(engine, learn_en_words=False)
    _english(svc, "zorbex " * 5)
    assert not user.en_words


def test_english_mode_needs_text_that_can_be_read_back(engine):
    svc, user = _service(engine)
    _english(svc, "sunshine!42 " * 4, hidden=True)  # a prompt that does not show what is typed
    assert not user.en_words and not svc.s.user.word_ask.get("seen")
    _english(svc, "zorbex " * 2)
    svc.app_lookup = lambda: "windowsterminal.exe"
    _english(svc, "zorbex " * 4)
    assert not user.en_words


def test_caret_moved_forgets_the_word(engine):
    from test_pime import char_ev, ev

    from monkime.pime.keys import VK_TAB

    svc, _ = _service(engine)
    svc.english = True
    for c in "teh":
        svc.handle({"method": "filterKeyDown", **char_ev(c)})
    assert svc.spell.fix == "the"
    assert svc.handle({"method": "filterKeyDown", **ev(VK_TAB)})["return"]
    reply = svc.handle({"method": "filterKeyDown", **ev(VK_TAB), "caretMoved": True})
    assert not reply["return"] and reply["spellHint"] == "" and svc.spell.word == ""
