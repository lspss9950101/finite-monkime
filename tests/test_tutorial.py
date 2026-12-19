"""The tutorial: every lesson's keys, typed into the real input method, give its target; nothing typed there is learned."""

import json
import re

import pytest

from monkime.learning import UserModel
from monkime.pime import settings_ui
from monkime.pime.keys import VK_BACK, VK_DOWN, VK_LEFT, VK_MENU, VK_RETURN, VK_SHIFT, VK_SPACE, VK_TAB
from monkime.pime.service import MonkimeService
from monkime.session import Session
from test_pime import engine, ev, press, type_keys  # noqa: F401

JS = (settings_ui.UI_DIR / "settings.js").read_text(encoding="utf-8")
LESSONS = json.loads(re.search(r"/\*lessons\*/(.*?)/\*end\*/", JS, re.S)[1])
NAMED = {"Enter": VK_RETURN, "Backspace": VK_BACK, "←": VK_LEFT, "↓": VK_DOWN, "Tab": VK_TAB, " ": VK_SPACE}
OEM = {";": 0xBA, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF}


def play(svc, lesson) -> list[str]:
    """What is in the practice box after every commit."""
    doc, seen, alt = "", [], False
    for k in lesson["seq"]:
        if k == "Shift":
            press(svc, ev(VK_SHIFT, down=(VK_SHIFT,)))
            press(svc, ev(VK_SHIFT), up=True)
            continue
        if k in ("按住 Alt", "放開 Alt"):
            alt = k == "按住 Alt"
            press(svc, ev(VK_MENU, down=(VK_MENU,) if alt else ()), up=not alt)
            continue
        if k == "Shift＋←":
            press(svc, ev(VK_LEFT, down=(VK_SHIFT,)))
            continue
        if k == "選字鍵":
            texts = [c.text for c in svc.s.candidates[:9]]
            assert lesson["pick"] in texts, texts  # on the first page
            k = str(texts.index(lesson["pick"]) + 1)
        char = k if len(k) == 1 and k not in "←↓" else ""
        eaten, reply = press(svc, ev(NAMED.get(k) or OEM.get(k) or ord(k.upper()), "" if alt else char, down=(VK_MENU,) if alt else ()))
        if eaten:
            doc += reply.get("commitString") or ""
        elif k == "Backspace":
            doc = doc[:-1]
        else:
            doc += char
        if reply.get("commitString"):
            seen.append(doc)
    return [*seen, doc]


def service(engine, user, practicing=True):  # noqa: F811
    svc = MonkimeService(Session(engine, user), app_lookup=lambda: "pythonw.exe")
    svc.practicing = lambda: practicing
    return svc


@pytest.mark.parametrize("lesson", LESSONS, ids=lambda x: x["id"])
def test_lesson_reaches_its_target(engine, lesson):  # noqa: F811
    u = UserModel()
    before = json.dumps(u.to_json(), sort_keys=True)
    svc = service(engine, u)
    words = []
    svc.on_words = words.append
    for _ in range(2):  # played again: the same, because nothing was learned
        seen = play(svc, lesson)
        if "again" in lesson:
            assert seen[0] != seen[-1] and {seen[0], seen[-1]} <= set(lesson["again"])
        else:
            assert seen[-1].replace(" ", "") == lesson["target"]
        svc.s.recent.lost()
        svc.s.left_position()
        svc._forget_typed()
        svc.spell.reset()
        svc.s.prev_context, svc.s.context_text = None, ""
    assert json.dumps(u.to_json(), sort_keys=True) == before and not words


def test_outside_the_tutorial_is_learned(engine):  # noqa: F811
    u = UserModel()
    play(service(engine, u, practicing=False), LESSONS[0])
    assert u.uni.data


def test_lessons_are_complete():
    assert [x["id"] for x in LESSONS] == ["first", "mixed", "tone", "pick", "fix", "range", "after", "complete", "raw", "symbol", "phrase", "shift"]
    for x in LESSONS:
        assert {"id", "glyph", "name", "text", "tip", "seq", "target", "goal"} <= set(x) and ("pick" in x) == ("選字鍵" in x["seq"])
    assert not re.search(r"startedAt|stars|顆星", JS)


def test_practice_is_only_for_the_window_in_front(engine, monkeypatch):  # noqa: F811
    from monkime.pime import winctx
    from monkime.pime.api import Api
    from monkime.pime.server import Server, Shared

    server = Server(Shared(engine, UserModel(), None))
    api = Api(server, None)  # type: ignore[arg-type]
    svc = server._new_service()
    front = [11]
    monkeypatch.setattr(winctx, "foreground_pid", lambda: front[0])
    assert not svc.practicing()
    api.practice(11, True)
    assert svc.practicing()
    front[0] = 12
    assert not svc.practicing()
    front[0] = 11
    api.practice(12, False)  # another window
    assert svc.practicing()
    api.practice(11, False)
    assert not svc.practicing()


def test_the_phrase_lesson_works_after_the_example_was_deleted(engine):  # noqa: F811
    lesson = next(x for x in LESSONS if x["id"] == "phrase")
    svc = service(engine, UserModel())
    svc.cfg.phrases = []
    assert play(svc, lesson)[-1] == lesson["target"]
    svc = service(engine, UserModel(), practicing=False)  # but not outside the tutorial
    svc.cfg.phrases = []
    for k in "monkime":
        press(svc, ev(ord(k.upper()), k))
    assert svc._phrase is None
