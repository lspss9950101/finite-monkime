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


def _model(**cfg):
    from monkime.learning import LearnConfig

    u = UserModel(LearnConfig(**cfg))
    u.general = lambda w: 12.0
    return u


def _commits(u, scopes):
    words = [Segment(0, 2, "猴子", "zh", (), 9.0), Segment(2, 4, "香蕉", "zh", (), 9.0)]
    for i, scope in enumerate(scopes):
        u.set_scope(*scope)
        u.observe_commit(words[: 1 + i % 2], manual={0} if i % 3 == 0 else set())


def test_session_layer_counts_in_its_session_and_is_undone():
    seg = Segment(0, 2, "猴子", "zh", (), 9.0)
    u = _model(session_gamma_uni=3000.0)
    plain = _model(session_layer=False)
    for m in (u, plain):
        m.set_scope("a", "t1")
        m.observe_commit([seg])
    assert u.adjust(None, seg) < plain.adjust(None, seg)  # likelier in the session it was typed in
    u.set_scope("b", "t2")  # another session: only the user's own counts
    plain.set_scope("b", "t2")
    assert math.isclose(u.adjust(None, seg), plain.adjust(None, seg), rel_tol=1e-9)
    u.set_scope("a", "t1")
    u.observe_commit([Segment(0, 2, "香蕉", "zh", (), 9.0)])
    u.undo_last_commit()
    assert u.session_counts.get(u._session_key(), "uni", "香蕉") == 0
    assert u.session_counts.get(u._session_key(), "uni", "猴子") == 1


def test_session_layer_weight_is_learned_from_the_choices():
    """The N-best of each sentence and what was sent: a user whose choices follow what this session typed moves the weight up,
    one whose choices go against it moves it down; undo takes the evidence back."""
    from monkime.learning import SESSION_WEIGHTS

    monkey, throat = Segment(0, 2, "猴子", "zh", (), 9.0), Segment(0, 2, "喉子", "zh", (), 9.0)

    def choice(label):  # both 9.0 without the user model; the costs given are with it, as it is now
        def cost(u, seg):
            return 9.0 + u.adjust(None, seg)
        return lambda u: (None, [([monkey], cost(u, monkey)), ([throat], cost(u, throat))], label)

    def run(follows: bool):
        u = _model()
        u.set_scope("a", "t1")
        start = u.session_weights()[0]
        for _ in range(6):
            u.observe_commit([monkey])  # typed in this session
            u.observe_commit([monkey if follows else throat], choice=choice(0 if follows else 1)(u))
        return u, start

    up, start = run(True)
    down, _ = run(False)
    assert up.session_weights()[0] > start > down.session_weights()[0]
    assert down.session_weights()[0] < 0.2 * SESSION_WEIGHTS[-1]
    ll = list(up.session_ll)
    up.observe_commit([monkey], choice=choice(0)(up))
    assert up.session_ll != ll
    up.undo_last_commit()
    assert up.session_ll == ll
    back = UserModel.from_json(up.to_json())
    assert back.session_ll == up.session_ll
