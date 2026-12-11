"""程式碼片段邊：路徑、網址、識別字、旗標、版本號原樣保留；正常的注音輸入不能被誤判。"""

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


# ---- 各模式原樣保留 ----

SNIPPETS = [
    "https://github.com/EasyIME/PIME",  # 網址
    "src/monkime/session.py",  # 路徑
    "origin/main",
    "frontend/pime/patches/pime.patch",
    "session.py",  # 檔名
    "uv.lock",
    "caret_left",  # snake_case
    "__init__",
    "minChance",  # camelCase
    "--dll",  # 旗標
    "--no-separator",
    "/ship",  # 斜線指令
    "@uv.lock",  # @ 開頭
    "@src/monkime/session.py",
    "`caret_left`",  # 反引號
    "v2.0.0-beta6",  # 版本號
    "3.13",
    "HEAD~1",  # git 參照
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
def test_snippet_glued_to_chinese(engine, d, snippet):
    """片段直接黏在中文旁邊，不打空白。"""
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


# ---- 反例：正常的注音輸入不能被當成程式碼 ----

@pytest.mark.parametrize(
    "keys, expected",
    [
        ("ji3ap", "我們"),
        ("su3cl3", "你好"),
        ("2k7meeting", "的meeting"),
        ("rup wu0 ", "今天"),
        ("ji3ap6/review", None),  # 不期望特定輸出，只檢查沒有被吞成程式碼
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
    """沒有程式碼證據的句子，開關程式碼邊結果一樣。"""
    from monkime.engine import EngineConfig

    en = EnglishLexicon.load()
    on, off = Engine(d, en), Engine(d, en, EngineConfig(code=False))
    for s in ["今天要開會 meeting 改到三點", "他說 OK 就好", "請問 1.5 倍是多少"]:
        keys = sentence_to_keys(s, d)
        assert best(on, keys).text == best(off, keys).text


@pytest.mark.parametrize("keys", ["ek.go", "vmfu.c", "fu/jp", "ru/jo", "jiapau/wu0", "xu/3au32", "5.4", "5042.4"])
def test_short_or_ambiguous_not_code(engine, keys):
    assert code_texts(best(engine, keys)) == []


def test_camel_prefix_must_be_word(engine):
    assert code_texts(best(engine, "gmSteam")) == []
    assert code_texts(best(engine, "setValue")) == ["setValue"]


# ---- 其他元件的行為 ----

def test_code_not_learned_as_word():
    from monkime.learning import _SKIP_KINDS

    assert "code" in _SKIP_KINDS


def test_code_spacing_like_english(engine):
    from monkime.spacing import _lang

    assert _lang(best(engine, "origin/main").segments[0]) == "en"
