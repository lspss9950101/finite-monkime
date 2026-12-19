import pytest

from monkime import Dictionary, Engine, EnglishLexicon
from monkime.engine import Constraint, Segment
from monkime.learning import UserModel
from monkime.session import PAGE_SIZE, Session


@pytest.fixture(scope="module")
def engine() -> Engine:
    # without the candidates grown from everyday text (corpus_words.tsv): these tests learn words the dictionary lacks (改完, 副本攻略)
    # from the user's typing alone
    e = Engine(Dictionary.load(corpus_words=None), EnglishLexicon.load())
    e._candidates = {}
    return e


def typed(engine, keys, user=None) -> Session:
    s = Session(engine, user)
    for k in keys:
        s.type(k)
    return s


KEYS_JIADIAN = "5k4ru8 2u042k7"  # 這家店的 (this shop's) -> defaults to 「這家電的」


def test_constraint_forces_text(engine):
    assert engine.convert(KEYS_JIADIAN)[0].text == "這家電的"
    # fix ㄉㄧㄢˋ to 「店」
    c = Constraint(7, 11, "店")
    assert engine.convert(KEYS_JIADIAN, constraints=[c])[0].text == "這家店的"


def test_shrink_then_select(engine):
    s = typed(engine, KEYS_JIADIAN)
    s.caret_left()  # the insertion point is after 「家電」: the selected character is 「電」
    assert s.current_segment().text == "家電"
    s.shrink()  # first Shift+←: shrinks to 「電」 first
    assert s.selection == (7, 11) and s.current_segment().start == 7
    s.open_candidates()
    idx = next(i for i, c in enumerate(s.candidates) if c.text == "店")
    s.select(idx)
    assert (7, 11, "店") in [(x.start, x.end, x.text) for x in s.segments()]
    assert s.best.text == "這家店的"
    assert s.selection is None  # the selection ends once picked


def test_select_anchor_stays_an_end(engine):
    """The anchor (the character before the insertion point) is always one end of the range: wrap toward one side; reversing first shrinks back to the anchor, then wraps toward the other side."""
    s = typed(engine, KEYS_JIADIAN)
    s.caret_left()  # anchor 「電」 (7, 11)
    steps = []
    for op in "LLRRRL":
        (s.shrink if op == "L" else s.extend)()
        steps.append(s.selection)
    assert steps == [(7, 11), (3, 11), (7, 11), (7, 14), (7, 14), (7, 11)]  # at the far right, no movement
    s.shrink()
    s.shrink()
    assert s.selection == (0, 11)
    s.shrink()
    assert s.selection == (0, 11)  # at the far left


def test_select_first_press_on_single_char_moves_at_once(engine):
    s = typed(engine, KEYS_JIADIAN)  # insertion point at the end: the anchor 「的」 is already one segment
    s.shrink()
    assert s.selection == (7, 14)


def test_select_range_that_is_not_a_word(engine):
    """A range that is not one word (這家電): the whole sentence converts as usual; the candidate list is a conversion of the whole span; picking splits it back into fixed segments."""
    s = typed(engine, KEYS_JIADIAN)
    s.caret_left()
    for _ in range(3):
        s.shrink()
    assert s.selection == (0, 11)
    assert s.best.text.endswith("的")
    s.open_candidates()
    texts = [c.text for c in s.candidates]
    assert texts[0] == s.best.text[:3] and "這家店" in texts
    s.select(texts.index("這家店"))
    assert s.best.text == "這家店的"
    assert all((x.start, x.end) in s.manual for x in s.segments()[:-1])
    s.commit()


def test_selection_ends_when_typing_or_moving(engine):
    s = typed(engine, KEYS_JIADIAN)
    s.shrink()
    assert s.selection is not None
    s.caret_left()
    assert s.selection is None
    s.shrink()
    s.type("j")
    assert s.selection is None


def test_select_records_rejected(engine):
    s = typed(engine, "su3")
    assert s.best.text == "你"
    s.open_candidates()
    idx = next(i for i, c in enumerate(s.candidates) if c.text != "你")
    s.select(idx)
    assert [seg.text for _, seg in s.rejected] == ["你"]


def test_pick_quasimode(engine):
    s = typed(engine, "su3")
    s.pick_begin()
    assert s.picking and s.candidates
    s.pick_commit()  # no movement = cancel
    assert not s.picking and s.candidates is None
    s.pick_begin()
    s.pick_move(1)
    second = s.candidates[1].text
    s.pick_commit()
    assert s.best.text == second


def test_toggle_raw(engine):
    s = typed(engine, "su3")
    s.toggle_raw()
    assert s.best.text == "su3"
    s.toggle_raw()
    assert s.best.text == "ㄋㄧˇ"
    s.toggle_raw()
    assert s.best.text == "你"


def test_space_after_english_word_is_separator(engine):
    # a space right after a Bopomofo key with no tone is usually tone one (未知), but after an English letter it is a separator
    assert engine.convert("ok ao6jp4wu6")[0].text == "ok 沒問題"


def test_learning_fixes_repeated_error(engine):
    user = UserModel()
    s = typed(engine, KEYS_JIADIAN, user)
    assert s.best.text == "這家電的"
    s.constraints = [Constraint(3, 7, "家"), Constraint(7, 11, "店")]
    s.manual = {(3, 7), (7, 11)}
    s._changed()
    assert s.commit() == "這家店的"
    s2 = typed(engine, KEYS_JIADIAN, user)
    assert s2.best.text == "這家店的"


