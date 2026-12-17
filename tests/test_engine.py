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
    def exact(edges):  # per-syllable keys typed (excluding typo corrections)
        return {e[:3] for e in edges if e[4] is None}

    edges = engine.syllable_edges("au/6")
    assert (4, "ㄇㄧㄥ", 2) in exact(edges[0])
    # unmarked: ㄒㄧㄢ can be one syllable, or ㄒㄧ + ㄢ
    edges = engine.syllable_edges("vu0")
    assert (3, "ㄒㄧㄢ", None) in exact(edges[0])
    assert (2, "ㄒㄧ", None) in exact(edges[0])


@pytest.mark.parametrize(
    "keys, expected",
    [
        ("au/6wu0 2k7", "明天的"),
        ("rup wu0 wu0 fu4cp3cl3", "今天天氣很好"),
        ("ji3ap", "我們"),  # tone omitted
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
    # keys that are not Bopomofo also always produce output
    assert engine.convert("QQ")[0].text == "QQ"
    assert engine.convert("")[0].text == ""


def test_reverse_lookup(d, engine):
    keys = sentence_to_keys("今天天氣很好", d)
    assert keys == "rup wu0 wu0 fu4cp3cl3"
    with pytest.raises(ReverseLookupError):
        sentence_to_keys("今天☃", d)


def test_edit_distance():
    assert edit_distance("今天天氣", "今天天器") == 1
    assert edit_distance("", "abc") == 3


# ---- Mixed Chinese and English typing ----


@pytest.fixture(scope="session")
def mixed_engine(d) -> Engine:
    from monkime import EnglishLexicon

    return Engine(d, EnglishLexicon.load())


@pytest.mark.parametrize(
    "keys, expected",
    [
        ("au/6wu0 2k7 meeting", "明天的 meeting"),
        ("5k4ek7 bug ", "這個 bug "),
        ("IG", "IG"),  # contains uppercase: English even if not in the dictionary
        ("Meeting", "Meeting"),  # keep case
        ("su3cl3", "你好"),  # pure Bopomofo must not become English
        ("vu85.ul release", "下週要 release"),  # tone omitted; the space is a separator, not a tone
        ("utf ", "utf "),  # tech.txt: past wordfreq's top 50000 and a valid Bopomofo abbreviation (ㄧㄔㄑ 燕巢區)
        ("npm install", "npm install"),
    ],
)
def test_convert_mixed(mixed_engine, keys, expected):
    assert mixed_engine.convert(keys)[0].text == expected


def test_english_split_points(mixed_engine):
    # a whole run of letters is always there; the first part of a known English word can be split off and followed by Chinese
    edges = mixed_engine.english_edges("meetingji3")
    assert {s.text for s in edges[0]} >= {"meetingji", "meeting"}
    # all lowercase, first part not in the dictionary: not split
    assert all(s.text in mixed_engine.english or s.text == "meetingji" for s in edges[0])


@pytest.mark.parametrize(
    "keys, expected",
    [
        ("YTg;4", "YT上"),  # uppercase converted to lowercase
        ("ji3d04xk7YTg;4u vu, ", "我看了YT上一些"),
        ("meetingji3", "meeting我"),  # known English word
        ("FPSyjo4", "FPS最"),
        ("su3cl3", "你好"),  # pure Bopomofo is unaffected
    ],
)
def test_english_then_chinese_without_space(mixed_engine, keys, expected):
    assert mixed_engine.convert(keys)[0].text == expected


def test_english_lexicon_file(tmp_path):
    from monkime import EnglishLexicon

    f = tmp_path / "w.tsv"
    f.write_text("# c\nHello\t100000\nworld\nnot-a-word\n", encoding="utf-8")
    lex = EnglishLexicon.load([f])
    assert "hello" in lex and "HELLO" in lex and "world" in lex
    assert "not-a-word" not in lex
    assert lex.cost("hello") < lex.cost("world")  # 100,000 per billion, cost compared with the default
    # several words on a line without frequencies (tech.txt)
    f.write_text("utf npm\nyaml\n", encoding="utf-8")
    lex = EnglishLexicon.load([f])
    assert {"utf", "npm", "yaml"} <= set(lex.costs)


def test_dictionary_skips_bopomofo_symbols(d):
    assert "ㄉ" not in d.syllables
    assert "ㄉ" not in d.word_freq


def test_reverse_lookup_mixed(d):
    assert sentence_to_keys("明天的 meeting", d) == "au/6wu0 2k7 meeting"


def test_reranker_hook(engine):
    from monkime.rerank import Reranker

    class Fake(Reranker):
        def __init__(self):
            super().__init__(None, [], weight=100.0, top_k=8)
            self.seen = None

        def scores(self, ctx, cands):  # prefers candidates containing "案"
            self.seen = ctx
            return [1.0 if "案" in c else 0.0 for c in cands]

    keys = "041j4"  # ㄢˋ ㄅㄨˋ
    plain = engine.convert(keys, n=1)[0].text
    fake = Fake()
    engine.reranker = fake
    try:
        assert "案" in engine.convert(keys, n=1, context="這個")[0].text
        assert fake.seen == "這個"
        assert engine.convert(keys, n=1)[0].text == plain  # no preceding text: no reranking
    finally:
        engine.reranker = None


def test_reranker_length_bonus():
    """The score is the sum of log probabilities; shorter candidates have a natural advantage: between candidates with the same English/number characters, each extra Chinese character adds cjk_bonus;
    no bonus between English/number characters and Chinese (fhr ↔ 此之)."""
    from monkime.rerank import Reranker

    r = Reranker(None, [], weight=1.0)
    r.cjk_bonus = 4.0
    assert r.length_bonus(["伺服器", "夫妻"]) == [4.0, 0.0]
    assert r.length_bonus(["fhr", "此之"]) == [0.0, 0.0]
    assert r.length_bonus(["ok 沒問題", "阿沒問題", "ok 美"]) == [8.0, 0.0, 0.0]
    r.cjk_bonus = 0.0
    assert r.length_bonus(["伺服器", "夫妻"]) == [0.0, 0.0]


def test_reranker_whole_prefix_candidate_scores_zero():
    """The candidate is exactly the common prefix (the rest is an empty string): there are no characters to score, so the last character must not be recomputed."""
    from monkime.engine import Candidate
    from monkime.rerank import Reranker

    class Fake(Reranker):
        def __init__(self):
            super().__init__(None, [], weight=1.0)
            self.cjk_bonus = 0.0
            self.calls = []

        def scores(self, ctx, cands):
            self.calls.append((ctx, cands))
            return [-10.0] * len(cands)

    r = Fake()
    out = r.rerank("", [Candidate("好的", 0.0, []), Candidate("好", 0.5, [])])
    assert r.calls == [("好", ["的"])]  # "好" has no characters left, so it is not sent for scoring
    assert [c.text for c in out] == ["好", "好的"]  # 0.5 + 0 < 0 + 10


def test_question_mark_prefers_question_particle():
    from monkime import Dictionary, Engine, EnglishLexicon

    e = Engine(Dictionary.load(), EnglishLexicon.load())
    assert e.convert("a87？")[0].text == "嗎？"
    base = e.convert("a87！", n=2)
    q = e.convert("a87？", n=2)
    assert (q[1].cost - q[0].cost) > (base[1].cost - base[0].cost)  # the question mark puts "嗎" further ahead


def test_bopomofo_order_does_not_matter_before_tone(engine):
    """Like normal Bopomofo: when a tone key ends the syllable, the order in which initial, medial and final were typed does not matter."""
    from monkime.typo import canonical_order

    assert canonical_order("ㄨㄓ") == "ㄓㄨ" and canonical_order("ㄣㄧㄐ") == "ㄐㄧㄣ"
    assert canonical_order("ㄅㄆ") is None  # two in the same cell: not out of order
    assert engine.convert("us3lc3")[0].text == "你好"  # ㄧㄋˇ ㄠㄏˇ
    assert engine.convert("upr wu0 ")[0].text == "今天"  # ㄧㄣㄐ (the space is a tone)
    assert engine.convert("su3cl3")[0].text == "你好"  # typed in order, unaffected


def test_order_free_can_be_turned_off(engine):
    from dataclasses import replace

    cfg = replace(engine.config, order_free=False)
    e = type(engine)(engine.dict, engine.english, config=cfg)
    assert e.convert("us3lc3")[0].text != "你好" or e.convert("us3lc3")[0].segments[0].typo


@pytest.mark.parametrize("keys,expected", [
    ("su3cl3j3ap", "你好我們"),  # 我 with ㄛ omitted: when too many corrections cost the same, the omitted one must not be pushed out
    ("su3c3ji3ap", "你好我們"),  # 好 with ㄠ omitted
])
def test_typo_missing_symbol_reachable(engine, keys, expected):
    assert engine.convert(keys)[0].text == expected


def test_typo_corrections_deterministic(engine, d):
    from monkime.typo import TypoTable

    again = TypoTable(d.syllables, popularity={b[0]: max(e.freq for e in v) for b, v in d.by_bases.items() if len(b) == 1})
    assert engine.typos.corrections("ㄨ") == again.corrections("ㄨ")


@pytest.mark.parametrize("keys,expected", [("overfit2k7", "overfit的"), ("underfit2k7", "underfit的")])
def test_compound_english_word_not_split(engine, keys, expected):
    assert engine.convert(keys)[0].text == expected


@pytest.mark.parametrize("keys,expected", [
    ("jo5 ", "未知"),  # 未 has no tone, 知 has tone one: not reordered to 追; the space is a tone, not a separator
])
def test_toneless_then_first_tone(engine, keys, expected):
    assert engine.convert(keys)[0].text == expected


@pytest.mark.parametrize("keys,expected", [
    ("ji32k6gj ", "我的書"),  # 的 typed as ㄉㄜˊ
    ("cl32k6", "好的"),
])
def test_neutral_tone_typo(engine, keys, expected):
    assert engine.convert(keys)[0].text == expected


def test_real_reranker_packed_matches_single():
    from monkime.rerank import Reranker

    r = Reranker.load()
    if r is None:
        pytest.skip("沒有重排模型或 onnxruntime")
    ctx = "數學是研究數量、結構以及空間等概念及其變化的一門學科，"
    cands = ["屬於形式科學的一種", "屬於形式科學地一種", "屬於型式科學的一種", "屬於刑事科學的一種"]
    packed = r.scores(ctx, cands)
    alone = [r.scores(ctx, [c])[0] for c in cands]
    assert max(abs(a - b) for a, b in zip(packed, alone)) < 0.5  # int8 quantization: different ordering has a small error
    assert max(range(4), key=packed.__getitem__) == 0


def test_variants_outside_big5_get_no_external_frequency(tmp_path):
    """wordfreq maps variants onto common characters (着 → 著, 爲 → 為): they must not rise above them (標註 came out as 標着)."""
    from monkime.dictionary import _load_char_freq, taiwan_char

    f = tmp_path / "char_freq.tsv"
    f.write_text("# test\n著\t100000.0\n着\t1659586.9\n爲\t4897788.2\n為\t4897788.2\n", encoding="utf-8")
    assert _load_char_freq(f) == {"著": 100000.0, "為": 4897788.2}
    assert taiwan_char("著") and not taiwan_char("着")


def test_no_variant_at_the_top(engine):
    assert engine.convert("5j4", n=1)[0].text != "着"
    assert "爲" not in [c.text for c in engine.convert("jo6", n=3)]
