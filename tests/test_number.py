"""Numbers inside Chinese text (number.py): digits are Bopomofo keys too."""

from __future__ import annotations

import re

import pytest

from monkime import Dictionary, Engine, EnglishLexicon
from monkime.learning import UserModel
from monkime.lm import BigramLM
from monkime.number import toneless
from monkime.reverse import sentence_to_keys
from monkime.session import Session


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine(Dictionary.load(), EnglishLexicon.load(), lm=BigramLM.load())


def keys_of(engine, text: str) -> str:
    """{Chinese} as keys, the rest as it is."""
    return re.sub(r"\{(.+?)\}", lambda m: sentence_to_keys(m[1], engine.dict), text)


def test_toneless():
    assert toneless("2026") is None and toneless("30") is None
    assert toneless("10") == 1 and toneless("100") == 2
    assert toneless("284") == 0 and toneless("504") == 0


@pytest.mark.parametrize("text", [
    "{等我}10{分鐘}", "{大概}5{分鐘}", "{差}2{天}", "2026{年}", "{我}30{歲}", "{總共}100{元}", "15{分}", "8{點}", "{剩下}7{個}", "{他買了}12{本書}",
    "{版本}2", "{總共}42", "{寬度}1920", "{時間是}12:30", "1,000", "2026/12/13", "192.168.0.1", "50%", "{大小}1920x1080", "{約}3-5{天}",
    "{等} 10 {分鐘}", "{總共} 42 {個}", "utf8", "gpt4", "top 10", "port 8080",
])
def test_numbers(engine, text):
    assert engine.convert(keys_of(engine, text), n=1)[0].text == re.sub(r"[{}]", "", text)


@pytest.mark.parametrize("text", [
    "大人", "車站", "帶來光明", "是正經的", "但比較", "戰鬥", "等級", "單位", "搬家", "上班", "八成是", "把他", "百分比", "運動", "必須", "地方", "賺錢", "白天",
])
def test_chinese_made_of_digit_keys_stays(engine, text):
    with_numbers = engine.convert(sentence_to_keys(text, engine.dict), n=1)[0].text
    engine.config.numbers, engine._memo_keys = False, None
    try:
        assert with_numbers == engine.convert(sentence_to_keys(text, engine.dict), n=1)[0].text
    finally:
        engine.config.numbers, engine._memo_keys = True, None


def test_number_is_one_segment_and_nothing_is_offered_for_it(engine):
    user = UserModel()
    s = Session(engine, user)
    for k in keys_of(engine, "{等我}10{分鐘}"):
        s.type(k)
    assert [(g.text, g.kind) for g in s.segments()][-2:] == [("10", "code"), ("分鐘", "zh")]
    assert s.commit() == "等我10分鐘"
    s.type("2026")
    assert s.text == "2026" and s.chinese_hint() is None and s.english_hint() is None and s.spelling_fix() is None
    s.commit()
    assert not user.auto_words and not user.en_words
