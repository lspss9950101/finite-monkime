"""Rust version of the hot path (monkime_core) must give exactly the same results as the Python version: segmentation, cost and order."""

import pytest

from monkime import Dictionary, Engine
from monkime.learning import UserModel
from monkime.reverse import sentence_to_keys

pytest.importorskip("monkime_core")

SENTENCES = [
    "今天天氣很好我們去公園散步",
    "這個問題的答案其實很簡單",
    "他說的得到底是哪一個",
    "我想要用YouTube看影片",
    "請把src/monkime/engine.py打開",
]


@pytest.fixture(scope="module")
def engines():
    d = Dictionary.load()
    fast = Engine(d)
    slow = Engine(d)
    slow.core = None
    assert fast.core is not None
    return fast, slow


def _keys():
    d = Dictionary.load()
    out = []
    for s in SENTENCES:
        k = sentence_to_keys(s, d)
        out += [k, sentence_to_keys(s, d, with_tones=False)]
    # typo, wrong tone, space
    out += ["ji3cp4u.4 ", "su3cl3 ", "5j4su6 ", "ru04wu0 "]
    return out


def _flat(rows):
    return [[(s.start, s.end, s.text, s.reading, s.cost, s.typo, s.typo_cost) for s in r] for r in rows]


@pytest.mark.parametrize("cap", [-1, None, 2])
def test_word_edges_same(engines, cap):
    fast, slow = engines
    for keys in _keys():
        assert _flat(fast.word_edges(keys, cap=cap)) == _flat(slow.word_edges(keys, cap=cap)), keys


def test_word_edges_same_with_user_words(engines):
    fast, slow = engines
    u = UserModel()
    u.add_word("天器", ("ㄊㄧㄢ", "ㄑㄧˋ"))
    u.add_word("猴子輸入", ("ㄏㄡˊ", "ㄗ˙", "ㄕㄨ", "ㄖㄨˋ"))
    for keys in _keys() + ["c.6y7gj bj4", "c.6ygjbj"]:
        assert _flat(fast.word_edges(keys, extra=u)) == _flat(slow.word_edges(keys, extra=u)), keys
        for start in range(len(keys)):
            a = fast._words_from(keys, fast.syllable_edges(keys), start, None, u)
            b = slow._words_from(keys, slow.syllable_edges(keys), start, None, u)
            assert _flat([a]) == _flat([b]), (keys, start)


def test_convert_same(engines):
    fast, slow = engines
    for keys in _keys():
        a = [(c.text, c.cost) for c in fast.convert(keys, n=8)]
        b = [(c.text, c.cost) for c in slow.convert(keys, n=8)]
        assert a == b, keys


@pytest.fixture(scope="module")
def lms():
    from monkime.lm import DEFAULT_BIGRAM, BigramLM

    if not DEFAULT_BIGRAM.exists():
        pytest.skip("沒有 bigram.tsv")
    fast, slow = BigramLM.load(), BigramLM.load(pure=True)
    assert fast.core is not None and slow.core is None
    return fast, slow


def test_bigram_same(lms):
    fast, slow = lms
    words = ["今天", "天氣", "很", "好", "我們", "去", "公園", "的", "得", "在", "再", "下班", "嗎", "abc", "，", None]
    for p in words:
        for w in words[:-1]:
            assert fast.log_ratio(p, w) == slow.log_ratio(p, w), (p, w)
        assert fast.predict(p) == slow.predict(p), p


def test_convert_same_with_lm_and_user(engines, lms):
    fast, slow = engines
    u = UserModel()
    u.add_word("天器", ("ㄊㄧㄢ", "ㄑㄧˋ"))
    try:
        fast.lm, slow.lm = lms
        for keys in _keys():
            for prev in (None, "今天", "，"):
                a = [(c.text, c.cost, [s.text for s in c.segments]) for c in fast.convert(keys, n=8, scorer=u, prev=prev)]
                b = [(c.text, c.cost, [s.text for s in c.segments]) for c in slow.convert(keys, n=8, scorer=u, prev=prev)]
                assert a == b, (keys, prev)
    finally:
        fast.lm = slow.lm = None
