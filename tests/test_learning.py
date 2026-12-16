import math

from monkime.engine import Segment
from monkime.learning import UserModel


def test_learns_word_before_punctuation():
    u = UserModel()
    segs = [Segment(0, 3, "嘛", "zh", ("ㄇㄚ˙",)), Segment(3, 4, "！", "raw")]
    for _ in range(3):
        u.observe_commit(segs)
    assert u.adjust("嘛", Segment(3, 4, "！", "raw")) < 0  # often typed "嘛！": gets a bonus afterwards
    assert u.adjust("嗎", Segment(3, 4, "！", "raw")) == 0


def test_rare_word_gains_more_than_a_common_one():
    u = UserModel()
    cost = {"的": 4.0, "猴子": 13.0}
    u.general = cost.get
    segs = [Segment(0, 2, "的", "zh", (), 0.0), Segment(2, 6, "猴子", "zh", (), 0.0)]
    u.observe_commit(segs)
    common, rare = (-u.adjust(None, s) for s in segs)
    assert rare > 10 * common > 0
    assert -u.adjust("的", segs[1]) > rare  # and more after the same word
    # the gain is the ratio of the two probabilities, so it never makes the word certain
    assert math.exp(-(cost["猴子"] - rare)) < 1


def test_settings_of_another_version_load():
    u = UserModel()
    data = u.to_json()
    data["config"] |= {"uni_scale": 1.2, "from_the_future": 1, "accept_weight": 0.4}
    assert UserModel.from_json(data).config.accept_weight == 0.4


def _stm_model(**cfg):
    from monkime.learning import LearnConfig

    u = UserModel(LearnConfig(stm=True, **cfg))
    u.general = lambda w: 12.0
    return u


def _plain_model():
    u = UserModel()
    u.general = lambda w: 12.0
    return u


def _commits(u, scopes):
    words = [Segment(0, 2, "猴子", "zh", (), 9.0), Segment(2, 4, "香蕉", "zh", (), 9.0)]
    for i, scope in enumerate(scopes):
        u.set_scope(*scope)
        u.observe_commit(words[: 1 + i % 2], manual={0} if i % 3 == 0 else set())


def test_short_term_memory_moved_at_once_is_the_same_as_without():
    scopes = [("a", "t1")] * 3 + [("b", "t2")] * 2 + [("a", "t1")]
    plain, stm = _plain_model(), _stm_model(stm_half_life=0, stm_boost=1.0, stm_keep=1.0)
    _commits(plain, scopes)
    _commits(stm, scopes)
    for scope in (("a", "t1"), ("b", "t2"), ("c", "")):
        plain.set_scope(*scope)
        stm.set_scope(*scope)
        for prev, seg in ((None, Segment(0, 2, "猴子", "zh", (), 9.0)), ("猴子", Segment(2, 4, "香蕉", "zh", (), 9.0))):
            assert math.isclose(plain.adjust(prev, seg), stm.adjust(prev, seg), rel_tol=1e-9)


def test_short_term_memory_counts_more_now_and_moves_to_long_term():
    seg = Segment(0, 2, "猴子", "zh", (), 9.0)
    u = _stm_model(stm_half_life=5, stm_boost=3.0, stm_keep=1.0)
    u.set_scope("a", "t1")
    u.observe_commit([seg], manual={0})
    fresh = u.adjust(None, seg)
    plain = _plain_model()
    plain.set_scope("a", "t1")
    plain.observe_commit([seg], manual={0})
    assert fresh < plain.adjust(None, seg)  # counts more while in short-term memory
    u.set_scope("b", "t2")  # another session: only what has been consolidated
    assert u.adjust(None, seg) > fresh
    for _ in range(100):
        u.observe_commit([Segment(0, 2, "香蕉", "zh", (), 9.0)])
    assert not u.stm.has(u._stm_session(), "uni", "猴子")
    now = sum(v * u.decay ** (u.clock - t) for v, t in u.uni.data["猴子"].values())
    # stm_keep 1: everything ends up in long-term memory (what moved later has decayed less there)
    assert 3.0 * u.decay ** (u.clock - 1) <= now <= 3.0
