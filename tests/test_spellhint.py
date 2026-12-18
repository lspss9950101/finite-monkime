"""Spelling hints in English mode: watches the typed characters, shows corrections, Tab replaces, and learns when not accepted."""

from monkime.pime.keys import VK_BACK, VK_SPACE, VK_TAB

from test_pime import char_ev, engine, ev, press, svc  # noqa: F401


def english(svc):
    svc.english = True
    return svc


def typ(svc, text):
    """English-mode typing: every key is handed to the program; returns the last reply."""
    last = None
    for ch in text:
        eaten, last = press(svc, char_ev(ch))
        assert not eaten, ch
    return last


def test_english_mode_completion(svc):
    svc.s.engine.set_project_words(["set_project_words"])
    try:
        english(svc)
        typ(svc, "set_pro")
        assert svc.spell.shown == "set_project_words　Tab"
        eaten, r = press(svc, ev(VK_TAB))
        assert eaten and r["replaceBeforeCaret"] == {"expect": "set_pro", "text": "set_project_words"}
        assert not svc.s.user.spell_ignored  # a completion not accepted does not count as "do not correct"
        svc.cfg.complete_en = False
        typ(svc, " set_pro")
        assert svc.spell.shown == ""
    finally:
        svc.s.engine.set_project_words([])


def test_completion_and_correction_are_one_model(svc):
    # completion and correction are one model (completion.py): what the word will most likely be
    english(svc)
    if not svc.s.engine.en_words.words:
        return
    typ(svc, "tomor")
    assert svc.spell.shown == "tomorrow　Tab"  # was corrected to tumor: a half-typed word is completed
    typ(svc, " bop")
    assert svc.spell.shown == ""
    svc.s.engine.set_project_words(["bopomofo", "set_project_words"])
    try:
        typ(svc, " bop")
        assert svc.spell.shown == "bopomofo　Tab"
        typ(svc, " set_pro")
        assert svc.spell.shown == "set_project_words　Tab"  # identifiers: project words only
    finally:
        svc.s.engine.set_project_words([])


def test_hint_and_tab_replace(svc):
    english(svc)
    r = typ(svc, "te")
    assert "spellHint" not in r or r["spellHint"] == ""
    r = typ(svc, "h")
    assert r["spellHint"] == "teh → the　Tab"
    eaten, r = press(svc, ev(VK_TAB))
    assert eaten and r["replaceBeforeCaret"] == {"expect": "teh", "text": "the"} and r["spellHint"] == ""
    eaten, _ = press(svc, ev(VK_TAB))  # with no hint, Tab goes to the program
    assert not eaten


def test_hint_follows_typing(svc):
    english(svc)
    assert typ(svc, "teh")["spellHint"]
    r = typ(svc, "r")  # tehr: not confident, hint turned off
    assert r.get("spellHint", "") == "" or "tehr" in r["spellHint"]
    _, r = press(svc, ev(VK_BACK))
    assert r["spellHint"] == "teh → the　Tab"
    press(svc, ev(VK_SPACE, " "))  # typed a space: the word ended, its correction stays (Tab keeps the space)
    assert svc.spell.shown == "teh → the　Tab"
    _, r = press(svc, char_ev("a"))  # typing on: hint turned off
    assert r["spellHint"] == ""


def test_kept_spelling_stops_hinting(svc):
    english(svc)
    for n in range(1, 6):
        typ(svc, "teh ")
        if not typ(svc, "teh").get("spellHint"):
            break
        typ(svc, " ")
    assert n <= 3  # a spelling the user keeps stops being corrected
    learned = svc.s.user.completion
    assert learned.useful["en"].counts[2] >= 1  # shown and not taken


def test_accepted_correction_is_learned(svc):
    english(svc)
    typ(svc, "teh")
    press(svc, ev(VK_TAB))
    assert svc.s.user.completion.counts["en:teh"] == {"the": 1.0}
    assert svc.s.user.completion.useful["en"].counts[0] == 1


def test_case_and_identifiers(svc):
    english(svc)
    assert typ(svc, "Teh")["spellHint"] == "Teh → The　Tab"
    typ(svc, " ")
    svc.s.user.completion.hint_cost = 4.0  # (spelling fixes have no calibration yet: json -> jon is just worth it at 2)
    assert not typ(svc, "json").get("spellHint")


