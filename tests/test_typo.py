

def test_typo_rate_scale_follows_recent_typing():
    from monkime.typo import TypoRate

    r = TypoRate()
    assert r.scale == 1.0
    for _ in range(30):  # 打得很亂：校正變便宜
        r.observe(10, 2)
    assert r.scale < 0.85
    for _ in range(80):  # 後來打得很準：變貴
        r.observe(10, 0)
    assert r.scale > 1.15
    r2 = TypoRate()
    for _ in range(30):  # 校正常被換掉（改過頭）：也變貴
        r2.observe(10, 1, reverted=1)
    assert r2.scale > 1.0
    assert r.lo <= r.scale <= r.hi


def test_typo_scale_changes_engine_cost():
    from monkime import Dictionary, Engine
    from monkime.typo import TypoRate

    e = Engine(Dictionary.load())
    keys = "su3cl3j3ap"  # 你好我們，我 少打 ㄛ
    base = min(s.cost for s in e.span_candidates(keys, 6) if s.text == "我們")
    e.typo_rate = TypoRate()
    e.typo_rate.scale = 0.5
    cheaper = min(s.cost for s in e.span_candidates(keys, 6) if s.text == "我們")
    assert cheaper < base


def test_typo_options_turn_off_kinds_and_fuzzy():
    from monkime import Dictionary, Engine

    e = Engine(Dictionary.load())
    keys = "su3cl3j3ap"  # 你好我們，我 少打 ㄛ
    assert e.convert(keys)[0].text == "你好我們"
    e.set_typo_options(off=["delete"])
    assert e.convert(keys)[0].text != "你好我們"
    e.set_typo_options()
    assert e.convert(keys)[0].text == "你好我們"
    # 模糊音：ㄣ／ㄥ 分得清楚就不校正
    assert any(base == "ㄕㄥ" for base, _, _ in e.typos.corrections("ㄕㄣ"))
    e.set_typo_options(fuzzy_off=["ㄣㄥ"])
    assert not any(base == "ㄕㄥ" and d[0] == "sub" and {d[1], d[2]} == {"ㄣ", "ㄥ"} for base, _, d in e.typos.corrections("ㄕㄣ"))
    # 聲調：關掉後單字清單也不列聲調校正
    e.set_typo_options(off=["tone"])
    assert all(c.typo[0][0] != "tone" for c in e.single_typo_candidates("2k6", 0, 3, limit=20))
