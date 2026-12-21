"""Completion and correction of a word that began in text already sent: 交通 sent, then 大 → 大學; tomor sent, then row."""

from __future__ import annotations

import sys

import pytest

sys.path.insert(0, __file__.rsplit("tests", 1)[0] + "tests")
from test_pime import char_ev, engine, ev, press, type_keys  # noqa: E402,F401

from monkime.learning import UserModel  # noqa: E402
from monkime.pime.keys import VK_BACK, VK_LEFT, VK_RETURN, VK_RIGHT, VK_SHIFT, VK_TAB  # noqa: E402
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


# ---- English mode: the word goes on from whatever is before the caret ----

def tap_shift(svc):
    press(svc, ev(VK_SHIFT, down=(VK_SHIFT,)))
    press(svc, ev(VK_SHIFT), up=True)


def en(svc, text, **extra):
    """English-mode keys; extra: what the DLL says with each (textBefore of the first key grows with what is typed)."""
    before = extra.pop("before", None)
    for ch in text:
        msg = {"method": "filterKeyDown", **char_ev(ch), **extra}
        if before is not None:
            msg["textBefore"], before = before, before + ch
        assert not svc.handle(msg)["return"], ch
        extra = {}


def key(svc, vk):
    return press(svc, ev(vk))


def test_back_over_the_space(svc):
    svc.english = True
    en(svc, "environ ")
    key(svc, VK_BACK)
    en(svc, "me")
    assert svc.spell.shown == "environment　Tab"
    _, r = key(svc, VK_TAB)
    assert r["replaceBeforeCaret"] == {"expect": "environme", "text": "environment"}
    en(svc, "s")  # typed on after Tab: environments, not s
    assert svc.spell.word == "environments"
    en(svc, " progra.")
    key(svc, VK_BACK)
    en(svc, "mming")
    assert svc.spell.shown == ""  # (was: mming → ming)


def test_deleting_back_into_an_earlier_word(svc):
    svc.english = True
    en(svc, "environ x")
    key(svc, VK_BACK)
    key(svc, VK_BACK)
    en(svc, "me")
    assert svc.spell.word == "environme"


def test_switching_modes_keeps_the_word(svc):
    svc.english = True
    en(svc, "environ")
    tap_shift(svc)
    tap_shift(svc)
    en(svc, "me")
    assert svc.spell.shown == "environment　Tab"


def test_english_mode_then_chinese_mode(svc):
    svc.english = True
    en(svc, "environ")
    tap_shift(svc)
    type_keys(svc, "me")
    assert svc.spell.shown == "ment　Tab"


def test_no_hint_when_the_start_of_the_word_is_unknown(svc):
    learned = []
    svc.on_english_word = learned.append
    svc.english = True
    en(svc, "progra")
    key(svc, VK_LEFT)
    key(svc, VK_RIGHT)
    en(svc, "mming")
    assert svc.spell.unsure and svc.spell.shown == ""
    en(svc, " environ")  # the next word is whole again
    assert svc.spell.shown == "environment　Tab"
    en(svc, "m", caretMoved=True)  # a terminal, after a pause
    assert svc.spell.unsure and svc.spell.shown == ""
    en(svc, " ")
    assert "mming" not in learned and "en:mming" not in svc.s.user.completion.counts


def test_the_program_tells_what_is_before_the_caret(svc):
    """The DLL sends the text before the caret with every character: right after a click at the end of a word too."""
    svc.english = True
    en(svc, "hello")
    en(svc, "me", before="see the environ")  # clicked elsewhere
    assert svc.spell.word == "environme" and svc.spell.shown == "environment　Tab"
    en(svc, "x", before="see the environm")  # one letter behind: not a move
    assert svc.spell.word == "environmex"
    key(svc, VK_LEFT)
    en(svc, "tomor", before="and ")
    assert svc.spell.shown == "tomorrow　Tab"


def test_a_new_place_is_not_joined_to_the_old_one(svc):
    type_keys(svc, "environ")
    send(svc)
    press(svc, ev(VK_RETURN))  # sent
    type_keys(svc, "Hm")
    send(svc)
    assert svc.s.letters_before() == "Hm"


def test_a_program_behind_and_an_emptied_field(svc):
    svc.english = True
    for i, ch in enumerate("see environ"):
        en(svc, ch, before="see environ"[: max(0, i - 3)])  # three letters behind
    assert svc.spell.word == "environ"
    key(svc, VK_BACK)
    en(svc, "n", before="see environ")  # the Backspace not shown yet
    assert svc.spell.word == "environ"
    en(svc, "tomor", before="")  # sent with a button: empty
    assert svc.spell.word == "tomor"


# ---- an unfinished word is not learned ----

def test_a_word_typed_on_is_learned_whole(svc):
    c = svc.s.user.completion
    type_keys(svc, "environ")
    send(svc)
    type_keys(svc, "ment")
    send(svc)
    assert "environ" not in c.once and c.counts["en:envi"] == {"environment": 1.0}
    assert c.counts["en:environ"] == {"environment": 1.0}
    svc.english = True
    en(svc, " environ ")
    assert "environ" in c.once
    key(svc, VK_BACK)
    en(svc, "ment ")
    assert "environ" not in c.once and c.counts["en:environ"] == {"environment": 2.0}


