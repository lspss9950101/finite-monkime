{
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
let api = null;
let S = {values:{}, defaults:{}, style:null, modes:{}, progress:{}, online:false};

// ---- Errors in this page go to settings.log ----
let jsErrors = 0;
function report(e) {
  if (!api || !api.js_error || ++jsErrors > 10) return;
  api.js_error(String(e?.name || "Error"), String(e?.message || ""), String(e?.stack || "")).catch(() => {});
}
addEventListener("error", e => report(e.error || {name: "Error", stack: `at (page:${e.lineno}:${e.colno})`}));
addEventListener("unhandledrejection", e => report(e.reason));

// ---- Shared ----
let toastTimer = 0;
function toast(msg, err) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast on" + (err ? " err" : "");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.className = "toast", err ? 4200 : 1800);
}
function setConn() {
  $("#conn").classList.toggle("on", S.online);
  $("#conn-text").textContent = S.online ? "輸入法連線中" : "輸入法沒在跑：只能改設定";
  $("#conn").title = S.info || "";
}
// Pages with tabs; go() takes a tab's name too (the start menu and earlier shortcuts use those)
const TABS = {mydata: ["words", "history", "stats", "data"], about: ["update", "diag"]};
const PAGE_NAMES = {"快速設定": "setup", "教學": "tutorial", "外觀": "look", "輸入": "input", "快捷鍵": "keys", "快捷輸入": "phrases", "中英模式": "modes", "Agent": "agent",
  "我的資料": "mydata", "我的詞": "words", "學習紀錄": "history", "打字狀況": "stats", "資料": "data", "更新與診斷": "about", "更新": "update", "診斷": "diag"};
const lastTab = {};
function place(name) {  // [page, tab]
  const parent = Object.keys(TABS).find(p => TABS[p].includes(name));
  if (parent) return [parent, lastTab[parent] = name];
  return [name, TABS[name] ? lastTab[name] || TABS[name][0] : null];
}
function go(name) {
  const [shown, tab] = place(name), page = tab || shown;
  if (api && api.page) api.page(name);  // where to open again if the input method restarts meanwhile
  document.querySelectorAll(".page").forEach(p => p.classList.toggle("on", p.id === "page-" + shown));
  if (tab) {
    TABS[shown].forEach(t => $("#tab-" + t).classList.toggle("on", t === tab));
    document.querySelectorAll(`#page-${shown} .tabs button`).forEach(b => b.classList.toggle("on", b.dataset.tab === tab));
  }
  document.querySelectorAll("#nav button").forEach(b => b.classList.toggle("on", b.dataset.page === shown));
  if (page === "keys") renderKeys();
  if (page !== "keys") recording = null;
  if (page === "agent") loadProjects();
  if (page === "modes") renderModes();
  if (page === "phrases") renderPhrases();
  if (page === "data") loadBackups();
  if (page === "stats") loadStats();
  if (page === "history") loadHistory();
  if (page === "words") loadWords();
  if (page === "diag") loadDiag();
  if (page === "update") loadUpdate();
  if (page === "tutorial") setTimeout(() => $("#practice").focus(), 50);
  if (page === "setup") startSetup();
}
// ---- Settings: saved on change (merged with a delay) ----
let pending = {}, saveTimer = 0;
function setValue(key, value) {
  S.values[key] = value === null ? S.defaults[key] : value;
  pending[key] = value;
  if (CHOICE_KEYS.has(key)) renderChoices();
  clearTimeout(saveTimer); saveTimer = setTimeout(flush, 400);
  if (["accent_color", "theme", "style", "font", "font_size", "sel_keys"].includes(key)) refreshStyle();
}
async function flush() {
  const values = pending; pending = {};
  if (!Object.keys(values).length) return;
  const r = await api.set_settings(values);
  if (r.error) toast("儲存失敗：" + r.error, true);
  else toast(r.online ? "已儲存，輸入法已套用" : "已儲存，輸入法下次啟動時套用");
}
function paintAccent(color) {  // this window's own theme color, and the monkey at top left (monkey.py)
  const root = document.documentElement.style;
  root.setProperty("--accent", color);
  for (const [k, c] of Object.entries(S.style.monkey || {})) root.setProperty("--monkey-" + k, c);
}
let styleSeq = 0, liveNext = null, liveBusy = false;
async function refreshStyle() {
  const seq = ++styleSeq; liveNext = null;
  const style = await api.preview_style(S.values);
  if (seq !== styleSeq) return;  // a newer change is already on its way
  S.style = style;
  paintAccent(S.values.accent_color);
  renderPreview(); renderLookControls();
}
// While a color picker is open: redraw the preview only. Nothing is saved until the picker closes ("change"), and the controls
// are not rebuilt, since replacing the input would close its picker. One request at a time; colors dragged past meanwhile are skipped.
async function previewLive(values) {
  liveNext = values;
  if (liveBusy) return;
  liveBusy = true;
  try {
    while (liveNext) {
      const v = liveNext, seq = styleSeq; liveNext = null;
      const style = await api.preview_style(v);
      if (seq !== styleSeq) continue;  // saved meanwhile: refreshStyle draws the final color
      S.style = style;
      paintAccent(v.accent_color);
      renderPreview();
    }
  } finally { liveBusy = false; }
}
function setTypingLog(on) { S.values.typing_log_asked = true; setValue("typing_log", on); $("#typing-ask").hidden = true; }
function withStyle(path, value) {
  const over = structuredClone(S.values.style || {});
  let node = over;
  for (const k of path.slice(0, -1)) node = node[k] = node[k] || {};
  node[path.at(-1)] = value;
  return over;
}
function setStyle(path, value) { setValue("style", withStyle(path, value)); }

// ---- Appearance: preview (drawn the way the DLL draws) ----
// 1:1: WebView's CSS pixels already follow screen scaling, and the DLL is also "points x screen scaling", so draw at the actual size
const ZOOM = 1;
function renderPreview() {
  for (const dark of [false, true]) drawPreview($(dark ? "#prev-dark" : "#prev-light"), dark);
}
function drawPreview(el, dark) {
  const st = S.style, pal = st[dark ? "dark" : "light"], v = S.values;
  const px = n => n * ZOOM + "px";
  const fs = v.font_size * 96 / 72 * ZOOM;
  // attribute values are wrapped in double quotes, so font names use single quotes (esc turns ' into &#39;)
  const font = `font-family:'${esc(v.font)}','Microsoft JhengHei UI',sans-serif;font-size:${fs}px;line-height:1.35`;
  // the composition area is drawn by the program with its own font (here a normal editor's 15px); only the candidate window uses the input method's font and size
  const appFont = `font:15px/1.4 'Segoe UI','Microsoft JhengHei UI',sans-serif`;
  const appText = dark ? "#d4d4d4" : "#1a1a1a";
  const lineCss = kind => {
    const s = st[kind + "LineStyle"] || 0;
    if (!s) return "";
    const style = ["", "solid", "dotted", "dashed", "wavy"][s] || "solid";
    return `text-decoration:underline ${style} ${pal[kind + "Line"] || "currentColor"};text-decoration-thickness:${st[kind + "LineBold"] ? 2 : 1}px;text-underline-offset:3px;`;
  };
  const seg = (text, kind) => `<span style="background:${pal[kind + "Bg"] || "transparent"};color:${pal[kind + "Text"] || appText};${lineCss(kind)}">${text}</span>`;
  const keys = (v.sel_keys || "").trim() ? v.sel_keys : "";
  const cands = ["輸入法", "輸入", "書", "樹", "叔"];
  const corrected = 3;  // 樹: shown as a corrected candidate (typo_mark shade)
  const corner = {2: 8, 3: 4}[st.corner] ?? 0;
  const barH = st.barHeightPct;
  const win = (rows, extra = "") => `<div class="cand" style="${font};left:0;top:calc(100% + ${px(st.windowGap)});padding:${px(st.margin)};background:${pal.bg};border:1px solid ${pal.border};border-radius:${corner * ZOOM}px;box-shadow:0 8px 24px rgb(0 0 0/${dark ? .45 : .14});${extra}">${rows}</div>`;
  const row = (inner, bg = "", bar = "", i = 0) => `<div class="r" style="${bg}border-radius:${px(st.radius)};padding:${px(st.padY)} ${px(st.padX)};margin-top:${i ? px(st.rowSpacing) : 0}">${bar}${inner}</div>`;
  const rows = cands.map((c, i) => {
    const on = i === 0;
    const shaded = !on && i === corrected && String(v.typo_mark || "shade").startsWith("shade");
    const bg = on && st.hiliteFill ? `background:${pal.hilite};` : shaded ? `background:${pal.shade};` : "";
    const bar = on && st.hiliteBar ? `<i class="bar" style="width:${px(st.barWidth)};height:${barH}%;top:${(100 - barH) / 2}%;border-radius:${px(st.barWidth / 2)};background:${pal.accent}"></i>` : "";
    const key = keys ? `<span style="color:${pal.subtext};margin-right:${px(st.selKeyGap)};min-width:1ch">${esc(keys[i] || "")}</span>` : "";
    const plus = i === corrected && ["plus", "shade_plus"].includes(v.typo_mark) ? "⁺" : "";
    return row(`${key}<span style="color:${shaded ? pal.shadeText : pal.text}">${c}${plus}</span>`, bg, bar, i);
  }).join("");
  const caret = `<i class="caret" style="height:1.2em"></i>`;
  const scene = (label, comp, window, reserve, ghost = "") =>
    `<div class="scene" style="padding-bottom:${reserve}px"><div class="tag">${label}</div><div class="line" style="${appFont};color:${appText}">我想用<span style="position:relative;display:inline-block">${comp}${caret}${ghost}${window}</span></div></div>`;
  // the completion after the caret: without a color of its own, the DLL draws it in the number's color
  const ghost = `<span style="background:${pal.ghostBg || "transparent"};color:${pal.ghostText || pal.subtext};${lineCss("ghost")}">法</span>`;
  // typing: no candidates open, the candidate window shows the Bopomofo actually typed for the current segment (raw input); no highlight, no pick keys
  const readingH = st.windowGap + 2 * st.margin + 2 * st.padY + fs * 1.35 + 2 + 18;
  const typing = v.show_reading
    ? scene("打字中", seg("有限猴子", "comp") + seg("輸入", "comp"), win(row(`<span style="color:${pal.text}">ㄕㄨ ㄖㄨˋ</span>`)), readingH, ghost)
    : scene("打字中（不顯示原始輸入）", seg("有限猴子", "comp") + seg("輸入", "comp"), "", 18, ghost);
  const note = `<div class="msg-demo" style="${font};padding:${px(st.msgPadY)} ${px(st.msgPadX)};background:${pal.bg};color:${pal.text};border:1px solid ${pal.border};border-radius:${corner}px">中文</div>`;
  el.innerHTML = typing.replace(/<\/div>$/, note + "</div>") + scene("選字", seg("有限猴子", "comp") + seg("輸入法", "target"), win(rows), 0);
}

const PRESETS = ["#279165", "#0f6cbd", "#038387", "#5c2e91", "#c239b3", "#d13438", "#ca5010", "#986f0b", "#4c5a63"];
function renderLookControls() {
  const v = S.values;
  $("#swatches").innerHTML = PRESETS.map(c => `<button class="sw${c === v.accent_color ? " on" : ""}" data-c="${c}" style="background:${c}" title="${c}"></button>`).join("") +
    `<label class="sw-custom${PRESETS.includes(v.accent_color) ? "" : " on"}" title="自訂顏色"><input type="color" id="accent-custom" value="${esc(v.accent_color)}"></label>`;
  document.querySelectorAll("#theme-seg button").forEach(b => b.classList.toggle("on", b.dataset.v === v.theme));
  showFont(v.font);
  $("#font-size").value = v.font_size; $("#font-size-out").textContent = v.font_size;
  renderAdvanced();
}