def test_off_in_chinese_mode_and_setting(svc):
    svc.cfg.spell_tab = False
    english(svc)
    assert not typ(svc, "teh").get("spellHint")
    eaten, _ = press(svc, ev(VK_TAB))
    assert not eaten


def test_official_dll_keeps_tab(svc):
    """The official DLL does not replace text: no hint, and it does not swallow Tab (otherwise Tab would do nothing)."""
    svc.custom_dll = False
    english(svc)
    assert not typ(svc, "teh").get("spellHint")
    eaten, _ = press(svc, ev(VK_TAB))
    assert not eaten


def test_dll_kind(tmp_path):
    from monkime.pime.dll import custom_dll

    d = tmp_path / "x64"
    d.mkdir()
    (d / "PIMETextService.dll").write_bytes(b"official")
    assert not custom_dll(tmp_path)
    (d / "PIMETextService.dll.orig").write_bytes(b"official")
    assert not custom_dll(tmp_path)
    (d / "PIMETextService.dll").write_bytes(b"ours")
    assert custom_dll(tmp_path)
    assert not custom_dll(tmp_path / "missing")


def test_tray_menu_opens_settings(svc, monkeypatch):
    opened = []
    svc.open_settings = opened.append
    r = svc.handle({"method": "onMenu", "id": "windows-mode-icon"})
    items = {i.get("text"): i.get("id") for i in r["return"]}
    assert "設定… (&S)" in items
    svc.handle({"method": "onCommand", "id": items["設定… (&S)"], "type": 0})
    svc.handle({"method": "onCommand", "id": items["新手教學 (&T)"], "type": 0})
    assert opened == ["", "tutorial"]


def compose(svc, text):
    last = None
    for ch in text:
        eaten, last = press(svc, char_ev(ch))
        assert eaten, ch
    return last


def test_compose_mode_hint_and_tab(svc):
    """While composing in Chinese mode: if the current segment is a misspelled English word, hint it, and Tab accepts; with no hint, Tab works as before (switches back to the key that was pressed)."""
    r = compose(svc, "teh")
    assert r["spellHint"] == "teh → the　Tab"
    eaten, r = press(svc, ev(VK_TAB))
    assert eaten and r["compositionString"] == "the" and r["spellHint"] == ""
    _, r = press(svc, ev(0x0D))  # Enter
    assert r["commitString"] == "the"


def test_compose_mode_hint_in_code_segment(svc):
    r = compose(svc, "DESGIN.md")
    assert r["spellHint"] == "DESGIN.md → DESIGN.md　Tab"
    _, r = press(svc, ev(VK_TAB))
    assert r["compositionString"] == "DESIGN.md"


def test_compose_mode_hint_learns_ignore(svc):
    for n in range(1, 6):  # kept as typed a few times: no hint afterward (learned in completion.py, undone with the commit)
        if not compose(svc, "teh").get("spellHint"):
            break
        _, r = press(svc, ev(0x0D))
        assert r["commitString"] == "teh" and r["spellHint"] == ""
    assert 1 < n <= 3  # a few times (a word only typed, never declined, takes longer)
    assert svc.s.user.completion.counts["en:teh"][""] > 0


def test_compose_mode_completion_and_undo(svc):
    if not svc.s.engine.en_words.words:
        return
    compose(svc, "tomor")
    assert svc.spell.shown == "tomorrow　Tab"
    eaten, r = press(svc, ev(VK_TAB))
    assert eaten and r["compositionString"] == "tomorrow"
    press(svc, ev(0x0D))
    model = svc.s.user.completion
    assert model.counts["en:tomor"] == {"tomorrow": 1.0} and model.useful["en"].counts[0] == 1
    assert svc.s.user.undo_last_commit()
    assert "en:tomor" not in model.counts


def test_compose_mode_hint_off_with_official_dll(svc):
    svc.custom_dll = False
    r = compose(svc, "teh")
    assert r.get("spellHint", "") == ""


def test_installed_fonts():
    import sys

    from monkime.pime.fonts import installed_fonts

    fonts = installed_fonts()
    if sys.platform != "win32":
        assert fonts == []
        return
    names = [f["name"] for f in fonts]
    assert len(names) == len(set(names)) and not any(n.startswith("@") for n in names)
    assert "Terminal" not in names  # bitmap fonts are not listed
    cjk = [f["cjk"] for f in fonts]
    assert cjk == sorted(cjk, reverse=True)  # Chinese first


