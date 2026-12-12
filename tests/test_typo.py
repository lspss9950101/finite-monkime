

def test_typo_rate_scale_follows_recent_typing():
    from monkime.typo import TypoRate

    r = TypoRate()
    assert r.scale == 1.0
    for _ in range(30):  # typed very messily: corrections become cheap
        r.observe(10, 2)
    assert r.scale < 0.85
    for _ in range(80):  # later typed accurately: becomes expensive
        r.observe(10, 0)
    assert r.scale > 1.15
    r2 = TypoRate()
    for _ in range(30):  # corrections are often replaced (overcorrected): also expensive
        r2.observe(10, 1, reverted=1)
    assert r2.scale > 1.0
    assert r.lo <= r.scale <= r.hi


def test_typo_scale_changes_engine_cost():
    from monkime import Dictionary, Engine
    from monkime.typo import TypoRate

    e = Engine(Dictionary.load())
    keys = "su3cl3j3ap"  # 你好我們; 我 is missing ㄛ
    base = min(s.cost for s in e.span_candidates(keys, 6) if s.text == "我們")
    e.typo_rate = TypoRate()
    e.typo_rate.scale = 0.5
    cheaper = min(s.cost for s in e.span_candidates(keys, 6) if s.text == "我們")
    assert cheaper < base


def test_typo_options_turn_off_kinds_and_fuzzy():
    from monkime import Dictionary, Engine

    e = Engine(Dictionary.load())
    keys = "su3cl3j3ap"  # 你好我們; 我 is missing ㄛ
    assert e.convert(keys)[0].text == "你好我們"
    e.set_typo_options(off=["delete"])
    assert e.convert(keys)[0].text != "你好我們"
    e.set_typo_options()
    assert e.convert(keys)[0].text == "你好我們"
    # fuzzy sounds: ㄣ and ㄥ are distinct enough, so no correction
    assert any(base == "ㄕㄥ" for base, _, _ in e.typos.corrections("ㄕㄣ"))
    e.set_typo_options(fuzzy_off=["ㄣㄥ"])
    assert not any(base == "ㄕㄥ" and d[0] == "sub" and {d[1], d[2]} == {"ㄣ", "ㄥ"} for base, _, d in e.typos.corrections("ㄕㄣ"))
    # tone: once turned off, the single-character list does not show tone corrections either
    e.set_typo_options(off=["tone"])
    assert all(c.typo[0][0] != "tone" for c in e.single_typo_candidates("2k6", 0, 3, limit=20))


def test_project_scan_and_english_words(tmp_path):
    import subprocess

    from monkime import Dictionary, Engine, EnglishLexicon
    from monkime.projectscan import scan_words, split_identifier

    assert split_identifier("askRate_v2Scale") == ["ask", "rate", "v", "2", "scale"] or "scale" in split_identifier("askRate_v2Scale")
    assert "typinglog" in split_identifier("typinglog.py".split(".")[0])
    (tmp_path / "pime").mkdir()
    (tmp_path / "pime" / "askrate.py").write_text("class AskPolicy:\n    def consider(self): ...\n    def reranker(self): ...\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    words = scan_words(tmp_path)
    assert set(words) == {"pime", "askrate", "reranker"}  # not the everyday words ask, policy, consider
    e = Engine(Dictionary.load(), EnglishLexicon.load())
    e.set_project_words(["pime", "dll"])
    from monkime.learning import UserModel
    from monkime.session import Session

    s = Session(e, UserModel())
    for k in "pime2k7dll":
        s.type(k)
    assert s.text == "pime的dll"


def test_untoned_zhi_syllable_is_not_overwrite_typo():
    from monkime import Dictionary, Engine, EnglishLexicon

    e = Engine(Dictionary.load(), EnglishLexicon.load())
    assert e.convert("tz0", n=1)[0].text == "吃飯"  # ㄔㄈㄢ: not 「ㄔ mistyped, overwritten by ㄈ」
    assert e.convert("gc.", n=1)[0].text == "時候"
