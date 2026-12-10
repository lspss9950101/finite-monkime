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
    assert lm.adjust("在", seg) < 0  # 加分
    assert lm.adjust("再", seg) == 0.0  # 沒見過：不扣分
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
    keys = "y94ru03"  # ㄗㄞˋ ㄐㄧㄢˋ：再見
    assert e.convert(keys)[0].cost <= plain.convert(keys)[0].cost
