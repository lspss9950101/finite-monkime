from pathlib import Path

import pytest

from monkime.dictionary import Dictionary
from monkime.engine import Engine
from monkime.english import EnglishLexicon
from monkime.learning import UserModel
from monkime.session import Session
from monkime.symbols import EARLY, EXACT, SymbolTable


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
    assert t.symbols("箭頭符號")[:4] == t.symbols("箭頭")[:4]  # 加「符號」也行
    assert t.symbols("Arrows")[:5] == t.symbols("arrow")[:5]  # 不分大小寫、複數
    assert t.symbols("約等於")[0] == "≈" and "≈" in t.symbols("approx")
    assert t.symbols("沒有這個名稱") == []


def test_emoji_and_fuzzy():
    t = SymbolTable.load()
    assert t.symbols("讚", EXACT) == ["👍"] and t.symbols("thumbsup", EXACT) == ["👍"]
    assert t.symbols("台灣國旗", EXACT) == ["🇹🇼"]
    assert "❤️" in t.symbols("愛心", EXACT)  # 完整形式（有 FE0F）
    assert "😂" in t.symbols("哈哈") and "😂" not in t.symbols("哈哈", EARLY)  # 關鍵字：排後面
    assert t.symbols("右箭頭")[0] == "→" and "➡️" in t.symbols("右箭頭", EARLY)  # 朝右箭頭
    assert "👍" in t.symbols("thumb", EARLY)  # 英文開頭
    assert "→" in t.symbols("arow", EARLY)  # 差一個字母
    assert "🙁" not in t.symbols("開心", EARLY)  # 「不開心」多了否定字，不算接近


def test_symbols_in_candidates(engine):
    _, c = cands(engine, "ru04w.6")  # ㄐㄧㄢˋ ㄊㄡˊ 箭頭
    assert c[0] == "箭頭" and c.index("→") == 7 and c.index("←") == 8  # 第一頁最後兩個
    assert all(len(x) >= 2 or x.isascii() for x in c[:7])  # 前面都是一般選字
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


def test_symbols_do_not_flood(engine):
    for keys in ("z;6vu;6", "ek u/ ", "ru04w.6", "su3cl3", "a83"):
        s, _ = cands(engine, keys)
        kinds = [x.kind for x in s.candidates]
        normal = [i for i, k in enumerate(kinds) if k not in ("sym", "zhuyin")]  # 注音符號本身排在最後，不算一般選字
        # 第一頁的符號最多兩個，在第七個之後，或一般選字本來就不到一頁（接在後面）
        assert kinds[:9].count("sym") <= 2
        assert all(i >= 7 or i > max(normal[:9]) for i, k in enumerate(kinds[:9]) if k == "sym")
        rest = kinds[9:]  # 第一頁之後：一般選字都排在符號前面
        assert "sym" not in rest or all(k == "sym" for k in rest[rest.index("sym"):])
    _, c = cands(engine, "a83")  # 馬：單字只放一個，在第一頁最後
    assert c.index("🐎") == 8 and sum(1 for x in c[:9] if x == "🐎") == 1


def test_pick_bonus_and_switch(engine):
    user = UserModel()
    s, c = cands(engine, "eu0 ", user)
    assert "😂" not in c[:9]
    s, c = cands(engine, "smile", user)  # 選過的符號以後排前面
    s.select(c.index("😺"))
    s.commit()
    _, c = cands(engine, "smile", user)
    assert c[1] == "😺"
    s = Session(engine, UserModel())
    s.show_symbols = False
    for k in "heart":
        s.type(k)
    s.open_candidates()
    assert all(x.kind != "sym" for x in s.candidates)


def test_adapts_to_habit(engine):
    user = UserModel()
    _, c = cands(engine, "a83", user)  # 馬：🐎 在第一頁最後
    assert c.index("🐎") == 8
    for _ in range(25):  # 一直沒選 emoji：第一頁就不放，但還在清單後面
        cands(engine, "a83", user)
    _, c = cands(engine, "a83", user)
    assert c.index("🐎") >= 9
    _, c = cands(engine, "ru04w.6", user)  # 其他符號不受影響
    assert c.index("→") == 7
    s, c = cands(engine, "a83", user)  # 選一次就恢復
    s.select(c.index("🐎"))
    s.commit()
    _, c = cands(engine, "a83", user)
    assert c.index("🐎") < 9


def test_categories_hard_switch(engine):
    t = SymbolTable.load()
    assert t.category["→"] == "arrows" and t.category["😀"] == "emoji_people" and t.category["☕"] == "emoji_food"
    user = UserModel()
    user.symbol_picks["🐎"] = 50  # 常選也一樣：關掉的類別完全不出現
    s = Session(engine, user)
    s.symbol_off = frozenset({"emoji_nature"})
    for k in "a83":
        s.type(k)
    s.open_candidates()
    assert not {"🐎", "🐴"} & {c.text for c in s.candidates}
    s = Session(engine, UserModel())
    s.symbol_off = frozenset({"arrows"})
    for k in "ru04w.6":
        s.type(k)
    s.open_candidates()
    assert "→" not in [c.text for c in s.candidates]
