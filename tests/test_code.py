"""Code-snippet edges: paths, URLs, identifiers, flags and version numbers are kept as-is; normal Bopomofo input must not be misjudged."""

import pytest

from monkime import Dictionary, Engine
from monkime.english import EnglishLexicon
from monkime.reverse import sentence_to_keys


@pytest.fixture(scope="module")
def d() -> Dictionary:
    return Dictionary.load()


@pytest.fixture(scope="module")
def engine(d) -> Engine:
    return Engine(d, EnglishLexicon.load())


def best(engine: Engine, keys: str):
    return engine.convert(keys, n=1, context="")[0]


def code_texts(cand) -> list[str]:
    return [s.text for s in cand.segments if s.kind == "code"]


# ---- Kept as-is in each mode ----

SNIPPETS = [
    "https://github.com/EasyIME/PIME",  # URL
    "src/monkime/session.py",  # path
    "origin/main",
    "frontend/pime/patches/pime.patch",
    "session.py",  # file name
    "uv.lock",
    "caret_left",  # snake_case
    "__init__",
    "minChance",  # camelCase
    "--dll",  # flag
    "--no-separator",
    "/ship",  # slash command
    "@uv.lock",  # starts with @
    "@src/monkime/session.py",
    "`caret_left`",  # backticks
    "v2.0.0-beta6",  # version number
    "3.13",
    "HEAD~1",  # git reference
]


@pytest.mark.parametrize("snippet", SNIPPETS)
def test_snippet_alone(engine, snippet):
    assert best(engine, snippet).text == snippet


@pytest.mark.parametrize("snippet", SNIPPETS)
def test_snippet_between_chinese_with_spaces(engine, d, snippet):
    keys = sentence_to_keys(f"我們 {snippet} 好嗎", d)
    out = best(engine, keys).text
    assert snippet in out
    assert out.startswith("我們") and out.endswith("好嗎")


@pytest.mark.parametrize("snippet", [s for s in SNIPPETS if s not in ("3.13", "@uv.lock")])
def test_snippet_glued_to_chinese(engine, d, snippet, request):
    """Snippets stuck directly next to Chinese, with no space typed."""
    if snippet == "https://github.com/EasyIME/PIME":
        # the keys of 好 (cl3) can as well end the URL: a close call either way (a space is the way to say where it ends);
        # see docs/roadmap.md B4, 中英相接的邊界
        request.applymarker(pytest.mark.xfail(reason="cl3 after a URL: a close call", strict=False))
    keys = sentence_to_keys(f"我們{snippet}好嗎", d, separators=False)
    assert best(engine, keys).text == f"我們{snippet}好嗎"


def test_snippet_glued_version_after_tone(engine, d):
    keys = sentence_to_keys("我們3.13好嗎", d)
    assert best(engine, keys).text == "我們3.13好嗎"


def test_trailing_punctuation_is_not_part_of_snippet(engine, d):
    out = best(engine, sentence_to_keys("改 session.py", d) + "。")
    assert code_texts(out) == ["session.py"]
    assert out.text.endswith("session.py。")
    out = best(engine, "src/monkime/session.py,")
    assert code_texts(out) == ["src/monkime/session.py"]


def test_sentence_from_the_task(engine, d):
    s = "把 src/monkime/session.py 的 caret_left 改掉 跑一下 --dll"
    out = best(engine, sentence_to_keys(s, d)).text
    for frag in ("src/monkime/session.py", "caret_left", "--dll"):
        assert frag in out


def test_code_segment_kind_and_cost(engine):
    seg = best(engine, "origin/main").segments[0]
    assert seg.kind == "code" and seg.text == "origin/main" and seg.reading == ()


# ---- Counterexamples: normal Bopomofo input must not be treated as code ----

@pytest.mark.parametrize(
    "keys, expected",
    [
        ("ji3ap", "我們"),
        ("su3cl3", "你好"),
        ("2k7meeting", "的meeting"),
        ("rup wu0 ", "今天"),
        ("ji3ap6/review", None),  # no specific output expected; only checks it was not swallowed as code
        ("5k4--1u4", "這--比"),  # -- then ㄅ: a flag needs a letter right after --
    ],
)
def test_zhuyin_not_code(engine, keys, expected):
    out = best(engine, keys)
    if keys == "ji3ap6/review":
        assert all("ji3ap6" not in t for t in code_texts(out))
        return
    assert code_texts(out) == []
    if expected is not None:
        assert out.text == expected


def test_normal_sentences_have_no_code(engine, d):
    for s in ["明天的會議改到下午", "我們明天去看電影", "需求還沒有確定", "今天天氣很好我想出去走走"]:
        for tones in (True, False):
            out = best(engine, sentence_to_keys(s, d, with_tones=tones))
            assert code_texts(out) == [], (s, tones, out.text)


def test_normal_sentences_unchanged_without_code(d):
    """A sentence with no code evidence gives the same result whether the code edge is on or off."""
    from monkime.engine import EngineConfig

    en = EnglishLexicon.load()
    on, off = Engine(d, en), Engine(d, en, EngineConfig(code=False))
    for s in ["今天要開會 meeting 改到三點", "他說 OK 就好", "請問 1.5 倍是多少"]:
        keys = sentence_to_keys(s, d)
        assert best(on, keys).text == best(off, keys).text


@pytest.mark.parametrize("keys", ["ek.go", "vmfu.c", "fu/jp", "ru/jo", "jiapau/wu0", "xu/3au32", "5.4", "5042.4"])
def test_short_or_ambiguous_not_code(engine, keys):
    assert [t for t in code_texts(best(engine, keys)) if not t.isdigit()] == []  # a lone digit at the end may be a number


