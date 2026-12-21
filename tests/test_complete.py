from monkime import Dictionary, Engine, EnglishLexicon
from monkime.completion import en_prefix
from monkime.learning import UserModel
from monkime.pime.keys import VK_TAB
from monkime.pime.service import MonkimeService
from monkime.reverse import sentence_to_keys
from monkime.session import Session

import pytest

from test_pime import char_ev, ev, press, type_keys


@pytest.fixture(scope="module")
def engine() -> Engine:
    # without the candidates grown from everyday text (corpus_words.tsv): these tests learn words the dictionary lacks (改完, 副本攻略)
    # from the user's typing alone
    e = Engine(Dictionary.load(corpus_words=None), EnglishLexicon.load())
    e._candidates = {}
    return e


def test_en_prefix():
    assert en_prefix("src/monkime/eng") == "eng"  # path: take the last segment
    assert en_prefix("看 set_pro") == "set_pro"
    assert en_prefix("中文") == ""


def test_service_tab_accepts_completion(engine):
    engine.set_project_words(["set_project_words"])
    try:
        svc = MonkimeService(Session(engine, UserModel()), app_lookup=lambda: "test.exe")
        type_keys(svc, "set_pro")
        assert svc.spell.shown == "set_project_words　Tab"  # the hint is sent only when it changes; it appears once "set" has been typed
        eaten, r = press(svc, ev(VK_TAB))
        assert eaten and r["compositionString"] == "set_project_words" and r["spellHint"] == ""
        svc.cfg.complete_en = False
        press(svc, ev(0x1B))  # Esc
        type_keys(svc, "set_pro")
        assert svc.spell.shown == ""
    finally:
        engine.set_project_words([])


@pytest.mark.parametrize("ghost", [False, True])
def test_esc_closes_the_hint_before_the_composition(engine, ghost):
    svc = MonkimeService(Session(engine, UserModel()), app_lookup=lambda: "test.exe")
    svc.ghost = ghost
    esc = ev(0x1B, down=(0x1B,))
    type_keys(svc, "tomor")
    assert svc._complete == "row"
    eaten, r = press(svc, esc)
    assert eaten and r["compositionString"] == "tomor" and "compositionGhost" not in r and svc.spell.shown == ""
    press(svc, esc)  # held down: the composition stays
    assert svc.s.text == "tomor"
    press(svc, ev(0x1B), up=True)
    type_keys(svc, "r")
    assert svc._complete == "ow"  # typing on brings the hint back
    press(svc, esc)
    press(svc, ev(0x1B), up=True)
    _, r = press(svc, esc)
    assert r["compositionString"] == "" and not svc.composing


def test_user_words_are_completed(engine):
    """One word list for completion as for conversion: a word the user added is in it, by its reading. (Its prior is what
    composing it costs, so it is offered once the user types it: test_collocations_typed_are_completed.)"""
    from monkime.bopomofo import parse_syllable

    u = UserModel()
    s = Session(engine, u)
    word, rd = "猴子輸入法", ("ㄏㄡˊ", "ㄗ˙", "ㄕㄨ", "ㄖㄨˋ", "ㄈㄚˇ")
    assert not any(e.word == word for es in engine.dict.by_bases.values() for e in es)
    s.type(sentence_to_keys("猴子輸入", engine.dict))
    h = s.chinese_hint()
    assert h is None or h[2] != word
    assert u.add_own_word(word, rd)
    assert s.zh_lexicon() is s.zh_lexicon()  # built again only when the user's words change
    bases = tuple(parse_syllable(r)[0] for r in rd)
    assert s.zh_lexicon().p("".join(b + " " for b in bases)) > 0 and engine.zh_words.p("".join(b + " " for b in bases)) == 0