def test_finished_word_is_corrected_not_completed(svc):
    """While typing, tomor is the start of tomorrow; after a space it is a finished word: the correction is tumor, and Tab keeps the space."""
    english(svc)
    if not svc.s.engine.en_words.words:
        return
    typ(svc, "tomor")
    assert svc.spell.shown == "tomorrow　Tab"
    typ(svc, " ")
    assert svc.spell.shown == "tomor → tumor　Tab"
    eaten, r = press(svc, ev(VK_TAB))
    assert eaten and r["replaceBeforeCaret"] == {"expect": "tomor ", "text": "tumor "}
    assert svc.s.user.completion.counts["en:tomor"].get("tumor") == 1.0
    typ(svc, "teh,")
    assert svc.spell.shown == "teh, → the,　Tab"
    typ(svc, "x")  # typing on: the word stays as typed, the hint goes
    assert svc.spell.shown == ""
    assert svc.s.user.completion.counts["en:teh"][""] > 1  # kept as typed and declined


def test_habitual_misspelling_is_learned(svc):
    """tumor typed as tomor again and again: the hint becomes tumor, also halfway (tomo)."""
    if not svc.s.engine.en_words.words:
        return
    for _ in range(2):  # picked from the candidate list while composing
        compose(svc, "tomor")
        svc.s.open_candidates()
        svc.s.select(next(i for i, c in enumerate(svc.s.candidates) if c.text == "tumor"))
        _, r = press(svc, ev(0x0D))
        assert r["commitString"] == "tumor"
        assert not press(svc, ev(0x0D))[0]  # sent: the next word is not a continuation
    assert svc.s.user.completion.counts["en:tomo"]["tumor"] == 2.0
    english(svc)
    for _ in range(2):  # English mode: the correction after the space, taken with Tab
        typ(svc, "tomor ")
        assert svc.spell.shown == "tomor → tumor　Tab"
        press(svc, ev(VK_TAB))
    typ(svc, "tomo")
    assert svc.spell.shown == "tomo → tumor　Tab"


def test_spelling_pick_keeps_the_english_segment(svc):
    """Picking tumor for tomor while composing is a spelling correction: tomor must stay one English segment (it became tomo 之)."""
    for _ in range(4):
        compose(svc, "tomor")
        assert [(s.kind, s.text) for s in svc.s.segments()] == [("en", "tomor")]
        svc.s.open_candidates()
        svc.s.select(next(i for i, c in enumerate(svc.s.candidates) if c.text == "tumor"))
        press(svc, ev(0x0D))


def test_ghost_completion_in_composition(svc):
    """A DLL that draws the ghost (init features): the completion is appended faint to the composition, not shown in the small window,
    and only what was typed is committed; Tab still takes it. A correction keeps the small window."""
    if not svc.s.engine.en_words.words:
        return
    svc.ghost = True
    r = compose(svc, "tomor")
    assert r["compositionString"] == "tomorrow" and r["compositionGhost"] == 5 and r["compositionCursor"] == 5
    assert svc.spell.shown == ""
    eaten, r = press(svc, ev(VK_TAB))
    assert eaten and r["compositionString"] == "tomorrow" and "compositionGhost" not in r
    press(svc, ev(0x0D))
    press(svc, ev(0x0D))  # to the program: the next word is not a continuation
    r = compose(svc, "tomor")
    assert r["compositionGhost"] == 5
    _, r = press(svc, ev(0x0D))
    assert r["commitString"] == "tomor"  # only what was typed (a hint left alone: it may not come back)
    press(svc, ev(0x0D))
    r = compose(svc, "teh")
    assert r["spellHint"] == "teh → the　Tab" and "compositionGhost" not in r


def test_ghost_completion_needs_the_caret_at_the_end(svc):
    if not svc.s.engine.en_words.words:
        return
    svc.ghost = True
    compose(svc, "tomor")
    _, r = press(svc, ev(0x25))  # Left
    assert "compositionGhost" not in r and r["compositionString"] == "tomor"


