import pytest

from monkime import Dictionary, Engine, EnglishLexicon
from monkime.engine import Constraint, Segment
from monkime.learning import UserModel
from monkime.session import PAGE_SIZE, Session


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine(Dictionary.load(), EnglishLexicon.load())


def typed(engine, keys, user=None) -> Session:
    s = Session(engine, user)
    for k in keys:
        s.type(k)
    return s


KEYS_JIADIAN = "5k4ru8 2u042k7"  # 這家店的 -> 預設轉成「這家電的」


def test_constraint_forces_text(engine):
    assert engine.convert(KEYS_JIADIAN)[0].text == "這家電的"
    # 把 ㄉㄧㄢˋ 固定成「店」
    c = Constraint(7, 11, "店")
    assert engine.convert(KEYS_JIADIAN, constraints=[c])[0].text == "這家店的"


def test_shrink_then_select(engine):
    s = typed(engine, KEYS_JIADIAN)
    s.caret_left()  # 插入點在「家電」後面：選中的字是「電」
    assert s.current_segment().text == "家電"
    s.shrink()  # 第一下 Shift+←：先縮成「電」
    assert s.selection == (7, 11) and s.current_segment().start == 7
    s.open_candidates()
    idx = next(i for i, c in enumerate(s.candidates) if c.text == "店")
    s.select(idx)
    assert (7, 11, "店") in [(x.start, x.end, x.text) for x in s.segments()]
    assert s.best.text == "這家店的"
    assert s.selection is None  # 選完就結束選取


def test_select_anchor_stays_an_end(engine):
    """錨點（插入點前的字）一定是範圍的一端：往一邊包，反方向先縮回錨點，再往另一邊包。"""
    s = typed(engine, KEYS_JIADIAN)
    s.caret_left()  # 錨點「電」(7, 11)
    steps = []
    for op in "LLRRRL":
        (s.shrink if op == "L" else s.extend)()
        steps.append(s.selection)
    assert steps == [(7, 11), (3, 11), (7, 11), (7, 14), (7, 14), (7, 11)]  # 右邊到底就不動
    s.shrink()
    s.shrink()
    assert s.selection == (0, 11)
    s.shrink()
    assert s.selection == (0, 11)  # 左邊到底


def test_select_first_press_on_single_char_moves_at_once(engine):
    s = typed(engine, KEYS_JIADIAN)  # 插入點在最後：錨點「的」本來就是一個分段
    s.shrink()
    assert s.selection == (7, 14)


def test_select_range_that_is_not_a_word(engine):
    """範圍不是一個詞（這家電）：整句照常轉，選字清單是整段的轉換，選了拆回各分段固定。"""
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
    s.pick_commit()  # 沒移動 = 取消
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
    # 空白緊接在沒打聲調的注音鍵後面通常是一聲（未知），但前面是英文字時是分隔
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
    user = UserModel()
    keys = "rup wu0 "  # 今天
    for _ in range(2):
        s = typed(engine, keys, user)
        s.constraints = [Constraint(0, 4, "金"), Constraint(4, 8, "天")]
        s.manual = {(0, 4), (4, 8)}
        s._changed()
        s.commit()
    assert any(e.word == "金天" for es in user.words.values() for e in es)
    assert any(c.text == "金天" for c in engine.span_candidates(keys, 0, 8, scorer=user))
    assert typed(engine, keys, user).best.text == "金天"


def test_forget(engine):
    user = UserModel()
    user.add_word("金天", ("ㄐㄧㄣ", "ㄊㄧㄢ"))
    assert typed(engine, "rup wu0 ", user).engine.span_candidates("rup wu0 ", 0, 8, scorer=user)
    user.forget("金天")
    assert not any(c.text == "金天" for c in engine.span_candidates("rup wu0 ", 0, 8, scorer=user))


def test_app_specific_habit():
    """只在程式 B 大量出現的詞，在程式 A 只打折算入；全域習慣則各程式都算。"""
    from monkime.engine import Segment

    user = UserModel()
    seg = Segment(0, 1, "龍", "zh")
    other = Segment(0, 1, "的", "zh")
    for _ in range(30):  # A、B 打字量相同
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
    assert in_b < in_a  # 在 B 加分較多（成本較低）
    assert general_in_a < in_a  # 「的」是全域習慣，在 A 也充分加分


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
    assert back.adjust("家", seg) == pytest.approx(user.adjust("家", seg))
    assert back.words.keys() == user.words.keys()


