"""Learning from text the user supplies (textlearn.py) and its way through the local API."""

from __future__ import annotations

import json

import pytest

from monkime import Dictionary
from monkime import textlearn as T
from monkime.learning import UserModel

from test_api import api, call, engine, ok  # noqa: F401


@pytest.fixture(scope="module")
def d() -> Dictionary:
    return Dictionary.load()


TEXT = "\n".join([
    "今天去打納迦許", "納迦許很強", "我覺得納迦許比較好玩", "朋友說納迦許的故事", "為什麼納迦許會輸", "看到納迦許出場",
    "記得把編輯器打開", "先把編輯器打開", "每次把編輯器打開都很慢",
    "密碼 12345678 寄到 someone@example.com", "https://example.com/secretpath/zzz", "用 Zorbex 開發，Zorbex 很快，Zorbex 好用",
])


def test_analyse_finds_words_pairs_and_drops_noise(d):
    r = T.analyse(TEXT, d)
    assert "納迦許" in [w for w, _, _ in r["words"]]
    assert ["納迦許"] in [row[:1] for row in r["uni"]]
    assert [w for w, _ in r["english"]] == ["Zorbex"]
    dumped = json.dumps(r, ensure_ascii=False)
    assert "1234" not in dumped and "example" not in dumped and "secret" not in dumped
    assert T.check(json.loads(dumped))["uni"] == r["uni"]


def test_repeated_lines_count_a_few_times_only(d):
    r = T.analyse("謝謝大家收看\n" * 500, d)
    assert max(n for *_, n in r["uni"]) <= T.MAX_REPEATS


def test_chat_export_only_learns_the_chosen_person():
    chat = "\n".join(["[LINE] 與小明的聊天記錄", "2024/05/01（週三）", "上午09:12\t小明\t早安", "上午09:13\t我自己\t\"第一行", "第二行\"",
                      "09:15\t小明\t吃飯了嗎", "2024/05/02（週四）", "下午01:00\t我自己\t還沒"])
    assert T.speakers(chat) == [("小明", 2), ("我自己", 2)]
    mine = T.messages_of(chat, "我自己")
    assert "第一行" in mine and "第二行" in mine and "還沒" in mine
    assert "早安" not in mine and "吃飯" not in mine and "2024" not in mine
    assert T.speakers("今天 09:12 開會\n然後回家") == []


@pytest.mark.parametrize("enc", ["utf-8", "utf-8-sig", "utf-16", "cp950"])
def test_decode(enc):
    assert T.decode("中文內容測試".encode(enc)) == "中文內容測試"


def test_apply_does_not_advance_the_clock_and_respects_skip(d):
    u, r = UserModel(), T.analyse(TEXT, d)
    T.apply(u, r, skip=frozenset({"納迦許"}))
    assert u.clock == 0 and not u.has_word("納迦許") and not u.knows("納迦許")
    assert u.knows("編輯器")
    u2 = UserModel()
    T.apply(u2, r)
    assert u2.has_word("納迦許") and "納迦許" in u2.auto_words and "zorbex" in u2.en_words


def test_api_learns_with_backup_and_rejects_bad_data(api, d):  # noqa: F811
    r = T.analyse(TEXT, d)
    out = ok(api, "data.learn", result=r, skip=[])
    assert out["words"] >= 1 and out["backup"].startswith("pre-learn-")
    assert api.shared.user.has_word("納迦許")
    assert api.shared.store.load().has_word("納迦許")
    assert not call(api, "data.learn", result={"chars": 3})["ok"]
    assert not call(api, "data.learn", result={**r, "bi": [["只有一個", 2]]})["ok"]
    assert not call(api, "data.learn", origin="mcp", result=r)["ok"]
    ok(api, "data.restore", name=out["backup"])
    assert not api.shared.user.has_word("納迦許")
