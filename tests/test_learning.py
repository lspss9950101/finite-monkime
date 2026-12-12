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