# ---- 中英交界空白 ----


def test_boundary_required_vs_free(engine):
    from monkime.spacing import find_boundaries

    keys = "YT g;4"  # YT上：空白兩側都是字母，必要分隔
    segs = engine.convert(keys)[0].segments
    assert [b.required for b in find_boundaries(segs, keys)] == [True]
    keys = "2k7 meeting"  # 的 meeting：聲調鍵後的空白是自由選擇
    segs = engine.convert(keys)[0].segments
    assert [b.required for b in find_boundaries(segs, keys)] == [False]


def test_learn_no_space_habit(engine):
    user = UserModel()
    assert typed(engine, "YT g;4", user).text == "YT 上"  # 沒資料：照打的輸出
    for _ in range(3):
        typed(engine, "2k7meeting", user).commit()  # 自由交界都不加空白
    assert typed(engine, "YT g;4", user).text == "YT上"


def test_learn_space_habit_auto_insert(engine):
    user = UserModel()
    assert typed(engine, "2k7meeting", user).text == "的meeting"
    for _ in range(6):
        typed(engine, "2k7 meeting", user).commit()  # 自由交界都加空白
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


# ---- 簡拼與學過的詞不被截斷 ----


def test_abbrev_basic(engine):
    # ㄐㄊ -> 今天（2 字以上的詞才查）
    assert any(s.text == "今天" for s in engine.abbrev_edges("rw", cap=None)[0])
    assert engine.abbrev_edges("r", cap=None)[0] == []


def test_learned_word_survives_cap(engine):
    """學過的詞即使在同音詞裡排名很後面，也要能進解碼（否則學了也沒用）。"""
    user = UserModel()
    keys = "rw"
    cands = engine.abbrev_edges(keys, cap=None)[0]
    rare = cands[-1].text  # 排最後的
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


# ---- 打錯校正 ----


def _typo_seg(engine, keys, word):
    cands = engine.convert(keys, n=20)
    seg = next(s for c in cands for s in c.segments if s.text == word and s.typo)
    return cands, seg


def test_typo_omission_corrected(engine):
    cands, seg = _typo_seg(engine, "rp wu0 ", "今天")  # ㄐㄣ：漏打 ㄧ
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
    assert 1.0 < user._typo_bonus(seg) <= seg.typo_cost  # 降低懲罰，但不會比照打還便宜
    exact = engine.convert("rup wu0 ")[0].segments[0]
    assert seg.cost + user.adjust(None, seg) >= exact.cost + user.adjust(None, exact)
    # 同一種錯誤模式在別的詞上也稍微降低
    _, other = _typo_seg(engine, "vp ", "新")  # ㄒㄣ：漏打 ㄧ
    assert user.adjust(None, other) < 0


def test_typo_rejection_only_penalizes_the_correction(engine):
    user = UserModel()
    _, seg = _typo_seg(engine, "rp wu0 ", "今天")
    user.observe_commit([], rejected=[(None, seg)])
    assert user.adjust(None, seg) > 0
    exact = engine.convert("rup wu0 ")[0].segments[0]
    assert user.adjust(None, exact) == 0.0  # 照打的「今天」不受影響


def test_typo_habit_roundtrip(engine, tmp_path):
    user = UserModel()
    _, seg = _typo_seg(engine, "rp wu0 ", "今天")
    user.observe_commit([seg])
    user.save(tmp_path / "u.json")
    loaded = UserModel.load(tmp_path / "u.json")
    assert loaded.adjust(None, seg) == pytest.approx(user.adjust(None, seg))




def test_retype_learns_typo_habit(engine):
    user = UserModel()
    _, seg = _typo_seg(engine, "rp wu0 ", "今天")  # 之後打錯時要校正成的分段
    assert user._typo_bonus(seg) == 0.0
    s = typed(engine, "rp", user)  # ㄐㄣ：漏打 ㄧ
    s.backspace()  # 發現了，刪掉 ㄣ
    for k in "up wu0 ":
        s.type(k)
    assert s.commit() == "今天"
    assert user._typo_bonus(seg) > 0  # 學到「今天」會漏打 ㄧ


