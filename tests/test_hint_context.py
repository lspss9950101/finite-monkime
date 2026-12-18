"""Completion and correction of a word that began in text already sent: 交通 sent, then 大 → 大學; tomor sent, then row."""

from __future__ import annotations

import sys

import pytest

sys.path.insert(0, __file__.rsplit("tests", 1)[0] + "tests")
from test_pime import char_ev, engine, ev, press, type_keys  # noqa: E402,F401

from monkime.learning import UserModel  # noqa: E402
from monkime.pime.keys import VK_LEFT, VK_RETURN, VK_SHIFT, VK_TAB  # noqa: E402
from monkime.pime.service import MonkimeService  # noqa: E402
from monkime.reverse import sentence_to_keys  # noqa: E402
from monkime.session import Session  # noqa: E402


@pytest.fixture
def svc(engine):  # noqa: F811
    if not engine.en_words.words or engine.zh_words.p("ㄆㄛ ㄅㄨ ㄐㄧ ㄉㄞ ") <= 0:
        pytest.skip("no word lists")
    return MonkimeService(Session(engine, UserModel()), app_lookup=lambda: "t.exe")


def zh(svc, text):
    return type_keys(svc, sentence_to_keys(text, svc.s.engine.dict))


def send(svc):
    return press(svc, ev(VK_RETURN))[1]["commitString"]


def test_chinese_word_goes_on_after_a_commit(svc):
    zh(svc, "迫不")
    sent = send(svc)
    zh(svc, "及")
    h = svc.s.chinese_hint()
    assert sent == "迫不" and h[0] == 0 and h[2] == "及待" and h[6] == 2
    _, r = press(svc, ev(VK_TAB))
    assert r["compositionString"] == "及待"
    words = set(svc.s.user.words)
    assert send(svc) == "及待"
    assert set(svc.s.user.words) == words  # 及待 is not a word: not learned as one


def test_characters_already_there_decide(svc):
    svc.s.context_text, svc.s.adjacent = "破布", True  # the same sounds, other characters: 迫不及待 cannot be meant
    zh(svc, "及")
    assert svc.s.chinese_hint() is None


def test_not_when_the_caret_moved(svc):
    zh(svc, "迫不")
    send(svc)
    press(svc, ev(VK_LEFT))
    zh(svc, "及")
    assert svc.s.chinese_hint() is None


def test_no_word_starts_inside_the_one_going_on(svc, monkeypatch):
    """交通 sent, 大學 typed: the word is 交通大學; what 大學 alone would be completed to is not offered."""
    for _ in range(6):
        svc.s.user.completion.observe_run(svc.s.engine.zh_words, "ㄉㄚ ㄒㄩㄝ ㄕㄥ ", True)
    zh(svc, "大學")
    assert svc.s.chinese_hint()[2] == "大學生"
    svc.s.reset()
    svc.s.context_text, svc.s.adjacent = "國立交通", True
    zh(svc, "大學")
    assert svc.s.chinese_hint() is None


def test_hint_left_alone_is_learned(svc):
    """The hint of a word that began in the document counts as wrong when something else is typed, and stops coming back."""
    for n in range(8):
        svc.s.context_text, svc.s.adjacent = "迫不", True
        zh(svc, "及")
        if svc.s.chinese_hint() is None:
            break
        zh(svc, "時")
        send(svc)
    assert 0 < n < 8 and svc.s.user.completion.useful["zh"].counts[2] > 0


def test_english_word_goes_on_after_a_commit(svc):
    type_keys(svc, "environ")
    assert send(svc) == "environ"
    r = type_keys(svc, "me")
    assert r["spellHint"] == "ment　Tab"
    press(svc, ev(VK_TAB))
    words = []
    svc.on_words = words.extend
    assert send(svc) == "ment" and words == ["environment"]  # one word, not ment
    assert "en:men" not in svc.s.user.completion.counts and "environment" in str(svc.s.user.completion.counts["en:environm"])


def test_the_end_of_an_english_word_is_not_corrected_alone(svc):
    type_keys(svc, "mming")
    assert "ming" in svc.spell.shown
    svc.s.reset()
    svc.s.context_text, svc.s.adjacent = "progra", True
    r = type_keys(svc, "mming")
    assert svc.s.text == "mming" and svc.spell.shown == "" and not r.get("spellHint")


def test_english_mode_goes_on_after_composing(svc):
    type_keys(svc, "tomor")
    press(svc, ev(VK_SHIFT, down=(VK_SHIFT,)))
    press(svc, ev(VK_SHIFT), up=True)  # sends it, English mode
    learned = []
    svc.on_english_word = learned.append
    assert not press(svc, char_ev("r"))[0]
    assert svc.spell.shown == "tomorrow　Tab"
    _, r = press(svc, ev(VK_TAB))
    assert r["replaceBeforeCaret"] == {"expect": "tomorr", "text": "tomorrow"}