def test_undo_commit_reverts_learning(engine):
    user = UserModel()
    s = typed(engine, KEYS_JIADIAN, user)
    s.constraints = [Constraint(3, 7, "家"), Constraint(7, 11, "店")]
    s.manual = {(3, 7), (7, 11)}
    s._changed()
    s.commit()
    assert s.undo_commit() == "這家店的"
    s.prev_context = None
    assert typed(engine, KEYS_JIADIAN, user).best.text == "這家電的"


def test_new_word_from_manual_singles(engine):
    """金 + 天 picked: typed again it becomes 金天, from the counts of the two and of 金 → 天 (no word is added). Against a word
    as common as 今天 that takes four times (bi's gain is capped by log1p; grown words should bring it down)."""
    user = UserModel()
    keys = "rup wu0 "  # 今天
    for _ in range(4):
        s = typed(engine, keys, user)
        s.constraints = [Constraint(0, 4, "金"), Constraint(4, 8, "天")]
        s.manual = {(0, 4), (4, 8)}
        s._changed()
        s.commit()
    assert not user.words
    assert typed(engine, keys, user).best.text == "金天"


def test_forget(engine):
    user = UserModel()
    user.add_word("金添", ("ㄐㄧㄣ", "ㄊㄧㄢ"))
    assert typed(engine, "rup wu0 ", user).engine.span_candidates("rup wu0 ", 0, 8, scorer=user)
    user.forget("金添")
    assert not any(c.text == "金添" for c in engine.span_candidates("rup wu0 ", 0, 8, scorer=user))


def test_app_specific_habit():
    """A word used heavily only in program B counts at a discount in program A; global habits count in every program."""
    from monkime.engine import Segment

    user = UserModel()
    seg = Segment(0, 1, "龍", "zh")
    other = Segment(0, 1, "的", "zh")
    for _ in range(30):  # A and B have the same typing volume
        user.set_scope("A")
        user.observe_commit([other], {0})
        user.set_scope("B")
        user.observe_commit([seg], {0})
        user.observe_commit([other], {0})
    user.set_scope("B")
    in_b = user.adjust(None, seg)
    user.set_scope("A")
    in_a = user.adjust(None, seg)
    general_in_a = user.adjust(None, other)
    assert in_b < in_a  # more bonus in B (lower cost)
    assert general_in_a < in_a  # 「的」 is a global habit: gets full bonus in A too


def test_user_model_roundtrip(tmp_path):
    from monkime.engine import Segment

    user = UserModel()
    user.set_scope("app", "ctx")
    user.observe_commit([Segment(0, 1, "店", "zh", ("ㄉㄧㄢˋ",))], {0}, prev="家")
    user.add_word("金天", ("ㄐㄧㄣ", "ㄊㄧㄢ"))
    f = tmp_path / "u.json"
    user.save(f)
    back = UserModel.load(f)
    back.set_scope("app", "ctx")
    seg = Segment(0, 1, "店", "zh")
    user.set_session("after reload")  # what was typed in a session stays in memory (the session layer): compare in a new one
    assert back.adjust("家", seg) == pytest.approx(user.adjust("家", seg))
    assert back.words.keys() == user.words.keys()


# ---- Spacing at the Chinese/English boundary ----


def test_boundary_required_vs_free(engine):
    from monkime.spacing import find_boundaries

    keys = "YT g;4"  # YT上: spaces on both sides are letters, a necessary separator
    segs = engine.convert(keys)[0].segments
    assert [b.required for b in find_boundaries(segs, keys)] == [True]
    keys = "2k7 meeting"  # 的 meeting: the space after a tone key is a free choice
    segs = engine.convert(keys)[0].segments
    assert [b.required for b in find_boundaries(segs, keys)] == [False]


def test_learn_no_space_habit(engine):
    user = UserModel()
    assert typed(engine, "YT g;4", user).text == "YT 上"  # no data: output as typed
    for _ in range(3):
        typed(engine, "2k7meeting", user).commit()  # free boundaries never add a space
    assert typed(engine, "YT g;4", user).text == "YT上"


def test_learn_space_habit_auto_insert(engine):
    user = UserModel()
    assert typed(engine, "2k7meeting", user).text == "的meeting"
    for _ in range(6):
        typed(engine, "2k7 meeting", user).commit()  # free boundaries always add a space
    assert typed(engine, "2k7meeting", user).text == "的 meeting"


def test_spacing_habit_per_app(engine):
    user = UserModel()
    for _ in range(10):
        user.set_scope("chat")
        typed(engine, "2k7meeting", user).commit()
        user.set_scope("docs")
        typed(engine, "2k7 meeting", user).commit()
    user.set_scope("chat")
    assert typed(engine, "YT g;4", user).text == "YT上"
    user.set_scope("docs")
    assert typed(engine, "YT g;4", user).text == "YT 上"


# ---- Abbreviated input and learned words are not cut off ----


def test_abbrev_basic(engine):
    # ㄐㄊ -> 今天 (only words of 2+ characters are looked up)
    assert any(s.text == "今天" for s in engine.abbrev_edges("rw", cap=None)[0])
    assert engine.abbrev_edges("r", cap=None)[0] == []