// Advanced appearance: grouped by what the user sees. Row: [type, key, name, what it does, ...details]
//   num: min, max, unit; flag; choice: options; color: whether "the program's own color" is possible
const LINES = ["無", "實線", "點線", "虛線", "波浪"];
const ADV = [
  {title: "候選視窗", note: "選字時跳出來的清單", rows: [
    ["num", "windowGap", "離文字多遠", "視窗與正在打的字之間的距離", 0, 30],
    ["num", "margin", "外框留白", "邊框與候選之間的空白", 0, 20],
    ["num", "padX", "每列左右留白", "", 0, 30],
    ["num", "padY", "每列上下留白", "越大，每列越高", 0, 20],
    ["num", "rowSpacing", "列與列的間隔", "", 0, 20],
    ["num", "selKeyGap", "編號與字的距離", "", 0, 30],
    ["choice", "corner", "視窗的角", "Windows 11 才有圓角", ["系統預設", "直角", "圓角", "小圓角"]],
    ["color", "bg", "背景", ""], ["color", "border", "邊框", ""],
    ["color", "text", "候選字", ""], ["color", "subtext", "編號", ""],
    ["color", "shade", "校正來的候選：底色", "選字清單裡校正來的候選（設定「灰底」時）"], ["color", "shadeText", "校正來的候選：文字", ""]]},
  {title: "選到的候選", note: "清單裡目前選到的那一列", rows: [
    ["flag", "hiliteFill", "整列加底色", ""], ["color", "hilite", "底色", ""],
    ["num", "radius", "底色的圓角", "0 是直角", 0, 20],
    ["flag", "hiliteBar", "左邊加細條", ""], ["color", "accent", "細條顏色", ""],
    ["num", "barWidth", "細條寬度", "", 1, 10],
    ["num", "barHeightPct", "細條高度", "佔整列高度的百分比", 10, 100]]},
  {title: "正在改的詞", note: "還沒送出時，游標所在的那個詞", rows: [
    ["color", "targetBg", "底色", "Chrome 等程式不畫底色，只有底線", 1], ["color", "targetText", "文字", "", 1],
    ["choice", "targetLineStyle", "底線", "", LINES], ["flag", "targetLineBold", "底線加粗", ""], ["color", "targetLine", "底線顏色", "", 1]]},
  {title: "其他還沒送出的字", note: "同一句裡，游標不在上面的部分", rows: [
    ["color", "compBg", "底色", "", 1], ["color", "compText", "文字", "", 1],
    ["choice", "compLineStyle", "底線", "", LINES], ["flag", "compLineBold", "底線加粗", ""], ["color", "compLine", "底線顏色", "", 1]]},
  {title: "淡色補字", note: "接在游標後面、按 Tab 才會打進去的字", rows: [
    ["color", "ghostText", "文字", ""], ["color", "ghostBg", "底色", "Chrome 等程式不畫底色", 1],
    ["choice", "ghostLineStyle", "底線", "", LINES], ["color", "ghostLine", "底線顏色", "", 1]]},
  {title: "提示訊息", note: "切換中英、詢問時跳出的小視窗", rows: [
    ["num", "msgPadX", "左右留白", "", 0, 30], ["num", "msgPadY", "上下留白", "", 0, 20]]},
];
let advTheme = null;  // which set of colors is being edited
function advControl([type, k, name, , a, b]) {
  const st = S.style;
  switch (type) {
    case "num": return `<input class="num" type="number" id="a-${k}" data-k="${k}" min="${a}" max="${b}" value="${esc(st[k])}" aria-label="${name}">`;
    case "flag": return `<label class="switch"><input type="checkbox" id="a-${k}" data-k="${k}"${st[k] ? " checked" : ""} aria-label="${name}"><i></i></label>`;
    case "choice": return `<select class="sel" id="a-${k}" data-k="${k}" aria-label="${name}">${a.map((o, i) => `<option value="${i}"${i === st[k] ? " selected" : ""}>${o}</option>`).join("")}</select>`;
  }
  const c = st[advTheme][k], key = `${advTheme}.${k}`;
  const app = a ? `<label class="appc"><input type="checkbox" id="a-none-${k}" data-none="${key}"${c === null ? " checked" : ""}>用程式的顏色</label>` : "";
  return `<span class="color">${app}<code>${c ? esc(c) : "—"}</code><span class="chipc${c === null ? " none" : ""}" style="background:${c ? esc(c) : "transparent"}"><input type="color" id="a-${k}" data-color="${key}" value="${esc(c || "#000000")}" aria-label="${name}"></span></span>`;
}
function renderAdvanced() {
  const open = $("#adv").open;
  $("#page-look .preview").classList.toggle("compact", open);
  if (!open) return;
  advTheme = advTheme || (S.values.theme === "dark" || (S.values.theme === "system" && matchMedia("(prefers-color-scheme: dark)").matches) ? "dark" : "light");
  const active = document.activeElement?.id;
  document.querySelectorAll("#adv-theme button").forEach(b => b.classList.toggle("on", b.dataset.v === advTheme));
  $("#adv-groups").innerHTML = ADV.map(g => `<div class="group"><h3>${g.title}<span>${g.note}</span></h3>${g.rows.map(r =>
    `<div class="kvrow"><div><span>${r[2]}</span>${r[3] ? `<small>${r[3]}</small>` : ""}</div>${advControl(r)}</div>`).join("")}</div>`).join("");
  if (active) document.getElementById(active)?.focus();
}

// ---- Keyboard shortcuts ----
let KM = null, recording = null, keyErrors = [];
const PRETTY = {Left: "←", Right: "→", Up: "↑", Down: "↓", LShift: "左 Shift", RShift: "右 Shift", PageUp: "PgUp", PageDown: "PgDn"};
const CODE = {Enter: "Enter", NumpadEnter: "Enter", Escape: "Esc", Backspace: "Backspace", Tab: "Tab", Space: "Space", Delete: "Delete",
  Insert: "Insert", Home: "Home", End: "End", PageUp: "PageUp", PageDown: "PageDown", ArrowLeft: "Left", ArrowRight: "Right",
  ArrowUp: "Up", ArrowDown: "Down", Semicolon: ";", Equal: "=", Comma: ",", Minus: "-", Period: ".", Slash: "/", Backquote: "`",
  BracketLeft: "[", Backslash: "\\", BracketRight: "]", Quote: "'"};
const TAPS = {ShiftLeft: "LShift", ShiftRight: "RShift", ControlLeft: "Ctrl", ControlRight: "Ctrl"};
function codeName(code) {
  if (CODE[code]) return CODE[code];
  let m = code.match(/^Key([A-Z])$/) || code.match(/^Digit(\d)$/) || code.match(/^(F\d{1,2})$/);
  return m ? m[1] : null;
}
const binds = id => (S.values.keys || {})[id] ?? KM.actions.find(a => a.id === id).default;
function comboHtml(c, isTap) {
  const parts = isTap ? ["單按", PRETTY[c] || c] : c.split("+").map(k => PRETTY[k] || k);
  return parts.map((k, i) => i === 0 && isTap ? `<span class="hint">${k}</span>` : `<kbd>${esc(k)}</kbd>`).join("");
}
function renderKeys() {
  if (!KM) return;
  const groups = Object.entries(KM.contexts);
  $("#keys").innerHTML = groups.map(([ctx, label]) => {
    const rows = KM.actions.filter(a => a.context === ctx).map(a => {
      const list = binds(a.id), changed = (S.values.keys || {})[a.id] !== undefined;
      let ctl;
      if (a.id === "pick_hold") {
        ctl = `<label class="switch"><input type="checkbox" data-pick${list.length ? " checked" : ""}><i></i></label><span class="hint">${list.length ? "按住 Alt" : "關閉"}</span>`;
      } else {
        const chips = list.map((c, i) => `<span class="combo">${comboHtml(c, a.id === "toggle_english" && KM.taps.includes(c))}<button class="x" data-del="${a.id}:${i}" title="移除">×</button></span>`).join("");
        const rec = recording === a.id;
        ctl = chips + `<button class="kadd${rec ? " rec" : ""}" data-rec="${a.id}">${rec ? "按下新的按鍵…" : "＋ 新增"}</button>`;
      }
      const reset = changed ? `<button class="kreset" data-kreset="${a.id}">預設</button>` : "";
      return `<div class="krow${changed ? " changed" : ""}"><div class="kl"><b>${esc(a.label)}</b>${a.note ? `<span>${esc(a.note)}</span>` : ""}</div><div class="kbinds">${ctl}${reset}</div></div>`;
    }).join("");
    return `<div class="kgroup"><h3>${label}</h3><div class="rows">${rows}</div></div>`;
  }).join("");
  const err = $("#keys-err");
  err.hidden = !keyErrors.length; err.textContent = keyErrors.join("；");
}
async function setBinds(id, list) {
  const keys = structuredClone(S.values.keys || {});
  const def = KM.actions.find(a => a.id === id).default;
  if (JSON.stringify(list) === JSON.stringify(def)) delete keys[id]; else keys[id] = list;
  keyErrors = await api.check_keys(keys);
  if (keyErrors.length) { renderKeys(); return; }
  setValue("keys", Object.keys(keys).length ? keys : null);
  if (!Object.keys(keys).length) S.values.keys = {};
  renderKeys();
}
function stopRecording() { const setup = recording === "setup"; recording = null; setup ? renderSetup() : renderKeys(); }
let tapCandidate = null;
function onRecordKey(e) {
  if (!recording) return;
  e.preventDefault(); e.stopPropagation();
  if (e.type === "keyup") {
    if (tapCandidate && TAPS[e.code] === tapCandidate && ["toggle_english", "setup"].includes(recording)) { addBind(recording, tapCandidate); }
    tapCandidate = null; return;
  }
  if (["Shift", "Control", "Alt", "Meta"].includes(e.key)) { tapCandidate = TAPS[e.code] || null; return; }
  tapCandidate = null;
  const name = codeName(e.code);
  if (!name) { toast("這個鍵不能用", true); return; }
  const combo = [e.ctrlKey && "Ctrl", e.shiftKey && "Shift", e.altKey && "Alt", name].filter(Boolean).join("+");
  addBind(recording, combo);
}
function addBind(id, combo) {
  if (id === "setup") return setupKey(combo);
  const list = binds(id);
  recording = null;
  if (!list.includes(combo)) setBinds(id, [...list, combo]); else renderKeys();
}

// ---- Quick phrases ----
let phraseEditing = null;  // the trigger being changed (修改)
function renderPhrases() {
  const list = S.values.phrases || [];
  $("#phrases").innerHTML = list.map((p, i) =>
    `<div class="row"><div><b>${esc(p.trigger)}</b><span>${esc(p.text)}</span></div><span><button class="btn ghost" data-phrase-edit="${i}">修改</button> <button class="btn ghost" data-phrase-del="${i}">刪除</button></span></div>`
  ).join("") || `<div class="empty">還沒有快捷輸入。</div>`;
}
function addPhrase() {
  const trigger = $("#phrase-trigger").value.trim(), text = $("#phrase-text").value.trim();
  if ([...trigger].length < 2 || /\s/.test(trigger)) { toast("觸發詞至少 2 個字，不能有空白", true); $("#phrase-trigger").focus(); return; }
  if (!text) { toast("還沒填內容", true); $("#phrase-text").focus(); return; }
  const same = t => p => p.trigger.toLowerCase() === t.toLowerCase();
  let list = S.values.phrases || [];
  if (phraseEditing !== null && !same(trigger)({trigger: phraseEditing})) {  // renamed: in its old place
    list = list.filter(p => !same(trigger)(p)).map(p => same(phraseEditing)(p) ? {...p, trigger} : p);
  }
  phraseEditing = null;
  const at = list.findIndex(same(trigger));
  if (at < 0 && list.length >= 100) { toast("最多 100 個", true); return; }
  setValue("phrases", at < 0 ? [...list, {trigger, text}] : list.map((p, i) => i === at ? {trigger, text} : p));  // the same trigger: replaced
  $("#phrase-trigger").value = $("#phrase-text").value = ""; $("#phrase-trigger").focus();
  renderPhrases();
}
function onPhraseClick(e) {
  const list = S.values.phrases || [], edit = e.target.closest("[data-phrase-edit]"), del = e.target.closest("[data-phrase-del]");
  if (edit) {
    const p = list[+edit.dataset.phraseEdit];
    phraseEditing = p.trigger;
    $("#phrase-trigger").value = p.trigger; $("#phrase-text").value = p.text; $("#phrase-text").focus();
  } else if (del) { phraseEditing = null; setValue("phrases", list.filter((_, i) => i !== +del.dataset.phraseDel)); renderPhrases(); }
}

// ---- Chinese/English mode ----
function renderModes() {
  const apps = Object.entries(S.modes);
  $("#modes").innerHTML = apps.length ? apps.map(([app, m]) =>
    `<div class="tr"><span class="name">${esc(app)}</span><span class="seg" data-app="${esc(app)}"><button data-v="zh" class="${m === "zh" ? "on" : ""}">中文</button><button data-v="en" class="${m === "en" ? "on" : ""}">英數</button></span><button class="btn ghost small" data-forget="${esc(app)}">忘記</button></div>`).join("")
    : `<div class="empty">還沒有記錄。在某個程式裡切換過中英模式就會出現在這裡。</div>`;
}

