"""Smart punctuation: [ ] ' , . ; choose full-width or half-width based on the preceding text; if the candidate list has the other form, picking it is learned (global, program, session)."""

import pytest

from monkime import Dictionary, Engine, EnglishLexicon
from monkime.learning import UserModel, punct_context
from monkime.session import Session


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine(Dictionary.load(), EnglishLexicon.load())


def conv(engine, keys, user=None) -> str:
    return engine.convert(keys, scorer=user)[0].text


@pytest.mark.parametrize(
    "keys, text",
    [
        ("su3cl3[ji3]", "你好「我」"),  # in Chinese: 「」
        ("ji3ap'su3cl3", "我們、你好"),  # in Chinese: 、
        ("[YouTube]", "「YouTube」"),  # bracket pairing: an opening 「 is closed with 」
        ("arr[0]", "arr[0]"),  # after English: an index, the digits inside are kept as-is
        ("list[str]", "list[str]"),
        ("don't", "don't"),  # apostrophe in a contraction
        ("I'm ok", "I'm ok"),
        ("su3 'foo' ji3", "你 'foo' 我"),  # quotes around an English word
        ("session.py'g;4", "session.py、上"),  # after code, no opening quote: enumeration comma
        ("hello, world", "hello, world"),  # comma and period after English
        ("test.", "test."),
        ("su,", "捏"),  # ordinary Bopomofo is unaffected
    ],
)
def test_defaults(engine, keys, text):
    assert conv(engine, keys) == text


def test_smart_punct_off(engine):
    engine.config.smart_punct = False
    try:
        assert conv(engine, "arr[0]") != "arr[0]"
    finally:
        engine.config.smart_punct = True


def test_both_forms_in_candidates(engine):
    pos = len("hello")
    cands = {c.text for c in engine.span_candidates("hello, world", pos, pos + 1)}
    assert {",", "，"} <= cands
    pos = len("su3cl3")
    assert {"「", "["} <= {c.text for c in engine.span_candidates("su3cl3[ji3]", pos, pos + 1)}


def pick(engine, user, keys, at, text) -> str:
    """Type keys, change the segment at the key number "at" to text, commit; returns the committed text."""
    s = Session(engine, user)
    for k in keys:
        s.type(k)
    s.cursor = at
    s.open_candidates()
    idx = next(i for i, c in enumerate(s.candidates) if c.text == text and c.end == at + 1)
    s.select(idx)
    return s.commit()


def test_learns_full_width_after_english(engine):
    user = UserModel()
    user.set_scope("chat.exe")
    assert conv(engine, "Python, ji3", user).startswith("Python,")
    for _ in range(2):
        assert pick(engine, user, "Python, ji3", 6, "，").startswith("Python，")
    assert conv(engine, "Python, ji3", user).startswith("Python，")


def test_app_and_session_layers(engine):
    user = UserModel()
    # keeps choosing full-width in chat.exe
    user.set_scope("chat.exe")
    for _ in range(6):
        pick(engine, user, "Python, ji3", 6, "，")
    user.set_session(None)
    assert conv(engine, "Python, ji3", user).startswith("Python，")
    # the editor gets a lot of typing, so chat.exe's habits count only at a discount; picking half-width twice in the editor makes the editor use half-width
    user.set_scope("code.exe")
    user.volume.add("", ("code.exe", ""), 5000.0, user.clock, user.decay)
    for _ in range(2):
        pick(engine, user, "Python, ji3", 6, ",")
    user.set_session(None)
    assert conv(engine, "Python, ji3", user).startswith("Python,")
    user.set_scope("chat.exe")
    assert conv(engine, "Python, ji3", user).startswith("Python，")  # chat.exe unchanged
    user.set_scope("code.exe")
    # this session picked full-width once: this session follows right away (the session's count is doubled);
    # this choice is also recorded in the editor's habits, but one is not enough to flip it
    s = Session(engine, user)
    for k in "Python, ji3":
        s.type(k)
    s.cursor = 6
    s.open_candidates()
    s.select(next(i for i, c in enumerate(s.candidates) if c.text == "，"))
    s.commit()
    user.set_session(s.session_id)
    assert conv(engine, "Python, ji3", user).startswith("Python，")
    user.set_session(None)  # another session: still the editor's half-width
    assert conv(engine, "Python, ji3", user).startswith("Python,")


def test_undo_reverts_session_habit(engine):
    user = UserModel()
    s = Session(engine, user)
    for k in "Python, ji3":
        s.type(k)
    s.cursor = 6
    s.open_candidates()
    s.select(next(i for i, c in enumerate(s.candidates) if c.text == "，"))
    s.commit()
    assert user.session_punct[s.session_id][(",", "en", "full")] > 0
    user.undo_last_commit()
    assert user.session_punct[s.session_id][(",", "en", "full")] == 0


def test_punct_context():
    assert punct_context(None) == "start"
    assert punct_context(" ") == "space"
    assert punct_context("arr") == "en"
    assert punct_context("我") == "zh"