def test_ghost_completion_in_english_mode(svc):
    """English mode: ghostHint carries the rest of the word, spellHint the small window's text (used by the DLL in terminals)."""
    if not svc.s.engine.en_words.words:
        return
    svc.ghost = True
    english(svc)
    r = typ(svc, "tomor")
    assert r["ghostHint"] == "row" and r["spellHint"] == "tomorrow　Tab"
    eaten, r = press(svc, ev(VK_TAB))
    assert eaten and r["replaceBeforeCaret"] == {"expect": "tomor", "text": "tomorrow"} and r["ghostHint"] == ""
    r = typ(svc, " teh")
    assert r["spellHint"] == "teh → the　Tab" and r.get("ghostHint", "") == ""
    r = typ(svc, " tomor ")
    assert r["ghostHint"] == "" and r["spellHint"] == "tomor → tumor　Tab"  # a finished word: a correction, not a completion


def test_ghost_feature_from_init(engine, tmp_path):
    """Only a DLL that says so in init gets the ghost; the official DLL (and older builds) keep the small window."""
    import json

    from monkime.learning import UserModel
    from monkime.pime.server import Server, Shared

    server = Server(Shared(engine, UserModel(), None))
    server.handle_line("old|" + json.dumps({"method": "init", "id": "x"}))
    server.handle_line("new|" + json.dumps({"method": "init", "id": "x", "features": ["ghost"]}))
    assert not server.clients["old"].ghost and server.clients["new"].ghost


def test_ghost_note_is_logged(engine, caplog):
    import json
    import logging

    from monkime.learning import UserModel
    from monkime.pime.server import Server, Shared

    server = Server(Shared(engine, UserModel(), None))
    server.handle_line("c|" + json.dumps({"method": "init", "id": "x", "features": ["ghost"]}))
    with caplog.at_level(logging.INFO):
        out = server.handle_line("c|" + json.dumps({"method": "filterKeyDown", "seqNum": 1, "ghostNote": "en: shown len=3 code=0", **char_ev("a")}))
    assert "en: shown len=3 code=0" in caplog.text and json.loads(out.split("|", 2)[2])["success"]


def _type_chinese(svc, text):
    from monkime.reverse import sentence_to_keys

    r = None
    for ch in sentence_to_keys(text, svc.s.engine.dict):
        eaten, r = press(svc, char_ev(ch))
        assert eaten
    return r


def test_chinese_completion_by_reading(svc):
    """Chinese completion goes by the syllables typed, not by how they were converted: 迫不及 shown as 破不及 still completes to
    迫不及待. Tab would change what is shown, so it is the small window; Tab fixes the whole word, and it is learned."""
    svc.ghost = True
    _type_chinese(svc, "迫不及")
    start, shown, word = svc._zh_hint[:3]
    assert word == "迫不及待" and start == 0
    if shown == word[: len(shown)]:
        assert svc._reply.get("compositionGhost") == len(shown)
    else:
        assert svc.spell.shown == f"{shown} → 迫不及待　Tab"  # faint text only adds: changing 破 is the small window's job
    _, r = press(svc, ev(VK_TAB))
    assert r["compositionString"] == "迫不及待"
    _, r = press(svc, ev(0x0D))
    assert r["commitString"] == "迫不及待"
    model = svc.s.user.completion
    assert model.counts["zh:ㄆㄛ ㄅㄨ ㄐㄧ "] == {"ㄆㄛ ㄅㄨ ㄐㄧ ㄉㄞ ": 1.0} and model.useful["zh"].counts[0] == 1
    assert svc.s.user.undo_last_commit() and "zh:ㄆㄛ ㄅㄨ ㄐㄧ " not in model.counts


def test_chinese_completion_after_other_words(svc):
    _type_chinese(svc, "我覺得迫不及")
    assert svc._zh_hint is not None and svc._zh_hint[2] == "迫不及待"
    press(svc, ev(VK_TAB))
    _, r = press(svc, ev(0x0D))
    assert r["commitString"] == "我覺得迫不及待"


def test_chinese_hints_left_alone_are_learned_at_the_commit(svc):
    """Every Chinese completion shown while composing and not taken is learned at the commit (completion.learn_chinese),
    not only the one still shown."""
    _type_chinese(svc, "迫不及")
    assert svc._zh_hint is not None
    key = (svc._zh_hint[0], svc._zh_hint[3])
    _type_chinese(svc, "格")
    assert key in svc._zh_shown
    press(svc, ev(0x0D))
    assert svc._zh_shown == {} and svc.s.user.completion.useful["zh"].counts[2] >= 1