def test_collocations_typed_are_completed(engine):
    """What the user types together (副本 + 攻略, not a word of the dictionary) is completed, with the characters typed, once it
    has come often enough: P = n / (n + K) (no corpus prior for it), calibrated, against what a wrong hint costs (hint_cost):
    the more a wrong one costs, the more times it takes."""
    from monkime.completion import learn_chinese, zh_segments

    def first_shown(cost: float) -> int:
        u = UserModel()
        u.completion.session_layer = False  # (the session layer: below)
        u.completion.hint_cost = cost
        s = Session(engine, u)
        for n in range(1, 9):
            s.reset()
            s.type(sentence_to_keys("副本", engine.dict))
            h = s.chinese_hint()
            if h is not None and h[2] == "副本攻略":
                return n
            s.reset()
            s.type(sentence_to_keys("副本攻略", engine.dict))
            segs = list(s.segments())
            assert "".join(g.text for g in segs) == "副本攻略" and len(segs) == 2
            s.commit()
            learn_chinese(u.completion, s.zh_lexicon(), zh_segments(segs))
        return 99

    cheap, dear = first_shown(2.0), first_shown(16.0)
    assert 1 < cheap < dear < 99  # (not before it was typed)


def test_session_layer_of_completion(engine):
    """What this session turned out to type at a key counts more in it (session layer, weight learned): 副本攻略 typed three times
    in one session is completed there; in a new session only the user's counts are left, and they are not enough yet. Undo takes
    the session's count back too."""
    from monkime.completion import SESSION_WEIGHTS, learn_chinese, zh_segments

    u = UserModel()
    u.completion.session_ll = [0.0] * (len(SESSION_WEIGHTS) - 1) + [5.0]  # (as if the user's evidence said: a strong layer)
    u.completion.hint_cost = 16.0  # (twice is not enough for the user's counts alone at this cost)
    s = Session(engine, u)

    def hint() -> str | None:
        s.reset()
        s.type(sentence_to_keys("副本", engine.dict))
        h = s.chinese_hint()
        return h[2] if h is not None else None

    undo = []
    for _ in range(3):
        s.reset()
        s.type(sentence_to_keys("副本攻略", engine.dict))
        segs = list(s.segments())
        s.commit()
        undo = learn_chinese(u.completion, s.zh_lexicon(), zh_segments(segs))
    assert hint() == "副本攻略"
    for f in reversed(undo):
        f()
    key = "zh:ㄈㄨ ㄅㄣ "
    assert u.completion.sessions[u._session_key()][key]["ㄈㄨ ㄅㄣ ㄍㄨㄥ ㄌㄩㄝ "] == 2.0
    u.set_session("another")
    assert hint() != "副本攻略"


def test_completion_session_weight_is_learned():
    """Outcomes that repeat in a session raise the weight; outcomes that differ from what the session typed lower it."""
    from monkime.completion import CompletionModel

    def run(same: bool) -> float:
        m = CompletionModel()
        start = m.weight()
        for i in range(8):
            m.observe_chain("ㄈㄨ ㄅㄣ ", "ㄍㄨㄥ ㄌㄩㄝ " if same else f"ㄒ{i} ")
        return m.weight() - start

    assert run(True) > 0 > run(False)


def test_phrase_table_learned_undone_and_forgotten(engine):
    from monkime.engine import Segment

    def segs(*ws):
        return [Segment(i, i + 1, w, "zh" if not w.isdigit() else "raw", (), 0.0) for i, w in enumerate(ws)]

    u = UserModel()
    u.observe_commit(segs("我", "覺得", "應該", "123", "可以", "了"))
    assert set(u.tri.data) == {("我", "覺得", "應該"), ("覺得", "應該", ""), ("可以", "了", "")}
    assert u.next_after_two("我", "覺得")[0][0] == "應該"
    u.undo_last_commit()
    assert u.next_after_two("我", "覺得") == []
    u.observe_commit(segs("我", "覺得", "應該"))
    u.forget("覺得")
    assert not any(u.tri.data.values())


# ---- Tab turns the segment into symbols (Session.symbol_fix) ----

def service(engine, **picks):
    user = UserModel()
    user.symbol_picks.update(picks.get("picks", {}))
    return MonkimeService(Session(engine, user), app_lookup=lambda: "test.exe")


def test_tab_offers_punctuation_read_as_chinese(engine):
    svc = service(engine)
    type_keys(svc, "a..b")
    assert svc.s.text != "a..b" and svc.spell.shown == "a..b　Tab"
    eaten, r = press(svc, ev(VK_TAB))
    assert eaten and r["compositionString"] == "a..b" and r["spellHint"] == ""
    svc = service(engine)
    type_keys(svc, "5..")
    assert svc.spell.shown == "..　Tab"
    press(svc, ev(VK_TAB))
    assert svc.s.text.endswith("..")