def test_learned_word_survives_cap(engine):
    """A learned word must be able to enter decoding even if it ranks very low among homophones (otherwise learning it does nothing)."""
    user = UserModel()
    keys = "rw"
    cands = engine.abbrev_edges(keys, cap=None)[0]
    rare = cands[-1].text  # ranked last
    assert rare not in [s.text for s in engine.abbrev_edges(keys)[0]]
    for _ in range(3):
        s = typed(engine, keys, user)
        s.constraints = [Constraint(0, 2, rare)]
        s.manual = {(0, 2)}
        s._changed()
        s.commit()
    # 沒學過時不會出現在整句候選；學過後至少要進得了解碼（能不能勝出是學習強度的問題）
    assert rare not in [c.text for c in engine.convert(keys, n=50)]
    assert rare in [c.text for c in engine.convert(keys, n=50, scorer=user)]


# ---- Typo correction ----


def _typo_seg(engine, keys, word):
    cands = engine.convert(keys, n=20)
    seg = next(s for c in cands for s in c.segments if s.text == word and s.typo)
    return cands, seg


def test_typo_omission_corrected(engine):
    cands, seg = _typo_seg(engine, "rp wu0 ", "今天")  # ㄐㄣ: missed ㄧ
    assert cands[0].text == "今天"
    assert seg.typo == (("del", "ㄧ", ""),) and seg.typo_cost > 0


def test_clean_input_not_marked_as_typo(engine):
    c = engine.convert("rup wu0 ")[0]
    assert c.text == "今天" and all(not s.typo for s in c.segments)


def test_typo_habit_lowers_penalty(engine):
    user = UserModel()
    _, seg = _typo_seg(engine, "rp wu0 ", "今天")
    assert user.adjust(None, seg) == 0.0
    for _ in range(3):
        user.observe_commit([seg])
    assert 1.0 < user._typo_bonus(seg) <= seg.typo_cost  # lower the penalty, but never cheaper than typing it correctly
    exact = engine.convert("rup wu0 ")[0].segments[0]
    assert seg.cost + user.adjust(None, seg) >= exact.cost + user.adjust(None, exact)
    # the same kind of error pattern on other words is also slightly lowered
    _, other = _typo_seg(engine, "vp ", "新")  # ㄒㄣ: missed ㄧ
    assert user.adjust(None, other) < 0


def test_typo_rejection_only_penalizes_the_correction(engine):
    user = UserModel()
    _, seg = _typo_seg(engine, "rp wu0 ", "今天")
    user.observe_commit([], rejected=[(None, seg)])
    assert user.adjust(None, seg) > 0
    exact = engine.convert("rup wu0 ")[0].segments[0]
    assert user.adjust(None, exact) == 0.0  # 今天 typed correctly: unaffected


def test_typo_habit_roundtrip(engine, tmp_path):
    user = UserModel()
    _, seg = _typo_seg(engine, "rp wu0 ", "今天")
    user.observe_commit([seg])
    user.save(tmp_path / "u.json")
    loaded = UserModel.load(tmp_path / "u.json")
    user.set_session("after reload")  # (the session layer stays in memory)
    assert loaded.adjust(None, seg) == pytest.approx(user.adjust(None, seg))




def test_retype_learns_typo_habit(engine):
    user = UserModel()
    _, seg = _typo_seg(engine, "rp wu0 ", "今天")  # the segment the correction should turn into when typing wrong later
    assert user._typo_bonus(seg) == 0.0
    s = typed(engine, "rp", user)  # ㄐㄣ: missed ㄧ
    s.backspace()  # found it: delete ㄣ
    for k in "up wu0 ":
        s.type(k)
    assert s.commit() == "今天"
    assert user._typo_bonus(seg) > 0  # learned that 今天 misses ㄧ


def test_retype_different_word_learns_nothing(engine):
    user = UserModel()
    s = typed(engine, "ji3", user)  # 我
    for _ in range(3):
        s.backspace()
    for k in "rup wu0 ":
        s.type(k)
    s.commit()
    assert not user.typo_pat.data and not user.typo_word.data


# ---- Words the dictionary lacks: their prior is composing them ----


def test_added_word_has_the_prior_of_composing_it(engine):
    """A word added (project, settings, text) costs what its parts cost together: adding it alone changes no conversion."""
    user = UserModel()
    Session(engine, user)  # attaches the composer
    assert user.add_word("金天", ("ㄐㄧㄣ", "ㄊㄧㄢ"))
    e = next(e for es in user.words.values() for e in es if e.word == "金天")
    d = engine.dict
    parts = d.cost(d.word_freq["金"]) + d.cost(d.word_freq["天"])
    assert abs(d.cost(e.freq) - parts) < 0.01
    assert typed(engine, "rup wu0 ", user).text == "今天"


def test_word_added_in_the_settings_counts_as_picked(engine):
    user = UserModel()
    Session(engine, user)
    assert not learned(user, engine)
    assert user.add_own_word("改完", ("ㄍㄞˇ", "ㄨㄢˊ"))
    assert learned(user, engine)


def test_words_learned_by_an_earlier_version_are_dropped_on_load(engine):
    user = UserModel()
    user.add_word("金天", ("ㄐㄧㄣ", "ㄊㄧㄢ"))
    data = user.to_json()
    data["auto_words"] = ["金天"]
    assert not UserModel.from_json(data).has_word("金天")


def _typed(engine, keys):
    s = Session(engine, UserModel())
    for k in keys:
        s.type(k)
    return s