// ---- Symbol categories ----
function renderSymbolCats() {
  const off = new Set(S.values.symbol_off || []);
  const box = $("#symbol-cats");
  box.classList.toggle("off", !S.values.symbols);
  box.innerHTML = S.symbolCategories.map(([k, name, ex]) =>
    `<button class="cat" data-cat="${k}" aria-pressed="${!off.has(k)}"><b>${esc(name)}</b><small>${esc(ex)}</small></button>`).join("");
}

// ---- One choice for several settings (the details under it are the settings themselves) ----
const HINTS_ON = {spell_tab: true, complete_en: true, complete_zh: true};
const CHOICES = {
  hints: {off: () => ({spell_tab: false, complete_en: false, complete_zh: false}),
    few: () => ({...HINTS_ON, hint_keys: 4}), normal: () => ({...HINTS_ON, hint_keys: 2}), many: () => ({...HINTS_ON, hint_keys: 1})},
  words: {both: () => ({learn_en_words: true, ask_words: true}), auto: () => ({learn_en_words: true, ask_words: false}),
    ask: () => ({learn_en_words: false, ask_words: true}), none: () => ({learn_en_words: false, ask_words: false})},
  typo: {all: () => ({typo_off: []}), fuzzy: () => ({typo_off: S.typoKinds.map(k => k[0]).filter(k => k !== "fuzzy")}),
    off: () => ({typo_off: S.typoKinds.map(k => k[0])})},
};
const CHOICE_KEYS = new Set(["spell_tab", "complete_en", "complete_zh", "hint_keys", "learn_en_words", "ask_words", "typo_off"]);
const sameValue = (a, b) => Array.isArray(a) ? a.length === (b || []).length && a.every(x => b.includes(x)) : a === b;
/** The option the settings match now; null: the details were set another way ("自訂"). */
function choiceOf(id) {
  return Object.keys(CHOICES[id]).find(v => Object.entries(CHOICES[id][v]()).every(([k, x]) => sameValue(x, S.values[k]))) ?? null;
}
function renderChoices() {
  for (const id of Object.keys(CHOICES)) {
    const now = choiceOf(id);
    document.querySelectorAll(`#choice-${id} button`).forEach(b => b.classList.toggle("on", b.dataset.v === now));
    $(`#choice-${id} em`).hidden = now !== null;
  }
}
function choose(id, v) {
  for (const [k, x] of Object.entries(CHOICES[id][v]())) setValue(k, x);
  fillForm();
}

// ---- Typo correction details ----
function renderTypoSwitches() {
  const off = new Set(S.values.typo_off || []), foff = new Set(S.values.fuzzy_off || []);
  $("#typo-kinds").innerHTML = S.typoKinds.map(([k, name, ex]) =>
    `<button class="cat" data-kind="${k}" aria-pressed="${!off.has(k)}"><b>${esc(name)}</b><small>${esc(ex)}</small></button>`).join("");
  const box = $("#fuzzy-pairs");
  box.classList.toggle("off", off.has("fuzzy"));
  box.innerHTML = S.fuzzyPairs.map(p =>
    `<button class="cat" data-pair="${p}" aria-pressed="${!foff.has(p)}"><b>${p[0]} ↔ ${p[1]}</b></button>`).join("");
}
function renderDefaultMode() {
  document.querySelectorAll("#default-mode button").forEach(b => b.classList.toggle("on", b.dataset.v === (S.values.default_mode || "zh")));
  document.querySelectorAll("#typo-mark button").forEach(b => b.classList.toggle("on", b.dataset.v === (S.values.typo_mark || "shade")));
  document.querySelectorAll("#zh-en-space button").forEach(b => b.classList.toggle("on", b.dataset.v === (S.values.zh_en_space || "auto")));
}

// ---- Quick setup: one question a page. Asked only what people differ in, the input method cannot learn and is noticed at once;
// a question is one thing and no two options do the same. What is set now is marked, and a question left alone changes nothing ----
const FUZZY_EX = {"ㄣㄥ": "真／蒸", "ㄓㄗ": "知／資", "ㄔㄘ": "吃／疵", "ㄕㄙ": "是／四", "ㄈㄏ": "飛／灰", "ㄌㄋ": "蘭／男", "ㄢㄤ": "山／商"};
// opts: [option, what it sets, what the user will notice]
const SETUP = [
  {id: "toggle", title: "用什麼鍵切換中文和英數？", key: true, opts: [
    ["單按 Shift", () => ({keys: setupKeys(null)}), "按一下就放開；Shift＋字母照常打大寫"],
    ["其他鍵", null, "點這裡，再按你要的鍵"]]},
  {id: "sel", title: "選字時用哪排鍵？", opts: [
    ["數字 1–9", () => ({sel_keys: "123456789"}), "最常見"],
    ["字母 a–l", () => ({sel_keys: "asdfghjkl"}), "手不用離開中排；候選開著時這些字母用來選字"]]},
  {id: "typo", title: "注音打錯時，要幫你改嗎？", opts: [
    ["全部都改", () => CHOICES.typo.all(), "按到隔壁鍵、漏打、順序顛倒、聲調錯，都會試著改對"],
    ["只改模糊音", () => CHOICES.typo.fuzzy(), "ㄣ／ㄥ、ㄓ／ㄗ 這類；其他照你打的轉換"],
    ["不要改", () => CHOICES.typo.off(), "完全照你打的注音轉換"]]},
  {id: "fuzzy", title: "哪些音你分不清楚？", note: "亮著的兩個音，打哪個都可以；分得清楚的點一下關掉。", fuzzy: true,
    when: () => setupNow("typo_off").indexOf("fuzzy") < 0},
  {id: "complete", title: "字打到一半，要提示後面嗎？", note: "按 Tab 採用，不理它就照常打。", opts: [
    ["中文和英文都要", () => ({complete_zh: true, complete_en: true}), "迫不及 → 迫不及待、environ → environment"],
    ["只要中文", () => ({complete_zh: true, complete_en: false}), "迫不及 → 迫不及待"],
    ["只要英文", () => ({complete_zh: false, complete_en: true}), "environ → environment"],
    ["都不要", () => ({complete_zh: false, complete_en: false}), "打字時不跳出補完"]]},
  {id: "space", title: "中文和英文之間要空一格嗎？", note: "例如「我們 meeting」或「我們meeting」。英數模式接在中文後面打也一樣。", opts: [
    ["照我的習慣", () => ({zh_en_space: "auto"}), "看你平常有沒有打空格，習慣明確後沒打也幫你補"],
    ["照我打的", () => ({zh_en_space: "keep"}), "有打才有，不會自己加"],
    ["一律加", () => ({zh_en_space: "always"}), "我們 meeting"],
    ["一律不加", () => ({zh_en_space: "never"}), "我們meeting；打了空格也拿掉"]]},
  {id: "words", title: "遇到沒見過的英文字，要記住嗎？", note: "記住以後，打中文時夾著這個字也認得。", opts: [
    ["自動記，也會問我", () => CHOICES.words.both(), "打過 3 次就記住；第二次打到時先問"],
    ["只自動記", () => CHOICES.words.auto(), "打過 3 次就記住，不會問"],
    ["問過我才記", () => CHOICES.words.ask(), "第二次打到時問，答應才記住"],
    ["不要記", () => CHOICES.words.none(), "只認得詞庫裡和你自己加的字"]]},
  {id: "ctrl", title: "Ctrl＋逗號要做什麼？", note: "Ctrl＋句號、Ctrl＋[ 這些也一樣。", opts: [
    ["打出「，」", () => ({ctrl_punct: true}), "會蓋過程式自己的快捷鍵"],
    ["留給程式", () => ({ctrl_punct: false}), "編輯器的快捷鍵照常能用"]]},
  {id: "log", title: "要記錄打字狀況嗎？", note: "只記次數和出問題的那一小段，只存在這台電腦。沒選就不記錄。", opts: [
    ["記錄，偶爾問我", () => ({typing_log: true, ask_rating: true}), "出問題時在游標旁問「影響大嗎？」"],
    ["只記錄", () => ({typing_log: true, ask_rating: false}), "不會問你"],
    ["不記錄", () => ({typing_log: false}), "「打字狀況」頁不會有資料"]]},
];
let setupStep = 0, setupAns = {};  // setupAns: question -> {setting: value}
const setupSame = (a, b) => sameValue(a, b) || JSON.stringify(a) === JSON.stringify(b);
const setupSaved = k => k === "typing_log" && !S.values.typing_log_asked ? undefined : k === "keys" ? S.values.keys || {} : S.values[k];
function setupNow(k) {
  for (const a of Object.values(setupAns)) if (k in a) return a[k];
  return setupSaved(k) ?? (k.endsWith("_off") ? [] : undefined);
}
const setupQs = () => SETUP.filter(q => !q.when || q.when());
/** All shortcuts with another key for switching; null: the default one. */
function setupKeys(combo) {
  const {toggle_english, ...rest} = S.values.keys || {};
  return combo ? {...rest, toggle_english: [combo]} : rest;
}
/** Which option is marked; -1: not answered yet, or set another way on its own page. */
function setupPicked(q) {
  const on = q.opts.findIndex(o => o[1] && Object.entries(o[1]()).every(([k, x]) => setupSame(x, setupNow(k))));
  return on < 0 && q.key ? 1 : on;
}
function startSetup() { setupStep = 0; setupAns = {}; renderSetup(); }
function setupPick(q, i) { setupAns[q.id] = q.opts[i][1](); }
function setupFuzzy(pair) {
  const off = setupNow("fuzzy_off");
  setupAns.fuzzy = {fuzzy_off: off.includes(pair) ? off.filter(p => p !== pair) : [...off, pair]};
}
async function setupKey(combo) {
  if (!/^(F\d+$|Ctrl|Alt|LShift$|RShift$|Shift\+(F\d+|Space)$)/.test(combo)) { toast("這個鍵打字會用到，請加上 Ctrl 或 Alt，或用 F1–F12", true); return; }
  recording = null;
  const keys = setupKeys(combo), errors = await api.check_keys(keys);
  if (errors.length) toast(errors.join("；"), true); else setupAns.toggle = {keys};
  renderSetup();
}
/** question -> what would really change */
function setupChanges() {
  return setupQs().map(q => [q, Object.fromEntries(Object.entries(setupAns[q.id] || {}).filter(([k, x]) => !setupSame(x, setupSaved(k) ?? (k.endsWith("_off") ? [] : undefined))))])
    .filter(([, c]) => Object.keys(c).length);
}
const setupPlan = () => Object.assign({}, ...setupChanges().map(c => c[1]));
const setupCombos = () => setupNow("keys").toggle_english || [];
const comboText = c => (KM?.taps.includes(c) ? "單按 " : "") + c.split("+").map(k => PRETTY[k] || k).join("＋");
function setupAnswer(q) {
  if (q.fuzzy) return S.fuzzyPairs.filter(p => !setupNow("fuzzy_off").includes(p)).map(p => `${p[0]}／${p[1]}`).join("、") || "都分得清楚";
  const on = setupPicked(q);
  return q.key && on === 1 ? setupCombos().map(comboText).join("、") || "沒有設定" : q.opts[on][0];
}
function setupQuestion(q) {
  const head = `<h2>${esc(q.title)}</h2>${q.note ? `<p class="q-note">${esc(q.note)}</p>` : ""}`;
  if (q.fuzzy) {
    const off = new Set(setupNow("fuzzy_off"));
    return head + `<div class="answers two">${S.fuzzyPairs.map(p => `<button class="answer" data-fuzzy="${p}" aria-pressed="${!off.has(p)}"><b>${p[0]} ↔ ${p[1]}</b><span>${esc(FUZZY_EX[p] || "")}</span></button>`).join("")}</div>`;
  }
  const on = setupPicked(q), rec = recording === "setup";
  const custom = on < 0 && q.id !== "log" ? `<p class="q-note">你另外調過細項，不選就維持現在的樣子。</p>` : "";
  return head + `<div class="answers">${q.opts.map((o, i) => {
    const text = q.key && i === 1 ? rec ? "按下你要的鍵…" : on === 1 ? `現在是 ${setupAnswer(q)}；點這裡換一個` : o[2] : o[2];
    return `<button class="answer${rec && i === 1 ? " rec" : ""}" data-opt="${i}" aria-pressed="${rec ? i === 1 : i === on}"><b>${esc(o[0])}</b><span>${esc(text)}</span></button>`;
  }).join("")}</div>` + custom;
}
function setupSummary() {
  const changes = setupChanges();
  return changes.length ? `<h2>要改這些</h2><p class="q-note">按「套用」才會改，其他設定不變。</p>
    <dl class="kv">${changes.map(([q]) => `<dt>${esc(q.title)}</dt><dd><b>${esc(setupAnswer(q))}</b></dd>`).join("")}</dl>`
    : `<h2>不用改任何設定</h2><p class="q-note">現在的設定就是你選的樣子。</p>`;
}
function renderSetup() {
  const qs = setupQs(), q = qs[setupStep];
  $("#setup-count").textContent = q ? `第 ${setupStep + 1} 題，共 ${qs.length} 題` : "確認";
  $("#setup-card").innerHTML = q ? setupQuestion(q) : setupSummary();
  $("#setup-back").disabled = setupStep === 0;
  $("#setup-next").textContent = q ? "下一題" : setupChanges().length ? "套用" : "完成";
}
function setupFinish(apply) {
  if (apply) for (const [k, x] of Object.entries(setupPlan())) {
    if (k === "typing_log") setTypingLog(x);
    else if (k === "keys" && !Object.keys(x).length) { setValue("keys", null); S.values.keys = {}; }
    else setValue(k, x);
  }
  setValue("setup_done", true);
  fillForm(); renderKeys();
  toast(apply ? "已套用設定" : "之後可以從「快速設定」重做");
  go(Object.keys(S.progress).length ? "look" : "tutorial");
}

