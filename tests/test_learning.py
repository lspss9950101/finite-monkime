

def test_learns_word_before_punctuation():
    from monkime.engine import Segment
    from monkime.learning import UserModel

    u = UserModel()
    segs = [Segment(0, 3, "嘛", "zh", ("ㄇㄚ˙",)), Segment(3, 4, "！", "raw")]
    for _ in range(3):
        u.observe_commit(segs)
    assert u.adjust("嘛", Segment(3, 4, "！", "raw")) < 0  # often typed "嘛！": gets a bonus afterwards
    assert u.adjust("嗎", Segment(3, 4, "！", "raw")) == 0