def test_caret_moves_by_syllable_and_replaces_wrong_syllable(engine):
    s = _typed(engine, "ji3ru0 ")  # 我間: the second character was typed wrong; wanted 「我們」
    assert s.units() == [0, 3, 7]
    assert [(g.start, g.end) for g in s.segments()] == [(0, 3), (3, 7)]
    s.caret_left()
    assert s.caret_pos() == 3
    s.caret_right()
    assert s.caret is None
    s.backspace()  # at the very end, tone typed: delete the whole character (like normal Bopomofo)
    assert s.keys == "ji3"
    for k in "ru0":
        s.type(k)
    s.backspace()  # tone not typed yet (0 is ㄢ): delete one key at a time
    assert s.keys == "ji3ru"
    s.type("0")
    s.caret_left()  # back after 「我」
    assert s.caret_pos() == 3
    for k in "a":
        s.type(k)  # insert
    assert s.keys == "ji3aru0" and s.caret_pos() == 4


def test_backspace_in_middle_deletes_whole_syllable(engine):
    s = _typed(engine, "su3cl3ji3")  # 你好我 (「你好」 is one word)
    assert s.units() == [0, 3, 6, 9]
    assert [(g.start, g.end) for g in s.segments()] == [(0, 6), (6, 9)]
    s.caret_home()
    s.caret_right(word=False)  # Ctrl+arrow moves one character at a time
    assert s.caret_pos() == 3
    s.caret_home()
    s.caret_right()  # arrow moves one word at a time: skips 「你好」
    assert s.caret_pos() == 6
    s.backspace()  # mid-sentence, at a word boundary: backspace deletes the whole 「你好」
    assert s.keys == "ji3" and s.caret_pos() == 0
    s.delete_forward()  # Delete removes the 「我」 after it
    assert s.keys == ""


def test_delete_inside_word_removes_one_syllable(engine):
    s = _typed(engine, "su3cl3ji3")  # 你好我
    s.caret_home()
    s.caret_right(word=False)  # Ctrl+→ stops between 「你」 and 「好」 (inside the word)
    s.backspace()  # inside a word: deletes only one character
    assert s.keys == "cl3ji3" and s.caret_pos() == 0
    s = _typed(engine, "su3cl3ji3")
    s.caret_home()
    s.caret_right(word=False)
    s.delete_forward()  # inside a word: Delete deletes only 「好」
    assert s.keys == "su3ji3"


def test_editing_keeps_constraints_outside(engine):
    s = _typed(engine, "su3cl3ji3")
    s.cursor = 0
    s.open_candidates()
    s.select(0)
    fixed = [(c.start, c.end) for c in s.constraints]
    s.caret_end()
    s.type("a")  # typing at the end: characters selected before are not moved
    assert [(c.start, c.end) for c in s.constraints] == fixed
    s.caret_home()
    s.type("j")  # inserting at the very front: the constraint moves along with it
    assert [(c.start + 0, c.end) for c in s.constraints] == [(a + 1, b + 1) for a, b in fixed]


def test_typing_after_selected_last_segment_does_not_extend_it(engine):
    s = _typed(engine, "su3")
    s.open_candidates()
    s.select(1)
    before = [(c.start, c.end, c.text) for c in s.constraints]
    s.type("c")
    assert [(c.start, c.end, c.text) for c in s.constraints] == before


def test_raw_keys_and_zhuyin_first_on_page_two(engine):
    """The keys as typed and the Bopomofo symbols go first on page 2 (the top of the second column when expanded, #4)."""
    s = _typed(engine, "q,")  # would be read as ㄆㄝ
    s.open_candidates()
    assert [c.text for c in s.candidates[PAGE_SIZE : PAGE_SIZE + 2]] == ["q,", "ㄆㄝ"]
    assert all(c.kind in ("zh", "abbrev", "sym") for c in s.candidates[1:PAGE_SIZE])
    s.select(PAGE_SIZE)
    assert s.text == "q,"
    s = _typed(engine, "d")  # ㄎ alone: hundreds of characters, the English d and ㄎ used to be far down
    s.open_candidates()
    assert [c.text for c in s.candidates[PAGE_SIZE : PAGE_SIZE + 2]] == ["d", "ㄎ"]


def test_zhuyin_symbols_as_candidate_and_toggle(engine):
    user = UserModel()
    s = typed(engine, "jo4", user)
    s.cursor = 0
    s.open_candidates()
    zh = [c for c in s.candidates if c.kind == "zhuyin"]
    assert [c.text for c in zh] == ["ㄨㄟˋ"]
    s.select(s.candidates.index(zh[0]))
    assert s.text == "ㄨㄟˋ"
    assert not user.rejected if hasattr(user, "rejected") else True
    # switch: Chinese → key as-is → Bopomofo → Chinese
    s = typed(engine, "su3cl3")  # (1qa is now 1 + English qa, not Chinese)
    s.cursor = 0
    first = s.text
    seen = []
    for _ in range(3):
        s.toggle_raw()
        seen.append(s.text)
    assert seen == ["su3cl3", "ㄋㄧˇㄏㄠˇ", first]


def test_zhuyin_segment_lists_itself_first(engine):
    # after switching to Bopomofo and picking: the current text is first, and from the second on it is Chinese (holding Alt to pick 「為」 back is not treated as no movement)
    s = typed(engine, "jo4")
    s.cursor = 0
    s.open_candidates()
    s.select([c.kind for c in s.candidates].index("zhuyin"))
    s.pick_begin()
    assert [c.text for c in s.candidates[:2]] == ["ㄨㄟˋ", "為"]
    s.pick_move(1)
    s.pick_commit()
    assert s.text == "為"


