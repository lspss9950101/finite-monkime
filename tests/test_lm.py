from monkime import Dictionary, Engine, EnglishLexicon
from monkime.engine import Segment
from monkime.lm import BigramLM


def _lm(tmp_path):
    p = tmp_path / "bigram.tsv"
    p.write_text(
        "#total\t1000\n在\t\t50\n再\t\t50\n下班\t\t10\n見\t\t10\n"
        "<s>\t在\t20\n在\t下班\t8\n再\t見\t9\n",
        encoding="utf-8",
    )
    return BigramLM.load(p)


def test_lm_bonus_only_for_seen_pairs(tmp_path):
    lm = _lm(tmp_path)
    seg = Segment(0, 3, "下班", "zh")
    assert lm.adjust("在", seg) < 0  # bonus
    assert lm.adjust("再", seg) == 0.0  # never seen: no penalty
    assert lm.adjust("在", Segment(0, 3, "meeting", "en")) == 0.0
    assert lm.context("，") == "<s>" and lm.context(None) == "<s>"


def test_lm_predict(tmp_path):
    lm = _lm(tmp_path)
    assert lm.predict("再")[0][0] == "見"


def test_missing_file_returns_none(tmp_path):
    assert BigramLM.load(tmp_path / "none.tsv") is None


def test_engine_uses_lm(tmp_path):
    lm = _lm(tmp_path)
    d = Dictionary.load()
    e = Engine(d, EnglishLexicon.load(), lm=lm)
    plain = Engine(d, EnglishLexicon.load())
    keys = "y94ru03"  # ㄗㄞˋ ㄐㄧㄢˋ: 再見
    assert e.convert(keys)[0].cost <= plain.convert(keys)[0].cost


def test_session_predict_next(tmp_path):
    from monkime.learning import UserModel
    from monkime.session import Session

    lm = _lm(tmp_path)
    e = Engine(Dictionary.load(), EnglishLexicon.load(), lm=lm)
    user = UserModel()
    s = Session(e, user)
    s.prev_context = "再"
    assert s.predict_next()[0] == "見"  # common collocation
    # the user's own habit takes priority
    user.observe_commit([Segment(0, 3, "說", "zh")], manual={0}, prev="再")
    assert s.predict_next()[0] == "說"
    assert "見" in s.predict_next()


def test_lines_in_any_order(tmp_path):
    """As mix_bigram.py writes them: the lines of one previous word are not together. Both versions give the same; equal counts in file order."""
    p = tmp_path / "bigram.tsv"
    p.write_text("#total\t1000\n今天\t天氣\t5\n我們\t今天\t7\n今天\t晚上\t9\n今天\t早上\t5\n<s>\t今天\t4\n"
                 "今天\t\t60\n天氣\t\t30\n晚上\t\t20\n早上\t\t10\n我們\t\t50\n", encoding="utf-8")
    for lm in (BigramLM.load(p), BigramLM.load(p, pure=True)):
        assert lm.predict("今天") == [("晚上", 9), ("天氣", 5), ("早上", 5)]
        assert lm.predict("今天", 1) == [("晚上", 9)]
        assert lm.predict("早上") == [] == lm.predict("沒有")
        assert lm.predict(None) == [("今天", 4)]
        assert lm.log_ratio("今天", "晚上") > lm.log_ratio("今天", "天氣") > 0 == lm.log_ratio("今天", "我們")