// ---- Agent ----
const mcpCmds = () => S.mcpCommands.map(([name, cmd]) =>
  `<div class="cmd"><b>${esc(name)}</b><code>${esc(cmd)}</code><button class="btn ghost small" data-copy>複製</button></div>`).join("");
async function loadProjects() {
  const box = $("#projects");
  $("#mcp-cmds").innerHTML = mcpCmds();
  if (!S.online) { box.innerHTML = `<div class="empty">輸入法沒在跑。先用一下輸入法，這裡就會列出各專案的用詞。</div>`; return; }
  const r = await api.call("terms.projects", {});
  if (r.error) { box.innerHTML = `<div class="empty">${esc(r.error)}</div>`; return; }
  const items = Object.entries(r.result);
  box.innerHTML = items.length ? items.map(([p, words]) => {
    const name = p.split(/[\\/]/).filter(Boolean).at(-1) || p;
    // all Chinese words are listed; English words (mostly file names and function names from scanning git) list only the first few
    const en = words.filter(w => /^[\x00-\x7f]+$/.test(w)), zh = words.filter(w => !/^[\x00-\x7f]+$/.test(w));
    const text = [zh.join("、"), en.length ? `英文 ${en.length} 個：${en.slice(0, 12).join(", ")}${en.length > 12 ? "…" : ""}` : ""].filter(Boolean).join("　");
    return `<div class="tr"><div><b>${esc(name)}</b><div class="terms">${esc(text)}</div></div><span class="meta">${words.length} 個詞</span><button class="btn ghost small" data-rmproj="${esc(p)}">移除</button></div>`;
  }).join("") : `<div class="empty">還沒有專案用詞。打開上面的開關、把 MCP 加到你的 agent 後，agent 在專案裡啟動時，輸入法就會學到專案的檔名、函式名，agent 也能教它專案的中文用詞。</div>`;
}

// ---- Typing status ----
const pct = x => x == null ? "—" : `${Math.round(x * 100)}%`;
const num = (x, d = 1) => x == null ? "—" : x.toFixed(d);
function problemText(p) {
  const s = p.sample || {};
  switch (p.kind) {
    case "retype_unknown": case "retype_known": return `${esc(s.typed)} → ${esc(s.fixed)}<small>最後是「${esc(s.final)}」</small>`;
    case "pick_far": return `${esc(s.reading)}：${esc(s.auto)} → ${esc(s.final)}<small>第 ${esc(s.rank)} 個候選</small>`;
    case "reverted_correction": return `${esc(s.reading)}：${esc(s.auto)} → ${esc(s.final)}<small>校正成「${esc(s.auto)}」被換掉</small>`;
    case "resegment": return `${esc(s.auto)} → ${esc(s.final)}<small>${esc(s.reading)}</small>`;
    case "abandon": return `${esc(s.reading)}<small>當時是「${esc(s.auto)}」</small>`;
    default: return esc(p.sig);
  }
}
async function loadStats() {
  $("#typing-ask").hidden = !!S.values.typing_log_asked;
  const cards = $("#stat-cards"), vers = $("#stat-versions"), probs = $("#stat-problems");
  if (!S.online) {
    cards.innerHTML = ""; $("#stat-typo").textContent = "";
    vers.innerHTML = `<div class="empty">輸入法沒在跑。先用一下輸入法，這裡就會顯示打字狀況。</div>`;
    probs.innerHTML = `<div class="empty">—</div>`; $("#stat-ratings").innerHTML = ""; return;
  }
  const [r, q] = await Promise.all([api.call("stats.summary", {days: 30}), api.call("stats.problems", {limit: 30})]);
  if (r.error || q.error) { vers.innerHTML = `<div class="empty">${esc(r.error || q.error)}</div>`; return; }
  const sm = r.result, w = sm.totals.week || {}, all = sm.totals.all || {};
  const card = (v, label, sub) => `<div class="stat"><b>${v}</b><span>${label}</span><small>${sub}</small></div>`;
  cards.innerHTML = [
    card(pct(w.first_ok_rate), "首選直接送出", `全部 ${pct(all.first_ok_rate)}`),
    card(num(w.edits_per_sentence, 2), "每句修正次數", `全部 ${num(all.edits_per_sentence, 2)}`),
    card(num(w.keys_per_char, 2), "每字按鍵", `全部 ${num(all.keys_per_char, 2)}`),
    card(w.sentences || 0, "最近 7 天句數", `全部 ${all.sentences || 0}`),
  ].join("");
  const ty = sm.typo || {};
  $("#stat-typo").textContent = ty.rate == null ? "" :
    `打錯校正：最近約 ${pct(ty.rate)} 的字是打錯再校正的，校正成本 × ${num(ty.scale, 2)}（打得越準越不會亂改，打得亂就放寬；重開輸入法從 × 1 開始）`;
  vers.innerHTML = sm.versions.length ? sm.versions.slice().reverse().map(v => `<div class="tr vrow">
      <div><b class="mono">${esc(v.key)}</b>${v.key === sm.version ? ' <span class="kind">目前</span>' : ""}<div class="meta">${esc(v.first_day)}${v.last_day !== v.first_day ? " ～ " + esc(v.last_day) : ""}</div></div>
      <span class="meta">${v.sentences} 句</span><span class="meta">首選 ${pct(v.first_ok_rate)}</span><span class="meta">每句修正 ${num(v.edits_per_sentence, 2)}</span></div>`).join("")
    : `<div class="empty">還沒有紀錄。打幾句之後再回來看。</div>`;
  probs.innerHTML = q.result.length ? q.result.map(p => `<div class="tr prow"><span class="kind">${esc(p.name)}</span>
      <div class="what">${problemText(p)}</div><span class="meta">×${p.count}　${esc((p.last_seen || "").slice(5, 10))}</span></div>`).join("")
    : `<div class="empty">目前沒有值得分析的問題。</div>`;
  const rt = Object.entries(sm.ratings || {});
  $("#stat-ratings").innerHTML = rt.length ? rt.map(([k, a]) => `<div class="tr vrow"><span>${esc(KIND_NAMES[k] || k)}</span>
      <span class="meta">很卡 ${a.bad}</span><span class="meta">還好 ${a.ok}</span><span class="meta">${a.mute ? "不再問" : `沒回答 ${a.ignored}`}</span></div>`).join("")
    : `<div class="empty">還沒問過。</div>`;
}
const KIND_NAMES = {retype_unknown: "沒見過的打錯", retype_known: "打錯沒校正對", reverted_correction: "校正被改掉",
  resegment: "分段不對", pick_far: "候選排太後面", abandon: "改了還是放棄", many_edits: "改了很多次"};

// ---- Data ----
async function loadHistory() {
  const box = $("#history");
  if (!S.online) { box.innerHTML = `<div class="empty">輸入法沒在跑。</div>`; return; }
  const r = await api.call("history.list", {limit: 300});
  if (r.error) { box.innerHTML = `<div class="empty">${esc(r.error)}</div>`; return; }
  if (!r.result.length) {
    box.innerHTML = `<div class="empty">${S.values.learn_history ? "還沒有紀錄。親自選字、改掉自動結果之後，這裡就會出現。" : "記錄學習關著。"}</div>`;
    return;
  }
  box.innerHTML = r.result.map(e => `<div class="tr${e.undone ? " undone" : ""}"><div><b>${esc(e.learned.join("、"))}</b>` +
    `<div class="terms">${esc(e.time)}${e.app ? "　" + esc(e.app) : ""}</div></div>` +
    (e.undone ? `<span class="meta">已撤銷</span>` : `<button class="btn ghost small" data-undo="${e.id}">撤銷</button>`) + `</div>`).join("");
}

// ---- My words ----
const WORD_KINDS = [
  ["mine", "自己加的", "你自己加的詞，不會自動消失。"],
  ["auto", "自動學的", "你常打、詞庫沒有的詞。很久沒用會自動消失；刪掉後如果又常打，會再學起來。"],
  ["en", "英文", "記住的英文字，用在補完和拼字檢查。"],
  ["project", "專案", "專案的用詞和檔名，只在那個專案裡有效，所以不能在這裡逐一刪除。要整個移除，到「Agent」頁。"],
  ["often", "常打的詞", "詞庫原本就有、你常打的詞，依打過的次數排列。「忘記」只清掉你的使用習慣，這個詞還是打得出來。"],
];
const WORDS_SHOWN = 200;
let words = null, wordKind = "mine";
async function loadWords() {
  if (!S.online) { $("#words-kind").innerHTML = $("#words-note").textContent = ""; $("#words").innerHTML = `<div class="empty">輸入法沒在跑。先用一下輸入法（Win＋空白鍵切換），這裡就能看到學到的詞。</div>`; return; }
  const r = await api.call("words.list", {limit: 5000});
  if (r.error) { $("#words").innerHTML = `<div class="empty">${esc(r.error)}</div>`; return; }
  const own = new Set(r.result.user_words.map(w => w.word));  // forgetting one of these also deletes the word: only in its own list
  words = {mine: [], auto: [], en: [], project: [], often: r.result.frequent.filter(w => !own.has(w.word) && !own.has(w.word.toLowerCase())).map(w => ({word: w.word, about: `約 ${Math.max(1, Math.round(w.count))} 次`}))};
  const seen = new Map();
  for (const w of r.result.user_words) {  // a word with two readings is one row: deleting removes both
    const reading = w.reading.join(" "), old = seen.get(w.word);
    if (old) { if (reading) old.about += "／" + reading; continue; }
    const row = {word: w.word, about: reading};
    seen.set(w.word, row); words[w.source].push(row);
  }
  renderWords();
}
function renderWords() {
  if (!words) return;
  const find = $("#words-find").value.trim().toLowerCase();
  const hit = k => find ? words[k].filter(w => w.word.toLowerCase().includes(find)) : words[k];
  $("#words-kind").innerHTML = WORD_KINDS.map(([k, name]) => `<button type="button" data-kind="${k}" class="${k === wordKind ? "on" : ""}" aria-pressed="${k === wordKind}">${name} ${hit(k).length}</button>`).join("");
  $("#words-note").textContent = WORD_KINDS.find(([k]) => k === wordKind)[2];
  const list = hit(wordKind), verb = wordKind === "often" ? "忘記" : "刪除";
  $("#words").innerHTML = !list.length ? `<div class="empty">${find ? "這一類沒有符合的詞。" : "還沒有。"}</div>`
    : list.slice(0, WORDS_SHOWN).map(w => `<div class="tr"><div><b>${esc(w.word)}</b></div><span class="meta">${esc(w.about)}</span>` +
      (wordKind === "project" ? "" : `<button class="btn ghost small" data-word="${esc(w.word)}" aria-label="${verb}「${esc(w.word)}」">${verb}</button>`) + `</div>`).join("") +
      (list.length > WORDS_SHOWN ? `<div class="empty">還有 ${list.length - WORDS_SHOWN} 個，用搜尋找。</div>` : "");
}
async function addWord() {
  const word = $("#word-new").value.trim(), reading = $("#word-reading").value.trim();
  if (!word) return;
  const r = await api.call("words.add", reading ? {word, reading: reading.split(/\s+/)} : {word});
  if (r.error) { toast(r.error, true); if (r.error.includes("讀音")) $("#word-reading").focus(); return; }
  toast(r.result.added ? `已加入「${word}」${r.result.reading.length ? "（" + r.result.reading.join(" ") + "）" : ""}` : `「${word}」已經有了`);
  $("#word-new").value = $("#word-reading").value = ""; $("#word-new").focus();
  wordKind = r.result.reading.length ? "mine" : "en"; $("#words-find").value = "";
  loadWords();
}
async function removeWord(btn) {
  if (!btn.classList.contains("danger-solid")) {  // the second click does it
    const verb = btn.textContent;
    btn.textContent = `確定${verb}`; btn.classList.add("danger-solid");
    setTimeout(() => { if (btn.isConnected) { btn.textContent = verb; btn.classList.remove("danger-solid"); } }, 3000);
    return;
  }
  const word = btn.dataset.word, r = await api.call("words.forget", {word});
  if (r.error) return toast(r.error, true);
  toast(wordKind === "often" ? `已忘記「${word}」的使用習慣` : `已刪除「${word}」`);
  loadWords();
}

