"""設定視窗：uv run python -m monkime.pime.settings_ui（之後從語言列選單的「設定…」開）。

tkinter（標準庫）＋ sv-ttk（Windows 11 外觀，選用：uv sync --extra ui；沒裝就用內建主題）。
獨立行程，透過本機 API（named pipe，見 api.py）和後端溝通；後端沒在跑時只能改設定與中英模式（直接寫檔）。
設定改了就存（短暫延遲合併），後端套用後候選視窗與組字區會跟著變。
"""

from __future__ import annotations

import copy
import ctypes
import json
import os
import sys
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import colorchooser, filedialog, messagebox, ttk

from .. import pipe
from .modes import ModeMemory
from .settings import USER_KEYS, Settings, default_style, merge, read_file, update_file

TITLE = "有限猴子輸入法 設定"
SAVE_DELAY_MS = 400


def data_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "finite-monkime"


def system_is_dark() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


# ---- 和後端溝通（後端沒在跑時直接讀寫檔案）----


class Backend:
    def __init__(self, settings_path: Path, modes_path: Path):
        self.settings_path = settings_path
        self.modes_path = modes_path
        self.online = False
        self.info = ""
        self.check()

    def check(self) -> bool:
        try:
            r = pipe.call("ping")
            self.online, self.info = True, f"已連線到輸入法（版本 {r['version']}，行程 {r['pid']}）"
        except pipe.BackendNotRunning:
            self.online, self.info = False, "輸入法沒在跑：可以改設定與中英模式（存進檔案，下次啟動套用），其他功能要先用一下輸入法"
        except Exception as e:
            self.online, self.info = False, f"連不上輸入法：{e}"
        return self.online

    def call(self, method: str, **params):
        """要後端才能做的事；連不上丟 RuntimeError（訊息給使用者看）。"""
        try:
            return pipe.call(method, **params)
        except pipe.BackendNotRunning as e:
            self.online = False
            raise RuntimeError(str(e)) from None

    def get_settings(self) -> tuple[dict, dict]:
        if self.online:
            try:
                r = self.call("settings.get")
                return r["values"], r["defaults"]
            except Exception:
                self.online = False
        cur, d = read_file(self.settings_path), Settings()
        return {k: getattr(cur, k) for k in USER_KEYS}, {k: getattr(d, k) for k in USER_KEYS}

    def set_settings(self, values: dict) -> None:
        if self.online:
            try:
                self.call("settings.set", values=values)
                return
            except RuntimeError:
                pass
        bad = update_file(self.settings_path, values)
        if bad:
            raise RuntimeError(f"這些設定的值不對：{', '.join(bad)}")

    def get_modes(self) -> dict:
        if self.online:
            try:
                return self.call("modes.list")
            except RuntimeError:
                pass
        return dict(sorted(ModeMemory(self.modes_path).modes.items()))

    def set_mode(self, app: str, mode: str | None) -> None:
        if self.online:
            try:
                self.call("modes.set", app=app, mode=mode)
                return
            except RuntimeError:
                pass
        m = ModeMemory(self.modes_path)
        m.remove(app) if mode is None else m.set(app, mode == "en")


# ---- 預覽（照 DLL 的畫法用同一組外觀參數畫）----


