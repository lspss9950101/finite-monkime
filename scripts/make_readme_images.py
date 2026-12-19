"""README images (docs/images): the real input method typing each example, drawn as an editor window.

    uv run --with pillow python scripts/make_readme_images.py            # all
    uv run --with pillow python scripts/make_readme_images.py typo code  # some

Every frame is what MonkimeService answered for that key (the same engine and models the input method loads, a new user with no
learned data): composition, its highlight, the faint completion, the candidate window and the small hint window. Only the window
around it is drawn here, so the pictures are renders of real output, not screen recordings. The comparisons run the same engine
with one feature off (EngineConfig), so both sides are real too.

Frames are HTML pages, photographed by headless Edge or Chrome (fonts and emoji as on Windows), and put together with Pillow.
"""

from __future__ import annotations

import argparse
import dataclasses
import html
import io
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

from PIL import Image

from monkime.bopomofo import KEY_TO_SYMBOL, KEY_TO_TONE
from monkime.engine import Engine
from monkime.learning import UserModel
from monkime.pime.keys import (
    VK_BACK, VK_CONTROL, VK_DOWN, VK_END, VK_LEFT, VK_MENU, VK_RETURN, VK_RIGHT, VK_SHIFT, VK_SPACE, VK_TAB, key_states,
)
from monkime.pime.server import Shared
from monkime.pime.service import MonkimeService
from monkime.pime.settings import Settings, apply, default_style
from monkime.reverse import sentence_to_keys
from monkime.session import Session

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "images"
BROWSERS = (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe")
PAL = default_style(Settings().accent_color)["light"]
FONT = '"Microsoft JhengHei UI", "Microsoft JhengHei", "Segoe UI", "Segoe UI Emoji", sans-serif'
MONO = '"Cascadia Mono", Consolas, monospace'

TYPE_MS, HOLD_MS, END_MS = 170, 900, 2600
BG = "linear-gradient(120deg, #1f8a5f 0%, #3fae82 38%, #9fd36b 72%, #f4cf4a 100%)"  # brand green into banana yellow
TONE_MARKS = {k: "ˉˊˇˋ˙"[t - 1] if isinstance(t, int) and 1 <= t <= 5 else str(t) for k, t in KEY_TO_TONE.items() if k != " "}


# ---- driving the input method ----

def key_event(code: int, char: str = "", down=()) -> dict:
    return {"charCode": ord(char) if char else 0, "keyCode": code, "repeatCount": 1, "scanCode": 0, "isExtended": False,
            "keyStates": key_states(*down)}


def char_event(ch: str) -> dict:
    code = VK_SPACE if ch == " " else ord(ch.upper()) if ch.isalnum() else 0xBC
    shift = ch.isupper() or ch in '~!@#$%^&*()_+{}|:"<>?'
    return key_event(code, ch, (VK_SHIFT,) if shift else ())


def key_label(ch: str) -> str:
    """What a keycap in the picture says: the key, and its Bopomofo while composing Chinese."""
    if ch == " ":
        return "空白"
    zh = TONE_MARKS.get(ch) or KEY_TO_SYMBOL.get(ch)
    return f"{ch}<small>{zh}</small>" if zh and zh != " " else html.escape(ch)


@dataclass
class Frame:
    doc: str  # text before the caret in the document
    comp: str = ""
    cursor: int = 0
    highlight: tuple[int, int] | None = None
    ghost: int | None = None  # the faint completion starts at this position of comp
    cands: list[str] = field(default_factory=list)
    cand_at: int = -1
    reading: bool = False  # the window shows the reading, not candidates
    per_row: int = 1
    labels: str = "123456789"
    hint: str = ""
    keys: list[str] = field(default_factory=list)  # the keycaps shown, newest last
    note: str = ""
    ms: int = TYPE_MS
    english: bool = False
    app: str = "文字編輯器"


class Demo:
    """One editor window with the input method: keys go to MonkimeService like PIME sends them; what it answers is drawn."""

    def __init__(self, shared: Shared, settings: Settings | None = None, user: UserModel | None = None):
        self.svc = MonkimeService(Session(shared.engine, user if user is not None else UserModel()),
                                  settings=settings or Settings(), app_lookup=lambda: "editor.exe")
        self.doc = ""
        self.state: dict = {}
        self.frames: list[Frame] = []
        self.keys: list[list] = []  # [label typed as English, label as Chinese, position in the composition keys or None]
        self.note = ""
        self.app = "文字編輯器"

    def _send(self, e: dict, up: bool = False) -> None:
        kind = "KeyUp" if up else "KeyDown"
        ctx = {"textBefore": self.doc, "textAfter": ""}
        r = self.svc.handle({"method": "filter" + kind, **e, **ctx})
        eaten = bool(r.get("return"))
        if eaten:
            r = self.svc.handle({"method": "on" + kind, **e, **ctx})
        self._take(r)
        if not eaten and not up:  # the key goes to the program
            if e["keyCode"] == VK_BACK:
                self.doc = self.doc[:-1]
            elif e["keyCode"] == VK_RETURN:
                self.doc += "\n"
            elif e["charCode"] and not ({VK_MENU} & set(_down(e))):
                self.doc += chr(e["charCode"])

    def _take(self, r: dict) -> None:
        if "commitString" in r:
            self.doc += r["commitString"]
        if "replaceBeforeCaret" in r:
            rep = r["replaceBeforeCaret"]
            if self.doc.endswith(rep["expect"]):
                self.doc = self.doc[: len(self.doc) - len(rep["expect"])] + rep["text"]
        for k in ("compositionString", "compositionCursor", "compositionHighlight", "compositionGhost", "candidateList",
                  "candidateCursor", "showCandidates", "spellHint", "ghostHint", "setSelKeys"):
            if k in r:
                self.state[k] = r[k]
        if "compositionString" in r and "compositionGhost" not in r:
            self.state.pop("compositionGhost", None)
        if "compositionString" in r and "compositionHighlight" not in r:
            self.state.pop("compositionHighlight", None)
        ui = r.get("customizeUI") or {}
        if "candPerRow" in ui:
            self.state["candPerRow"] = ui["candPerRow"]

    def press(self, e: dict, label: str, ms: int = TYPE_MS, release: bool = True, zh_label: str | None = None) -> None:
        before = len(self.svc.s.keys)
        self._send(e)
        if release:
            self._send(e, up=True)
        s = self.svc.s
        pos = len(s.keys) - 1 if zh_label and len(s.keys) == before + 1 and s.caret is None else None
        self.keys = (self.keys + [[label, zh_label or label, pos]])[-9:]
        self.snap(ms)

    def type(self, text: str, ms: int = TYPE_MS) -> None:
        for ch in text:
            plain = "空白" if ch == " " else html.escape(ch)
            self.press(char_event(ch), plain, ms, zh_label=None if self.svc.english else key_label(ch))

    def _labels(self) -> list[str]:
        """A key shows its Bopomofo only when it ended up in Chinese (the m of meeting is just m). Settled once committed."""
        s = self.svc.s
        segs = s.segments() if s.keys else []
        out = []
        for k in self.keys:
            if k[2] is not None:
                if not s.keys or k[2] >= len(s.keys):
                    k[2] = None  # committed: keep the last look
                else:
                    seg = next((g for g in segs if g.start <= k[2] < g.end), None)
                    if seg is not None and seg.kind not in ("sym", "user", "zhuyin"):  # (turned into a symbol: still typed as Bopomofo)
                        k[3:] = [seg.kind in ("zh", "abbrev")]
            zh = k[3] if len(k) > 3 else False
            out.append(k[1] if zh else k[0])
        return out

    def key(self, code: int, label: str, ms: int = TYPE_MS, down=()) -> None:
        self.press(key_event(code, "\t" if code == VK_TAB else "", down), label, ms)

    def shift_tap(self, ms: int = HOLD_MS) -> None:
        self._send(key_event(VK_SHIFT, down=(VK_SHIFT,)))
        self._send(key_event(VK_SHIFT), up=True)
        self.keys = (self.keys + [["Shift", "Shift", None]])[-9:]
        self.snap(ms)

    def hold(self, ms: int) -> None:
        if self.frames:
            self.frames[-1] = replace(self.frames[-1], ms=self.frames[-1].ms + ms)

    def snap(self, ms: int = TYPE_MS) -> None:
        st, s = self.state, self.svc
        comp = st.get("compositionString", "") if s.composing else ""
        hl = st.get("compositionHighlight")
        cands = st.get("candidateList") or [] if st.get("showCandidates") and comp else []
        hint = st.get("spellHint") or ""
        ghost = st.get("compositionGhost") if comp else None
        doc = self.doc
        if not comp and s.english and st.get("ghostHint"):  # English mode: the faint rest of the word after the caret
            comp, ghost = st["ghostHint"], 0
        self.frames.append(Frame(
            doc=doc, comp=comp, cursor=st.get("compositionCursor", len(comp)), highlight=tuple(hl) if hl and hl[0] < hl[1] else None,
            ghost=ghost, cands=list(cands), cand_at=st.get("candidateCursor", -1) if s._window != "reading" else -1,
            reading=s._window == "reading", per_row=st.get("candPerRow", 1), labels=st.get("setSelKeys", "123456789"),
            hint=hint, keys=self._labels(), note=self.note,
            ms=ms, english=s.english, app=self.app,
        ))


def _down(e: dict) -> list[int]:
    states = e["keyStates"]
    return [i for i, v in enumerate(states) if v & 0x80]


# ---- drawing ----

CSS = f"""
* {{ box-sizing: border-box; margin: 0; }}
body {{ background: #ffffff; font-family: {FONT}; }}
.frame {{ position: relative; overflow: hidden; background: {BG}; padding: 18px; }}
.win {{ background: #fff; border: 1px solid rgba(255,255,255,.6); border-radius: 10px; box-shadow: 0 10px 30px rgba(10,50,30,.28); height: 100%;
        display: flex; flex-direction: column; }}
.bar {{ height: 34px; border-bottom: 1px solid #e6ebe8; display: flex; align-items: center; padding: 0 14px; color: #5d6b64;
        font-size: 14px; gap: 10px; }}
.bar .mode {{ margin-left: auto; border: 1px solid #cfe0d8; border-radius: 6px; padding: 1px 8px; color: {PAL["accent"]};
              font-weight: 700; font-size: 13px; }}
.text {{ flex: 1; padding: 18px 22px; font-size: 27px; line-height: 1.55; color: #1a1a1a; white-space: pre-wrap;
         overflow-wrap: anywhere; }}  /* CJK breaks anywhere anyway; English words stay whole */
.comp {{ background: {PAL["compBg"]}; text-decoration: underline dashed {PAL["compLine"]}; text-underline-offset: 5px; }}
.target {{ background: {PAL["targetBg"]}; color: {PAL["targetText"]}; text-decoration: underline solid {PAL["targetLine"]};
           text-decoration-thickness: 2px; text-underline-offset: 5px; }}
.ghost {{ color: {PAL["ghostText"]}; background: {PAL["ghostBg"]}; }}
.caret {{ display: inline-block; width: 0; height: 1.15em; vertical-align: -0.2em; position: relative;
           border-left: 2px solid #1a1a1a; margin-right: -2px; }}
.pop {{ position: absolute; left: -8px; top: calc(100% + 8px); z-index: 3; white-space: nowrap; line-height: 1.3; }}
.cands {{ background: {PAL["bg"]}; border: 1px solid {PAL["border"]}; border-radius: 4px; padding: 4px; font-size: 19px;
          box-shadow: 0 4px 14px rgba(0,0,0,.12); display: grid; gap: 2px; }}
.cand {{ padding: 3px 10px 3px 8px; border-radius: 3px; color: {PAL["text"]}; position: relative; }}
.cand b {{ color: {PAL["subtext"]}; font-weight: 400; margin-right: 8px; font-size: 16px; }}
.cand.on {{ background: {PAL["hilite"]}; }}
.cand.on::before {{ content: ""; position: absolute; left: 0; top: 25%; height: 50%; border-left: 3px solid {PAL["accent"]};
                    border-radius: 2px; }}
.reading {{ color: {PAL["subtext"]}; }}
.hint {{ background: {PAL["bg"]}; border: 1px solid {PAL["border"]}; border-radius: 3px; padding: 5px 10px; font-size: 18px;
         color: {PAL["text"]}; box-shadow: 0 3px 10px rgba(0,0,0,.10); display: inline-block; margin-top: 4px; }}
.keys {{ position: absolute; right: 30px; bottom: 28px; display: flex; gap: 6px; align-items: flex-end; }}
.k {{ min-width: 34px; height: 38px; padding: 0 8px; border: 1px solid #c9d3ce; border-bottom-width: 3px; border-radius: 7px;
      background: #fff; font: 600 16px "Segoe UI", {FONT}; color: #6b7872; display: flex; align-items: center; justify-content: center;
      gap: 4px; opacity: .55; }}
.k small {{ font: 400 14px {FONT}; color: {PAL["accent"]}; }}
.k.new {{ opacity: 1; color: #1a1a1a; border-color: {PAL["accent"]}; }}
.note {{ font-size: 14px; color: #2f5d4a; background: #e8f2ed; padding: 2px 10px; border-radius: 5px; }}
.note b {{ color: #c0392b; }}
"""


def _comp_html(f: Frame) -> str:
    """The composition with its highlight, the faint completion, the caret and the windows below it."""
    text = f.comp
    end = f.ghost if f.ghost is not None else len(text)
    marks = []  # (start, end, class)
    if f.highlight:
        a, b = f.highlight
        marks += [(0, a, "comp"), (a, b, "target"), (b, end, "comp")]
    else:
        marks.append((0, end, "comp"))
    if f.ghost is not None:
        marks.append((end, len(text), "ghost"))
    pop = ""
    if f.cands:
        cols = max(1, f.per_row)
        items = []
        for i, c in enumerate(f.cands):
            if f.reading:
                items.append(f'<div class="cand reading">{html.escape(c)}</div>')
            elif c:
                label = f"<b>{f.labels[i]}</b>" if i < len(f.labels) and f.labels[i].strip() else '<b style="visibility:hidden">0</b>'
                items.append(f'<div class="cand{" on" if i == f.cand_at else ""}">{label}{html.escape(c)}</div>')
            else:
                items.append("<div></div>")
        pop += f'<div class="cands" style="grid-template-columns: repeat({cols}, auto)">{"".join(items)}</div>'
    if f.hint:
        pop += f'<div class="hint">{html.escape(f.hint)}</div>'
    caret_at = len(text) if f.ghost is not None and f.cursor >= end else f.cursor
    out, pos = [], 0
    cuts = sorted({0, len(text), caret_at, *(p for m in marks for p in m[:2])})
    for a, b in zip(cuts, cuts[1:]):
        if a == caret_at:
            out.append(f'<span class="caret">{f"<div class=pop>{pop}</div>" if pop else ""}</span>')
        cls = next((c for s, e, c in marks if s <= a and b <= e and s < e), "")
        out.append(f'<span class="{cls}">{html.escape(text[a:b])}</span>')
    if caret_at == len(text):
        out.append(f'<span class="caret">{f"<div class=pop>{pop}</div>" if pop else ""}</span>')
    return "".join(out)


def frame_html(f: Frame, w: int, h: int) -> str:
    body = html.escape(f.doc) + (_comp_html(f) if f.comp or f.hint else '<span class="caret"></span>')
    keys = "".join(f'<div class="k{" new" if i == len(f.keys) - 1 else ""}">{k}</div>' for i, k in enumerate(f.keys))
    note = f'<span class="note">{f.note}</span>' if f.note else ""
    mode = "英" if f.english else "中"
    return (f'<div class="frame" style="width:{w}px;height:{h}px"><div class="win"><div class="bar">{html.escape(f.app)}{note}'
            f'<span class="mode">{mode}</span></div><div class="text">{body}</div></div>'
            f'<div class="keys">{keys}</div></div>')


def shoot(pages: list[str], w: int, h: int) -> list[Image.Image]:
    """Photograph the pages (each w×h) with a headless browser, a batch at a time stacked in one tall page."""
    browser = _browser()
    per = max(1, 12000 // h)
    shots = []
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(0, len(pages), per):
            batch = pages[i : i + per]
            page = Path(tmp) / "f.html"
            page.write_text(f"<!doctype html><meta charset=utf-8><style>{CSS}</style>{''.join(batch)}", encoding="utf-8")
            png = Path(tmp) / "f.png"
            subprocess.run([browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
                            f"--window-size={w},{h * len(batch)}", f"--screenshot={png}", "--virtual-time-budget=2000",
                            page.as_uri()], check=True, capture_output=True, timeout=120)
            tall = Image.open(png).convert("RGB")
            shots += [tall.crop((0, k * h, w, (k + 1) * h)) for k in range(len(batch))]
    return shots


def _browser() -> str:
    browser = next((b for b in BROWSERS if Path(b).exists()), None) or shutil.which("msedge") or shutil.which("chrome")
    if browser is None:
        sys.exit("needs Microsoft Edge or Google Chrome")
    return browser


def save_gif(frames: list[Frame], name: str, w: int, h: int) -> None:
    shots = shoot([frame_html(f, w, h) for f in frames], w, h)
    frames, shots = _dedupe(frames, shots)
    pal = shots[-1].quantize(colors=200, method=Image.Quantize.MEDIANCUT)
    images = [s.quantize(palette=pal, dither=Image.Dither.NONE) for s in shots]
    durations = [f.ms for f in frames]
    durations[-1] = max(durations[-1], END_MS)
    images[0].save(OUT / name, save_all=True, append_images=images[1:], duration=durations, loop=0, optimize=True, disposal=1)
    print(f"{name}: {len(images)} frames, {(OUT / name).stat().st_size // 1024} KB")


def _dedupe(frames, shots):
    """Frames that look the same (a key that changed nothing on screen) are merged, their time added together."""
    fs, ss = [], []
    for f, s in zip(frames, shots):
        if ss and s.tobytes() == ss[-1].tobytes():
            fs[-1] = replace(fs[-1], ms=fs[-1].ms + f.ms)
            continue
        fs.append(f)
        ss.append(s)
    return fs, ss


def save_png(page: str, name: str, w: int, h: int) -> None:
    shoot([page], w, h)[0].save(OUT / name, optimize=True)
    print(f"{name}: {(OUT / name).stat().st_size // 1024} KB")


# ---- comparisons: the same engine with one feature off ----

CMP_CSS = f"""
.cmp {{ background: {BG}; padding: 22px 24px; font-family: {FONT}; }}
.cmp h3 {{ font-size: 18px; color: #fff; font-weight: 700; margin-bottom: 14px; text-shadow: 0 1px 3px rgba(0,0,0,.25); }}
.row {{ display: grid; grid-template-columns: 1fr 1fr; gap: 14px; margin-bottom: 12px; }}
.side {{ background: #fff; border: 1px solid #d6dcd9; border-radius: 10px; padding: 12px 16px; box-shadow: 0 6px 18px rgba(10,50,30,.2); }}
.side.on {{ border-color: {PAL["accent"]}; box-shadow: 0 0 0 3px {PAL["compBg"]}, 0 6px 18px rgba(10,50,30,.2); }}
.side.off {{ background: #f7f5f4; }}
.side .lab {{ font-size: 13px; color: #7a8781; margin-bottom: 4px; }}
.side.on .lab {{ color: {PAL["accent"]}; font-weight: 700; }}
.side .out {{ font-size: 26px; color: #1a1a1a; white-space: pre; }}
.side.off .out {{ color: #8a5a52; }}
.kk {{ margin-bottom: 8px; }}
.kk span {{ border-radius: 6px; padding: 2px 10px; font: 600 16px {MONO}; color: #1d5c42; background: rgba(255,255,255,.88);
            letter-spacing: .5px; }}
.kk small {{ color: #fff; font: 13px {FONT}; margin-left: 8px; text-shadow: 0 1px 2px rgba(0,0,0,.25); }}
.before {{ color: #9aa59f; }}
"""


def compare_html(title: str, off_label: str, rows: list[tuple[str, str, str, str]], on_label: str = "有限猴子") -> str:
    """rows: (keys, text before it in the document, result with the feature off, result with it on)."""
    out = [f'<div class="cmp"><h3>{title}</h3>']
    for keys, before, off, on in rows:
        caps = f"<span>{html.escape(keys).replace(' ', '␣')}</span><small>按的鍵{"（␣ 是空白）" if " " in keys else ""}</small>"
        pre = f'<span class="before">{html.escape(before)}</span>' if before else ""
        out.append(f'<div class="kk">{caps}</div><div class="row">'
                   f'<div class="side off"><div class="lab">{off_label}</div><div class="out">{pre}{html.escape(off)}</div></div>'
                   f'<div class="side on"><div class="lab">{on_label}</div><div class="out">{pre}{html.escape(on)}</div></div></div>')
    return "".join(out) + "</div>"


def convert(engine: Engine, keys: str, before: str = "") -> str:
    s = Session(engine, UserModel())
    if before:
        s.set_surroundings(before, "")
    for k in keys:
        s.type(k)
    return s.best.text


def without(sh, **flags) -> Engine:
    e = sh.engine
    return Engine(e.dict, e.english, dataclasses.replace(e.config, **flags), lm=e.lm, reranker=e.reranker)


def compare_rows(sh, flags: dict, cases: list[str]) -> list[tuple[str, str, str, str]]:
    off = without(sh, **flags)
    return [(k, "", convert(off, k), convert(sh.engine, k)) for k in cases]


def cmp_typo(sh):
    return "打錯的鍵", "關掉自動修正", compare_rows(sh, {"typo": False}, ["ji3a;p"])


def cmp_lazy(sh):
    return "只打聲母", "關掉簡拼", compare_rows(sh, {"abbrev": False}, ["rw"])


def cmp_code(sh):
    keys = zh(sh, "照片放在") + " Photos/2026/trip"
    return "檔名、網址、路徑", "關掉檔名辨識", compare_rows(sh, {"code": False}, [keys])


def cmp_numbers(sh):
    return "數字", "關掉數字辨識", compare_rows(sh, {"numbers": False}, ["2/3ji310zp 5j/"])


def cmp_context(sh):
    e = sh.engine
    rows = [(k, before, convert(e, k), convert(e, k, before)) for k, before in (("g4", "有"), ("m,4", "音"))]
    return "文件裡游標前已經有字", "單獨打（不看前面）", [(k, b, off, on[len(b):] if on.startswith(b) else on) for k, b, off, on in rows]


def cmp_agent(sh):
    """The same keys before and after a project's terms are added (UserModel.add_term, what terms.add over MCP does)."""
    import re

    from monkime.reverse import sentence_to_syllables

    rows = []
    for sentence, term, toneless in (("早鳥價到月底", "早鳥價", False), ("集點卡", "集點卡", False), ("滿額贈的規則", "滿額贈", True)):
        keys = zh(sh, sentence)
        if toneless:
            keys = re.sub(r"[3467 ]", "", keys)
        user = UserModel()
        before = _convert_with(sh.engine, user, keys)
        user.add_term("網購網站", term, tuple(b for b, _ in sentence_to_syllables(term, sh.engine.dict)))
        rows.append((keys, "", before, _convert_with(sh.engine, user, keys)))
    return "agent 教過專案用詞（例：一個網購網站的專案；第三行沒打聲調）", "還沒教", rows, "教過之後"


def _convert_with(engine: Engine, user: UserModel, keys: str) -> str:
    s = Session(engine, user)
    for k in keys:
        s.type(k)
    return s.best.text


COMPARES = {"compare_agent": cmp_agent, "compare_typo": cmp_typo, "compare_lazy": cmp_lazy, "compare_code": cmp_code, "compare_numbers": cmp_numbers,
            "compare_context": cmp_context}


def save_compare(sh, name: str) -> None:
    title, off_label, rows, *on = COMPARES[name](sh)
    h = 74 + 118 * len(rows)
    page = f"<style>{CMP_CSS}</style>" + compare_html(title, off_label, rows, *on)
    save_png(page, f"{name}.png", W, h)


# ---- the settings window: the real page and JsApi, its backend calls going straight to the local API (no input method running) ----

MOCK = ("window.pywebview = {api: new Proxy({}, {get: (_, m) => (...a) => fetch('/api/' + m, "
        "{method: 'POST', body: JSON.stringify(a)}).then(r => r.json())})};")


def settings_shot(sh, name: str, page: str, prepare=None, w: int = 1100, h: int = 760) -> None:
    import http.server
    import json
    import threading

    from monkime.pime import settings_ui as ui
    from monkime.pime.api import Api
    from monkime.pime.server import Server

    tmp = Path(tempfile.mkdtemp())
    api = Api(Server(sh), tmp)

    def call(method, **params):
        r = api.dispatch({"method": method, "params": params})
        if not r["ok"]:
            raise RuntimeError(r["error"])
        return r["result"]

    ui.pipe.call = call
    js = ui.JsApi(ui.Backend(tmp / "settings.json", tmp / "app_modes.json"), tmp / "tutorial.json")
    if prepare is not None:
        prepare(call)
    doc = ui.build_html(page).replace("<head>", f"<head><script>{MOCK}</script>", 1).encode("utf-8")

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self._send(doc, "text/html; charset=utf-8")

        def do_POST(self):
            args = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or "[]")
            try:
                out = getattr(js, self.path.rsplit("/", 1)[-1])(*args)
            except Exception as e:
                out = {"error": str(e)}
            self._send(json.dumps(out, ensure_ascii=False, default=str).encode("utf-8"), "application/json")

        def _send(self, body, kind):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        png = tmp / "shot.png"
        subprocess.run([_browser(), "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
                        f"--window-size={w},{h}", f"--screenshot={png}", "--virtual-time-budget=8000",
                        f"http://127.0.0.1:{srv.server_address[1]}/"], check=True, capture_output=True, timeout=120)
        Image.open(png).convert("RGB").save(OUT / name, optimize=True)
        print(f"{name}: {(OUT / name).stat().st_size // 1024} KB")
    finally:
        srv.shutdown()


def _words(call) -> None:
    """What 「我的詞」 shows: words added by hand, English words, and a project's terms (as an agent adds them over MCP)."""
    for w in ("有限猴子", "珍奶", "揪團", "brunch"):
        call("words.add", word=w)
    call("terms.add", project="網購網站", terms=[{"word": "早鳥價"}, {"word": "滿額贈"}, {"word": "集點卡"}])


SHOTS = {"words": ("words.png", "words", _words), "look": ("look.png", "look", None), "tutorial": ("tutorial.png", "tutorial", None)}

# ---- the scenes ----

W, H = 800, 240


# Ctrl+key for full-width punctuation (CTRL_PUNCT in the service): text -> (virtual key, extra keys held, label)
PUNCT_KEYS = {"，": (0xBC, (), "Ctrl+,"), "。": (0xBE, (), "Ctrl+."), "：": (0xBA, (VK_SHIFT,), "Ctrl+Shift+;")}
HERO_MS = 75  # the quote is long: typed faster than the other scenes


def punct(d: Demo, mark: str, ms: int = HERO_MS) -> None:
    code, extra, label = PUNCT_KEYS[mark]
    d.key(code, label, ms, down=(VK_CONTROL, *extra))


def scene_hero(sh):
    """The quote at the top of the README, with English in it, typed without switching; 無限台 comes out 無線臺, fixed with
    Shift+← and the list."""
    d = Demo(sh)
    d.type(zh(sh, "無限猴子定理說"), HERO_MS)
    punct(d, "：")
    d.key(VK_RETURN, "Enter", HERO_MS)
    d.type(zh(sh, "給無限隻猴子無限台打字機"), HERO_MS)
    d.hold(HOLD_MS)
    d.key(VK_LEFT, "←", HOLD_MS // 2)  # to after 臺 (the caret was after 打字機)
    for _ in range(2):
        d.key(VK_LEFT, "Shift+←", HOLD_MS // 2, down=(VK_SHIFT,))
    d.key(VK_DOWN, "↓", HOLD_MS)
    pick_text(d, "無限台", HOLD_MS)
    d.key(VK_END, "End", HERO_MS)
    punct(d, "，")
    d.type(zh(sh, "總有一隻會打出") + " Shakespeare", HERO_MS)
    punct(d, "。")
    d.key(VK_RETURN, "Enter", HERO_MS)
    d.key(VK_RETURN, "Enter", HERO_MS)
    d.type(zh(sh, "但猴子多") + " banana " + zh(sh, "少"), HERO_MS)
    punct(d, "，")
    d.key(VK_RETURN, "Enter", HERO_MS)
    d.key(VK_RETURN, "Enter", HERO_MS)
    d.type(zh(sh, "或許") + "..." + zh(sh, "一隻懂機率的就夠了"), HERO_MS)
    punct(d, "。")
    d.hold(HOLD_MS)
    d.key(VK_RETURN, "Enter", END_MS)
    want = "無限猴子定理說：給無限隻猴子無限台打字機，總有一隻會打出 Shakespeare。\n但猴子多 banana 少，\n或許...一隻懂機率的就夠了。"
    assert d.doc == want, d.doc
    return d.frames, 1120, 340


def scene_mixed(sh):
    d = Demo(sh)
    d.type("au/6wu0 2k7 meeting")
    d.hold(HOLD_MS)
    d.key(VK_RETURN, "Enter", END_MS)
    return d.frames, W, H


def scene_lazy(sh):
    d = Demo(sh)
    d.note = "不打聲調"
    d.type("qi1jru29")
    d.hold(HOLD_MS)
    d.key(VK_RETURN, "Enter", HOLD_MS)
    d.key(VK_RETURN, "Enter", TYPE_MS)
    d.note = "只打聲母 ㄐㄊ"
    d.type("rw")
    d.hold(HOLD_MS)
    d.key(VK_RETURN, "Enter", END_MS)
    return d.frames, W, 280


def scene_typo(sh):
    d = Demo(sh)
    d.note = "ㄨㄛˇ ㄇ<b>ㄤ</b>ㄣ：多按了一個 ;"
    d.type("ji3a;p")
    d.hold(HOLD_MS)
    d.key(VK_RETURN, "Enter", END_MS)
    return d.frames, W, H


def scene_complete(sh):
    d = Demo(sh)
    d.type("bp6ej/ 54")
    d.hold(HOLD_MS)
    d.key(VK_TAB, "Tab", HOLD_MS)
    d.key(VK_RETURN, "Enter", HOLD_MS)
    d.shift_tap(400)
    d.type(" recieve")
    d.hold(HOLD_MS)
    d.key(VK_TAB, "Tab", END_MS)
    return d.frames, W, 290


def scene_context(sh):
    d = Demo(sh)
    d.type("u.3")
    d.key(VK_RETURN, "Enter", HOLD_MS)
    d.note = "「有」已經送出，接著打 ㄕˋ"
    d.type("g4")
    d.hold(HOLD_MS)
    d.key(VK_RETURN, "Enter", END_MS)
    return d.frames, W, H


def scene_pick(sh):
    d = Demo(sh)
    d.type(zh(sh, "有") + "g4")
    d.key(VK_DOWN, "↓", HOLD_MS)
    d.key(VK_RIGHT, "→", HOLD_MS * 2)
    d.key(VK_LEFT, "←", HOLD_MS)
    pick_text(d, "事", HOLD_MS)
    d.key(VK_RETURN, "Enter", END_MS)
    return d.frames, W, 470


def scene_range(sh):
    d = Demo(sh)
    d.type("u.3g4")
    d.hold(HOLD_MS)
    d.key(VK_LEFT, "Shift+←", HOLD_MS, down=(VK_SHIFT,))
    d.key(VK_LEFT, "Shift+←", HOLD_MS, down=(VK_SHIFT,))
    d.key(VK_DOWN, "↓", HOLD_MS * 2)
    pick_text(d, "有事", HOLD_MS)
    d.key(VK_RETURN, "Enter", END_MS)
    return d.frames, W, 440


def scene_phrases(sh):
    st = Settings()
    assert not apply(st, {"phrases": [{"trigger": "email1", "text": "monkey@example.com"}]})
    d = Demo(sh, st)
    d.type(zh(sh, "寄到"))
    d.type("email1")
    d.hold(HOLD_MS)
    d.key(VK_TAB, "Tab", END_MS)
    return d.frames, W, 290


def scene_symbols(sh):
    d = Demo(sh)
    d.type(zh(sh, "箭頭"))
    d.key(VK_DOWN, "↓", HOLD_MS)
    pick_text(d, "→", HOLD_MS)
    d.key(VK_RETURN, "Enter", HOLD_MS)
    d.type(zh(sh, "讚"))
    d.key(VK_DOWN, "↓", HOLD_MS)
    pick_text(d, "👍", HOLD_MS)
    d.key(VK_RETURN, "Enter", END_MS)
    return d.frames, W, 470


def scene_combos(sh):
    d = Demo(sh)
    d.type(zh(sh, "設定"))
    d.type("->")
    d.hold(HOLD_MS)
    d.key(VK_TAB, "Tab", HOLD_MS)
    d.type(zh(sh, "外觀"))
    d.hold(HOLD_MS)
    d.key(VK_RETURN, "Enter", END_MS)
    return d.frames, W, 260


def scene_code(sh):
    d = Demo(sh)
    d.type(zh(sh, "會議改到") + " 12:30 " + zh(sh, "連結在") + " example.com/meet")
    d.hold(HOLD_MS)
    d.key(VK_RETURN, "Enter", END_MS)
    return d.frames, W, H


def scene_learn(sh):
    d = Demo(sh)
    d.note = "送出後發現不是想要的字"
    d.type("w8 ")
    d.key(VK_RETURN, "Enter", HOLD_MS)
    d.note = "刪掉重打，換成另一個"
    d.key(VK_BACK, "Backspace", HOLD_MS)
    d.type("w8 ")
    d.hold(HOLD_MS)
    d.key(VK_RETURN, "Enter", END_MS)
    return d.frames, W, H


def zh(sh, text: str) -> str:
    """The Dachen keys of a Chinese text (with tones), as a new user would type it."""
    return sentence_to_keys(text, sh.engine.dict)


def pick_text(d: Demo, text: str, ms: int) -> None:
    """Press the selection key of the candidate text in the open window."""
    cands, labels = d.state.get("candidateList", []), d.state.get("setSelKeys", "123456789")
    i = cands.index(text)
    d.press(key_event(ord(labels[i].upper()), labels[i]), labels[i], ms)


SCENES = {
    "hero": scene_hero, "mixed": scene_mixed, "lazy": scene_lazy, "typo": scene_typo, "complete": scene_complete,
    "context": scene_context, "pick": scene_pick, "range": scene_range, "phrases": scene_phrases, "symbols": scene_symbols,
    "combos": scene_combos, "code": scene_code, "learn": scene_learn,
}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("names", nargs="*", help=f"some of: {' '.join([*SCENES, *COMPARES, *SHOTS])}")
    args = ap.parse_args()
    shared = Shared.load()
    OUT.mkdir(parents=True, exist_ok=True)
    for name in args.names or [*SCENES, *COMPARES, *SHOTS]:
        if name in SHOTS:
            file, page, prepare = SHOTS[name]
            settings_shot(shared, file, page, prepare)
            continue
        if name in COMPARES:
            save_compare(shared, name)
            continue
        frames, w, h = SCENES[name](shared)
        save_gif(frames, f"{name}.gif", w, h)


if __name__ == "__main__":
    main()