async function loadBackups() {
  const box = $("#backups");
  if (!S.online) { box.innerHTML = `<div class="empty">輸入法沒在跑。先用一下輸入法（Win＋空白鍵切換），這裡就能管理備份。</div>`; return; }
  const r = await api.call("data.backups", {});
  if (r.error) { box.innerHTML = `<div class="empty">${esc(r.error)}</div>`; return; }
  box.innerHTML = r.result.length ? r.result.map(b => `<div class="tr"><span class="name mono">${esc(b.name)}</span><span class="meta">${esc(b.time)}　${Math.max(1, Math.round(b.size / 1024))} KB</span><button class="btn ghost small" data-restore="${esc(b.name)}">還原</button></div>`).join("")
    : `<div class="empty">還沒有備份。輸入法每天第一次存檔時會備份一份。</div>`;
}
async function dataCall(method, params, done) {
  const r = await api.call(method, params);
  if (r.error) toast(r.error, true); else { toast(done(r.result)); loadBackups(); }
}

// ---- Diagnostics ----
let lastDiag = null;
async function loadDiag() {
  const st = await api.state(); Object.assign(S, st); setConn();
  const n = await api.errors(), errors = n.count ? `${n.count} 次，最後一次 ${n.last}` : "沒有";
  if (!S.online) { $("#diag-kv").innerHTML = `<dt>狀態</dt><dd>${esc(S.info)}</dd><dt>資料夾</dt><dd>${esc(S.dataDir)}</dd><dt>最近 7 天的錯誤</dt><dd>${esc(errors)}</dd>`; $("#diag-log").textContent = ""; return; }
  const r = await api.call("diag", {lines: 200});
  if (r.error) { toast(r.error, true); return; }
  const d = lastDiag = r.result;
  const dll = Object.entries(d.dll).map(([a, x]) => `${a}：${x.kind === "official" ? "官方版" : "finite-monkime 版"}（${x.modified}）`).join("　") || "找不到 PIME";
  const rows = [["最近 7 天的錯誤", errors], ["版本", d.version], ["Python", d.python], ["行程", d.pid], ["連線中的程式", d.clients], ["資料夾", d.data_dir], ["PIME DLL", dll],
    ["模型", `語言模型${d.lm ? "已載入" : "沒載入"}、重排模型${d.rerank ? "已載入" : "沒載入"}`],
    ["學習資料", `${d.user_model.keys} 筆計數、${d.user_model.user_words} 個使用者詞`]];
  $("#diag-kv").innerHTML = rows.map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("");
  const log = $("#diag-log"); log.textContent = d.log.join("\n"); log.scrollTop = log.scrollHeight;
}

// ---- Updates (updater.py) ----
let updateInfo = null, updatePoll = 0;
async function loadUpdate(quiet = false) {
  clearTimeout(updatePoll);
  if (!S.online) { $("#update-kv").innerHTML = `<dt>狀態</dt><dd>${esc(S.info)}</dd>`; $("#update-actions").hidden = $("#update-progress").hidden = true; return; }
  const r = await api.call("update.status");
  if (r.error) { if (!quiet) toast(r.error, true); return; }
  const before = updateInfo, u = updateInfo = r.result;
  const when = u.last_check ? new Date(u.last_check * 1000).toLocaleString() : "還沒檢查過";
  const latest = u.phase === "check" ? "檢查中…" : u.latest || "已是最新版";
  const rows = [["目前版本", u.current], ["最新版本", latest], ["上次檢查", when]];
  if (u.skipped) rows.push(["略過的版本", u.skipped]);
  if (u.error) rows.push(["問題", u.error]);
  if (u.dev) rows.push(["說明", "從原始碼執行，不會自動檢查"]);
  $("#update-kv").innerHTML = rows.map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("");
  $("#update-actions").hidden = !u.latest;
  const installing = u.phase === "download" || u.phase === "verify";
  const pct = u.size ? Math.min(100, Math.floor(u.done / u.size * 100)) : 0, mb = n => (n / 1e6).toFixed(1);
  $("#update-progress").hidden = !installing;
  $("#update-progress i").style.width = pct + "%";
  $("#update-progress .meter").setAttribute("aria-valuenow", pct);
  $("#update-progress span").textContent = u.phase === "verify" ? "核對檔案…" : `下載中 ${pct}%（${mb(u.done)}／${mb(u.size)} MB）`;
  $("#update-install").disabled = !u.available || !!u.phase;
  $("#update-check").disabled = $("#update-skip").disabled = !!u.phase;
  for (const el of [$("#nav-update"), $("#tab-new")]) {
    const dot = !installing && u.available;
    el.textContent = installing ? pct + "%" : "";
    el.classList.toggle("new-dot", dot);
    if (dot) { el.setAttribute("role", "img"); el.setAttribute("aria-label", "有新版本"); }
    else { el.removeAttribute("role"); el.removeAttribute("aria-label"); }
  }
  if (u.started && !(before && before.started)) toast(/Mac/.test(navigator.platform) ? "安裝程式已打開，請照它的步驟完成"
    : "已啟動安裝程式：設定視窗會先關閉，輸入法暫停約一分鐘，裝好後兩者都會自動回來");
  clearTimeout(updatePoll);  // another call may have finished meanwhile
  if (u.phase) updatePoll = setTimeout(() => loadUpdate(quiet), installing ? 300 : 1000);
}
function renderUpdateSettings() {
  $("#check-updates").checked = S.values.check_updates !== false;
  document.querySelectorAll("#update-channel button").forEach(b => b.classList.toggle("on", b.dataset.v === (S.values.update_channel || "auto")));
}

// ---- Beginner tutorial ----
const DACHEN = [
  [["1","ㄅ"],["2","ㄉ"],["3","ˇ"],["4","ˋ"],["5","ㄓ"],["6","ˊ"],["7","˙"],["8","ㄚ"],["9","ㄞ"],["0","ㄢ"],["-","ㄦ"]],
  [["q","ㄆ"],["w","ㄊ"],["e","ㄍ"],["r","ㄐ"],["t","ㄔ"],["y","ㄗ"],["u","ㄧ"],["i","ㄛ"],["o","ㄟ"],["p","ㄣ"]],
  [["a","ㄇ"],["s","ㄋ"],["d","ㄎ"],["f","ㄑ"],["g","ㄕ"],["h","ㄘ"],["j","ㄨ"],["k","ㄜ"],["l","ㄠ"],[";","ㄤ"]],
  [["z","ㄈ"],["x","ㄌ"],["c","ㄏ"],["v","ㄒ"],["b","ㄖ"],["n","ㄙ"],["m","ㄩ"],[",","ㄝ"],[".","ㄡ"],["/","ㄥ"]],
];
const ZHU = Object.fromEntries(DACHEN.flat());
// JSON between the markers: tests/test_tutorial.py types every lesson into the real input method.
// seq: keys to press; "選字鍵" = the number in front of `pick` (it depends on what was learned, so it is not fixed). again: typed twice, the second text differs.
// goal: what has to be done to pass; target: what check() looks for in the box. tip: shown when the lesson is done
const LESSONS = /*lessons*/[
  {"id": "first", "glyph": "我", "name": "第一個詞", "target": "我們", "seq": ["j", "i", "3", "a", "p", "Enter"],
   "goal": "打出「我們」，按 Enter 送出",
   "text": "照著亮起來的鍵打「ㄨㄛˇ ㄇㄣ」，打完按 Enter 送出。",
   "tip": "不用選字，它會自己組成詞。"},
  {"id": "mixed", "glyph": "開", "name": "中英混打", "target": "開meeting", "seq": ["d", "9", "m", "e", "e", "t", "i", "n", "g", "Enter"],
   "goal": "不切換模式，打出「開meeting」並送出",
   "text": "英文直接接著打，不用切換模式。前面的字會跟著後面打的內容自己改對。",
   "tip": "檔名、路徑和網址也可以這樣直接打。"},
  {"id": "tone", "glyph": "你", "name": "省略聲調", "target": "你好", "seq": ["s", "u", "c", "l", "Enter"],
   "goal": "不打聲調，打出「你好」並送出",
   "text": "聲調可以不打。只打 ㄋㄧ ㄏㄠ，照樣轉成「你好」。",
   "tip": "打聲調會更準，轉錯時再補也可以。"},
  {"id": "pick", "glyph": "事", "name": "自己選字", "target": "事", "pick": "事", "seq": ["g", "4", "↓", "選字鍵", "Enter"],
   "goal": "從候選清單選「事」，送出",
   "text": "ㄕˋ 有很多同音字。按 ↓ 打開候選，找到「事」，按它前面的數字。",
   "tip": "平常選過的字會記住，下次排前面。"},
  {"id": "fix", "glyph": "妳", "name": "回頭改字", "target": "妳好我們", "pick": "妳好", "seq": ["s", "u", "3", "c", "l", "3", "j", "i", "3", "a", "p", "←", "↓", "選字鍵", "Enter"],
   "goal": "先打「你好我們」，不要刪掉，把前面改成「妳好」，送出「妳好我們」",
   "text": "打完「你好我們」才想到要「妳好」。按 ← 回到「你好」後面，按 ↓ 打開候選，再選「妳好」。",
   "tip": "← → 一次移動一個詞，加 Ctrl 一次一個字。"},
  {"id": "range", "glyph": "有", "name": "自己選範圍", "target": "有事", "pick": "有事", "seq": ["u", ".", "3", "g", "4", "Shift＋←", "Shift＋←", "↓", "選字鍵", "Enter"],
   "goal": "先打出「有是」，用 Shift＋← 選起來改成「有事」，送出",
   "text": "打 ㄧㄡˇ ㄕˋ 會變成「有是」，因為它被當成兩個詞。按兩次 Shift＋← 把兩個字一起選起來，再按 ↓ 選「有事」。",
   "tip": "斷詞斷錯時都可以這樣改；Shift＋→ 往右選。"},
  {"id": "after", "glyph": "她", "name": "送出後才改", "target": "另一個ㄊㄚ", "again": ["他", "她", "它", "牠", "祂"], "seq": ["w", "8", " ", "Enter", "Backspace", "w", "8", " ", "Enter"],
   "goal": "送出一個 ㄊㄚ，用退格刪掉再打一次，第二次送出的字要和第一次不同",
   "text": "打 ㄊㄚ 送出後，才發現不是要這個字？用退格刪掉，再打一次同樣的音，它會換一個字給你。",
   "tip": "平常這樣改，它也會知道剛才選錯了。"},
  {"id": "complete", "glyph": "env", "name": "Tab 補完", "target": "environment", "seq": ["e", "n", "v", "i", "r", "o", "n", "Tab", "Enter"],
   "goal": "只打到 environ，按 Tab 補成「environment」，送出",
   "text": "長的字不用打完。打 environ，後面出現淡色的 ment 時，按 Tab 補完。",
   "tip": "中文的詞也會補。英文拼錯（例如 teh）時，提示的是修正，一樣按 Tab。不要的話不用理它，繼續打就好。"},
  {"id": "raw", "glyph": "原", "name": "Tab 換回原文", "target": "5j/", "seq": ["5", "j", "/", "Tab", "Enter"],
   "goal": "打出「中」之後按 Tab 換回「5j/」，送出",
   "text": "想打「5j/」卻被轉成「中」？旁邊沒有提示時，按 Tab 會換回原本按的鍵。",
   "tip": "再按一次 Tab 可以換成注音符號。"},
  {"id": "symbol", "glyph": "→", "name": "打出符號", "target": "→", "pick": "→", "seq": ["r", "u", "0", "4", "w", ".", "6", "↓", "選字鍵", "Enter"],
   "goal": "打「箭頭」，從候選清單選「→」，送出",
   "text": "打符號的名字就找得到符號。打「箭頭」，按 ↓ 打開候選，選「→」。",
   "tip": "表情符號也可以，例如「讚」。同一個選過兩次後，打到名稱旁邊就會提示，按 Tab 直接換。"},
  {"id": "phrase", "glyph": "速", "name": "快捷輸入", "target": "有限猴子輸入法", "seq": ["m", "o", "n", "k", "i", "m", "e", "Tab"],
   "goal": "打 monkime，按 Tab 換成「有限猴子輸入法」",
   "text": "常打的內容可以用一個短短的觸發詞代替。已經預設一筆：打 monkime，旁邊出現提示時按 Tab。",
   "tip": "到「快捷輸入」頁加入自己的 Email、地址，也可以改掉或刪掉預設的這筆。"},
  {"id": "shift", "glyph": "A", "name": "Shift 切英數", "target": "su3", "seq": ["Shift", "s", "u", "3", "Shift"],
   "goal": "按一下 Shift，打出「su3」（不是「你」），再按一下 Shift 切回中文",
   "text": "要打一整段英文或代碼時，單按一下 Shift 切到英數模式，打 su3。打完再按一次 Shift 切回中文。",
   "tip": "記得再按一次 Shift 切回中文。每個程式會各自記住上次用的模式。"}
]/*end*/;
let cur = 0, composing = false, won = false, committed = [];

