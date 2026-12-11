"""聰明標點：[ ] ' , . ; 依前文選全形或半形；選字清單找得到另一種寫法，選過會學起來（全域、程式、session）。"""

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
        ("su3cl3[ji3]", "你好「我」"),  # 中文裡：「」
        ("ji3ap'su3cl3", "我們、你好"),  # 中文裡：、
        ("[YouTube]", "「YouTube」"),  # 括號配對：「 開頭就用 」 結尾
        ("arr[0]", "arr[0]"),  # 接在英文後面：索引，裡面的數字照原樣
        ("list[str]", "list[str]"),
        ("don't", "don't"),  # 縮寫的撇號
        ("I'm ok", "I'm ok"),
        ("su3 'foo' ji3", "你 'foo' 我"),  # 引號包住英文字
        ("session.py'g;4", "session.py、上"),  # 程式碼後面、沒有開頭引號：頓號
        ("hello, world", "hello, world"),  # 英文後的逗號、句點
        ("test.", "test."),
        ("su,", "捏"),  # 一般注音不受影響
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
    """打 keys，把第 at 個按鍵那一段改成 text，送出；回傳送出的文字。"""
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
    # 在 chat.exe 一直選全形
    user.set_scope("chat.exe")
    for _ in range(6):
        pick(engine, user, "Python, ji3", 6, "，")
    user.set_session(None)
    assert conv(engine, "Python, ji3", user).startswith("Python，")
    # 編輯器打字量大，chat.exe 的習慣只打折算入；在編輯器選兩次半形，編輯器就用半形
    user.set_scope("code.exe")
    user.volume.add("", ("code.exe", ""), 5000.0, user.clock, user.decay)
    for _ in range(2):
        pick(engine, user, "Python, ji3", 6, ",")
    user.set_session(None)
    assert conv(engine, "Python, ji3", user).startswith("Python,")
    user.set_scope("chat.exe")
    assert conv(engine, "Python, ji3", user).startswith("Python，")  # chat.exe 照舊
    user.set_scope("code.exe")
    # 這個 session 選了一次全形：這個 session 馬上跟著用（session 的計數加倍算）；
    # 這次選擇也記進編輯器的習慣，但一次還不夠翻過來
    s = Session(engine, user)
    for k in "Python, ji3":
        s.type(k)
    s.cursor = 6
    s.open_candidates()
    s.select(next(i for i, c in enumerate(s.candidates) if c.text == "，"))
    s.commit()
    user.set_session(s.session_id)
    assert conv(engine, "Python, ji3", user).startswith("Python，")
    user.set_session(None)  # 別的 session：還是編輯器的半形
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
