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


# ---- Punctuation typed in a row is one segment (engine.PUNCT_RUN) ----

def typed(engine, keys, user=None) -> Session:
    s = Session(engine, user)
    for k in keys:
        s.type(k)
    return s


@pytest.mark.parametrize(
    "keys, segments",
    [
        ("..", [".."]),
        ("...", ["..."]),
        ("//", ["//"]),
        ("--", ["--"]),
        ("cd ..", ["cd", " ", ".."]),
        ("cd ../src", ["cd", " ", "../", "src"]),
        ("../../src", ["../../", "src"]),
        ("./build", ["./", "build"]),
        ("./run.sh", ["./run.sh"]),
        ("su3cl3..", ["你好", ".."]),
        ("ji3ap...", ["我們", "..."]),
        ("main..dev", ["main", "..", "dev"]),
        ("--help", ["--help"]),
        ("5.", ["週"]),  # the punctuation key ends the syllable: Bopomofo
        ("5j/", ["中"]),
        ("y.3", ["走"]),
    ],
)
def test_run_is_one_segment(engine, keys, segments):
    assert [s.text for s in typed(engine, keys).segments()] == segments


def test_run_before_chinese_without_tones(engine):
    assert "--" not in conv(engine, "2jow9bjo--u0")  # 爾而言 without tones


def test_tab_changes_the_whole_run(engine):
    s = typed(engine, "su3cl3..")
    s.toggle_raw()
    assert s.text == "你好ㄡㄡ"
    s.toggle_raw()
    assert s.text == "你好.."
    s = typed(engine, "g..")  # the first . can belong to the syllable: the rest is tried first, then all of it
    texts = []
    for _ in range(2):
        s.toggle_raw()
        texts.append(s.text)
    assert texts[-1].endswith("..")


def test_run_candidates(engine):
    s = typed(engine, "...")
    s.open_candidates()
    texts = [c.text for c in s.candidates]
    assert texts[:2] == ["...", "……"] and "偶偶偶" in texts[:9]
    s = typed(engine, "5..")  # read as Chinese: the punctuation is on the first page
    s.open_candidates()
    assert ".." in [c.text for c in s.candidates][:9]


def test_run_choice_is_learned(engine):
    user = UserModel()
    s = typed(engine, "...", user)
    s.open_candidates()
    s.select([c.text for c in s.candidates].index("……"))
    s.commit()
    assert conv(engine, "...", user) == "……"
    assert not user.words  # punctuation is not learned as a word