function renderLevels() {
  const done = LESSONS.filter(l => S.progress[l.id]).length, all = LESSONS.length;
  $("#score-num").textContent = done; $("#score-of").textContent = `／${all} 關`;
  $("#score-bar").style.width = (100 * done / all) + "%";
  $("#nav-done").textContent = done && done < all ? `${done}/${all}` : "";
  $("#levels").innerHTML = LESSONS.map((l, i) => {
    const ok = !!S.progress[l.id], cls = ["lv", ok ? "done" : "", i === cur ? "cur" : ""].join(" ");
    return `<li><button class="${cls}" data-lv="${i}" aria-label="第 ${i + 1} 關 ${l.name}${ok ? "，已完成" : ""}"><span class="cap${l.glyph.length > 1 ? " long" : ""}"><small>${i + 1}</small>${l.glyph}${ok ? '<svg class="ok" viewBox="0 0 16 16"><path d="M4 8.3l2.7 2.7L12 5.5"/></svg>' : ""}</span><span class="lvname">${l.name}</span></button></li>`;
  }).join("");
}
function keyLabel(k) { return {"Backspace": "⌫ 退格", " ": "空白"}[k] || k; }
function renderLesson() {
  const l = LESSONS[cur];
  won = false; committed = [];
  $("#win").hidden = true;
  $("#lesson-no").textContent = `第 ${cur + 1} 關`;
  $("#lesson-title").textContent = l.name;
  $("#lesson-text").textContent = l.text;
  $("#lesson-goal").textContent = l.goal;
  $("#feedback").textContent = ""; $("#feedback").className = "feedback";
  $("#practice").value = "";
  $("#lesson-seq").innerHTML = l.seq.map((k, i) => `<span class="sk" data-i="${i}"><em>${i + 1}</em><b>${esc(keyLabel(k))}</b>${ZHU[k] ? `<span>${ZHU[k]}</span>` : ""}</span>`).join("");
  const order = {};
  l.seq.forEach((k, i) => { (order[k] = order[k] || []).push(i + 1); });
  $("#kb").innerHTML = DACHEN.map((row, r) => `<div class="kr r${r + 1}">${row.map(([k, z]) =>
    `<span class="k${order[k] ? " on" : ""}" data-k="${esc(k)}"><i>${esc(k)}</i><span>${z}</span>${order[k] ? `<b class="ord">${order[k].join("·")}</b>` : ""}</span>`).join("")}</div>`).join("") +
    `<div class="kr r5"><span class="k wide${order[" "] ? " on" : ""}" data-k=" "><span>ˉ 空白鍵</span>${order[" "] ? `<b class="ord">${order[" "].join("·")}</b>` : ""}</span></div>`;
  renderLevels();
}
let demoTimer = 0;
function demo() {
  clearInterval(demoTimer);
  const l = LESSONS[cur]; let i = 0;
  const clear = () => document.querySelectorAll(".k.press,.sk.lit").forEach(e => e.classList.remove("press", "lit"));
  if (REDUCED) return;
  demoTimer = setInterval(() => {
    clear();
    if (i >= l.seq.length) { clearInterval(demoTimer); return; }
    document.querySelector(`.k[data-k="${CSS.escape(l.seq[i])}"]`)?.classList.add("press");
    document.querySelector(`.sk[data-i="${i}"]`)?.classList.add("lit");
    i++;
  }, 520);
}
function check() {
  if (won) return;
  const l = LESSONS[cur], got = $("#practice").value.replace(/\s+/g, "");
  const fb = $("#feedback");
  if (composing) { fb.textContent = "還沒送出：打完按 Enter"; fb.className = "feedback"; return; }  // (the box also holds the faint completion now: no verdict yet)
  if (!got) { fb.textContent = ""; return; }
  if (l.again) {  // the same sounds twice: done when another character came out
    if (!l.again.includes(got)) { fb.textContent = `目前是「${got}」，按「重來」再試一次`; fb.className = "feedback warn"; return; }
    if (committed.some(x => x !== got)) return win();
    if (!committed.includes(got)) committed.push(got);
    fb.textContent = `先當作不要「${got}」：按退格刪掉，再打一次`; fb.className = "feedback";
    return;
  }
  if (got.includes(l.target)) return win();
  if (got.length >= l.target.length) { fb.textContent = `還沒過關：送出的是「${got}」，要的是「${l.target}」。按「重來」再試一次`; fb.className = "feedback warn"; }
  else { fb.textContent = `還差一點：要的是「${l.target}」`; fb.className = "feedback"; }
}
async function win() {
  won = true;
  const l = LESSONS[cur];
  S.progress = await api.save_progress(l.id);
  const all = LESSONS.every(x => S.progress[x.id]);
  $("#win-title").textContent = all ? "全部完成" : "完成";
  $("#win-sub").textContent = l.tip;
  $("#win-next").hidden = cur === LESSONS.length - 1;
  $("#win").hidden = false;
  renderLevels();
  $("#win-next").focus();
}