def _round_rect(c: tk.Canvas, x0, y0, x1, y1, r, **kw):
    r = max(0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
    if r < 1:
        return c.create_rectangle(x0, y0, x1, y1, **kw)
    pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1,
           x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
    return c.create_polygon(pts, smooth=True, **kw)


def _line(c: tk.Canvas, x0, x1, y, style: int, bold: bool, color: str):
    if style <= 0:
        return
    w = 2 if bold else 1
    if style == 4:  # 波浪
        pts = []
        x, up = x0, True
        while x <= x1:
            pts += [x, y - 1.5 if up else y + 1.5]
            x, up = x + 3, not up
        if len(pts) >= 4:
            c.create_line(pts, fill=color, width=w, smooth=True)
        return
    dash = {2: (1, 2), 3: (4, 2)}.get(style)
    c.create_line(x0, y, x1, y, fill=color, width=w, dash=dash)


def draw_preview(c: tk.Canvas, style: dict, dark: bool, font: tkfont.Font, sel_keys: str, scale: float) -> None:
    c.delete("all")
    pal = style["dark" if dark else "light"]
    app_bg, app_text = ("#1e1e1e", "#d4d4d4") if dark else ("#ffffff", "#1a1a1a")
    c.configure(background=app_bg)
    px = lambda v: int(round(v * scale))  # noqa: E731
    lh = font.metrics("linespace")

    # 組字區：還沒確認的字（compBg）＋目前分段（targetBg）
    x, y = px(14), px(14)
    c.create_text(x, y, text="我想用", anchor="nw", font=font, fill=app_text)
    x += font.measure("我想用")
    for text, kind in (("有限猴子", "comp"), ("輸入法", "target")):
        w = font.measure(text)
        bg, fg = pal.get(kind + "Bg"), pal.get(kind + "Text") or app_text
        if bg:
            c.create_rectangle(x, y, x + w, y + lh, fill=bg, width=0)
        c.create_text(x, y, text=text, anchor="nw", font=font, fill=fg)
        _line(c, x, x + w, y + lh - 1, style.get(kind + "LineStyle", 0), style.get(kind + "LineBold", False),
              pal.get(kind + "Line") or fg)
        x += w
    c.create_line(x + 1, y, x + 1, y + lh, fill=app_text)  # 游標

    # 候選視窗
    cands = ["輸入法", "輸入", "書", "樹", "shu"]
    keys = sel_keys if sel_keys.strip() else ""
    m, padx, pady = px(style["margin"]), px(style["padX"]), px(style["padY"])
    gap, rs = px(style["selKeyGap"]), px(style["rowSpacing"])
    key_w = max((font.measure(k) for k in keys[: len(cands)]), default=0) if keys else 0
    row_h = lh + 2 * pady
    text_w = max(font.measure(t) for t in cands)
    win_w = 2 * m + 2 * padx + (key_w + gap if key_w else 0) + text_w + px(8)
    win_h = 2 * m + len(cands) * row_h + (len(cands) - 1) * rs
    wx0 = px(14) + font.measure("我想用")
    wy0 = y + lh + px(style["windowGap"])
    corner = style.get("corner", 3)
    wr = {2: px(8), 3: px(4)}.get(corner, 0)
    _round_rect(c, wx0, wy0, wx0 + win_w, wy0 + win_h, wr, fill=pal["bg"], outline=pal["border"])
    for i, cand in enumerate(cands):
        ry = wy0 + m + i * (row_h + rs)
        rx0, rx1 = wx0 + m, wx0 + win_w - m
        if i == 0:
            if style.get("hiliteFill", True):
                _round_rect(c, rx0, ry, rx1, ry + row_h, px(style["radius"]), fill=pal["hilite"], outline="")
            if style.get("hiliteBar", True):
                bh = row_h * style.get("barHeightPct", 50) / 100
                by = ry + (row_h - bh) / 2
                _round_rect(c, rx0, by, rx0 + px(style["barWidth"]), by + bh, px(style["barWidth"]) / 2,
                            fill=pal["accent"], outline="")
        tx = rx0 + padx
        if key_w and i < len(keys):
            c.create_text(tx, ry + pady, text=keys[i], anchor="nw", font=font, fill=pal["subtext"])
        if key_w:
            tx += key_w + gap
        c.create_text(tx, ry + pady, text=cand, anchor="nw", font=font, fill=pal["text"])


# ---- 小元件 ----


class ColorButton(ttk.Frame):
    """色塊＋按鈕：選顏色；nullable 時多一個「用程式的顏色」勾選（→ None）。"""

    def __init__(self, master, on_change, nullable=False):
        super().__init__(master)
        self.on_change = on_change
        self.value: str | None = None
        self.swatch = tk.Label(self, width=3, relief="solid", borderwidth=1)
        self.swatch.pack(side="left", padx=(0, 6))
        self.swatch.bind("<Button-1>", lambda e: self.pick())
        self.code = ttk.Label(self, width=8)
        self.code.pack(side="left")
        self.none_var = tk.BooleanVar()
        if nullable:
            ttk.Checkbutton(self, text="程式的顏色", variable=self.none_var, command=self._toggle_none).pack(side="left")

    def set(self, value: str | None) -> None:
        self.value = value
        self.none_var.set(value is None)
        self.swatch.configure(background=value or "#ffffff", text="" if value else "—")
        self.code.configure(text=value or "")

    def pick(self) -> None:
        got = colorchooser.askcolor(color=self.value or "#279165", parent=self)[1]
        if got:
            self.set(got.lower())
            self.on_change(self.value)

    def _toggle_none(self) -> None:
        if self.none_var.get():
            self.set(None)
            self.on_change(None)
        else:
            self.pick()
            if self.value is None:
                self.none_var.set(True)


# ---- 主視窗 ----


NUM_KEYS = [
    ("margin", "視窗內距", 0, 20), ("padX", "候選左右留白", 0, 30), ("padY", "候選上下留白", 0, 20),
    ("rowSpacing", "列距", 0, 20), ("selKeyGap", "選字鍵與字的距離", 0, 30), ("radius", "反白圓角", 0, 20),
    ("barWidth", "反白細條寬", 1, 10), ("barHeightPct", "反白細條高（%）", 10, 100),
    ("windowGap", "視窗與文字的距離", 0, 30), ("msgPadX", "訊息左右留白", 0, 30), ("msgPadY", "訊息上下留白", 0, 20),
]
BOOL_KEYS = [("hiliteFill", "反白填底色"), ("hiliteBar", "反白左側細條"),
             ("compLineBold", "還沒確認的字：粗線"), ("targetLineBold", "目前分段：粗線")]
CORNERS = ["系統預設", "直角", "圓角", "小圓角"]
LINE_STYLES = ["無", "實線", "點線", "虛線", "波浪"]
PALETTE_KEYS = [
    ("bg", "背景", False), ("border", "邊框", False), ("text", "文字", False), ("subtext", "選字鍵", False),
    ("hilite", "反白底色", False), ("accent", "反白細條", False),
    ("compBg", "還沒確認的字：底色", True), ("compText", "還沒確認的字：文字", True), ("compLine", "還沒確認的字：線", True),
    ("targetBg", "目前分段：底色", True), ("targetText", "目前分段：文字", True), ("targetLine", "目前分段：線", True),
]


class SettingsApp:
    def __init__(self, root: tk.Tk, backend: Backend):
        self.root = root
        self.backend = backend
        self.values, self.defaults = backend.get_settings()
        self.pending: dict = {}
        self._save_job = None
        self._loading = False
        self.scale = root.winfo_fpixels("1i") / 96

        root.title(TITLE)
        root.geometry(f"{int(920 * self.scale)}x{int(660 * self.scale)}")
        root.minsize(int(760 * self.scale), int(520 * self.scale))

        outer = ttk.Frame(root, padding=0)
        outer.pack(fill="both", expand=True)
        nav = ttk.Frame(outer, padding=(12, 16))
        nav.pack(side="left", fill="y")
        ttk.Separator(outer, orient="vertical").pack(side="left", fill="y")
        self.body = ttk.Frame(outer, padding=(20, 16))
        self.body.pack(side="left", fill="both", expand=True)
        self.status = ttk.Label(root, padding=(12, 6), foreground="#808080")
        self.status.pack(side="bottom", fill="x", before=outer)

        self.pages: dict[str, ttk.Frame] = {}
        self.nav_buttons: dict[str, ttk.Button] = {}
        self.page_var = tk.StringVar()
        for name, build in (
            ("外觀", self.build_appearance), ("輸入", self.build_input), ("中英模式", self.build_modes),
            ("Agent", self.build_agent), ("資料", self.build_data), ("診斷", self.build_diag),
        ):
            frame = ttk.Frame(self.body)
            build(frame)
            self.pages[name] = frame
            btn = ttk.Button(nav, text=name, width=10, command=lambda name=name: self.goto(name))
            btn.pack(fill="x", pady=2)
            self.nav_buttons[name] = btn
        self.page_var.set(os.environ.get("MONKIME_SETTINGS_PAGE", "外觀"))
        self.show_page()
        self.refresh_status()
        self.load_values()
        root.protocol("WM_DELETE_WINDOW", self.close)

    # ---- 共用 ----

    def goto(self, name: str) -> None:
        self.page_var.set(name)
        self.show_page()

    def show_page(self) -> None:
        current = self.page_var.get()
        for name, btn in self.nav_buttons.items():  # 目前這頁用主題色按鈕
            btn.configure(style="Accent.TButton" if name == current and HAS_SV else "Toolbutton" if HAS_SV else "TButton")
        for f in self.pages.values():
            f.pack_forget()
        self.pages[self.page_var.get()].pack(fill="both", expand=True)
        if self.page_var.get() == "中英模式":
            self.reload_modes()
        elif self.page_var.get() == "資料":
            self.reload_backups()
        elif self.page_var.get() == "診斷":
            self.reload_diag()

    def refresh_status(self, msg: str | None = None) -> None:
        self.status.configure(text=msg or self.backend.info)

    def heading(self, parent, text: str, sub: str = "") -> None:
        ttk.Label(parent, text=text, font=("Microsoft JhengHei UI", 16, "bold")).pack(anchor="w")
        if sub:
            ttk.Label(parent, text=sub, foreground="#808080", wraplength=int(640 * self.scale), justify="left").pack(
                anchor="w", pady=(2, 10))

    def set_value(self, key: str, value) -> None:
        """改一個設定（None：回到預設）；延遲合併後存。"""
        if self._loading:
            return
        self.values[key] = self.defaults[key] if value is None else value
        self.pending[key] = value
        if self._save_job is not None:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(SAVE_DELAY_MS, self.flush)
        self.update_preview()

    def flush(self) -> None:
        self._save_job = None
        if not self.pending:
            return
        values, self.pending = self.pending, {}
        try:
            self.backend.set_settings(values)
            self.refresh_status("已儲存" + ("，輸入法已套用" if self.backend.online else "（輸入法下次啟動套用）"))
        except Exception as e:
            messagebox.showerror(TITLE, f"儲存失敗：{e}", parent=self.root)

    def close(self) -> None:
        self.flush()
        self.root.destroy()

    def guarded(self, fn, *args):
        """要後端才能做的事：失敗就跳訊息。"""
        try:
            return fn(*args)
        except Exception as e:
            messagebox.showerror(TITLE, str(e), parent=self.root)
            self.refresh_status()
            return None

    # ---- 外觀 ----

    def style(self) -> dict:
        return merge(default_style(self.values["accent_color"], self.values["theme"]), self.values["style"] or {})

    def set_style(self, path: tuple[str, ...], value) -> None:
        over = copy.deepcopy(self.values.get("style") or {})
        node = over
        for k in path[:-1]:
            node = node.setdefault(k, {})
        node[path[-1]] = value
        self.set_value("style", over)

    def build_appearance(self, page: ttk.Frame) -> None:
        self.heading(page, "外觀", "改了就存。主題色、深淺色和下面的細節需要 finite-monkime 版的 PIME DLL；官方 DLL 只認字型與字級。")
        top = ttk.Frame(page)
        top.pack(fill="x")
        form = ttk.Frame(top)
        form.pack(side="left", anchor="n", padx=(0, 24))

        families = sorted({f for f in tkfont.families(self.root) if not f.startswith("@")})
        self.font_var = tk.StringVar()
        self.size_var = tk.IntVar()
        self.theme_var = tk.StringVar()
        ttk.Label(form, text="字型").grid(row=0, column=0, sticky="w", pady=4)
        cb = ttk.Combobox(form, textvariable=self.font_var, values=families, width=24)
        cb.grid(row=0, column=1, sticky="w", pady=4)
        cb.bind("<<ComboboxSelected>>", lambda e: self.set_value("font", self.font_var.get()))
        cb.bind("<FocusOut>", lambda e: self._font_typed())
        cb.bind("<Return>", lambda e: self._font_typed())
        ttk.Label(form, text="字級").grid(row=1, column=0, sticky="w", pady=4)
        sp = ttk.Spinbox(form, from_=6, to=48, textvariable=self.size_var, width=6,
                         command=lambda: self._int_changed("font_size", self.size_var, 6, 48))
        sp.grid(row=1, column=1, sticky="w", pady=4)
        sp.bind("<FocusOut>", lambda e: self._int_changed("font_size", self.size_var, 6, 48))
        ttk.Label(form, text="主題色").grid(row=2, column=0, sticky="w", pady=4)
        self.accent_btn = ColorButton(form, lambda v: self.set_value("accent_color", v))
        self.accent_btn.grid(row=2, column=1, sticky="w", pady=4)
        ttk.Label(form, text="深淺色").grid(row=3, column=0, sticky="w", pady=4)
        tf = ttk.Frame(form)
        tf.grid(row=3, column=1, sticky="w", pady=4)
        for v, t in (("system", "跟系統"), ("light", "淺色"), ("dark", "深色")):
            ttk.Radiobutton(tf, text=t, value=v, variable=self.theme_var,
                            command=lambda: self.set_value("theme", self.theme_var.get())).pack(side="left", padx=(0, 10))
        ttk.Label(form, text="試打").grid(row=4, column=0, sticky="w", pady=(14, 4))
        ttk.Entry(form, width=28).grid(row=4, column=1, sticky="w", pady=(14, 4))
        btns = ttk.Frame(form)
        btns.grid(row=5, column=1, sticky="w", pady=(10, 0))
        ttk.Button(btns, text="外觀恢復預設", command=self.reset_appearance).pack(side="left")
        self.adv_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(btns, text="進階", variable=self.adv_var, command=self._toggle_adv,
                        style="Switch.TCheckbutton" if HAS_SV else "TCheckbutton").pack(side="left", padx=12)

        prev = ttk.Frame(top)
        prev.pack(side="left", anchor="n")
        self.previews = []
        for dark, label in ((False, "淺色"), (True, "深色")):
            box = ttk.Frame(prev)
            box.pack(side="left", padx=(0, 12))
            ttk.Label(box, text=label, foreground="#808080").pack(anchor="w")
            cv = tk.Canvas(box, width=int(220 * self.scale), height=int(250 * self.scale), highlightthickness=1,
                           highlightbackground="#c0c0c0")
            cv.pack()
            self.previews.append((cv, dark))

        # 進階：可捲動
        self.adv = ttk.Frame(page)
        canvas = tk.Canvas(self.adv, highlightthickness=0, height=int(260 * self.scale))
        sb = ttk.Scrollbar(self.adv, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas)
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        canvas.bind_all("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units")
                        if self.adv.winfo_ismapped() else None)
        self._adv_canvas = canvas
        self.build_advanced(inner)

    def build_advanced(self, f: ttk.Frame) -> None:
        self.num_vars: dict[str, tk.IntVar] = {}
        g = ttk.LabelFrame(f, text="候選視窗", padding=10)
        g.grid(row=0, column=0, columnspan=2, sticky="nw", pady=6)
        for i, (k, label, lo, hi) in enumerate(NUM_KEYS):
            var = tk.IntVar()
            self.num_vars[k] = var
            ttk.Label(g, text=label).grid(row=i % 6, column=(i // 6) * 2, sticky="w", padx=(0, 6), pady=2)
            sp = ttk.Spinbox(g, from_=lo, to=hi, textvariable=var, width=5,
                             command=lambda k=k, var=var, lo=lo, hi=hi: self._style_int(k, var, lo, hi))
            sp.grid(row=i % 6, column=(i // 6) * 2 + 1, sticky="w", padx=(0, 18), pady=2)
            sp.bind("<FocusOut>", lambda e, k=k, var=var, lo=lo, hi=hi: self._style_int(k, var, lo, hi))
        self.bool_vars: dict[str, tk.BooleanVar] = {}
        h = ttk.LabelFrame(f, text="反白與線", padding=10)
        h.grid(row=1, column=0, columnspan=2, sticky="nw", pady=6)
        for i, (k, label) in enumerate(BOOL_KEYS):
            var = tk.BooleanVar()
            self.bool_vars[k] = var
            ttk.Checkbutton(h, text=label, variable=var,
                            command=lambda k=k, var=var: self.set_style((k,), var.get())).grid(
                row=i // 2, column=(i % 2) * 2, columnspan=2, sticky="w", padx=(0, 18))
        self.combo_vars: dict[str, tk.StringVar] = {}
        for i, (k, label, choices) in enumerate((("corner", "視窗圓角", CORNERS),
                                                  ("compLineStyle", "還沒確認的字：線", LINE_STYLES),
                                                  ("targetLineStyle", "目前分段：線", LINE_STYLES))):
            var = tk.StringVar()
            self.combo_vars[k] = var
            ttk.Label(h, text=label).grid(row=2 + i, column=0, sticky="w", pady=2)
            cb = ttk.Combobox(h, textvariable=var, values=choices, state="readonly", width=8)
            cb.grid(row=2 + i, column=1, sticky="w", pady=2)
            cb.bind("<<ComboboxSelected>>", lambda e, k=k, choices=choices, var=var:
                    self.set_style((k,), choices.index(var.get())))
        self.color_btns: dict[tuple[str, str], ColorButton] = {}
        for col, (theme, label) in enumerate((("light", "淺色的顏色"), ("dark", "深色的顏色"))):
            p = ttk.LabelFrame(f, text=label, padding=10)
            p.grid(row=2, column=col, sticky="nw", padx=(0, 12), pady=6)
            for i, (k, name, nullable) in enumerate(PALETTE_KEYS):
                ttk.Label(p, text=name).grid(row=i, column=0, sticky="w", padx=(0, 8), pady=1)
                btn = ColorButton(p, lambda v, theme=theme, k=k: self.set_style((theme, k), v), nullable)
                btn.grid(row=i, column=1, sticky="w", pady=1)
                self.color_btns[(theme, k)] = btn

    def _toggle_adv(self) -> None:
        if self.adv_var.get():
            self.adv.pack(fill="both", expand=True, pady=(14, 0))
        else:
            self.adv.pack_forget()

    def _font_typed(self) -> None:
        name = self.font_var.get().strip()
        if name and name != self.values["font"] and 0 < len(name) < 32:
            self.set_value("font", name)

    def _int_changed(self, key, var, lo, hi) -> None:
        try:
            v = int(var.get())
        except (tk.TclError, ValueError):
            return
        v = max(lo, min(hi, v))
        if v != self.values[key]:
            self.set_value(key, v)

    def _style_int(self, key, var, lo, hi) -> None:
        try:
            v = max(lo, min(hi, int(var.get())))
        except (tk.TclError, ValueError):
            return
        if v != self.style().get(key):
            self.set_style((key,), v)

    def reset_appearance(self) -> None:
        if not messagebox.askyesno(TITLE, "字型、字級、主題色、深淺色與所有外觀細節都回到預設？", parent=self.root):
            return
        for k in ("font", "font_size", "accent_color", "theme", "style"):
            self.set_value(k, None)
        self.load_values()

    def load_values(self) -> None:
        self._loading = True
        try:
            v = self.values
            self.font_var.set(v["font"])
            self.size_var.set(v["font_size"])
            self.accent_btn.set(v["accent_color"])
            self.theme_var.set(v["theme"])
            st = self.style()
            for k, var in self.num_vars.items():
                var.set(st[k])
            for k, var in self.bool_vars.items():
                var.set(bool(st[k]))
            self.combo_vars["corner"].set(CORNERS[st["corner"]] if 0 <= st["corner"] < 4 else CORNERS[3])
            for k in ("compLineStyle", "targetLineStyle"):
                self.combo_vars[k].set(LINE_STYLES[st[k]] if 0 <= st[k] < 5 else LINE_STYLES[0])
            for (theme, k), btn in self.color_btns.items():
                btn.set(st[theme][k])
            self.selkeys_var.set(v["sel_keys"])
            self.reading_var.set(v["show_reading"])
            self.punct_var.set(v["ctrl_punct"])
            self.mcp_var.set(v["mcp_enabled"])
            self.mcp_read_var.set(v["mcp_read"])
            self._sync_mcp()
        finally:
            self._loading = False
        self.update_preview()

    def update_preview(self) -> None:
        st = self.style()
        try:
            font = tkfont.Font(root=self.root, family=self.values["font"], size=self.values["font_size"])
        except tk.TclError:
            font = tkfont.Font(root=self.root, size=self.values["font_size"])
        for cv, dark in self.previews:
            draw_preview(cv, st, dark, font, self.values["sel_keys"], self.scale)
        if not self._loading:  # 主題色改了：進階裡由主題色推出來的顏色也要更新
            for (theme, k), btn in self.color_btns.items():
                btn.set(st[theme][k])

    # ---- 輸入 ----

    def build_input(self, page: ttk.Frame) -> None:
        self.heading(page, "輸入")
        self.selkeys_var = tk.StringVar()
        self.reading_var = tk.BooleanVar()
        self.punct_var = tk.BooleanVar()
        f = ttk.Frame(page)
        f.pack(anchor="w")
        ttk.Label(f, text="選字鍵").grid(row=0, column=0, sticky="w", pady=6)
        e = ttk.Entry(f, textvariable=self.selkeys_var, width=14)
        e.grid(row=0, column=1, sticky="w", pady=6)
        e.bind("<FocusOut>", lambda ev: self._selkeys_changed())
        e.bind("<Return>", lambda ev: self._selkeys_changed())
        ttk.Label(f, text="1 到 10 個不重複的鍵（例：123456789、asdfghjkl）", foreground="#808080").grid(
            row=0, column=2, sticky="w", padx=10)
        ttk.Checkbutton(f, text="候選沒開時顯示實際打的注音／英文", variable=self.reading_var,
                        command=lambda: self.set_value("show_reading", self.reading_var.get())).grid(
            row=1, column=0, columnspan=3, sticky="w", pady=6)
        ttk.Checkbutton(f, text="Ctrl＋按鍵輸入標點（會蓋過程式的 Ctrl+, Ctrl+[ 等快捷鍵）", variable=self.punct_var,
                        command=lambda: self.set_value("ctrl_punct", self.punct_var.get())).grid(
            row=2, column=0, columnspan=3, sticky="w", pady=6)
        ttk.Label(page, text="打錯校正、模糊音的細項開關之後開放。", foreground="#808080").pack(anchor="w", pady=(16, 0))

    def _selkeys_changed(self) -> None:
        v = self.selkeys_var.get()
        if v == self.values["sel_keys"]:
            return
        if not (1 <= len(v) <= 10 and len(set(v)) == len(v)):
            messagebox.showwarning(TITLE, "選字鍵要是 1 到 10 個不重複的鍵", parent=self.root)
            self.selkeys_var.set(self.values["sel_keys"])
            return
        self.set_value("sel_keys", v)

    # ---- 中英模式 ----

    def build_modes(self, page: ttk.Frame) -> None:
        self.heading(page, "中英模式", "在某個程式切換過中英模式，下次在這個程式打字就從那個模式開始。")
        self.modes_tree = ttk.Treeview(page, columns=("mode",), height=14, selectmode="browse")
        self.modes_tree.heading("#0", text="程式")
        self.modes_tree.heading("mode", text="模式")
        self.modes_tree.column("#0", width=int(320 * self.scale))
        self.modes_tree.column("mode", width=int(100 * self.scale))
        self.modes_tree.pack(anchor="w", fill="y")
        b = ttk.Frame(page)
        b.pack(anchor="w", pady=10)
        ttk.Button(b, text="改成中文", command=lambda: self._set_mode("zh")).pack(side="left")
        ttk.Button(b, text="改成英數", command=lambda: self._set_mode("en")).pack(side="left", padx=8)
        ttk.Button(b, text="忘記", command=lambda: self._set_mode(None)).pack(side="left")

    def reload_modes(self) -> None:
        self.modes_tree.delete(*self.modes_tree.get_children())
        for app, mode in self.backend.get_modes().items():
            self.modes_tree.insert("", "end", iid=app, text=app, values=("英數" if mode == "en" else "中文",))

    def _set_mode(self, mode) -> None:
        sel = self.modes_tree.selection()
        if not sel:
            return
        self.guarded(self.backend.set_mode, sel[0], mode)
        self.reload_modes()

    # ---- Agent ----

    def build_agent(self, page: ttk.Frame) -> None:
        self.heading(page, "Agent（MCP）", "讓 Claude Code 等 agent 透過 MCP 教輸入法專案用詞。預設關閉；只開放低風險的寫入（加詞）。")
        self.mcp_var = tk.BooleanVar()
        self.mcp_read_var = tk.BooleanVar()
        ttk.Checkbutton(page, text="允許 agent 透過 MCP 呼叫輸入法（加詞）", variable=self.mcp_var,
                        command=lambda: (self.set_value("mcp_enabled", self.mcp_var.get()), self._sync_mcp())).pack(
            anchor="w", pady=4)
        self.mcp_read_cb = ttk.Checkbutton(page, text="也允許 agent 讀取學到的詞（你的打字習慣，屬於隱私）",
                                           variable=self.mcp_read_var,
                                           command=lambda: self.set_value("mcp_read", self.mcp_read_var.get()))
        self.mcp_read_cb.pack(anchor="w", pady=4, padx=(24, 0))
        ttk.Label(page, text="重設、匯入、改設定等操作 agent 一律不能做。MCP 橋接程式還在開發中。",
                  foreground="#808080").pack(anchor="w", pady=(12, 0))

    def _sync_mcp(self) -> None:
        self.mcp_read_cb.state(["!disabled"] if self.mcp_var.get() else ["disabled"])

    # ---- 資料 ----

    def build_data(self, page: ttk.Frame) -> None:
        self.heading(page, "資料", "學習資料存在本機，不會上傳。匯入、還原、重設之前都會自動留一份備份。")
        b = ttk.Frame(page)
        b.pack(anchor="w", pady=(0, 12))
        ttk.Button(b, text="開啟資料夾", command=lambda: os.startfile(data_dir())).pack(side="left")
        ttk.Button(b, text="匯出…", command=self.export).pack(side="left", padx=8)
        ttk.Button(b, text="匯入…", command=self.import_).pack(side="left")
        ttk.Label(page, text="備份（每天一份保留 7 天，更早的每週一份保留 4 週）").pack(anchor="w")
        self.backup_tree = ttk.Treeview(page, columns=("time", "size"), height=10, selectmode="browse")
        self.backup_tree.heading("#0", text="檔名")
        self.backup_tree.heading("time", text="時間")
        self.backup_tree.heading("size", text="大小")
        self.backup_tree.column("#0", width=int(300 * self.scale))
        self.backup_tree.column("time", width=int(160 * self.scale))
        self.backup_tree.column("size", width=int(80 * self.scale), anchor="e")
        self.backup_tree.pack(anchor="w", pady=4)
        b2 = ttk.Frame(page)
        b2.pack(anchor="w", pady=8)
        ttk.Button(b2, text="從選取的備份還原", command=self.restore).pack(side="left")
        ttk.Button(b2, text="重設學習資料…", command=self.reset).pack(side="left", padx=24)

    def reload_backups(self) -> None:
        self.backup_tree.delete(*self.backup_tree.get_children())
        if not self.backend.online and not self.backend.check():
            self.refresh_status()
            return
        rows = self.guarded(self.backend.call, "data.backups") or []
        for r in rows:
            self.backup_tree.insert("", "end", iid=r["name"], text=r["name"],
                                    values=(r["time"], f"{r['size'] // 1024} KB"))

    def export(self) -> None:
        path = filedialog.asksaveasfilename(parent=self.root, title="匯出學習資料", defaultextension=".json",
                                            initialfile="finite-monkime-學習資料.json",
                                            filetypes=[("JSON", "*.json")])
        if path and self.guarded(self.backend.call, "data.export", path=os.path.abspath(path)) is not None:
            self.refresh_status(f"已匯出到 {path}")

    def import_(self) -> None:
        path = filedialog.askopenfilename(parent=self.root, title="匯入學習資料",
                                          filetypes=[("學習資料", "*.json *.sqlite"), ("所有檔案", "*.*")])
        if not path or not messagebox.askyesno(
                TITLE, "匯入會取代目前的學習資料（會先自動備份）。要繼續嗎？", parent=self.root):
            return
        r = self.guarded(self.backend.call, "data.import", path=os.path.abspath(path))
        if r is not None:
            self.refresh_status(f"已匯入；原本的資料備份在 {r['backup']}")
            self.reload_backups()

    def restore(self) -> None:
        sel = self.backup_tree.selection()
        if not sel:
            messagebox.showinfo(TITLE, "先在列表選一個備份", parent=self.root)
            return
        if not messagebox.askyesno(TITLE, f"用 {sel[0]} 取代目前的學習資料（會先自動備份）？", parent=self.root):
            return
        r = self.guarded(self.backend.call, "data.restore", name=sel[0])
        if r is not None:
            self.refresh_status(f"已還原；原本的資料備份在 {r['backup']}")
            self.reload_backups()

    def reset(self) -> None:
        if not messagebox.askyesno(TITLE, "清空所有學習資料（學到的詞、習慣、打錯習慣）？", parent=self.root):
            return
        if not messagebox.askyesno(TITLE, "再確認一次：真的要清空嗎？（會先自動備份，之後可以從備份還原）",
                                   icon="warning", default="no", parent=self.root):
            return
        r = self.guarded(self.backend.call, "data.reset", confirm="reset")
        if r is not None:
            self.refresh_status(f"已清空；原本的資料備份在 {r['backup']}")
            self.reload_backups()

    # ---- 診斷 ----

    def build_diag(self, page: ttk.Frame) -> None:
        self.heading(page, "診斷")
        self.diag_info = ttk.Label(page, justify="left")
        self.diag_info.pack(anchor="w")
        b = ttk.Frame(page)
        b.pack(anchor="w", pady=8)
        ttk.Button(b, text="重新整理", command=self.reload_diag).pack(side="left")
        ttk.Button(b, text="複製", command=self.copy_diag).pack(side="left", padx=8)
        self.log_text = tk.Text(page, height=16, wrap="none", font=("Consolas", 9))
        self.log_text.pack(fill="both", expand=True)

    def reload_diag(self) -> None:
        self.backend.check()
        self.refresh_status()
        self.log_text.delete("1.0", "end")
        if not self.backend.online:
            self.diag_info.configure(text=self.backend.info)
            return
        d = self.guarded(self.backend.call, "diag", lines=200)
        if d is None:
            return
        dll = "、".join(f"{a}：{v['kind']}（{v['modified']}）" for a, v in d["dll"].items()) or "找不到 PIME"
        um = d["user_model"]
        self.diag_info.configure(text=(
            f"版本 {d['version']}　Python {d['python']}　行程 {d['pid']}　連線中的程式 {d['clients']}\n"
            f"資料夾 {d['data_dir']}\nPIME DLL：{dll}\n"
            f"學習資料：{um['keys']} 筆計數、{um['user_words']} 個使用者詞"))
        self.log_text.insert("1.0", "\n".join(d["log"]))
        self.log_text.see("end")
        self._diag = d

    def copy_diag(self) -> None:
        d = getattr(self, "_diag", None)
        if d:
            self.root.clipboard_clear()
            self.root.clipboard_append(json.dumps(d, ensure_ascii=False, indent=2))
            self.refresh_status("已複製診斷資料")


HAS_SV = False


def focus_existing() -> bool:
    """已經開著就帶到前面，不開第二個。"""
    if sys.platform != "win32":
        return False
    user32 = ctypes.windll.user32
    hwnd = user32.FindWindowW(None, TITLE)
    if hwnd:
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        return True
    return False


def main() -> None:
    global HAS_SV
    if focus_existing():
        return
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # 高 DPI 不模糊
        except (AttributeError, OSError):
            pass
    root = tk.Tk()
    try:
        import sv_ttk

        sv_ttk.set_theme("dark" if system_is_dark() else "light")
        HAS_SV = True
    except ImportError:
        ttk.Style(root).theme_use("vista" if sys.platform == "win32" else "clam")
    for name in tkfont.names(root):  # 包含 sv-ttk 的 SunValley* 字型：中文才不會掉到細明體
        try:
            tkfont.nametofont(name, root).configure(family="Microsoft JhengHei UI")
        except tk.TclError:
            pass
    d = data_dir()
    SettingsApp(root, Backend(d / "settings.json", d / "app_modes.json"))
    root.mainloop()


if __name__ == "__main__":
    main()