def test_retype_different_word_learns_nothing(engine):
    user = UserModel()
    s = typed(engine, "ji3", user)  # 我
    for _ in range(3):
        s.backspace()
    for k in "rup wu0 ":
        s.type(k)
    s.commit()
    assert not user.typo_pat.data and not user.typo_word.data


# ---- 線上新詞：頻率校準、移除、清理 ----


def _learn_jintian(engine, user, times=2):
    for _ in range(times):
        s = typed(engine, "rup wu0 ", user)
        s.constraints = [Constraint(0, 4, "金"), Constraint(4, 8, "天")]
        s.manual = {(0, 4), (4, 8)}
        s._changed()
        s.commit()


def test_auto_word_starts_low_and_is_marked(engine):
    user = UserModel()
    _learn_jintian(engine, user)
    assert "金天" in user.auto_words
    e = next(e for es in user.words.values() for e in es if e.word == "金天")
    assert e.freq == user.config.new_word_freq < user.config.phrase_word_freq
    assert user._effective(user.uni, "金天") > 0  # 手選證據記成使用次數


def test_auto_word_removed_after_rejections(engine):
    user = UserModel()
    _learn_jintian(engine, user)
    wrong = Segment(0, 8, "金天", "zh", ("ㄐㄧㄣ", "ㄊㄧㄢ"))
    right = Segment(0, 8, "今天", "zh", ("ㄐㄧㄣ", "ㄊㄧㄢ"))
    for i in range(10):
        if "金天" not in user.auto_words:
            break
        user.observe_commit([right], manual={0}, rejected=[(None, wrong)])
    assert "金天" not in user.auto_words
    assert i <= 5  # 被改掉幾次就移除，不必等很久


def test_explicit_word_not_auto_removed(engine):
    user = UserModel()
    user.add_word("金天", ("ㄐㄧㄣ", "ㄊㄧㄢ"))
    assert "金天" not in user.auto_words
    seg = Segment(0, 8, "金天", "zh")
    for _ in range(5):
        user.observe_commit([], rejected=[(None, seg)])
    assert any(e.word == "金天" for es in user.words.values() for e in es)


def test_prune_unused_auto_words(engine):
    user = UserModel()
    _learn_jintian(engine, user)
    user.clock += user.config.half_life * 12  # 很久沒用
    user.prune()
    assert "金天" not in user.auto_words


def _typed(engine, keys):
    s = Session(engine, UserModel())
    for k in keys:
        s.type(k)
    return s


def test_caret_moves_by_syllable_and_replaces_wrong_syllable(engine):
    s = _typed(engine, "ji3ru0 ")  # 我間：第二個字打錯了，想打「我們」
    assert s.units() == [0, 3, 7]
    assert [(g.start, g.end) for g in s.segments()] == [(0, 3), (3, 7)]
    s.caret_left()
    assert s.caret_pos() == 3
    s.caret_right()
    assert s.caret is None
    s.backspace()  # 在最後面、打完聲調：整個字刪掉（像一般注音）
    assert s.keys == "ji3"
    for k in "ru0":
        s.type(k)
    s.backspace()  # 還沒打聲調（0 是 ㄢ）：一次刪一個鍵
    assert s.keys == "ji3ru"
    s.type("0")
    s.caret_left()  # 回到「我」後面
    assert s.caret_pos() == 3
    for k in "a":
        s.type(k)  # 插入
    assert s.keys == "ji3aru0" and s.caret_pos() == 4


def test_backspace_in_middle_deletes_whole_syllable(engine):
    s = _typed(engine, "su3cl3ji3")  # 你好我（「你好」是一個詞）
    assert s.units() == [0, 3, 6, 9]
    assert [(g.start, g.end) for g in s.segments()] == [(0, 6), (6, 9)]
    s.caret_home()
    s.caret_right(word=False)  # Ctrl+方向鍵一次一個字
    assert s.caret_pos() == 3
    s.caret_home()
    s.caret_right()  # 方向鍵一次一個詞：跳過「你好」
    assert s.caret_pos() == 6
    s.backspace()  # 句中、在詞的邊界：退格刪掉整個「你好」
    assert s.keys == "ji3" and s.caret_pos() == 0
    s.delete_forward()  # Delete 刪掉後面的「我」
    assert s.keys == ""