def test_an_unlisted_word_counts_from_the_second_time(svc):
    c = svc.s.user.completion
    svc.english = True
    en(svc, "environ environ")
    assert svc.spell.shown == "environment　Tab"  # once: not a word yet
    assert type(c).from_dump(c.dump()).once == {"environ": None}
    en(svc, " ")
    assert c.counts["en:envi"] == {"environ": 1.0} and not c.once
    en(svc, "hello zorbex ")  # in the list, or nothing in it starts so: at once
    assert c.counts["en:hel"] == {"hello": 1.0} and c.counts["en:zor"] == {"zorbex": 1.0}


# ---- what was typed too much and deleted leaves the hint as it was ----

def comp(svc, keys):
    """Types keys in Chinese mode; the last reply's composition and where its ghost starts."""
    return [(r.get("compositionString"), r.get("compositionGhost")) for r in [type_keys(svc, keys)]][0]


@pytest.mark.parametrize("extra", ["x", "xy", "r", " ", ",", ".", " k", "3", "-"])
def test_deleting_brings_the_hint_back_in_english_mode(svc, extra):
    svc.ghost = svc.english = True
    en(svc, "envi")
    assert (svc.spell.shown, svc._ghost_en) == ("environment　Tab", "ronment")
    en(svc, extra)
    for _ in extra:
        _, r = key(svc, VK_BACK)
    assert r["ghostHint"] == "ronment" and r["spellHint"] == svc.spell.shown == "environment　Tab"
    assert not svc.s.user.completion.counts and not svc.s.user.completion.once  # not a word: nothing learned
    _, r = key(svc, VK_TAB)
    assert r["replaceBeforeCaret"] == {"expect": "envi", "text": "environment"}


@pytest.mark.parametrize("typed, extra", [("envi", c) for c in ("x", "xy", " ", "3", "4k", "6", ",")] + [("2u04s", "3"), ("2u04s", "j")])
def test_deleting_brings_the_hint_back_in_chinese_mode(svc, typed, extra):
    svc.ghost = True
    before = comp(svc, typed)
    assert before[1] is not None
    type_keys(svc, extra)
    for _ in extra:
        _, r = key(svc, VK_BACK)
    assert (r["compositionString"], r.get("compositionGhost")) == before and svc.s.keys == typed


def test_a_whole_syllable_is_still_deleted_at_once(svc):
    for keys in ("su3", "ji3", "bup4"):  # bup: ㄖㄧㄣ, not English
        type_keys(svc, "2u04" + keys)
        key(svc, VK_BACK)
        assert svc.s.keys == "2u04", keys
        svc.s.reset()


def test_shift_alone_does_not_lose_the_faint_text(svc):
    """The DLL clears it at every key, Shift too."""
    svc.ghost = svc.english = True
    en(svc, "envi")
    press(svc, ev(VK_SHIFT, down=(VK_SHIFT,)))
    svc._shift_tap = False  # (held with the mouse, or too long for a tap)
    _, r = press(svc, ev(VK_SHIFT), up=True)
    assert r["ghostHint"] == "ronment"


@pytest.mark.parametrize("newline", ["\r", "\n", "\r\n"])
def test_a_word_does_not_go_on_over_a_new_line(svc, newline):
    svc.english = True
    en(svc, "dire", before="")
    assert svc.spell.shown == "direct　Tab"
    key(svc, VK_RETURN)
    assert svc.spell.shown == ""
    learned = []
    svc.on_english_word = learned.append
    en(svc, "d", before="dire" + newline)
    assert svc.spell.word == "d" and svc.spell.shown == ""  # (was: dired → direct)
    en(svc, "ocument ", before="dire" + newline + "d")
    assert learned == ["document"]


@pytest.mark.parametrize("newline", ["\r", "\n"])
def test_back_over_a_new_line(svc, newline):
    svc.english = svc.ghost = True
    en(svc, "dire", before="")
    key(svc, VK_RETURN)
    r = svc.handle({"method": "filterKeyDown", **ev(VK_BACK), "textBefore": "dire" + newline})
    assert svc.spell.word == "dire" and r["ghostHint"] == "ct"  # (was: ect)


@pytest.mark.parametrize("newline", ["\r", "\n", "\r\n"])
def test_chinese_mode_does_not_go_on_over_a_new_line(svc, newline):
    def first_key(ch, before):
        e = char_ev(ch)
        assert svc.handle({"method": "filterKeyDown", **e, "textBefore": before})["return"]
        svc.handle({"method": "onKeyDown", **e, "textBefore": before, "textAfter": ""})

    first_key("a", "dire" + newline)
    assert svc.s.letters_before() == "" and svc.spell.shown == ""  # (was: direa → direct)
    svc.handle({"method": "onCompositionTerminated"})
    first_key("2", "迫不" + newline)
    assert svc.s.zh_before() == []
