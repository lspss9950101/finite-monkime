"""打字紀錄：統計、問題的篩選與合併、API、分析報告。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from monkime import Dictionary, Engine, EnglishLexicon
from monkime.learning import UserModel
from monkime.session import Session
from monkime.typinglog import Report, TypingLog, version_tag


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine(Dictionary.load(), EnglishLexicon.load())


def typed(engine, keys: str, sink) -> Session:
    s = Session(engine, UserModel(), report_sink=sink)
    for k in keys:
        s.type(k)
    return s


def test_log_counts_and_merges(tmp_path):
    log = TypingLog(tmp_path / "t.sqlite", "abc+lm")
    log.add(Report(chars=4, keys=10))
    log.add(Report(chars=2, keys=6, picks=1, problems=[{"kind": "pick_far", "sig": "g4→視", "sample": {"rank": 11}}]))
    log.add(Report(chars=2, keys=6, picks=1, problems=[{"kind": "pick_far", "sig": "g4→視", "sample": {"rank": 12}}]))
    log.add(Report(committed=False))
    log.add(Report(committed=False, undo=True))
    sm = log.summary()
    v = sm["versions"][0]
    assert v["key"] == "abc+lm" and v["sentences"] == 3 and v["first_ok"] == 1
    assert v["cancels"] == 1 and v["undos"] == 1
    assert v["first_ok_rate"] == pytest.approx(1 / 3) and v["keys_per_char"] == pytest.approx(22 / 8)
    probs = log.problems()
    assert len(probs) == 1 and probs[0]["count"] == 2 and probs[0]["sample"]["rank"] == 12  # 合併，留最近的例子
    log.clear()
    assert log.summary()["versions"] == [] and log.problems() == []
    log.close()
    # 重開檔案還在（清除後新增的）
    log = TypingLog(tmp_path / "t.sqlite", "abc+lm")
    log.add(Report(chars=1, keys=3))
    log.close()
    assert TypingLog(tmp_path / "t.sqlite").summary()["totals"]["all"]["sentences"] == 1


def test_disabled_log_records_nothing(tmp_path):
    log = TypingLog(tmp_path / "t.sqlite")
    log.enabled = False
    log.add(Report(chars=1, keys=3))
    assert log.summary()["versions"] == []


def test_session_reports(engine):
    got: list[Report] = []
    s = typed(engine, "su3cl3ji3ap", got.append)
    s.commit()
    assert got[-1].first_ok and got[-1].chars == 4 and not got[-1].problems

    # 我 少打 ㄛ，刪掉重打：打錯（差一個鍵）
    s = typed(engine, "su3cl3j3", got.append)
    s.backspace()
    for k in "ji3":
        s.type(k)
    s.commit()
    r = got[-1]
    assert r.retypes == 1 and not r.first_ok
    assert [(p["kind"], p["sig"]) for p in r.problems] == [("retype_unknown", "ㄨˇ→ㄨㄛˇ")]

    # 還沒打完聲調就改：打字中的自我修正，不記問題
    s = typed(engine, "jo5", got.append)
    s.backspace()
    s.type("m")
    s.type(" ")
    s.commit()
    assert got[-1].problems == []

    # 換了說法（差很多）：不記
    s = typed(engine, "ji3vu;3", got.append)
    s.backspace()
    s.backspace()
    for k in "ru.4":
        s.type(k)
    s.commit()
    assert got[-1].problems == []

    # 改分段
    s = typed(engine, "u06ru.4g/ au/4", got.append)
    s.cursor = 0
    s.extend()
    s.commit()
    assert [p["kind"] for p in got[-1].problems] == ["resegment"] and got[-1].resizes == 1

    # 第二頁以後才找到
    s = typed(engine, "g4", got.append)
    s.cursor = 0
    s.open_candidates()
    s.select(next(i for i, c in enumerate(s.candidates) if i >= 9 and c.kind == "zh" and not c.typo))
    s.commit()
    assert [p["kind"] for p in got[-1].problems] == ["pick_far"] and got[-1].far_picks == 1

    # 選符號不算修正
    s = typed(engine, "a83", got.append)
    s.cursor = 0
    s.open_candidates()
    s.select(next(i for i, c in enumerate(s.candidates) if c.kind == "sym"))
    s.commit()
    assert got[-1].first_ok

    # 改過還是放棄；沒改就放棄不算問題
    s = typed(engine, "su3cl3", got.append)
    s.cursor = 0
    s.open_candidates()
    s.select(1)
    s.cancel()
    assert not got[-1].committed and [p["kind"] for p in got[-1].problems] == ["abandon"]
    s = typed(engine, "su3cl3", got.append)
    s.cancel()
    assert not got[-1].committed and got[-1].problems == []


def test_api_stats(tmp_path, engine):
    from monkime.pime.api import Api
    from monkime.pime.server import Server, Shared
    from monkime.pime.settings import Settings

    shared = Shared(engine, UserModel(), None)
    shared.typing_log = TypingLog(tmp_path / "t.sqlite", "v1")
    server = Server(shared, settings=Settings())
    api = Api(server, tmp_path)
    svc = server._new_service()
    for k in "su3cl3":
        svc.s.type(k)
    svc.s.commit()
    r = api.dispatch({"method": "stats.summary", "params": {}})
    assert r["ok"] and r["result"]["totals"]["all"]["sentences"] == 1 and r["result"]["enabled"]
    assert api.dispatch({"method": "stats.problems", "params": {}})["result"] == []
    assert not api.dispatch({"method": "stats.clear", "params": {}})["ok"]  # 要確認
    assert api.dispatch({"method": "stats.clear", "params": {"confirm": "clear"}})["ok"]
    assert api.dispatch({"method": "stats.summary", "params": {}})["result"]["versions"] == []
    # 設定關掉就不記；MCP 不能讀
    server.settings.typing_log = False
    for k in "su3cl3":
        svc.s.type(k)
    svc.s.commit()
    assert api.dispatch({"method": "stats.summary", "params": {}})["result"]["versions"] == []
    assert not api.dispatch({"method": "stats.problems", "params": {}, "origin": "mcp"})["ok"]


def test_analyze_report(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from analyze_typing_log import report

    log = TypingLog(tmp_path / "t.sqlite", "v1")
    log.add(Report(chars=2, keys=7, retypes=1, problems=[{"kind": "retype_unknown", "sig": "ㄨˇ→ㄨㄛˇ",
                                                          "sample": {"typed": "ㄨˇ", "fixed": "ㄨㄛˇ", "final": "我"}}]))
    text = report(log)
    assert "ㄨˇ → ㄨㄛˇ" in text and "沒見過的打錯" in text and "`v1`" in text


def test_version_tag():
    tag = version_tag(lm=True, rerank=False)
    assert tag.endswith("+lm") and len(tag.split("+")[0]) in (3, 7)


# ---- 自動提問 ----

from monkime.pime.askrate import AskPolicy, Question  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def bad_report(kind="retype_unknown", sig="ㄨˇ→ㄨㄛˇ"):
    return Report(chars=2, keys=7, retypes=1, problems=[{"kind": kind, "sig": sig,
                                                         "sample": {"typed": "ㄨˇ", "fixed": "ㄨㄛˇ", "final": "我"}}])


def test_ask_only_serious(tmp_path):
    clock = Clock()
    pol = AskPolicy(TypingLog(tmp_path / "t.sqlite"), clock=clock)
    assert pol.consider(Report(chars=2, keys=6, picks=1)) is None  # 正常選字
    assert pol.consider(Report(chars=1, keys=2, picks=1, far_picks=1, problems=[
        {"kind": "pick_far", "sig": "g4→視", "sample": {}}])) is None  # 只有候選排太後面：不夠嚴重
    q = pol.consider(bad_report())
    assert q is not None and q.kind == "retype_unknown" and "F1" in q.text and "ㄨˇ→ㄨㄛˇ" in q.text
    # 改很多次也算
    clock.t += 3600
    q = pol.consider(Report(chars=6, keys=20, picks=2, resizes=2))
    assert q is not None and q.kind == "many_edits"


def test_ask_rate_decays_and_settles(tmp_path):
    clock = Clock()
    log = TypingLog(tmp_path / "t.sqlite")
    pol = AskPolicy(log, clock=clock)
    q = pol.consider(bad_report())
    assert q is not None
    clock.t += 30
    assert pol.consider(bad_report()) is None  # 間隔太短
    pol.answer(q, "ignored")
    assert log.get_state("ask")["rate"] < 1
    # 同一類回答「很卡」三次後就有把握，不再問；其他類照問
    for _ in range(3):
        pol.answer(Question("resegment", "a→b", "", 0), "bad")
    assert pol.settled("resegment") and not pol.settled("retype_unknown")
    pol.answer(Question("abandon", "x", "", 0), "mute")
    assert pol.settled("abandon")
    assert log.ratings_summary()["resegment"]["bad"] == 3 and log.ratings_summary()["abandon"]["mute"] == 1
    # 一天最多 DAILY_MAX 次
    pol2 = AskPolicy(TypingLog(tmp_path / "u.sqlite"), clock=clock)
    n = 0
    for _ in range(50):
        clock.t += 3600
        if pol2.consider(bad_report()) is not None:
            n += 1
    from monkime.pime.askrate import DAILY_MAX
    assert 0 < n <= DAILY_MAX


def test_ask_in_service(engine, tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_pime import char_ev, ev, press, type_keys

    from monkime.pime.keys import VK_BACK, VK_RETURN
    from monkime.pime.server import Server, Shared
    from monkime.pime.settings import Settings

    shared = Shared(engine, UserModel(), None)
    shared.typing_log = TypingLog(tmp_path / "t.sqlite", "v1")
    server = Server(shared, settings=Settings())
    svc = server._new_service()
    svc.app_lookup = lambda: "test.exe"
    # 我 少打 ㄛ → 刪掉重打 → 送出：問
    type_keys(svc, "su3cl3j3")
    press(svc, ev(VK_BACK))
    type_keys(svc, "ji3")
    _, r = press(svc, ev(VK_RETURN))
    assert r["commitString"] == "你好我" and "影響大嗎" in r["showMessage"]["message"]
    # F1 回答：吃掉、關掉提問、記下
    eaten, r = press(svc, ev(0x70))
    assert eaten and svc._ask is None and "謝謝" in r["showMessage"]["message"] and "hideMessage" not in r
    assert shared.typing_log.ratings_summary()["retype_unknown"]["bad"] == 1
    # 沒有提問時 F1 交給程式
    assert press(svc, ev(0x70))[0] is False
    # 提問中繼續打字：按鍵照常，算沒回答
    from monkime.pime.askrate import Question
    svc.ask(Question("resegment", "x", "？", __import__("time").time()))
    eaten, r = press(svc, char_ev("j"))
    assert eaten and svc._ask is None and r.get("hideMessage")
    assert shared.typing_log.ratings_summary()["resegment"]["ignored"] == 1
    # 設定關掉就不問
    server.settings.ask_rating = False
    press(svc, ev(VK_BACK))
    type_keys(svc, "su3cl3j3")
    press(svc, ev(VK_BACK))
    type_keys(svc, "ji3")
    _, r = press(svc, ev(VK_RETURN))
    assert "showMessage" not in r
