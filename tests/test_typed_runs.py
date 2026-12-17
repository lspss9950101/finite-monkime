"""Strings kept as typed in Bopomofo mode (uni/bi): learned as words (Engine.own_edges, UserModel.typed_runs)."""
from monkime import Dictionary, Engine, EnglishLexicon
from monkime.learning import UserModel
from monkime.reverse import sentence_to_keys
from monkime.session import Session

import pytest


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine(Dictionary.load(), EnglishLexicon.load())


def keep_as_typed(s: Session, keys: str) -> None:
    """Type keys, select all of it (Shift+←) and pick the keys as typed, then commit."""
    s.reset()
    s.type(keys)
    for _ in range(len(keys)):
        if s.selection == (0, len(s.keys)):
            break
        s._select_move(-1)
    s.open_candidates()
    s.select(next(i for i, c in enumerate(s.candidates) if c.text == keys))
    s.commit()


def test_kept_once_then_converted(engine):
    u = UserModel()
    s = Session(engine, u)
    s.type("uni/bi")
    assert s.text != "uni/bi"  # / is ㄥ: read as Chinese
    keep_as_typed(s, "uni/bi")
    assert u.typed_runs() == ("uni/bi",)
    k = lambda t: sentence_to_keys(t, engine.dict)  # noqa: E731
    for keys, want in [("uni/bi", "uni/bi"), (k("用") + "uni/bi" + k("的機率"), "用uni/bi的機率"),
                       ("uni/bi" + k("跟詞頻"), "uni/bi跟詞頻")]:
        s.reset()
        s.type(keys)
        assert s.text == want


def test_undone_and_forgotten(engine):
    u = UserModel()
    s = Session(engine, u)
    keep_as_typed(s, "uni/bi")
    u.undo_last_commit()
    assert u.typed_runs() == ()
    s.reset()
    s.type("uni/bi")
    assert s.text != "uni/bi"
    keep_as_typed(s, "uni/bi")
    u.forget("uni/bi")
    assert u.typed_runs() == ()


def test_letters_and_code_are_not_runs(engine):
    """A run of letters is an English edge already, and code (v2.1) a code edge: neither is listed."""
    u = UserModel()
    s = Session(engine, u)
    for keys in ("unibi", "v2.1"):
        keep_as_typed(s, keys)
    assert u.typed_runs() == ()