def test_delete_inside_word_removes_one_syllable(engine):
    s = _typed(engine, "su3cl3ji3")  # 你好我
    s.caret_home()
    s.caret_right(word=False)  # Ctrl+→ 停在「你」「好」之間（詞中間）
    s.backspace()  # 詞中間：只刪一個字
    assert s.keys == "cl3ji3" and s.caret_pos() == 0
    s = _typed(engine, "su3cl3ji3")
    s.caret_home()
    s.caret_right(word=False)
    s.delete_forward()  # 詞中間：Delete 只刪「好」
    assert s.keys == "su3ji3"


def test_editing_keeps_constraints_outside(engine):
    s = _typed(engine, "su3cl3ji3")
    s.cursor = 0
    s.open_candidates()
    s.select(0)
    fixed = [(c.start, c.end) for c in s.constraints]
    s.caret_end()
    s.type("a")  # 在後面打字：前面選過的字不動
    assert [(c.start, c.end) for c in s.constraints] == fixed
    s.caret_home()
    s.type("j")  # 在最前面插入：約束跟著往後移
    assert [(c.start + 0, c.end) for c in s.constraints] == [(a + 1, b + 1) for a, b in fixed]


def test_typing_after_selected_last_segment_does_not_extend_it(engine):
    s = _typed(engine, "su3")
    s.open_candidates()
    s.select(1)
    before = [(c.start, c.end, c.text) for c in s.constraints]
    s.type("c")
    assert [(c.start, c.end, c.text) for c in s.constraints] == before


def test_raw_keys_last_on_first_page(engine):
    s = _typed(engine, "1.")  # 會被當成 ㄅㄡ
    s.open_candidates()
    assert s.candidates[8].text == "1."
    s.select(8)
    assert s.text == "1."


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
    # 切換：中文 → 按鍵原樣 → 注音 → 中文
    s = typed(engine, "1qa")
    s.cursor = 0
    first = s.text
    seen = []
    for _ in range(3):
        s.toggle_raw()
        seen.append(s.text)
    assert seen == ["1qa", "ㄅㄆㄇ", first]


def test_zhuyin_segment_lists_itself_first(engine):
    # 換成注音之後再選字：目前的文字在第一個，第二個起是中文（按住 Alt 選回「為」不會被當成沒動）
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
    # 沒有聲調鍵可以切的一個音節，也要能縮短（以前「追」切不開）
    s = typed(engine, "jo5 ")
    s.constraints = [Constraint(0, 4, "追")]
    s._changed()
    s.cursor = 0
    s.shrink()
    assert len(s.segments()) >= 2


def test_retyping_in_middle_keeps_far_segments(engine):
    s = _typed(engine, "u06ru.4g/ au/4fu3m06")  # 研究生命起源：把「命」刪掉重打
    before = s.text
    s.caret_left(word=False)
    s.caret_left(word=False)
    s.backspace()
    for k in "au/4":
        s.type(k)
    assert s.text.startswith(before[:2]) and s.text.endswith(before[-2:])


def test_single_char_typo_candidates(engine):
    """單字打成另一個合法音節（ㄨˇ「五」其實要 ㄨㄛˇ「我」）：首選不改，選字清單第一頁找得到，選了會記下校正。"""
    from monkime.pime.service import _cand_label

    s = _typed(engine, "j3")
    assert s.text == "五"
    s.cursor = 0
    s.open_candidates()
    texts = [c.text for c in s.candidates]
    i = texts.index("我")
    assert 5 <= i < PAGE_SIZE and texts[:5] == [c.text for c in s.candidates[:5] if not c.typo]
    assert _cand_label(s.candidates[i], engine) == "我（ㄨㄛˇ）"
    s.select(i)
    assert s.text == "我" and s.segments()[0].typo
    # 聲調打錯的單字也列出來，讀音顯示正確的聲調
    s = _typed(engine, "2k6")  # ㄉㄜˊ
    s.cursor = 0
    s.open_candidates()
    labels = [_cand_label(c, engine) for c in s.candidates]
    assert "的（ㄉㄜ˙）" in labels[:PAGE_SIZE]
    # 多字詞的聲調校正：讀音標在對的字上
    s = _typed(engine, "ji3vu;3")
    s.cursor = 0
    s.open_candidates()
    assert any(_cand_label(c, engine) == "我向（ㄨㄛˇㄒㄧㄤˋ）" for c in s.candidates)