def test_shrink_splits_reordered_syllable(engine):
    # a single syllable with no tone key to switch on must still be able to shorten (before, 「追」 could not be split)
    s = typed(engine, "jo5 ")
    s.constraints = [Constraint(0, 4, "追")]
    s._changed()
    s.cursor = 0
    s.shrink()
    assert len(s.segments()) >= 2


def test_reordered_syllable_is_split_only_into_syllables(engine):
    # ㄧㄐㄝ is 皆 typed out of order: ㄧ|ㄐㄝ (ㄐㄝ only when corrected) and ㄧㄐ|ㄝ (ㄧㄐ only as an abbreviation) are not places to cut
    s = typed(engine, "ur, ")
    assert s._select_units() == [0, 4]
    s = typed(engine, "jo5 ")  # ㄨㄟ|ㄓ: two syllables
    assert 2 in s._select_units()


def test_retyping_in_middle_keeps_far_segments(engine):
    s = _typed(engine, "u06ru.4g/ au/4fu3m06")  # 研究生命起源: delete 「命」 and retype
    before = s.text
    s.caret_left(word=False)
    s.caret_left(word=False)
    s.backspace()
    for k in "au/4":
        s.type(k)
    assert s.text.startswith(before[:2]) and s.text.endswith(before[-2:])


def test_single_char_typo_candidates(engine):
    """A single character typed as another valid syllable (ㄨˇ 「五」 is really ㄨㄛˇ 「我」): the top candidate does not change, it is found on the first page of the candidate list, and picking it records the correction."""
    from monkime.pime.service import _cand_label

    s = _typed(engine, "j3")
    assert s.text == "五"
    s.cursor = 0
    s.open_candidates()
    texts = [c.text for c in s.candidates]
    i = texts.index("我")
    assert 5 <= i < PAGE_SIZE and texts[:5] == [c.text for c in s.candidates[:5] if not c.typo]
    assert _cand_label(s.candidates[i], engine, "reading") == "我（ㄨㄛˇ）"
    s.select(i)
    assert s.text == "我" and s.segments()[0].typo
    # tone-wrong single characters are listed too; the reading shows the correct tone
    s = _typed(engine, "2k6")  # ㄉㄜˊ
    s.cursor = 0
    s.open_candidates()
    labels = [_cand_label(c, engine, "reading") for c in s.candidates]
    assert "的（ㄉㄜ˙）" in labels[:PAGE_SIZE]
    # tone correction in multi-character words: the reading is marked on the right character
    s = _typed(engine, "ji3vu;3")
    s.cursor = 0
    s.open_candidates()
    assert any(_cand_label(c, engine, "reading") == "我向（ㄨㄛˇㄒㄧㄤˋ）" for c in s.candidates)
    # the other ways to mark them (setting typo_mark): ⁺ after the word, or nothing (shade is only a background)
    assert any(_cand_label(c, engine, "plus") == "我向⁺" for c in s.candidates)
    assert any(_cand_label(c, engine, "shade") == "我向" and c.typo for c in s.candidates)


# ---- Learning words that are not in the dictionary (改完) ----

KEYS_GAIWAN = "e93j06"  # ㄍㄞˇㄨㄢˊ; the dictionary has 改為 (a correction) and 改元, but not 改完


def pick(s: Session, text: str) -> None:
    s.open_candidates()
    s.select([c.text for c in s.candidates].index(text))


def learned(user, engine) -> bool:
    """Typed again, it comes out as 改完 (from the counts of 改, 完 and 改 → 完: no word is added)."""
    return typed(engine, KEYS_GAIWAN, user).text == "改完"


def corrected(engine, user) -> Session:
    """改完, with only 完 picked by hand."""
    s = typed(engine, KEYS_GAIWAN, user)
    s.constraints = [Constraint(0, 3, None), Constraint(3, 6, None)]
    s._changed()
    s.cursor = 3
    pick(s, "完")
    assert s.text == "改完" and s.manual == {(3, 6)}
    return s


def test_wrapping_corrected_characters_keeps_text_and_learns(engine):
    user = UserModel()
    s = corrected(engine, user)
    s.shrink()
    assert s.selection == (0, 6) and s.text == "改完"  # not switched back to 改為
    s.open_candidates()
    assert s.candidates[0].text == "改完"
    s.close_candidates()
    s.commit()
    assert learned(user, engine)
    s.undo_commit()
    assert not learned(user, engine)


def test_wrapping_untouched_characters_converts_as_before(engine):
    user = UserModel()
    s = typed(engine, KEYS_GAIWAN, user)
    s.constraints = [Constraint(0, 3, "改"), Constraint(3, 6, "完")]
    s._changed()
    s.cursor = 3
    s.shrink()
    # 改為 and 改元 need a correction and score worse than 改 + 完: what is shown stays (#15)
    assert s.selection == (0, 6) and s.text == "改完"
    s.commit()
    assert not user.words  # what was committed is learned (改完 from now on), but no word is added


def _keys(engine, sentence, tones=True):
    from monkime.reverse import sentence_to_units

    return "".join(k for _, k in sentence_to_units(sentence, engine.dict, with_tones=tones))


