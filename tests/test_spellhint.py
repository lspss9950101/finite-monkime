"""英數模式的拼字提示：旁觀打的字、顯示修正、Tab 替換、不接受就學起來。"""

from monkime.pime.keys import VK_BACK, VK_SPACE, VK_TAB

from test_pime import char_ev, engine, ev, press, svc  # noqa: F401


def english(svc):
    svc.english = True
    return svc


def typ(svc, text):
    """英數模式打字：每個鍵都交給程式；回傳最後一次的回覆。"""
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
        assert not svc.s.user.spell_ignored  # 補完沒接受不算「不要修正」
        svc.cfg.complete_en = False
        typ(svc, " set_pro")
        assert svc.spell.shown == ""
    finally:
        svc.s.engine.set_project_words([])


def test_completion_and_spelling_nearest_wins(svc):
    # 補完和拼字修正比距離：compos → compose 差 1、composing 差 3 → 修正；composit 只剩 composition
    svc.s.engine.set_project_words(["composing", "composition"])
    try:
        english(svc)
        typ(svc, "compos")
        assert svc.spell.shown.startswith("compos → ")  # 拼字修正（comes／compose）比 composing 近
        typ(svc, "it")
        assert svc.spell.shown == "composit → composite　Tab"  # composite 差 1、composition 差 3
        typ(svc, " bop")
        assert svc.spell.shown == ""  # 不是記過的詞的開頭、也沒有修正
        svc.s.engine.set_project_words(["bopomofo"])
        typ(svc, " bop")
        assert svc.spell.shown == "bopomofo　Tab"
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
    eaten, _ = press(svc, ev(VK_TAB))  # 沒有提示時 Tab 交給程式
    assert not eaten


def test_hint_follows_typing(svc):
    english(svc)
    assert typ(svc, "teh")["spellHint"]
    r = typ(svc, "r")  # tehr：沒把握，提示關掉
    assert r.get("spellHint", "") == "" or "tehr" in r["spellHint"]
    _, r = press(svc, ev(VK_BACK))
    assert r["spellHint"] == "teh → the　Tab"
    _, r = press(svc, ev(VK_SPACE, " "))  # 打空白：字結束，提示關掉
    assert r["spellHint"] == ""


def test_ignored_twice_stops_hinting(svc):
    english(svc)
    for _ in range(2):
        typ(svc, "teh ")
    assert svc.s.user.spell_ignored["teh"] == 2
    r = typ(svc, "teh")
    assert not r.get("spellHint")


def test_case_and_identifiers(svc):
    english(svc)
    assert typ(svc, "Teh")["spellHint"] == "Teh → The　Tab"
    typ(svc, " ")
    assert not typ(svc, "json").get("spellHint")


def test_off_in_chinese_mode_and_setting(svc):
    svc.cfg.spell_tab = False
    english(svc)
    assert not typ(svc, "teh").get("spellHint")
    eaten, _ = press(svc, ev(VK_TAB))
    assert not eaten


def test_official_dll_keeps_tab(svc):
    """官方 DLL 不會替換文字：不提示，也不吃掉 Tab（不然 Tab 就什麼都不做）。"""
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
    monkeypatch.setattr(type(svc), "open_settings", staticmethod(lambda page="": opened.append(page)))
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
    """中文模式組字中：目前分段是打錯的英文就提示，Tab 採用；沒有提示時 Tab 照舊（換回原本按的鍵）。"""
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
    for _ in range(2):  # 兩次都沒採用就送出：以後不提示
        assert compose(svc, "teh")["spellHint"]
        _, r = press(svc, ev(0x0D))
        assert r["commitString"] == "teh" and r["spellHint"] == ""
    r = compose(svc, "teh")
    assert r.get("spellHint", "") == ""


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
    assert "Terminal" not in names  # 點陣字型不列
    cjk = [f["cjk"] for f in fonts]
    assert cjk == sorted(cjk, reverse=True)  # 中文的在前