// ---- Events ----
function bind() {
  $("#wc-min").addEventListener("click", () => api.win_minimize());
  $("#wc-max").addEventListener("click", () => { document.body.classList.toggle("maxed"); api.win_toggle_max(); });
  document.querySelector(".rz").addEventListener("mousedown", e => {
    const edge = e.target.dataset.e; if (!edge || e.button !== 0) return;
    e.preventDefault(); api.win_resize_start(edge);
  });
  $("#wc-close").addEventListener("click", async () => { clearTimeout(saveTimer); await flush(); api.win_close(); });
  $("#nav").addEventListener("click", e => { const b = e.target.closest("button"); if (b) go(b.dataset.page); });
  document.querySelectorAll(".tabs").forEach(t => t.addEventListener("click", e => { const b = e.target.closest("[data-tab]"); if (b) go(b.dataset.tab); }));
  // appearance
  $("#swatches").addEventListener("click", e => { const b = e.target.closest(".sw"); if (b) setValue("accent_color", b.dataset.c); });
  $("#swatches").addEventListener("change", e => { if (e.target.id === "accent-custom") setValue("accent_color", e.target.value.toLowerCase()); });
  $("#swatches").addEventListener("input", e => {
    if (e.target.id !== "accent-custom") return;
    document.querySelectorAll("#swatches .sw").forEach(b => b.classList.remove("on"));
    e.target.parentElement.classList.add("on");
    previewLive({...S.values, accent_color: e.target.value.toLowerCase()});
  });
  $("#theme-seg").addEventListener("click", e => { const b = e.target.closest("button"); if (b) setValue("theme", b.dataset.v); });
  $("#font").addEventListener("change", e => { const v = e.target.value; if (v && v.length < 32) setValue("font", v); });
  $("#font-size").addEventListener("input", e => { $("#font-size-out").textContent = e.target.value; setValue("font_size", +e.target.value); });
  $("#look-reset").addEventListener("click", () => { for (const k of ["font", "font_size", "accent_color", "theme", "style"]) setValue(k, null); toast("外觀已恢復預設"); });
  $("#adv").addEventListener("toggle", renderAdvanced);
  $("#adv-theme").addEventListener("click", e => { const b = e.target.closest("button"); if (b) { advTheme = b.dataset.v; renderAdvanced(); } });
  $("#adv-reset").addEventListener("click", () => { setValue("style", null); toast("進階外觀已恢復預設"); });
  $("#adv").addEventListener("input", e => {
    const t = e.target;
    if (!t.dataset.color) return;
    const c = t.value.toLowerCase(), chip = t.parentElement, none = chip.parentElement.querySelector("[data-none]");
    chip.style.background = c; chip.classList.remove("none"); chip.previousElementSibling.textContent = c;
    if (none) none.checked = false;
    previewLive({...S.values, style: withStyle(t.dataset.color.split("."), c)});
  });
  $("#adv").addEventListener("change", e => {
    const t = e.target, k = t.dataset.k;
    if (t.classList.contains("num")) { const v = Math.max(+t.min, Math.min(+t.max, Math.round(+t.value || 0))); setStyle([k], v); }
    else if (t.type === "checkbox" && k) setStyle([k], t.checked);
    else if (t.tagName === "SELECT") setStyle([k], +t.value);
    else if (t.dataset.color) setStyle(t.dataset.color.split("."), t.value.toLowerCase());
    else if (t.dataset.none) setStyle(t.dataset.none.split("."), t.checked ? null : S.style[t.dataset.none.split(".")[0]][t.dataset.none.split(".")[1]] || "#279165");
  });
  // input
  const selKeys = v => { if (v.length >= 1 && v.length <= 10 && new Set(v).size === v.length) { setValue("sel_keys", v); $("#sel-keys").value = v; } else { toast("選字鍵要是 1 到 10 個不重複的鍵", true); $("#sel-keys").value = S.values.sel_keys; } };
  $("#sel-keys").addEventListener("change", e => selKeys(e.target.value));
  document.querySelectorAll(".chip[data-keys]").forEach(b => b.addEventListener("click", () => selKeys(b.dataset.keys)));
  $("#show-reading").addEventListener("change", e => setValue("show_reading", e.target.checked));
  $("#ctrl-punct").addEventListener("change", e => setValue("ctrl_punct", e.target.checked));
  $("#symbols").addEventListener("change", e => { setValue("symbols", e.target.checked); renderSymbolCats(); });
  $("#spell-candidates").addEventListener("change", e => setValue("spell_candidates", e.target.checked));
  $("#spell-tab").addEventListener("change", e => setValue("spell_tab", e.target.checked));
  $("#complete-en").addEventListener("change", e => setValue("complete_en", e.target.checked));
  $("#complete-zh").addEventListener("change", e => setValue("complete_zh", e.target.checked));
  $("#hint-keys").addEventListener("input", e => { $("#hint-keys-out").textContent = e.target.value; setValue("hint_keys", +e.target.value); });
  $("#explain-candidates").addEventListener("change", e => setValue("explain_candidates", e.target.checked));
  $("#learn-history").addEventListener("change", async e => { await setValue("learn_history", e.target.checked); loadHistory(); });
  $("#history").addEventListener("click", async e => {
    const id = e.target.dataset.undo;
    if (!id) return;
    e.target.disabled = true;
    const r = await api.call("history.undo", {id: Number(id)});
    if (r.error) { e.target.disabled = false; e.target.textContent = "失敗"; e.target.title = r.error; return; }
    loadHistory();
  });
  $("#phrases-add").addEventListener("submit", e => { e.preventDefault(); addPhrase(); });
  $("#phrases").addEventListener("click", onPhraseClick);
  $("#words-add").addEventListener("submit", e => { e.preventDefault(); addWord(); });
  $("#words-find").addEventListener("input", renderWords);
  $("#words-kind").addEventListener("click", e => { const b = e.target.closest("[data-kind]"); if (b) { wordKind = b.dataset.kind; renderWords(); } });
  $("#words").addEventListener("click", e => { if (e.target.dataset.word !== undefined) removeWord(e.target); });
  $("#history-clear").addEventListener("click", async () => { await api.call("history.clear"); loadHistory(); });
  $("#learn-en-words").addEventListener("change", e => setValue("learn_en_words", e.target.checked));
  $("#ask-words").addEventListener("change", e => setValue("ask_words", e.target.checked));
  for (const id of Object.keys(CHOICES)) $(`#choice-${id}`).addEventListener("click", e => { const b = e.target.closest("[data-v]"); if (b) choose(id, b.dataset.v); });
  $("#symbol-cats").addEventListener("click", e => {
    const b = e.target.closest("[data-cat]"); if (!b) return;
    const off = new Set(S.values.symbol_off || []);
    off.has(b.dataset.cat) ? off.delete(b.dataset.cat) : off.add(b.dataset.cat);
    setValue("symbol_off", [...off]); renderSymbolCats();
  });
  $("#typo-kinds").addEventListener("click", e => {
    const b = e.target.closest("[data-kind]"); if (!b) return;
    const off = new Set(S.values.typo_off || []);
    off.has(b.dataset.kind) ? off.delete(b.dataset.kind) : off.add(b.dataset.kind);
    setValue("typo_off", [...off]); renderTypoSwitches();
  });
  $("#fuzzy-pairs").addEventListener("click", e => {
    const b = e.target.closest("[data-pair]"); if (!b) return;
    const off = new Set(S.values.fuzzy_off || []);
    off.has(b.dataset.pair) ? off.delete(b.dataset.pair) : off.add(b.dataset.pair);
    setValue("fuzzy_off", [...off]); renderTypoSwitches();
  });
  $("#default-mode").addEventListener("click", e => {
    const b = e.target.closest("[data-v]"); if (!b) return;
    setValue("default_mode", b.dataset.v); renderDefaultMode();
  });
  $("#typo-mark").addEventListener("click", e => {
    const b = e.target.closest("[data-v]"); if (!b) return;
    setValue("typo_mark", b.dataset.v); renderDefaultMode();
  });
  $("#update-check").addEventListener("click", async () => {
    const r = await api.call("update.check"); if (r.error) { toast(r.error, true); return; }
    loadUpdate();
  });
  $("#update-install").addEventListener("click", async () => {
    $("#update-install").disabled = true;
    const r = await api.call("update.install"); if (r.error) toast(r.error, true);
    loadUpdate();
  });
  $("#update-skip").addEventListener("click", async () => {
    if (!updateInfo || !updateInfo.latest) return;
    const r = await api.call("update.skip", {version: updateInfo.latest}); if (r.error) { toast(r.error, true); return; }
    loadUpdate();
  });
  $("#update-page").addEventListener("click", () => { if (updateInfo && updateInfo.page) api.open_release(updateInfo.page); });
  $("#check-updates").addEventListener("change", e => setValue("check_updates", e.target.checked));
  $("#update-channel").addEventListener("click", e => {
    const b = e.target.closest("[data-v]"); if (!b) return;
    setValue("update_channel", b.dataset.v); renderUpdateSettings();
  });
  $("#zh-en-space").addEventListener("click", e => {
    const b = e.target.closest("[data-v]"); if (!b) return;
    setValue("zh_en_space", b.dataset.v); renderDefaultMode();
  });
  $("#mcp-enabled").addEventListener("change", e => { setValue("mcp_enabled", e.target.checked); $("#mcp-read-row").classList.toggle("off", !e.target.checked); });
  $("#mcp-read").addEventListener("change", e => setValue("mcp_read", e.target.checked));
  // keyboard shortcuts
  $("#keys").addEventListener("click", e => {
    const t = e.target.closest("button,input"); if (!t) return;
    if (t.dataset.rec) { recording = recording === t.dataset.rec ? null : t.dataset.rec; renderKeys(); return; }
    if (t.dataset.del) { const [id, i] = t.dataset.del.split(":"); setBinds(id, binds(id).filter((_, j) => j !== +i)); }
    if (t.dataset.kreset) setBinds(t.dataset.kreset, KM.actions.find(a => a.id === t.dataset.kreset).default);
    if (t.dataset.pick !== undefined) setBinds("pick_hold", t.checked ? ["Alt"] : []);
  });
  document.addEventListener("keydown", onRecordKey, true);
  document.addEventListener("keyup", onRecordKey, true);
  document.addEventListener("mousedown", e => { if (recording && !e.target.closest(".kadd,.answer.rec")) stopRecording(); });
  $("#keys-reset").addEventListener("click", () => { keyErrors = []; setValue("keys", null); S.values.keys = {}; renderKeys(); toast("快捷鍵已恢復預設"); });
  // Chinese/English mode
  $("#modes").addEventListener("click", async e => {
    const b = e.target.closest("button"); if (!b) return;
    const app = b.dataset.forget || b.closest(".seg")?.dataset.app;
    const r = await api.set_mode(app, b.dataset.forget ? null : b.dataset.v);
    if (r.error) toast(r.error, true); else { S.modes = r.modes; renderModes(); }
  });
  $("#mcp-ask").addEventListener("click", e => {
    const v = e.target.dataset.v; if (!v) return;
    for (const k of S.mcpPending) setValue(k, v === "yes");
    S.mcpPending = [];
    $("#mcp-ask").hidden = true;
    $("#mcp-enabled").checked = S.values.mcp_enabled; $("#mcp-read").checked = S.values.mcp_read;
    $("#mcp-read-row").classList.toggle("off", !S.values.mcp_enabled);
  });
  document.addEventListener("click", e => {  // the Agent page
    const b = e.target.closest("[data-copy]");
    if (b) navigator.clipboard.writeText(b.previousElementSibling.textContent).then(() => toast("已複製指令"));
  });
  $("#projects").addEventListener("click", async e => {
    const p = e.target.dataset.rmproj; if (!p) return;
    if (!confirm(`移除「${p}」加入的所有用詞？`)) return;
    const r = await api.call("terms.remove_project", {project: p});
    if (r.error) toast(r.error, true); else { toast(`已移除 ${r.result.removed.length} 個詞`); loadProjects(); }
  });
  // learning from the user's own text
  const learnShow = html => { $("#learn-start").hidden = !!html; $("#learn-step").hidden = !html; $("#learn-step").innerHTML = html || ""; };
  const learnStop = () => { learnShow(""); api.learn_cancel(); };
  async function learnRun(speaker) {
    learnShow(`<p class="busy">分析中…文字很多的時候要幾十秒。</p>`);
    const r = await api.learn_analyse(speaker || "");
    if (r.error) { toast("分析失敗：" + r.error, true); return learnStop(); }
    if (!r.chars) { toast("裡面沒有中文可以學", true); return learnStop(); }
    const words = r.words.map(([w, n]) => `<button class="lw" data-w="${esc(w)}" aria-pressed="true" title="出現 ${n} 次">${esc(w)}</button>`).join("");
    learnShow(`<p><b>${r.chars.toLocaleString()} 個中文字</b>，用了 ${r.kinds.toLocaleString()} 個不同的詞、${r.pairs.toLocaleString()} 組常用搭配。${r.cut ? "文字太長，只分析了前面的部分。" : ""}</p>
      ${words ? `<p class="note">詞庫沒有的新詞 ${r.words.length} 個。看起來切錯的點一下就不學：</p><div class="lws">${words}</div>` : `<p class="note">沒有找到詞庫缺的新詞。</p>`}
      ${r.english.length ? `<p class="note">英文字：${esc(r.english.slice(0, 40).join("、"))}${r.english.length > 40 ? ` 等 ${r.english.length} 個` : ""}（已經認得的不會重複加）</p>` : ""}
      <div class="actions"><button class="btn primary" id="learn-apply">學起來</button><button class="btn ghost" id="learn-cancel">取消</button></div>`);
  }
  function learnGot(r) {
    if (!r) return;
    if (r.error) return toast(r.error, true);
    if (!r.speakers.length) return learnRun("");
    learnShow(`<p>這是聊天記錄。哪一個是你？只會學你說的話。</p><div class="lws">${r.speakers.map(([n, c]) => `<button class="btn ghost" data-who="${esc(n)}">${esc(n)}（${c} 則）</button>`).join("")}</div>
      <div class="actions"><button class="btn ghost" id="learn-cancel">取消</button></div>`);
  }
  $("#learn-text").addEventListener("input", e => { $("#learn-go").disabled = !e.target.value.trim(); });
  $("#learn-files").addEventListener("click", async () => learnGot(await api.learn_files()));
  $("#learn-go").addEventListener("click", async () => learnGot(await api.learn_paste($("#learn-text").value)));
  $("#learn-step").addEventListener("click", async e => {
    const t = e.target;
    if (t.id === "learn-cancel") return learnStop();
    if (t.dataset.who !== undefined) return learnRun(t.dataset.who);
    if (t.classList.contains("lw")) return t.setAttribute("aria-pressed", t.getAttribute("aria-pressed") !== "true");
    if (t.id !== "learn-apply") return;
    t.disabled = true;
    const r = await api.learn_apply([...document.querySelectorAll('.lw[aria-pressed="false"]')].map(b => b.dataset.w));
    if (r.error) { t.disabled = false; return toast(r.error, true); }
    learnShow(""); $("#learn-text").value = ""; $("#learn-go").disabled = true;
    toast(`學好了：新詞 ${r.result.words} 個、英文字 ${r.result.english} 個。不滿意可以從下面的備份還原`);
    loadBackups();
  });
  // data
  $("#open-folder").addEventListener("click", () => api.open_folder());
  $("#export").addEventListener("click", async () => { const p = await api.pick_file(true); if (p) dataCall("data.export", {path: p}, () => "已匯出到 " + p); });
  $("#import").addEventListener("click", async () => {
    const p = await api.pick_file(false); if (!p) return;
    if (confirm("匯入會取代目前的學習資料（會先自動備份）。要繼續嗎？")) dataCall("data.import", {path: p}, r => "已匯入；原本的資料備份在 " + r.backup);
  });
  $("#backups").addEventListener("click", e => {
    const n = e.target.dataset.restore; if (!n) return;
    if (confirm(`用 ${n} 取代目前的學習資料（會先自動備份）？`)) dataCall("data.restore", {name: n}, r => "已還原；原本的資料備份在 " + r.backup);
  });
  $("#reset-box").addEventListener("click", e => {
    const box = $("#reset-box");
    if (e.target.id === "reset") box.innerHTML = `<span class="hint">真的要清空？</span><button class="btn ghost" id="reset-cancel">取消</button><button class="btn danger-solid" id="reset-go">清空學習資料</button>`;
    else if (e.target.id === "reset-cancel") box.innerHTML = `<button class="btn danger-btn" id="reset">重設…</button>`;
    else if (e.target.id === "reset-go") { box.innerHTML = `<button class="btn danger-btn" id="reset">重設…</button>`; dataCall("data.reset", {confirm: "reset"}, r => "已清空；原本的資料備份在 " + r.backup); }
  });
  // quick setup
  $("#setup-card").addEventListener("click", e => {
    const b = e.target.closest("[data-opt],[data-fuzzy]"); if (!b) return;
    const q = setupQs()[setupStep], i = +b.dataset.opt, at = b.dataset.fuzzy ? `[data-fuzzy="${b.dataset.fuzzy}"]` : `[data-opt="${i}"]`;
    if (b.dataset.fuzzy) setupFuzzy(b.dataset.fuzzy);
    else if (q.key && i === 1) recording = recording ? null : "setup";
    else { recording = null; setupPick(q, i); }
    renderSetup();
    $("#setup-card " + at)?.focus();  // drawn again: the keyboard stays where it was
  });
  $("#setup-next").addEventListener("click", () => {
    recording = null;
    if (setupStep >= setupQs().length) return setupFinish(setupChanges().length > 0);
    setupStep++; renderSetup();
  });
  $("#setup-back").addEventListener("click", () => { recording = null; if (setupStep > 0) { setupStep--; renderSetup(); } });
  $("#setup-skip").addEventListener("click", () => setupFinish(false));
  // typing status
  $("#stats-refresh").addEventListener("click", loadStats);
  // export: numbers only, or with the examples the user kept in the preview
  let exportProblems = [];
  const renderExport = () => {
    const list = $("#stats-export-list"), on = $("#stats-export-samples").checked;
    list.hidden = !on;
    list.innerHTML = exportProblems.length ? exportProblems.map((p, i) => `<div class="tr xrow"><span class="kind">${esc(p.name)}</span>
      <div class="what">${problemText(p)}</div><span class="meta">×${p.count}</span><button class="btn ghost" data-drop="${i}">刪掉</button></div>`).join("")
      : `<div class="empty">沒有例子。</div>`;
  };
  $("#stats-export").addEventListener("click", () => {
    $("#stats-export-box").hidden = false; $("#stats-export-samples").checked = false; exportProblems = []; renderExport();
  });
  $("#stats-export-cancel").addEventListener("click", () => { $("#stats-export-box").hidden = true; });
  $("#stats-export-samples").addEventListener("change", async e => {
    if (e.target.checked) {
      const r = await api.call("stats.problems", {limit: 500});
      if (r.error) { toast(r.error, true); e.target.checked = false; return; }
      exportProblems = r.result;
    }
    renderExport();
  });
  $("#stats-export-list").addEventListener("click", e => {
    const b = e.target.closest("[data-drop]"); if (!b) return;
    exportProblems.splice(+b.dataset.drop, 1); renderExport();
  });
  $("#stats-export-save").addEventListener("click", async () => {
    const samples = $("#stats-export-samples").checked;
    const p = await api.pick_file(true, `finite-monkime-打字狀況${samples ? "-含例子" : ""}.json`); if (!p) return;
    // only the examples still in the list: everything else the backend has is dropped
    const kept = new Set(exportProblems.map(x => x.kind + "\u0000" + x.sig));
    const all = samples ? await api.call("stats.problems", {limit: 2000}) : {result: []};
    const drop = (all.result || []).filter(x => !kept.has(x.kind + "\u0000" + x.sig)).map(x => [x.kind, x.sig]);
    const r = await api.call("stats.export", {path: p, samples, drop});
    if (r.error) { toast(r.error, true); return; }
    toast(samples ? `已匯出到 ${p}（${r.result.problems} 個例子）` : "已匯出到 " + p);
    $("#stats-export-box").hidden = true;
  });
  $("#typing-log").addEventListener("change", e => { setTypingLog(e.target.checked); });
  $("#typing-ask").addEventListener("click", e => {
    const v = e.target.dataset.v; if (!v) return;
    setTypingLog(v === "yes"); $("#typing-log").checked = v === "yes";
  });
  $("#ask-rating").addEventListener("change", e => setValue("ask_rating", e.target.checked));
  $("#stats-clear-box").addEventListener("click", async e => {
    const box = $("#stats-clear-box"), idle = `<button class="btn danger-btn" id="stats-clear">清除…</button>`;
    if (e.target.id === "stats-clear") box.innerHTML = `<span class="hint">真的要清除？</span><button class="btn ghost" id="stats-cancel">取消</button><button class="btn danger-solid" id="stats-go">清除打字紀錄</button>`;
    else if (e.target.id === "stats-cancel") box.innerHTML = idle;
    else if (e.target.id === "stats-go") {
      box.innerHTML = idle;
      const r = await api.call("stats.clear", {confirm: "clear"});
      if (r.error) toast(r.error, true); else { toast("已清除打字紀錄"); loadStats(); }
    }
  });
  // diagnostics
  $("#diag-refresh").addEventListener("click", loadDiag);
  $("#diag-export").addEventListener("click", async () => {
    const box = $("#diag-box");
    if (!box.hidden) { box.hidden = true; return; }
    const c = await api.diag_contents(), list = xs => `<ul>${xs.map(x => `<li>${esc(x)}</li>`).join("")}</ul>`;
    box.innerHTML = `<div class="can"><div><h3>會包含</h3>${list(c.included)}</div><div><h3>不會包含</h3>${list(c.excluded)}</div></div>
      <p class="note">存成桌面上的一個 zip 檔，不會自動傳送。傳給別人之前可以先打開看內容。</p>
      <div class="actions"><button class="btn primary" id="diag-save">存到桌面</button><button class="btn ghost" id="diag-cancel">取消</button></div>`;
    box.hidden = false;
  });
  $("#diag-box").addEventListener("click", async e => {
    if (e.target.id === "diag-cancel") $("#diag-box").hidden = true;
    if (e.target.id !== "diag-save") return;
    e.target.disabled = true;
    const r = await api.export_diag();
    e.target.disabled = false;
    if (r.error) toast("匯出失敗：" + r.error, true); else { $("#diag-box").hidden = true; toast("已存到 " + r.path); }
  });
  $("#diag-copy").addEventListener("click", () => { if (lastDiag) navigator.clipboard.writeText(JSON.stringify(lastDiag, null, 2)).then(() => toast("已複製")); });
  // tutorial
  $("#levels").addEventListener("click", e => { const b = e.target.closest("[data-lv]"); if (b) { cur = +b.dataset.lv; renderLesson(); $("#practice").focus(); } });
  const pr = $("#practice");
  pr.addEventListener("focus", () => api.practice(true));  // what is typed here is not learned
  pr.addEventListener("blur", () => api.practice(false));
  pr.addEventListener("compositionstart", () => { composing = true; });
  pr.addEventListener("compositionend", () => { composing = false; setTimeout(check, 0); });
  pr.addEventListener("input", () => setTimeout(check, 0));
  $("#practice-clear").addEventListener("click", () => { pr.value = ""; committed = []; $("#feedback").textContent = ""; pr.focus(); });
  $("#demo").addEventListener("click", demo);
  $("#win-again").addEventListener("click", () => { renderLesson(); pr.focus(); });
  $("#win-next").addEventListener("click", () => { cur = Math.min(cur + 1, LESSONS.length - 1); renderLesson(); pr.focus(); });
}