@pytest.mark.parametrize("sentence", ["今天天氣很好我們去公園散步", "我想要買一台新的筆記型電腦", "這個問題應該可以很快解決"])
@pytest.mark.parametrize("tones", [True, False])
def test_moving_the_selection_does_not_change_the_text(engine, sentence, tones):
    """#15: every Shift+← used to convert again with the range as a constraint; a range edge inside a word turned both halves into
    other characters (散步 → 三|部, 筆記型 → 比|紀行)."""
    s = typed(engine, _keys(engine, sentence, tones))
    shown = s.text
    for _ in range(8):
        s.shrink()
        assert s.text == shown
    for _ in range(3):
        s.extend()
        assert s.text == shown


def test_selecting_a_wrongly_cut_word_makes_it_the_word(engine):
    k = _keys(engine, "公園")
    s = typed(engine, k)
    cut = s.units()[1]
    s.constraints = [Constraint(0, cut, "工"), Constraint(cut, len(k), "圓")]
    s._changed()
    assert s.text == "工圓"
    s.shrink()  # 圓 is already a segment, so the first press takes [工圓]: 公園 covers it and scores better
    assert s.selection == (0, len(k)) and s.text == "公園"


def test_wrapping_past_a_word_keeps_its_characters(engine):
    s = typed(engine, "su3cl3" + KEYS_GAIWAN, UserModel())
    s.constraints = [Constraint(0, 6, "你好"), Constraint(6, 9, "改"), Constraint(9, 12, "完")]
    s.manual = {(9, 12)}
    s._changed()
    for want in ((6, 12), (3, 12)):
        s.shrink()
        assert s.selection == want and s.text == "你好改完"


def test_typing_after_wrap_still_learns_but_changing_it_does_not(engine):
    user = UserModel()
    s = corrected(engine, user)
    s.shrink()
    for k in "xk7":
        s.type(k)
    s.commit()
    assert learned(user, engine)
    user = UserModel()
    s = corrected(engine, user)
    s.shrink()
    s.backspace()
    for k in "j06":
        s.type(k)
    s.commit()
    assert not learned(user, engine)


def test_composed_candidate_is_listed_and_learned_at_once(engine):
    user = UserModel()
    s = typed(engine, KEYS_GAIWAN, user)
    s.constraints = [Constraint(0, 6, "改為")]
    s._changed()
    s.open_candidates()
    assert s.candidates[0].text == "改為"
    assert "改完" in [c.text for c in s.candidates[:PAGE_SIZE]]
    pick(s, "改完")
    s.commit()
    assert learned(user, engine)


def test_one_picked_character_is_learned_and_adds_no_word(engine):
    user = UserModel()
    assert not learned(user, engine)
    corrected(engine, user).commit()
    assert learned(user, engine) and not user.words
    u = UserModel()
    segs = [Segment(0, 3, "的", "zh", ("ㄉㄜ˙",)), Segment(3, 6, "完", "zh", ("ㄨㄢˊ",))]
    for _ in range(5):
        u.observe_commit(segs, {1})
    assert not u.words


def test_current_text_is_always_the_first_candidate(engine):
    s = typed(engine, KEYS_JIADIAN)
    s.caret_left()
    s.open_candidates()
    other = next(c.text for c in s.candidates[1:] if c.kind == "zh" and len(c.text) == 2)
    s.constraints = [Constraint(3, 11, other)]  # the sentence conversion chose a word that is not the best one by itself
    s._changed()
    s.open_candidates()
    texts = [c.text for c in s.candidates]
    assert s.text == f"這{other}的" and texts[0] == other and texts.count(other) == 1


def test_number_key_on_first_item_is_a_pick(engine):
    s = typed(engine, KEYS_JIADIAN)
    s.pick_begin()
    s.pick_commit()
    assert not s.manual  # released without moving: cancelled
    s.pick_begin()
    s.pick_to(0)
    s.pick_commit()
    assert s.manual


def test_prune_removes_faded_counts(engine):
    from monkime.learning import TABLE_NAMES

    user = UserModel()
    for name in TABLE_NAMES:
        user._add(getattr(user, name), ("a", "b", "c") if name == "tri" else ("a", "b"), 3.0)
    assert user.bi.after(("a",)) == {("a", "b")}
    user.add_word("測試詞彙", ("ㄘㄜˋ", "ㄕˋ", "ㄘˊ", "ㄏㄨㄟˋ"))
    for t in TABLE_NAMES:
        getattr(user, t).dirty.clear()
    user.clock += user.config.half_life  # half is left: everything stays
    user.prune()
    assert all(getattr(user, name).data for name in TABLE_NAMES)
    user.clock += user.config.half_life * 6
    user._add(user.uni, "剛打的", 0.3)
    user.prune()
    assert list(user.uni.data) == ["剛打的"]
    assert not any(getattr(user, name).data for name in TABLE_NAMES if name != "uni")
    assert user.bi.dirty == {("a", "b")} and not user.bi.after(("a",))  # also removed from the file and the index
    assert user.has_word("測試詞彙")  # added by the user: stays


def test_cells_after_a_separator_was_left_out(engine):
    from monkime.aftercommit import cells_of
    from monkime.spacing import SpacingPolicy

    for policy, text in ((SpacingPolicy(keep_required=False), "YT上"), (SpacingPolicy(), "YT 上")):
        user = UserModel()
        user.spacing_policy = lambda policy=policy: policy
        s = Session(engine, user)
        for k in "YT g;4":
            s.type(k)
        s.commit()
        assert s.last_commit.text == text
        last = cells_of(s.last_commit)[-1]
        assert (last.char, last.seg) == ("上", 2) and last.sound is not None


