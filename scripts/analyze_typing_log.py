"""分析打字紀錄（%APPDATA%\\finite-monkime\\typing_log.sqlite），輸出 Markdown 報告。

    uv run python scripts/analyze_typing_log.py              # 印出報告
    uv run python scripts/analyze_typing_log.py --out r.md   # 存成檔案

報告內容：
- 各版本的首選直接送出率、每句修正次數（改版前後比較）
- 問題依「次數 × 嚴重程度」排序：沒見過的打錯、放棄最嚴重（輸入法完全幫不上），
  打錯沒校正對、校正被換掉、分段不對次之，候選排太後面最輕
- 各類問題的前幾名，附例子

紀錄只在這台電腦；報告裡會有出問題那一小段的按鍵與字，分享前請自己看過。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from monkime.typinglog import KIND_NAMES, TypingLog  # noqa: E402

SEVERITY = {
    "retype_unknown": 3.0,
    "abandon": 3.0,
    "retype_known": 2.0,
    "reverted_correction": 2.0,
    "resegment": 2.0,
    "pick_far": 1.5,
}


def default_db() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "finite-monkime" / "typing_log.sqlite"


def pct(x) -> str:
    return "—" if x is None else f"{x * 100:.1f}%"


def num(x, d: int = 2) -> str:
    return "—" if x is None else f"{x:.{d}f}"


def describe(p: dict) -> str:
    s = p["sample"]
    k = p["kind"]
    if k in ("retype_unknown", "retype_known"):
        extra = f"，校正：{s['typo']}" if s.get("typo") else ""
        return f"{s.get('typed')} → {s.get('fixed')}（最後是「{s.get('final')}」{extra}）"
    if k == "pick_far":
        return f"{s.get('reading')}：{s.get('auto')} → {s.get('final')}（第 {s.get('rank')} 個候選）"
    if k == "reverted_correction":
        return f"{s.get('reading')}：校正成「{s.get('auto')}」→ 換成「{s.get('final')}」（{s.get('typo')}）"
    if k == "resegment":
        return f"{s.get('auto')} → {s.get('final')}（{s.get('reading')}）"
    if k == "abandon":
        return f"{s.get('reading')}（當時是「{s.get('auto')}」）"
    return p["sig"]


def report(log: TypingLog, top: int = 10) -> str:
    sm = log.summary(days=30)
    probs = log.problems(limit=2000)
    out = ["# 打字紀錄分析", ""]
    w, a = sm["totals"].get("week", {}), sm["totals"].get("all", {})
    out += [
        f"目前版本：`{sm['version']}`",
        "",
        "| 範圍 | 句數 | 首選直接送出 | 每句修正 | 每字按鍵 | 選字 | 改分段 | 刪字重打 | 放棄 | 撤銷 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, r in (("最近 7 天", w), ("全部", a)):
        if r:
            out.append(
                f"| {name} | {r['sentences']} | {pct(r['first_ok_rate'])} | {num(r['edits_per_sentence'])} | "
                f"{num(r['keys_per_char'])} | {r['picks']} | {r['resizes']} | {r['retypes'] + r['mid_deletes']} | "
                f"{r['cancels']} | {r['undos']} |"
            )
    out += ["", "## 各版本", "", "| 版本 | 期間 | 句數 | 首選直接送出 | 每句修正 | 每字按鍵 |", "|---|---|---|---|---|---|"]
    for v in sm["versions"]:
        span = v["first_day"] if v["first_day"] == v["last_day"] else f"{v['first_day']}～{v['last_day']}"
        out.append(f"| `{v['key']}` | {span} | {v['sentences']} | {pct(v['first_ok_rate'])} | "
                   f"{num(v['edits_per_sentence'])} | {num(v['keys_per_char'])} |")
    out += ["", "句數少（< 200）的版本差異不可靠。", ""]

    ratings = sm.get("ratings", {})
    feel = {}  # 各類的「很卡」比例（Beta(1,1) 平滑）→ 嚴重程度 × 0.5～1.5
    for kind, a in ratings.items():
        feel[kind] = 0.5 + (a["bad"] + 1) / (a["bad"] + a["ok"] + 2)
        if a.get("mute"):
            feel[kind] = min(feel[kind], 0.75)  # 叫我們別問：大概不太在意

    def weight(p: dict) -> float:
        return p["count"] * SEVERITY.get(p["kind"], 1.0) * feel.get(p["kind"], 1.0)

    ranked = sorted(probs, key=lambda p: -weight(p))
    out += ["## 先修這些（次數 × 嚴重程度 × 使用者感受）", "", "| 分數 | 類別 | 次數 | 例子 |", "|---|---|---|---|"]
    for p in ranked[:top]:
        out.append(f"| {weight(p):.1f} | {p['name']} | {p['count']} | {describe(p)} |")
    out.append("")
    if ratings:
        out += ["## 提問的回答", "", "| 類別 | 很卡 | 還好 | 不再問 | 沒回答 |", "|---|---|---|---|---|"]
        for kind, a in ratings.items():
            out.append(f"| {KIND_NAMES.get(kind, kind)} | {a['bad']} | {a['ok']} | {a['mute']} | {a['ignored']} |")
        out.append("")

    by_kind: dict[str, list[dict]] = {}
    for p in probs:
        by_kind.setdefault(p["kind"], []).append(p)
    out += ["## 各類問題", ""]
    for kind, name in KIND_NAMES.items():
        items = by_kind.get(kind, [])
        total = sum(p["count"] for p in items)
        out.append(f"### {name}（{len(items)} 種，共 {total} 次）")
        out.append("")
        for p in items[:top]:
            out.append(f"- ×{p['count']}　{describe(p)}　（最近 {p['last_seen'][:10]}，`{p['version']}`）")
        if not items:
            out.append("- （沒有）")
        out.append("")
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=default_db())
    ap.add_argument("--top", type=int, default=10, help="每類列幾個")
    ap.add_argument("--out", type=Path, help="存成檔案（預設印出）")
    args = ap.parse_args()
    if not args.db.exists():
        sys.exit(f"找不到 {args.db}：輸入法還沒記錄過，或設定裡關掉了「記錄打字狀況」")
    log = TypingLog(args.db)
    text = report(log, args.top)
    log.close()
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
        print(f"已寫入 {args.out}")
    else:
        print(text)


if __name__ == "__main__":
    main()
