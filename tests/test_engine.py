import pytest

from monkime import Dictionary, Engine
from monkime.bopomofo import keys_to_display, parse_syllable, syllable_to_keys
from monkime.evaluate import edit_distance
from monkime.reverse import ReverseLookupError, sentence_to_keys


@pytest.fixture(scope="session")
def d() -> Dictionary:
    return Dictionary.load()


@pytest.fixture(scope="session")
def engine(d) -> Engine:
    return Engine(d)


def test_parse_syllable():
    assert parse_syllable("ㄌㄜ˙") == ("ㄌㄜ", 5)
    assert parse_syllable("ㄊㄧㄢ") == ("ㄊㄧㄢ", 1)
    assert parse_syllable("ㄇㄧㄥˊ") == ("ㄇㄧㄥ", 2)
    assert parse_syllable("abc") is None


def test_syllable_keys_roundtrip():
    assert syllable_to_keys("ㄇㄧㄥ", 2) == "au/6"
    assert syllable_to_keys("ㄊㄧㄢ", 1) == "wu0 "
    assert syllable_to_keys("ㄊㄧㄢ", None) == "wu0"
    assert keys_to_display("au/6wu0 2k7") == "ㄇㄧㄥˊㄊㄧㄢˉㄉㄜ˙"


def test_syllable_edges_tone_and_toneless(engine):
    edges = engine.syllable_edges("au/6")
    assert (4, "ㄇㄧㄥ", 2) in edges[0]
    # 沒打聲調：ㄒㄧㄢ 可以是一個音節，也可以是 ㄒㄧ + ㄢ
    edges = engine.syllable_edges("vu0")
    assert (3, "ㄒㄧㄢ", None) in edges[0]
    assert (2, "ㄒㄧ", None) in edges[0]


@pytest.mark.parametrize(
    "keys, expected",
    [
        ("au/6wu0 2k7", "明天的"),
        ("rup wu0 wu0 fu4cp3cl3", "今天天氣很好"),
        ("ji3ap", "我們"),  # 省略聲調
    ],
)
def test_convert(engine, keys, expected):
    assert engine.convert(keys)[0].text == expected


def test_convert_segments_cover_keys(engine):
    keys = "rup wu0 wu0 fu4cp3cl3"
    segs = engine.convert(keys)[0].segments
    assert segs[0].start == 0 and segs[-1].end == len(keys)
    assert all(a.end == b.start for a, b in zip(segs, segs[1:]))


def test_nbest_distinct(engine):
    cands = engine.convert("au/6wu0 2k7", n=5)
    assert len(cands) == 5
    assert len({c.text for c in cands}) == 5
    assert [c.cost for c in cands] == sorted(c.cost for c in cands)


def test_raw_fallback(engine):
    # 不是注音的按鍵也一定有輸出
    assert engine.convert("QQ")[0].text == "QQ"
    assert engine.convert("")[0].text == ""


def test_reverse_lookup(d, engine):
    keys = sentence_to_keys("今天天氣很好", d)
    assert keys == "rup wu0 wu0 fu4cp3cl3"
    with pytest.raises(ReverseLookupError):
        sentence_to_keys("今天ABC", d)


def test_edit_distance():
    assert edit_distance("今天天氣", "今天天器") == 1
    assert edit_distance("", "abc") == 3