def test_shift_selecting_one_word_lists_more_conversions_after_the_words(engine):
    """A name not in the dictionary (拉庫斯, shown as the word 拉克絲): selecting that word with Shift also lists conversions of its
    keys that are not words, after the words, which keep their places. (Not 馬庫斯: the local Wikipedia list, wiki_words.tsv, has it.)"""
    k = _keys(engine, "拉庫斯")
    s = typed(engine, k)
    assert "拉庫斯" not in {x.word for es in engine.dict.by_bases.values() for x in es}
    assert s.text == "拉克絲"
    s.near_typos = False  # only the usual words (words one symbol away go after them and move with what is added)
    s.open_candidates()
    plain = [c.text for c in s.candidates]
    s.close_candidates()
    while s.selection != (0, len(k)):
        s.shrink()
    s.open_candidates()
    listed = [c.text for c in s.candidates]
    words = [t for t in plain if t in listed]
    assert listed[: len(words)] == words or listed[: len(words) - 2] == words[:-2]  # the words keep their places (key text and Bopomofo may move to the end)
    assert "拉庫斯" in listed and "拉庫斯" not in plain
    s.select(listed.index("拉庫斯"))
    assert s.text == "拉庫斯"


def test_word_one_symbol_away_is_listed_after_the_usual_candidates(engine):
    """面 ㄇㄧㄢˋ with ㄢ dropped is ㄇㄧˋ, a legal syllable, so decoding gives 李密 and the list of the usual corrections has no 裡面.
    Words one Bopomofo symbol away are listed after the usual ones, which keep their places."""
    keys = "xu3au4"  # ㄌㄧˇㄇㄧˋ
    s = typed(engine, keys)
    s.near_typos = False
    s.open_candidates()
    plain = [c.text for c in s.candidates]
    s.close_candidates()
    s.near_typos = True
    s.open_candidates()
    listed = [c.text for c in s.candidates]
    assert "裡面" not in plain and "裡面" in listed
    i = listed.index("裡面")
    assert all(t in listed for t in plain) and listed.index(plain[1]) < i
    s.select(i)
    assert s.text == "裡面"


def test_down_right_after_a_pick_goes_on_to_the_next_word(engine):
    """Continuous picking (#10): ↓ after a pick opens the next word; after the last word it opens the same one; anything in
    between (here moving the insertion point) ends it."""
    s = typed(engine, KEYS_JIADIAN)
    s.caret_home()
    s.caret_right()  # after 這
    words = [g.text for g in s.segments()]
    assert words == ["這", "家電", "的"]
    s.open_candidates()
    assert s.current_segment().text == "這"
    s.select(0)
    s.open_candidates()
    assert s.current_segment().text == "家電" and s.candidates[0].text == "家電"
    s.select(next(i for i, c in enumerate(s.candidates) if c.text == "家店" or c.text == "家電"))
    s.open_candidates()
    assert s.current_segment().text == "的"
    s.select(0)
    s.open_candidates()
    assert s.current_segment().text == "的"  # the last word: opens it again
    s.close_candidates()
    # moving in between ends it
    s = typed(engine, KEYS_JIADIAN)
    s.caret_home()
    s.caret_right()
    s.open_candidates()
    s.select(0)
    s.caret_left()
    s.caret_right()
    s.open_candidates()
    assert s.current_segment().text == "這"


def _around(engine, before, after, keys):
    s = Session(engine)
    s.set_surroundings(before, after)
    for k in keys:
        s.type(k)
    return s.text


@pytest.mark.parametrize("before,after,keys,want", [
    ("I like appl", "", "e", "e"),  # appl + e = apple
    ("he", "lo world", "l", "l"),  # he + l + lo = hello
    ("pyth", "n", "o", "o"),
    ("我在用 githu", "", "b", "b"),
])
def test_a_letter_typed_into_an_english_word_stays_english(engine, before, after, keys, want):
    """#12: the letters around the composition in the document are taken in: when they and the typed letter form a known word,
    the letter stays English."""
    assert _around(engine, before, after, keys) == want


@pytest.mark.parametrize("before,keys", [
    ("", "e"),  # nothing around: as before
    ("hello", "e"),  # hello + e is not a word
    ("今天", "e"),
    ("the", "y4"),  # a whole syllable with its tone, right after an English word: Chinese as before
    ("in", "g4"),
])
def test_english_around_changes_nothing_when_no_word_is_formed(engine, before, keys):
    assert _around(engine, before, "", keys) == _around(engine, "", "", keys)


def _spaced_user(mode, habit=None):
    user = UserModel()
    user.spacing_mode = mode
    for _ in range(10 if habit is not None else 0):
        user._add(user.spacing, "spaced" if habit else "tight", 1.0)
    return user


def _spacing_text(engine, user, keys, before=None, after=""):
    s = Session(engine, user)
    if before is not None:
        s.set_surroundings(before, after)
    for k in keys:
        s.type(k)
    return s.text


