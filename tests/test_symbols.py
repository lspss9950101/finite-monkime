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
    assert t.symbols("箭頭符號")[:4] == t.symbols("箭頭")[:4]  # 「符號」 added also works
    assert t.symbols("Arrows")[:5] == t.symbols("arrow")[:5]  # case-insensitive, plural too
    assert t.symbols("約等於")[0] == "≈" and "≈" in t.symbols("approx")
    assert t.symbols("沒有這個名稱") == []


def test_emoji_and_fuzzy():
    t = SymbolTable.load()
    assert t.symbols("讚", EXACT) == ["👍"] and t.symbols("thumbsup", EXACT) == ["👍"]
    assert t.symbols("台灣國旗", EXACT) == ["🇹🇼"]
    assert "❤️" in t.symbols("愛心", EXACT)  # full form (with FE0F)
    assert "😂" in t.symbols("哈哈") and "😂" not in t.symbols("哈哈", EARLY)  # keyword: ranked later
    assert t.symbols("右箭頭")[0] == "→" and "➡️" in t.symbols("右箭頭", EARLY)  # toward the right arrow
    assert "👍" in t.symbols("thumb", EARLY)  # English start
    assert "→" in t.symbols("arow", EARLY)  # one letter off
    assert "🙁" not in t.symbols("開心", EARLY)  # 「不開心」 adds a negation word, so it is not counted as close


def test_symbols_in_candidates(engine):
    _, c = cands(engine, "ru04w.6")  # ㄐㄧㄢˋ ㄊㄡˊ 箭頭
    assert c[0] == "箭頭" and c.index("→") == 7 and c.index("←") == 8  # the last two on the first page
    assert all(len(x) >= 2 or x.isascii() for x in c[:7])  # the front ones are normal candidates
    _, c = cands(engine, "check")
    assert c[:2] == ["check", "✓"]
    _, c = cands(engine, "2j4")  # 度: single-character names go at the end of the first page
    assert c[0] == "度" and c.index("°") == 8
    _, c = cands(engine, "heart")
    assert c[:3] == ["heart", "♥", "♡"] and "❤️" in c


def test_pick_symbol_and_commit(engine):
    user = UserModel()
    s, c = cands(engine, "ru04w.6", user)
    s.select(c.index("⇒"))
    assert s.text == "⇒"
    assert s.commit() == "⇒"
    assert not user.has_word("⇒")  # symbols are not learned as words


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
        normal = [i for i, k in enumerate(kinds) if k not in ("sym", "zhuyin")]  # the Bopomofo symbols themselves are ranked last and do not count as normal candidates
        # at most two symbols on the first page, after the seventh, or the normal candidates do not fill a page anyway (follows)
        assert kinds[:9].count("sym") <= 2
        assert all(i >= 7 or i > max(normal[:9]) for i, k in enumerate(kinds[:9]) if k == "sym")
        rest = kinds[9:]  # after the first page: all normal candidates are ranked before the symbols
        assert "sym" not in rest or all(k == "sym" for k in rest[rest.index("sym"):])
    _, c = cands(engine, "a83")  # 馬: a single character gets only one, at the end of the first page
    assert c.index("🐎") == 8 and sum(1 for x in c[:9] if x == "🐎") == 1


def test_pick_bonus_and_switch(engine):
    user = UserModel()
    s, c = cands(engine, "eu0 ", user)
    assert "😂" not in c[:9]
    s, c = cands(engine, "smile", user)  # picked symbols are ranked first afterward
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
    _, c = cands(engine, "a83", user)  # 馬: 🐎 at the end of the first page
    assert c.index("🐎") == 8
    for _ in range(25):  # never picked emoji: not put on the first page, but still in the list after
        cands(engine, "a83", user)
    _, c = cands(engine, "a83", user)
    assert c.index("🐎") >= 9
    _, c = cands(engine, "ru04w.6", user)  # other symbols are unaffected
    assert c.index("→") == 7
    s, c = cands(engine, "a83", user)  # picking once restores it
    s.select(c.index("🐎"))
    s.commit()
    _, c = cands(engine, "a83", user)
    assert c.index("🐎") < 9


def test_categories_hard_switch(engine):
    t = SymbolTable.load()
    assert t.category["→"] == "arrows" and t.category["😀"] == "emoji_people" and t.category["☕"] == "emoji_food"
    user = UserModel()
    user.symbol_picks["🐎"] = 50  # even when often picked: a turned-off category never appears at all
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


def test_kaomoji_by_name():
    """Kaomoji are typed by name like emoji (symbols_kaomoji.txt, scripts/build_kaomoji.py), counted apart from emoji and symbols."""
    from monkime.learning import symbol_class

    t = SymbolTable.load()
    flip = t.symbols("翻桌", EARLY)
    assert flip and all("┻" in s for s in flip[:3])
    k = flip[0]
    assert t.category[k] == "kaomoji" and symbol_class(k) == "kaomoji"
    assert symbol_class("👍") == "emoji" and symbol_class("→") == "symbol"
    # no Japanese in the generated table (the hand-written classics in symbols.txt may have it: ¯\_(ツ)_/¯)
    import re

    from monkime.symbols import HERE

    kana = re.compile(r"[ぁ-ヿｦ-ﾟ]")
    generated = SymbolTable.parse((HERE / "symbols_kaomoji.txt").read_text(encoding="utf-8"))
    assert generated and not any(kana.search(sym) for sym, *_ in generated)
    assert t.symbols("魔貫光殺砲", EARLY) and "ツ" in t.symbols("聳肩", EARLY)[2]


def test_range_lists_symbols_named_by_it():
    """A name that is not one word (翻桌) is reached by selecting it (Shift+arrows)."""
    from monkime.dictionary import Dictionary
    from monkime.engine import Engine
    from monkime.reverse import sentence_to_units
    from monkime.session import Session

    d = Dictionary.load()
    s = Session(Engine(d))
    s.type("".join(k for _, k in sentence_to_units("翻桌", d)))
    s.shrink()
    s.shrink()
    s.open_candidates()
    assert any("┻" in c.text for c in s.candidates)
