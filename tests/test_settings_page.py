"""The settings page: tabs, the choices that stand for several settings, and that no setting lost its control."""

import json
import re
import shutil
import subprocess

import pytest

from monkime.pime.api import PAGES
from monkime.pime.settings import Settings, default_style
from monkime.pime.settings_ui import UI_DIR
from monkime.typo import TYPO_KINDS

HTML = (UI_DIR / "settings.html").read_text(encoding="utf-8")
JS = (UI_DIR / "settings.js").read_text(encoding="utf-8")
IDS = re.findall(r'\bid="([^"]+)"', HTML)

# every setting that can be changed on the page, and where
CONTROLS = {
    "sel_keys": "sel-keys", "show_reading": "show-reading", "ctrl_punct": "ctrl-punct", "explain_candidates": "explain-candidates",
    "spell_candidates": "spell-candidates", "spell_tab": "spell-tab", "complete_en": "complete-en", "complete_zh": "complete-zh",
    "hint_keys": "hint-keys", "learn_en_words": "learn-en-words", "ask_words": "ask-words", "symbols": "symbols",
    "symbol_off": "symbol-cats", "typo_off": "typo-kinds", "fuzzy_off": "fuzzy-pairs", "typo_mark": "typo-mark",
    "default_mode": "default-mode", "zh_en_space": "zh-en-space", "font": "font", "font_size": "font-size", "theme": "theme-seg",
    "accent_color": "swatches", "style": "adv-groups", "keys": "keys", "phrases": "phrases", "mcp_enabled": "mcp-enabled",
    "mcp_read": "mcp-read", "typing_log": "typing-log", "ask_rating": "ask-rating", "learn_history": "learn-history",
    "check_updates": "check-updates", "update_channel": "update-channel",
}


def test_ids_are_unique_and_all_there():
    assert len(IDS) == len(set(IDS))
    made = set(re.findall(r'\bid="([\w-]+)"', JS))  # put on the page by the script
    used = set(re.findall(r'\$\("#([\w-]+)', JS))
    assert used - set(IDS) - made - {"tab-"} == set()  # ("#tab-" + name)


@pytest.mark.parametrize("key,control", CONTROLS.items())
def test_every_setting_still_has_its_control(key, control):
    assert control in IDS
    assert re.search(rf'(setValue|setBinds)\("{key}"', JS) or key == "typing_log" and "setTypingLog(e.target.checked)" in JS


def test_every_page_name_opens_a_page_or_tab():
    names = dict(re.findall(r'"([^"]+)": "(\w+)"', re.search(r"const PAGE_NAMES = \{(.*?)\};", JS, re.S)[1]))
    assert set(names) | set(names.values()) == set(PAGES)  # the Chinese names and the page ids both open it
    for name in names.values():
        assert f"page-{name}" in IDS or f"tab-{name}" in IDS
    assert set(re.findall(r'data-page="(\w+)"', HTML)) == {i[5:] for i in IDS if i.startswith("page-")}
    assert set(re.findall(r'data-tab="(\w+)"', HTML)) == {i[4:] for i in IDS if i.startswith("tab-") and i != "tab-new"}


FUZZY_PAIRS = ["ㄣㄥ", "ㄓㄗ"]
HARNESS = r"""
const js = require("fs").readFileSync(0, "utf8"), given = JSON.parse(process.argv[1]);
const el = new Proxy(function () {}, {get: (t, k) => k === Symbol.toPrimitive ? () => "" : k === "forEach" ? () => {} : k === "innerHTML" ? "" : el, set: () => true, apply: () => el});
const probe = `globalThis.run = () => {
  Object.assign(S, given); const first = structuredClone(S.values); const out = {first: {}, back: {}, pages: {}};
  for (const id of Object.keys(CHOICES)) {
    out.first[id] = choiceOf(id); out.back[id] = {};
    for (const v of Object.keys(CHOICES[id])) { Object.assign(S.values, CHOICES[id][v]()); out.back[id][v] = [choiceOf(id), CHOICES[id][v]()]; }
  }
  Object.assign(S.values, {spell_tab: true, complete_en: false, complete_zh: true, typo_off: ["tone"]});
  const before = JSON.stringify(S.values); renderChoices();
  out.custom = [choiceOf("hints"), choiceOf("typo")]; out.untouched = before === JSON.stringify(S.values) && !Object.keys(pending).length;
  for (const n of ["words", "mydata", "diag", "about", "look", "mydata"]) out.pages[n] = place(n);
  const q = id => SETUP.find(x => x.id === id), fresh = v => { Object.assign(S.values, first, {typing_log_asked: false, keys: {}}, v || {}); startSetup(); };
  fresh(); out.setup = {untouched: setupPlan(), ids: setupQs().map(x => x.id), picked: Object.fromEntries(SETUP.filter(x => x.opts).map(x => [x.id, setupPicked(x)])), each: {}};
  for (const x of SETUP.filter(x => x.opts)) out.setup.each[x.id] = x.opts.map((o, i) => { if (!o[1]) return null; fresh(); setupPick(x, i); return [setupPicked(x) === i, o[1]()]; });
  fresh(); setupPick(q("log"), 2); setupFuzzy("ㄣㄥ"); out.setup.plan = setupPlan();
  setupPick(q("typo"), 2); out.setup.off = [setupQs().map(x => x.id), Object.keys(setupPlan())];
  setupPick(q("typo"), 0); setupFuzzy("ㄣㄥ"); out.setup.back = setupPlan();
  fresh({keys: {toggle_english: ["Ctrl+Space"], toggle_raw: ["Ctrl+R"]}}); out.setup.key = [setupPicked(q("toggle")), setupAnswer(q("toggle"))];
  out.setup.other = setupKeys("F9"); setupPick(q("toggle"), 0); out.setup.shift = setupPlan();
  fresh({typo_off: ["tone"]}); out.setup.custom = [setupPicked(q("typo")), setupPlan()];
  fresh(); setupPick(q("sel"), 1); out.setup.pages = [...SETUP.map(setupQuestion), setupSummary()];
  const box = {}; drawPreview(box, false); out.ghost = /<span style="[^"]*">法<\\/span>/.test(box.innerHTML);
  return out;
};
// ---- Events ----`;
new Function("document", "window", "matchMedia", "setTimeout", "clearTimeout", "setInterval", "clearInterval", "addEventListener", "given",
  js.replace("// ---- Events ----", () => probe))(el, el, () => ({matches: false}), () => 0, () => 0, () => 0, () => 0, () => 0, given);
console.log(JSON.stringify(globalThis.run()));
"""


