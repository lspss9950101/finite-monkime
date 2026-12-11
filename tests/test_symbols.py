from pathlib import Path

import pytest

from monkime.dictionary import Dictionary
from monkime.engine import Engine
from monkime.english import EnglishLexicon
from monkime.learning import UserModel
from monkime.session import Session
from monkime.symbols import SymbolTable


@pytest.fixture(scope="module")
def engine():
    return Engine(Dictionary.load(), EnglishLexicon.load())


def cands(engine, keys, user=None):
    s = Session(engine, user or UserModel())
    for k in keys:
        s.type(k)
    s.open_candidates()
    return s, [c.text for c in s.candidates]


def test_lookup_aliases():
    t = SymbolTable.load()
    assert t.lookup("箭頭")[0] == "→" and "⇒" in t.lookup("箭頭")
    assert t.lookup("箭頭符號") == t.lookup("箭頭")  # 加「符號」也行
    assert t.lookup("Arrows") == t.lookup("arrow")  # 不分大小寫、複數
    assert t.lookup("約等於") == ["≈"] and t.lookup("approx") == ["≈"]
    assert t.lookup("沒有這個") == []


def test_symbols_in_candidates(engine):
    _, c = cands(engine, "ru04w.6")  # ㄐㄧㄢˋ ㄊㄡˊ 箭頭
    assert c[0] == "箭頭" and c[1] == "→"
    _, c = cands(engine, "check")
    assert c[:2] == ["check", "✓"]
    _, c = cands(engine, "2j4")  # 度：單字名稱放在第一頁最後
    assert c[0] == "度" and c.index("°") == 8


def test_pick_symbol_and_commit(engine):
    user = UserModel()
    s, c = cands(engine, "ru04w.6", user)
    s.select(c.index("⇒"))
    assert s.text == "⇒"
    assert s.commit() == "⇒"
    assert not user.has_word("⇒")  # 符號不學成詞


def test_user_table_first_and_reloads(tmp_path: Path):
    f = tmp_path / "symbols.txt"
    t = SymbolTable.load(f)
    assert t.lookup("猴子") == []
    f.write_text("🐒\t猴子,monkey\n→\t箭頭\n", encoding="utf-8")
    t.refresh()
    assert t.lookup("monkey") == ["🐒"] and t.lookup("箭頭")[0] == "→"
