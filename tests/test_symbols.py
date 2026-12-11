from pathlib import Path

import pytest

from monkime.dictionary import Dictionary
from monkime.engine import Engine
from monkime.english import EnglishLexicon
from monkime.learning import UserModel
from monkime.session import Session
from monkime.symbols import CLOSE, EXACT, KEYWORD, SymbolTable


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
    assert t.symbols("箭頭")[0] == "→" and "⇒" in t.symbols("箭頭")
    assert t.symbols("箭頭符號")[:5] == t.symbols("箭頭")[:5]  # 加「符號」也行
    assert t.symbols("Arrows")[:5] == t.symbols("arrow")[:5]  # 不分大小寫、複數
    assert t.symbols("約等於", EXACT) == ["≈", "≅"] and "≈" in t.symbols("approx")
    assert t.symbols("沒有這個名稱") == []


def test_emoji_and_fuzzy():
    t = SymbolTable.load()
    assert t.symbols("讚", EXACT) == ["👍"] and t.symbols("thumbsup", EXACT) == ["👍"]
    assert t.symbols("台灣國旗", EXACT) == ["🇹🇼"]
    assert "❤️" in t.symbols("愛心", EXACT)  # 完整形式（有 FE0F）
    assert "😂" in t.symbols("哈哈", KEYWORD)  # 關鍵字
    assert "→" in t.symbols("右箭頭", CLOSE) and "➡️" in t.symbols("右箭頭", CLOSE)  # 朝右箭頭
    assert "👍" in t.symbols("thumb", CLOSE)  # 英文開頭
    assert "→" in t.symbols("arow", CLOSE)  # 差一個字母
    assert "🙁" not in t.symbols("開心", CLOSE)  # 「不開心」多了否定字，不算接近


def test_symbols_in_candidates(engine):
    _, c = cands(engine, "ru04w.6")  # ㄐㄧㄢˋ ㄊㄡˊ 箭頭
    assert c[0] == "箭頭" and c[1] == "→"
    _, c = cands(engine, "check")
    assert c[:2] == ["check", "✓"]
    _, c = cands(engine, "2j4")  # 度：單字名稱放在第一頁最後
    assert c[0] == "度" and c.index("°") == 8
    _, c = cands(engine, "heart")
    assert c[:3] == ["heart", "♥", "♡"] and "❤️" in c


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
    assert t.symbols("猴子猴孫", EXACT) == []
    f.write_text("🙈\t猴子猴孫,monkeys\n→\t箭頭\n", encoding="utf-8")
    t.refresh()
    assert t.symbols("猴子猴孫", EXACT) == ["🙈"] and t.symbols("箭頭")[0] == "→"