@pytest.mark.parametrize("keys", ["..", "su3cl3..", "5j/", "5.", "y.3", "su3cl3"])  # ... offers … (combos.py)
def test_no_symbol_hint_when_nothing_to_change(engine, keys):
    svc = service(engine)
    type_keys(svc, keys)
    assert svc.spell.shown == ""


def test_tab_offers_an_emoji_the_user_picks(engine):
    keys = sentence_to_keys("讚", engine.dict)
    for n, shown in ((0, ""), (1, "👍　Tab")):  # picked once is enough
        svc = service(engine, picks={"👍": n} if n else {})
        type_keys(svc, keys)
        assert svc.s.text == "讚" and svc.spell.shown == shown
    press(svc, ev(VK_TAB))
    assert svc.s.text == "👍" and svc.spell.shown == ""
    svc.cfg.symbols = False
    press(svc, ev(0x1B))
    type_keys(svc, keys)
    assert svc.spell.shown == ""


def test_symbol_hint_stops_after_two_refusals(engine):
    svc = service(engine, picks={"👍": 3})
    keys = sentence_to_keys("讚", engine.dict)
    for shown in ("👍　Tab", "👍　Tab", ""):
        type_keys(svc, keys)
        assert svc.spell.shown == shown
        press(svc, ev(0x0D))  # Enter: committed as it was
        assert svc.spell.shown == ""


def test_completion_and_fix_at_the_same_time(engine):
    """termina: terminal is both the completion (a word the user typed before) and the spelling correction."""
    svc = service(engine)
    svc.s.user.add_en_word("terminal")
    keys = sentence_to_keys("在", engine.dict)
    type_keys(svc, keys)
    for k in "terminal":
        type_keys(svc, k)
        assert svc.s.text.startswith("在")
    assert svc.s.text == "在terminal"


def test_a_failing_hint_does_not_touch_the_composition(engine, monkeypatch):
    svc = service(engine)
    monkeypatch.setattr(svc.s, "chinese_hint", lambda: 1 / 0)
    type_keys(svc, "su3cl3")
    assert svc.s.text == "你好" and svc.spell.shown == ""


def test_what_came_after_a_run_is_chained(engine):
    """A phrase typed often (感謝各位的協助, longer than MAX_RUN) is completed one run after another: once 感謝各位 is typed, what
    came after it (的協助) is offered with nothing of it typed, once it came often enough (P = n / (n + K), the prior all on STOP,
    calibrated). It is taken back with the commit's undo."""
    from monkime.completion import CHAIN, MAX_RUN, learn_chinese, reading

    def seg(start, syls, text):
        return (start, syls.split(), text)

    phrase = [seg(0, "ㄍㄢ ㄒㄧㄝ", "感謝"), seg(4, "ㄍㄜ ㄨㄟ", "各位"), seg(8, "ㄉㄜ", "的"), seg(10, "ㄒㄧㄝ ㄓㄨ", "協助")]
    assert sum(len(p[1]) for p in phrase) > MAX_RUN
    u = UserModel()
    u.completion.session_layer = False  # (the user's counts alone)
    s = Session(engine, u)
    first, after = reading("ㄍㄢ ㄒㄧㄝ ㄍㄜ ㄨㄟ".split()), reading("ㄉㄜ ㄒㄧㄝ ㄓㄨ".split())
    undos, n = [], 0
    while u.completion.suggest_chain(first) is None:
        n += 1
        assert n <= 6
        undos = learn_chinese(u.completion, s.zh_lexicon(), phrase)
    assert n > 1 and u.completion.suggest_chain(first).word == after
    assert u.completion.text_of(after) == "的協助"
    s.reset()
    s.type(sentence_to_keys("感謝各位", engine.dict))
    h = s.chinese_hint()
    assert h is not None and h[0] == len(s.keys) and h[1] == "" and h[2] == "的協助" and h[3] == ""
    s.apply_zh_completion(h[0], h[2])  # Tab
    assert s.text == "感謝各位的協助"
    for undo in reversed(undos):
        undo()
    assert u.completion.mine(CHAIN + first)[after] == pytest.approx(n - 1)
    assert u.completion.suggest_chain(first) is None
