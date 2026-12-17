"""Project terms: files (termfiles.py), relevance from what is typed (topics.py), and the MCP tools that edit them."""

import pytest

from monkime.engine import Segment
from monkime.learning import UserModel
from monkime.store import UserStore
from monkime.termfiles import INDEX, TermFiles, Term, parse_term
from monkime.topics import ACTIVE, Topics
from test_api import api, bridge_for, engine, ok, rpc  # noqa: F401

# ---- Files ----


def test_term_lines():
    assert parse_term("候選視窗 = 選字窗，候選窗, 候選視窗") == Term("候選視窗", "", ["選字窗", "候選窗"])
    assert parse_term("猴子\tㄏㄡˊ  ㄗ˙ = 猴") == Term("猴子", "ㄏㄡˊ ㄗ˙", ["猴"])
    assert parse_term("# x") is None and parse_term(" = x") is None
    for line in ("候選視窗 = 選字窗, 候選窗", "猴子\tㄏㄡˊ ㄗ˙ = 猴", "組字區"):
        assert parse_term(line).line() == line


def test_files_by_category(tmp_path):
    f = TermFiles(tmp_path)
    f.add("", [Term("有限猴子")])
    f.describe("選字", "候選清單\n與改字")
    f.add("選字", [Term("候選視窗", "", ["選字窗"])])
    f.add("學習", [Term("重排模型", "", ["rerank"]), Term("候選視窗")])  # not in the index
    assert f.index() == {"選字": "候選清單 與改字", "學習": ""}
    assert f.add("選字", [Term("候選視窗", "", ["候選窗"])]) == 1 and f.add("選字", [Term("候選視窗")]) == 0
    rows = {r["word"]: r for r in f.request()}
    assert rows["候選視窗"]["categories"] == ["選字", "學習"] and rows["有限猴子"]["categories"] == [""]
    assert rows["候選窗"] == {"word": "候選窗", "categories": ["選字"], "alias_of": "候選視窗"}
    assert f.remove(["候選窗", "重排模型", "沒有"]) == ["候選窗", "重排模型"]
    assert "rerank" not in {r["word"] for r in f.request()}


def test_edited_files_survive(tmp_path):
    f = TermFiles(tmp_path)
    (tmp_path / ".monkime" / "terms").mkdir(parents=True)
    (tmp_path / INDEX).write_text("# 我的說明\n\n- 選字：舊的\n- 沒檔案: x\n結尾\n", encoding="utf-8")
    f.describe("選字", "新的")
    assert (tmp_path / INDEX).read_text(encoding="utf-8") == "# 我的說明\n\n- 選字：新的\n- 沒檔案: x\n結尾\n"
    assert f.all() == {"選字": [], "沒檔案": []}


@pytest.mark.parametrize("name", ["../x", "a/b", "a.b", "", "nul", "C:", "字" * 25])
def test_category_names_cannot_leave_the_folder(tmp_path, name):
    f = TermFiles(tmp_path)
    if name:
        with pytest.raises(ValueError):
            f.path(name)
    (tmp_path / ".monkime").mkdir()
    (tmp_path / INDEX).write_text(f"- {name}：x\n", encoding="utf-8")
    assert all(f.path(c).parent == tmp_path / ".monkime" / "terms" for c in f.index())


# ---- Relevance ----


def topics(now=None) -> Topics:
    t = Topics(clock=lambda: now[0] if now else 0.0)
    t.add("猴子", "組字區", ["選字"])
    t.add("猴子", "重排模型", ["學習"])
    t.add("猴子", "設定", ["選字"], general=8.5)
    t.add("別的", "先鋒軍")
    return t


def test_distinctive_terms_count_common_ones_do_not():
    t = topics()
    for i in range(5):
        t.hit("設定", "w", i)
    assert t.level(("猴子", "選字"), "w", 5) < 0.2
    t.hit("組字區", "w", 6)
    assert t.level(("猴子", "選字"), "w", 6) > ACTIVE
    assert t.level(("猴子", "學習"), "w", 6) < t.level(("猴子", "選字"), "w", 6)  # the other category is behind
    assert t.level(("猴子", "選字"), "other window", 6) == 0
    assert t.level(("別的", ""), "w", 6) < 0.1


def test_other_text_commits_and_time_cool_down():
    now = [0.0]
    t = topics(now)
    t.hit("組字區", "w", 0)
    warm = t.level(("猴子", "選字"), "w", 0)
    assert t.level(("猴子", "選字"), "w", 40) < warm
    now[0] = 7200.0
    assert t.level(("猴子", "選字"), "w", 0) < warm
    now[0] = 0.0
    for i in range(20):
        t.hit("今天天氣很好我們出去走走", "w", i)
    assert t.level(("猴子", "選字"), "w", 20) < 0.1