function fillForm() {
  const v = S.values;
  $("#sel-keys").value = v.sel_keys;
  $("#show-reading").checked = v.show_reading;
  renderUpdateSettings();
  $("#ctrl-punct").checked = v.ctrl_punct;
  $("#symbols").checked = v.symbols;
  $("#spell-candidates").checked = v.spell_candidates;
  $("#spell-tab").checked = v.spell_tab;
  $("#complete-en").checked = v.complete_en;
  $("#complete-zh").checked = v.complete_zh;
  $("#hint-keys").value = v.hint_keys; $("#hint-keys-out").textContent = v.hint_keys;
  $("#explain-candidates").checked = v.explain_candidates;
  $("#learn-history").checked = v.learn_history;
  $("#learn-en-words").checked = v.learn_en_words;
  $("#ask-words").checked = v.ask_words;
  renderTypoSwitches(); renderDefaultMode(); renderChoices();
  renderSymbolCats();
  if (S.answerKeys) document.querySelectorAll("[data-answer]").forEach(e => { e.textContent = S.answerKeys[e.dataset.answer]; });
  $("#mcp-enabled").checked = v.mcp_enabled;
  $("#mcp-read").checked = v.mcp_read;
  const ask = S.mcpPending || [];
  $("#mcp-ask").hidden = !ask.length;
  $("#mcp-ask-text").textContent = `設定檔裡的「${ask.map(k => k === "mcp_read" ? "讀取學到的詞" : "允許 agent 呼叫輸入法").join("」「")}」被打開了，但不是從這個視窗改的，所以還沒有套用。如果不是你改的，請按「不要」。`;
  $("#typing-log").checked = v.typing_log && v.typing_log_asked;
  $("#ask-rating").checked = v.ask_rating;
  $("#mcp-read-row").classList.toggle("off", !v.mcp_enabled);
  loadFonts();
}

let fontsLoaded = false;
async function loadFonts() {
  // Installed system fonts: the dropdown is split into "can show Chinese" and "other"; when they cannot be read, a few common ones are used.
  // the options are not displayed in their own fonts: opening it would load over two hundred font files at once (Chinese fonts are several MB each), which freezes it for seconds the first time; the preview beside it shows the effect
  if (fontsLoaded) return;
  fontsLoaded = true;
  let list = [];
  try { list = await api.fonts(); } catch (e) { list = []; }
  if (!Array.isArray(list) || !list.length)
    list = ["Microsoft JhengHei UI", "Microsoft JhengHei", "Noto Sans TC", "PMingLiU", "DFKai-SB", "Segoe UI"].map(name => ({name, cjk: true}));
  const opt = f => `<option value="${esc(f.name)}">${esc(f.name)}</option>`;
  const group = (label, fs) => fs.length ? `<optgroup label="${label}">${fs.map(opt).join("")}</optgroup>` : "";
  $("#font").innerHTML = group("可顯示中文", list.filter(f => f.cjk)) + group("其他", list.filter(f => !f.cjk));
  showFont(S.values.font);
}

function showFont(name) {
  // a font in the settings is not in the list (removed, or typed by hand): add it at the top so the current value is visible
  const sel = $("#font");
  if (!name) return;
  if (![...sel.options].some(o => o.value === name)) {
    const o = document.createElement("option");
    o.value = o.textContent = name;
    sel.prepend(o);
  }
  sel.value = name;
}

async function init() {
  api = window.pywebview.api;
  Object.assign(S, await api.state());
  KM = await api.keymap_info();
  setConn(); fillForm(); bind();
  await refreshStyle();
  const first = LESSONS.findIndex(l => !S.progress[l.id]);
  cur = first < 0 ? 0 : first;
  renderLesson();
  go(PAGE_NAMES[window.START_PAGE] || window.START_PAGE || (!S.values.setup_done ? "setup" : Object.keys(S.progress).length ? "look" : "tutorial"));
  addEventListener("beforeunload", flush);
  addEventListener("focus", () => { api.alive(); if (S.online) loadUpdate(true); });  // and an installation begun from the menu shows in the sidebar  // the input method restarted meanwhile (an update): this window is replaced by a new one
}
// ---- Trial box: WebView does not draw the input method's composition background (only the underline), so while composing it draws its own layer (colors follow the DLL: S.style) ----
(() => {
  const input = $("#try"), ov = $("#try-ov"), box = input && input.parentElement;
  if (!input) return;
  let start = 0, comp = "", seq = 0;
  // the composition area follows the program's (this page's) light/dark setting, not the candidate window's setting (the DLL's ApplyCompositionStyle does the same)
  const imeDark = () => matchMedia("(prefers-color-scheme: dark)").matches;
  async function draw() {
    const my = ++seq, want = comp;
    let hl = null;
    try {
      const r = await api.composition();
      if (r && r.text === want && Array.isArray(r.highlight)) hl = r.highlight;
    } catch (e) { /* cannot reach the input method: draw only the unconfirmed background */ }
    if (my !== seq || !comp || !S.style) return;
    const st = S.style, pal = st[imeDark() ? "dark" : "light"];
    const line = kind => {  // draw the underline like the DLL does (the appearance page preview also draws it this way)
      const s = st[kind + "LineStyle"] || 0;
      if (!s) return "";
      const style = ["", "solid", "dotted", "dashed", "wavy"][s] || "solid";
      return `text-decoration:underline ${style} ${pal[kind + "Line"] || "currentColor"};text-decoration-thickness:${st[kind + "LineBold"] ? 2 : 1}px;text-underline-offset:3px;`;
    };
    const span = (t, kind) => t ? `<span style="background:${pal[kind + "Bg"] || "transparent"};color:${pal[kind + "Text"] || "var(--ink)"};${line(kind)}">${esc(t)}</span>` : "";
    const v = input.value;
    const c = v.slice(start, start + want.length) === want ? want : v.slice(start);
    const [a, b] = hl || [0, 0];
    ov.innerHTML = esc(v.slice(0, start)) + span(c.slice(0, a), "comp") + span(c.slice(a, b), "target") +
      span(c.slice(b), "comp") + esc(v.slice(start + c.length));
    ov.style.transform = `translateX(${-input.scrollLeft}px)`;
    box.classList.add("composing");
  }
  input.addEventListener("compositionstart", () => { start = input.selectionStart ?? input.value.length; comp = ""; });
  input.addEventListener("compositionupdate", e => { comp = e.data || ""; if (comp) draw(); else box.classList.remove("composing"); });
  input.addEventListener("compositionend", () => { comp = ""; seq++; box.classList.remove("composing"); });
  input.addEventListener("scroll", () => { ov.style.transform = `translateX(${-input.scrollLeft}px)`; });
})();

if (window.pywebview?.api) init(); else addEventListener("pywebviewready", init);
}