@pytest.fixture(scope="module")
def ran():
    node = shutil.which("node")
    if node is None:
        pytest.skip("needs node")
    values = {k: v for k, v in vars(Settings()).items()}
    given = {"values": values, "style": default_style("#279165"), "fuzzyPairs": FUZZY_PAIRS, "typoKinds": [[k, *v] for k, v in TYPO_KINDS.items()]}
    r = subprocess.run([node, "-e", HARNESS, json.dumps(given)], input=JS, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_choices_match_the_defaults_and_come_back(ran):
    assert ran["first"] == {"hints": "normal", "words": "both", "typo": "all"}
    for id_, options in ran["back"].items():
        assert set(re.findall(r'data-v="(\w+)"', re.search(rf'id="choice-{id_}".*', HTML)[0])) == set(options)
        assert all(now == v for v, (now, _) in options.items())
    assert "hint_keys" not in ran["back"]["hints"]["off"][1]  # kept for when the hints are turned on again
    assert set(ran["back"]["typo"]["fuzzy"][1]["typo_off"]) == set(TYPO_KINDS) - {"fuzzy"}


def test_other_combinations_are_shown_as_custom_and_kept(ran):
    assert ran["custom"] == [None, None] and ran["untouched"]


def test_old_page_names_open_their_tab(ran):
    assert ran["pages"]["words"] == ["mydata", "words"] and ran["pages"]["look"] == ["look", None]
    assert ran["pages"]["mydata"][0] == "mydata" and ran["pages"]["about"] == ["about", "diag"]  # the tab opened last


def test_quick_setup_and_preview(ran):
    setup = ran["setup"]
    assert setup["ids"] == ["toggle", "sel", "typo", "fuzzy", "complete", "space", "words", "ctrl", "log"]
    assert setup["untouched"] == {}  # only going through it changes nothing
    assert setup["picked"] == {"toggle": 0, "sel": 0, "typo": 0, "complete": 0, "space": 0, "words": 0, "ctrl": 0, "log": -1}  # recording is never assumed
    known = set(vars(Settings()))
    for options in setup["each"].values():
        done = [o for o in options if o]
        assert all(marked and set(sets) <= known for marked, sets in done)
        assert len({json.dumps(sets, sort_keys=True) for _, sets in done}) == len(done)  # no two options do the same
    assert setup["plan"] == {"typing_log": False, "fuzzy_off": ["ㄣㄥ"]}
    assert "fuzzy" not in setup["off"][0] and set(setup["off"][1]) == {"typo_off", "typing_log"}  # a skipped question changes nothing
    assert setup["back"] == {"typing_log": False}
    assert setup["key"] == [1, "Ctrl＋Space"]
    assert setup["other"] == {"toggle_raw": ["Ctrl+R"], "toggle_english": ["F9"]}  # other shortcuts are kept
    assert setup["shift"] == {"keys": {"toggle_raw": ["Ctrl+R"]}}
    assert setup["custom"] == [-1, {}]
    *pages, summary = setup["pages"]
    assert [p.count('aria-pressed="true"') for p in pages] == [1, 1, 1, len(FUZZY_PAIRS), 1, 1, 1, 1, 0]
    assert "選字時用哪排鍵？" in summary and "字母 a–l" in summary and "undefined" not in "".join(setup["pages"])
    assert ran["ghost"]