def test_camel_prefix_must_be_word(engine):
    assert code_texts(best(engine, "gmSteam")) == []
    assert code_texts(best(engine, "setValue")) == ["setValue"]


# ---- Behavior of other components ----

def test_code_not_learned_as_word():
    from monkime.learning import _SKIP_KINDS

    assert "code" in _SKIP_KINDS


def test_code_spacing_like_english(engine):
    from monkime.spacing import _lang

    assert _lang(best(engine, "origin/main").segments[0]) == "en"


@pytest.mark.parametrize("text", [
    "https://github.com/", "https://github.com/a/b/", "src/main/", "docs/images/", "/usr/bin/", "https:/",
])
def test_a_slash_at_the_end_stays(engine, text):
    """The / was left out of the snippet and came out as ㄥ: https://github.com鞥."""
    assert best(engine, text).text == text


def test_a_url_stays_as_it_is_while_typed(engine):
    url = "https://github.com/someone/project/blob/main/README.md"
    for n in range(url.index(":") + 1, len(url) + 1):
        if url[n - 1] != ".":  # (a dot not followed by anything yet is still ㄡ)
            assert best(engine, url[:n]).text == url[:n]


def test_chinese_ending_in_eng_is_not_a_folder(engine, d):
    for text in ("不能", "我們的東方", "很冷"):
        keys = sentence_to_keys(text, d)
        assert not code_texts(best(engine, keys)) and not code_texts(best(engine, "".join(c for c in keys if c not in "3467 ")))


@pytest.mark.parametrize("text", [
    "https://github.", "C:/", "C:/Users/", "C:/Users/me/a.txt", "C:\\Users\\", "src/monkime/pime/",
])
def test_paths_and_urls_that_go_on(engine, text):
    assert best(engine, text).text == text


def test_toneless_chinese_is_not_a_path(engine):
    assert best(engine, "jiapau/wu").text == "我們命題"


# ---- Everyday things typed inside Chinese (not only programmers): files, addresses, phone numbers, ranges ----

EVERYDAY = [
    "report.pdf", "song.mp3", "video.mp4", "book.epub",  # documents, sound, video
    "shopee.tw", "example.com.tw", "bit.ly/3abc", "youtu.be/abc123", "line.me/ti/p/abc", "gov.tw",  # addresses without https://
    "0912-345-678", "02-2345-6789", "+886",  # phone numbers
    "15:00-17:00", "12/19-12/25",  # ranges of times and dates
    "COVID-19",  # capitals with a dash
]


@pytest.mark.parametrize("snippet", EVERYDAY)
def test_everyday_snippet_between_chinese(engine, d, snippet):
    keys = sentence_to_keys("寄給我", d) + f" {snippet} " + sentence_to_keys("就好", d)
    assert best(engine, keys).text == f"寄給我 {snippet} 就好"


@pytest.mark.parametrize("text", ["報價單.xlsx", "圖.jpeg"])
def test_extension_right_after_a_chinese_name(engine, d, text):
    name, ext = text.split(".")
    keys = sentence_to_keys(f"寄給我 {name}", d) + f".{ext} " + sentence_to_keys("就好", d)
    assert best(engine, keys).text == f"寄給我 {text} 就好"


def test_decimal_before_a_measure_word(engine, d):
    """1.5 stays a number although 倍 starts with a digit key (1o4); which homophone follows is the language model's call."""
    keys = sentence_to_keys("放大", d) + " 1.5" + sentence_to_keys("倍", d)
    out = best(engine, keys).text
    assert out.startswith("放大 1.5") and len(out) == len("放大 1.5倍")


@pytest.mark.parametrize("keys", ["yjo281lrufu.fm", "bkvu.so", "vmfu.c9aou.fm"])
def test_toneless_zhuyin_ending_like_a_domain_is_not_an_address(engine, keys):
    """.so .fm .com are Bopomofo keys too (ㄋㄟ ㄑㄩ): without www., a path or an English name it is not an address."""
    assert code_texts(best(engine, keys)) == []


@pytest.mark.parametrize("before, snippet, after", [
    ("寄給我", " ~/Downloads ", "就好"),  # ~ is no Bopomofo key
    ("放在", " Desktop/", "報告"),  # a capitalized English folder before a Chinese name
    ("買了", " 30cm ", "的"), ("要", " 64GB ", "的"),  # a number with a unit
    ("買了", " B2 ", "的"), ("印", " A4 ", "的"),  # capitals with digits
])
def test_paths_units_and_model_names(engine, d, before, snippet, after):
    keys = sentence_to_keys(before, d) + snippet + sentence_to_keys(after, d)
    assert best(engine, keys).text == before + snippet + after


@pytest.mark.parametrize("keys", ["5kg", "2x"])
def test_number_with_unit_that_reads_as_zhuyin_stays_zhuyin(engine, keys):
    """5kg is ㄓㄜ ㄕˋ 這是 and 2x is ㄉㄚˋ ㄌㄨ 大陸: the keys are Bopomofo, so they are left to the lattice."""
    assert code_texts(best(engine, keys)) == []


def test_capitals_with_digits_glued_to_zhuyin(engine, d):
    """PVP28 is PVP + 達人: capitals with digits count only when they stand alone."""
    keys = "PVP" + sentence_to_keys("達人", d)
    assert "PVP28" not in code_texts(best(engine, keys))
