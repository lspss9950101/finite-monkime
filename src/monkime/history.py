"""學習紀錄與候選說明（DESIGN.md 差異化方向 4；兩個都是選擇性功能，預設關）。

學習紀錄（設定 learn_history）：每次送出學到的東西記一筆，設定視窗的「學習紀錄」頁列出來、可以逐筆撤銷。
- 只記「學到的東西」：親自選的字、被改掉的自動結果、打錯習慣、升級的新詞。直接接受的自動結果不記：
  依序列出來等於整句話（只存學到的東西、不存句子）；直接接受的權重也小，撤銷的意義不大
- 一筆 = {"time", "app", "items": [[表, 鍵, 程式, 情境, 量, 時鐘]], "words": [升級的新詞]}；存在 user_model.sqlite
  的 history 表（store.py），保留 KEEP_DAYS 天
- 撤銷照時間衰減扣回去（UserModel.undo_items），最多扣到 0

候選說明（設定 explain_candidates）：選字時反白的候選為什麼排在這裡（你打過幾次、前面那個詞後面常接、
多半在哪個程式打、你常犯的打錯、你加的詞）。只用學習資料，沒有學到東西的候選不說明。
"""

from __future__ import annotations

import time

from .learning import TABLE_NAMES, Decayed, UserModel, _enc

KEEP_DAYS = 30
_TYPO_TABLES = ("typo_pat", "typo_word", "neg_typo_word")


def entry_from_journal(m: UserModel, journal: list[tuple], promoted: list[str]) -> dict | None:
    """一次送出的 journal（UserModel._add 記的）→ 一筆學習紀錄；沒學到值得記的東西時 None。"""
    names = {id(getattr(m, n)): n for n in TABLE_NAMES}
    manual = m.config.manual_weight - 1e-9
    items = []
    for table, key, scope, amount, clock in journal:
        name = names.get(id(table))
        keep = (
            (name in ("uni", "bi") and amount >= manual)  # 親自選的（直接接受的不記）
            or name in ("neg_uni", "neg_bi")
            or name in _TYPO_TABLES
        )
        if keep:
            items.append([name, _enc(key), scope[0], scope[1], amount, clock])
    if not items and not promoted:
        return None
    return {"time": time.time(), "app": m.scope[0], "items": items, "words": list(promoted)}


def describe_typo(d) -> str:
    """錯誤描述（typo.py）→ 給人看的：「ㄣ 打成 ㄥ」。"""
    kind, a, b = d
    if kind == "sub":
        return f"{a} 打成 {b}"
    if kind == "del":
        return f"漏打 {a}"
    if kind == "ins":
        return f"多打 {b}"
    if kind == "swap" and len(a) == 2:
        return f"{a} 打成 {a[::-1]}"
    if kind == "over":
        return f"{a} 前面多打 {b}"
    if kind == "tone":
        return f"{a} 聲打成 {b} 聲"
    return f"{kind} {a} {b}".strip()


def describe(entry: dict) -> list[str]:
    """一筆紀錄學到了什麼（設定視窗顯示用）。"""
    out: list[str] = []
    seen: set[str] = set()

    def add(s: str) -> None:
        if s not in seen:
            seen.add(s)
            out.append(s)

    for name, key, *_ in entry["items"]:
        if name == "bi":
            add(f"選了「{key[1]}」（前面是「{key[0]}」）")
        elif name == "uni" and not any(n == "bi" and k[1] == key for n, k, *_ in entry["items"]):
            add(f"選了「{key}」")
        elif name == "neg_uni":
            add(f"改掉「{key}」")
        elif name == "typo_pat":
            add(f"打錯習慣：{describe_typo(key)}")
        elif name == "neg_typo_word":
            add(f"「{key[0]}」不要這樣校正")
    for w in entry.get("words", []):
        add(f"學到新詞「{w}」")
    return out


def _times(m: UserModel, table: Decayed, key: object, once: float) -> float:
    return m._effective(table, key) / once


def explain(m: UserModel, text: str, prev: str | None = None, typo=()) -> str | None:
    """候選 text 為什麼排在這裡（只說學習資料的部分）：只給最主要的一個理由、越短越好（小視窗會蓋到內容）；沒有就 None。
    順序：打錯習慣 → 前面的詞後面常接 → 專案用詞／自己的詞 → 打過幾次 → 被改掉過。"""
    cfg = m.config
    once = cfg.accept_weight * (1.0 + cfg.ctx_weight)  # 直接接受一次（同一情境再算一倍）＝ 1 次
    for d in typo:
        n = m._effective(m.typo_pat, d) / (1.0 + cfg.ctx_weight)
        if n >= 1:
            return f"常{describe_typo(d)}"
    if prev:
        n = _times(m, m.bi, (prev, text), once)
        if n >= 1:
            return f"接在「{prev}」後 {n:.0f} 次"
    if text in m.term_sources:
        return "專案用詞"
    if m._has_word(text):
        return "學到的新詞" if text in m.auto_words else "你加的詞"
    n = _times(m, m.uni, text, once)
    if n >= 1:
        return f"打過 {n:.0f} 次"
    n = m._effective(m.neg_uni, text) / (cfg.reject_weight * (1.0 + cfg.ctx_weight))
    if n >= 1:
        return f"被改掉過 {n:.0f} 次"
    return None