def test_projects_compete_and_the_last_one_wins():
    t = topics()
    for i in range(30):
        t.hit("組字區的重排模型", "w", i)
    for i in range(30, 38):
        t.hit("先鋒軍", "w", i)
    assert t.level(("別的", ""), "w", 38) > ACTIVE > t.level(("猴子", "選字"), "w", 38)


def test_hit_is_undone():
    t = topics()
    t.hit("組字區", "w", 0)
    before = {k: list(v) for k, v in t._heat["w"].items()}
    t.hit("先鋒軍", "w", 1)()
    assert t._heat["w"] == before


def test_agent_makes_the_project_relevant():
    t = topics()
    assert t.level(("猴子", "學習"), None, 0, frozenset({"猴子"})) == 1.0


def test_longer_term_hides_the_shorter_and_identifiers_are_split():
    t = Topics()
    for w in ("候選", "候選視窗", "monkime", "askrate"):
        t.add("p", w)
    assert t.found("打開候選視窗") == ["候選視窗"]
    assert set(t.found("monkime_core askRate AskrateTest")) == {"monkime", "askrate"}


def test_user_model_boosts_and_saves(tmp_path):
    u = UserModel()
    u.add_term("P", "組字區", ("ㄗㄨˇ", "ㄗˋ", "ㄑㄩ"), ["選字"])
    u.add_term("P", "組區", ("ㄗㄨˇ", "ㄑㄩ"), ["選字"], alias_of="組字區")
    seg = Segment(0, 3, "組字區", "zh", (), 0.0)
    assert u.adjust(None, seg) == 0.0
    u.set_window(1)
    u.observe_commit([seg], {0})
    learned = u.adjust(None, seg)
    u.set_window(2)
    assert u.adjust(None, seg) > learned  # nothing typed in this window yet
    store = UserStore(tmp_path / "u.sqlite")
    store.save(u)
    for m in (store.load(), UserModel.from_json(u.to_json())):
        assert m.topics.terms == u.topics.terms and m.topics.aliases == {"P": {"組區": "組字區"}}
    u.drop_term("P", "組字區")
    assert not u.topics.aliases and "組字區" not in u.topics.terms


def test_typing_a_project_word_makes_it_the_users():
    u = UserModel()
    u.add_term("P", "組字區", ("ㄗㄨˇ", "ㄗˋ", "ㄑㄩ"))
    u.observe_commit([Segment(0, 3, "組字區", "zh", (), 0.0)])  # accepted as it came: still the project's
    assert "組字區" in u.term_owned
    u.observe_commit([Segment(0, 3, "組字區", "zh", (), 0.0)], manual={0})  # picked by hand
    assert "組字區" not in u.term_owned
    u.undo_last_commit()
    assert "組字區" in u.term_owned


# ---- MCP tools ----


def tool(b, name, **args):
    r = rpc(b, "tools/call", name=name, arguments=args)["result"]
    return r["content"][0]["text"], r["isError"]


def test_tools_with_categories(api, tmp_path):  # noqa: F811
    proj = tmp_path / "proj"
    proj.mkdir()
    ok(api, "settings.set", values={"mcp_enabled": True})
    b, u = bridge_for(api, proj), api.shared.user
    pid = str(proj)
    terms = [{"word": "候選視窗", "aliases": ["選字窗", "bad=alias"]}]
    text, err = tool(b, "add_terms", terms=terms, category="選字")
    assert err and "category_description" in text and not (proj / ".monkime").exists()
    text, err = tool(b, "add_terms", terms=terms, category="選字", category_description="候選清單")
    assert not err and u.topics.terms["選字窗"] == {pid: ["選字"]} and u.topics.aliases == {pid: {"選字窗": "候選視窗"}}
    # the same sounds in other characters: added, and the agent is told
    text, err = tool(b, "add_terms", terms=[{"word": "後選視窗"}], category="選字")
    assert not err and "「候選視窗」同音" in text
    assert tool(b, "remove_terms", words=["後選視窗"])[1] is False and not u.has_word("後選視窗")
    # the same term in a second category keeps the first
    tool(b, "add_terms", terms=["候選視窗"], category="介面", category_description="畫面")
    assert u.topics.terms["候選視窗"] == {pid: ["介面", "選字"]}
    assert "- 選字：候選清單" in tool(b, "list_terms")[0] and "候選視窗 = 選字窗" in tool(b, "list_terms", category="選字")[0]
    assert tool(b, "list_terms", category="沒有")[1] and tool(b, "add_terms", terms=["猴子"], category="../x", category_description="x")[1]
    text = rpc(b, "initialize")["result"]["instructions"]
    assert "- 選字: 候選清單" in text and "alias" in text and "typing mistake" in text


def test_general_frequency_reaches_the_model(api):  # noqa: F811
    ok(api, "terms.sync", project="P", terms=["設定", "組字區", "state", "monkime"])
    assert set(api.shared.user.topics.general) == {"設定", "state"}
    api.shared.sync_words()
    e = api.shared.engine
    assert "monkime" in e.quiet_words and "monkime" not in e.project_words and "state" not in e.quiet_words
