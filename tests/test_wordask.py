"""沒見過的英文字：第二次送出時問要不要記住。"""

import sys
from pathlib import Path

import pytest

from monkime import Dictionary, Engine, EnglishLexicon
from monkime.learning import UserModel
from monkime.pime.wordask import WordAsk

sys.path.insert(0, str(Path(__file__).resolve().parent))


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine(Dictionary.load(), EnglishLexicon.load())


def test_unknown_words(engine):
    wa = WordAsk(UserModel(), engine)
    assert wa.unknown("Zorbex") and wa.unknown("monkime")
    assert not wa.unknown("the") and not wa.unknown("json")  # 認得的字
    assert not wa.unknown("teh")  # 像打錯：走拼字提示
    assert not wa.unknown("ab") and not wa.unknown("x2")  # 太短


def test_ask_on_second_time_and_answers(engine):
    t = [1000.0]
    u = UserModel()
    wa = WordAsk(u, engine, clock=lambda: t[0])
    assert wa.consider(["Zorbex"]) is None  # 第一次只記次數
    q = wa.consider(["Zorbex", "the"])
    assert q is not None and q.sig == "Zorbex" and "F1 記住" in q.text
    wa.answer(q, "bad")
    assert "zorbex" in u.en_words and not wa.unknown("Zorbex")
    # 說不用：不再問這個字
    wa.consider(["Quuxly"])
    t[0] += 100
    q = wa.consider(["Quuxly"])
    wa.answer(q, "ok")
    t[0] += 100
    assert wa.consider(["Quuxly"]) is None and wa.consider(["Quuxly"]) is None
    # 間隔太短不問（次數照記，下次再問）
    wa.consider(["Frobnic"])
    assert wa.consider(["Frobnic"]) is not None
    wa.consider(["Plorbit"])
    assert wa.consider(["Plorbit"]) is None
    t[0] += 100
    assert wa.consider(["Plorbit"]) is not None
    # F3：以後都不問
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
    assert "記住英文字「Zorbex」" in r["showMessage"]["message"]
    eaten, r = press(svc, ev(0x70))  # F1 記住
    assert eaten and r["showMessage"]["message"] == "記住了"
    assert "zorbex" in shared.user.en_words and "zorbex" in engine.project_words
    server.settings.ask_words = False
    for i in range(2):
        type_keys(svc, "Quuxly")
        _, r = press(svc, ev(VK_RETURN))
    assert "showMessage" not in r
    engine.set_project_words(())