@pytest.mark.parametrize("mode,habit,spaced,tight", [
    ("auto", False, "I like蘋果", "I like蘋果"),  # the habit drops the typed separator (as before)
    ("auto", True, "I like 蘋果", "I like 蘋果"),
    ("keep", False, "I like 蘋果", "I like蘋果"),  # as typed, whatever the habit
    ("always", None, "I like 蘋果", "I like 蘋果"),
    ("never", True, "I like蘋果", "I like蘋果"),
])
def test_spacing_setting_replaces_the_habit(engine, mode, habit, spaced, tight):
    """#5: zh_en_space chooses how spaces between Chinese and English are output."""
    pg = _keys(engine, "蘋果")
    user = _spaced_user(mode, habit)
    assert _spacing_text(engine, user, "I like " + pg) == spaced
    assert _spacing_text(engine, user, "I like" + pg) == tight


@pytest.mark.parametrize("mode,habit,want", [("auto", True, True), ("always", None, True), ("auto", None, False), ("keep", None, False),
                                             ("never", None, False)])
def test_space_next_to_the_document_text(engine, mode, habit, want):
    """#5: when spaces are added, the boundary with the text already in the document counts too (before and after)."""
    pg = _keys(engine, "蘋果")
    user = _spaced_user(mode, habit)
    assert _spacing_text(engine, user, pg, before="I like") == (" 蘋果" if want else "蘋果")
    assert _spacing_text(engine, user, pg, before="", after="is") == ("蘋果 " if want else "蘋果")
    assert _spacing_text(engine, user, pg, before="我喜歡") == "蘋果"  # same language: nothing
    assert _spacing_text(engine, user, "e", before="I like appl") == "e"  # a letter typed into a word (#12)


@pytest.mark.parametrize("typed,forms", [
    ("，", ["，", ",", "，"]),  # Ctrl+, : the only way to get a half-width comma in Chinese mode (, is ㄝ)
    ("。", ["。", ".", "。"]),
    ("？", ["？", "?", "/", "？"]),  # the / key: Ctrl+/, Shift+/, / (ㄥ)
    ("?", ["?", "/", "？", "?"]),
    ("《", ["《", "<", ",", "《"]),
    ("！", ["！", "!", "1", "！"]),
    ("？？", ["？？", "??", "//", "？？"]),  # consecutive marks change together
])
def test_tab_cycles_the_forms_of_a_punctuation_key(engine, typed, forms):
    """#6: Tab on punctuation goes through the forms of the key it was typed with."""
    s = Session(engine)
    for k in _keys(engine, "蘋果") + typed:
        s.type(k)
    got = [s.text]
    for _ in forms[1:]:
        s.toggle_raw()
        got.append(s.text)
    assert got == ["蘋果" + f for f in forms]


def test_tab_on_a_bopomofo_key_keeps_its_cycle(engine):
    s = Session(engine)
    for k in _keys(engine, "蘋果") + ",":
        s.type(k)
    got = [s.text]
    for _ in range(3):
        s.toggle_raw()
        got.append(s.text)
    assert got[1:3] == ["蘋果,", "蘋果ㄝ"]  # Chinese -> keys -> Bopomofo, as before


def test_a_selected_range_lists_its_keys_and_zhuyin_on_page_two(engine):
    s = _typed(engine, _keys(engine, "我們今天"))
    for _ in range(3):
        s.shrink()  # a range that is not one word
    s.open_candidates()
    kinds = {c.kind: i for i, c in enumerate(s.candidates)}
    assert "zhuyin" in kinds and "raw" in kinds
    if len(s.candidates) > PAGE_SIZE:
        assert {kinds["raw"], kinds["zhuyin"]} == {PAGE_SIZE, PAGE_SIZE + 1}


def test_the_caret_is_always_right_after_the_selection(engine):
    """而偶 selected whole with Shift+←, then ←: the very start, nothing selected (it became 「而」).
    Shift+→ past the insertion point carries it along; at the very start, Shift+← selects nothing."""
    s = typed(engine, "-.")
    s.shrink()
    assert s.selection == (0, 2)
    s.caret_left()
    assert s.selection is None and s.caret_pos() == 0 and s.current_segment() is None
    s.shrink()
    assert s.selection is None
    s.extend()  # 而偶 stayed one word (it was selected), so the whole word
    assert s.selection == (0, 2) and s.caret_pos() == 2
    s = typed(engine, "-.")
    s.caret_home()
    s.extend()
    assert s.selection == (0, 1) and s.caret_pos() == 1
    s.extend()
    assert s.selection == (0, 2) and s.caret_pos() == 2
    s.shrink()
    assert s.selection == (0, 1) and s.caret_pos() == 1
    s.caret_right()
    assert s.selection is None and s.caret_pos() == 1
    s = typed(engine, KEYS_JIADIAN)
    s.caret_left()
    caret = s.caret_pos()
    s.shrink()
    s.extend()
    s.extend()
    assert s.selection[1] == s.caret_pos() > caret


def test_a_selected_range_stays_one_word_when_the_caret_moves(engine):
    """測試而>, 而> selected with Shift+←: after ← and → it is still one segment. A word cut while passing (測|試) is whole again."""
    from monkime.reverse import sentence_to_keys

    keys = sentence_to_keys("測試", engine.dict) + "->"
    s = typed(engine, keys)
    s.shrink()
    assert s.selection == (5, 7)
    s.caret_left()
    s.caret_right()
    assert [g.text for g in s.segments()] == ["測試", "而>"]
    s.caret_home()
    s.caret_end()
    assert [g.text for g in s.segments()] == ["測試", "而>"]
