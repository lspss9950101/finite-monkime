"""Generate src/monkime/symbols_unicode.txt: symbol and emoji names from Unicode CLDR (Taiwanese Traditional Chinese plus English).

    uv run python scripts/build_symbols.py [--cache user_data/cldr]

Sources (Unicode License v3; can be distributed with the product, the full license goes together in symbols_unicode.LICENSE):
- CLDR annotations / annotationsDerived (cldr-json): the name (tts) and keywords of each symbol
- emoji-test.txt: fills in emoji with their full form (adds U+FE0F, so they display as colored emoji instead of text symbols)
- GitHub gemoji (MIT): the familiar English short names (smile, joy, +1, tada, fire, also used by Slack and Discord), used as the primary name; tags as keywords

Output one symbol per line: symbol<Tab>primary names (comma separated)<Tab>keywords (comma separated).
Primary names come first in the candidate list; keywords (for example "臉" matches hundreds of emoji) come last.
Skin-tone variants are not included (too many; the basic ones are enough).
"""

from __future__ import annotations

import argparse
import json
import re
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "src" / "monkime" / "symbols_unicode.txt"
LICENSE_OUT = ROOT / "src" / "monkime" / "symbols_unicode.LICENSE"
CLDR = "https://raw.githubusercontent.com/unicode-org/cldr-json/main/cldr-json"
SOURCES = {
    "zh-base.json": f"{CLDR}/cldr-annotations-full/annotations/zh-Hant/annotations.json",
    "zh-derived.json": f"{CLDR}/cldr-annotations-derived-full/annotationsDerived/zh-Hant/annotations.json",
    "en-base.json": f"{CLDR}/cldr-annotations-full/annotations/en/annotations.json",
    "en-derived.json": f"{CLDR}/cldr-annotations-derived-full/annotationsDerived/en/annotations.json",
    "emoji-test.txt": "https://unicode.org/Public/emoji/latest/emoji-test.txt",
    "LICENSE": "https://raw.githubusercontent.com/unicode-org/cldr-json/main/LICENSE",
    "package.json": f"{CLDR}/cldr-annotations-full/package.json",
    "gemoji.json": "https://raw.githubusercontent.com/github/gemoji/master/db/emoji.json",
    "gemoji-LICENSE": "https://raw.githubusercontent.com/github/gemoji/master/LICENSE",
}
SKIN = re.compile("[\U0001f3fb-\U0001f3ff]")
# names that can be typed: Chinese characters, letters, digits, spaces, and a few connector symbols
TYPABLE = re.compile(r"^[\w㐀-鿿豈-﫿' &+\-.]+$")


def fetch(cache: Path) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    for name, url in SOURCES.items():
        path = cache / name
        if not path.exists():
            print("downloading", url)
            req = urllib.request.Request(url, headers={"User-Agent": "finite-monkime-build"})
            with urllib.request.urlopen(req, timeout=60) as r:
                path.write_bytes(r.read())


def annotations(cache: Path, lang: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for kind, key in (("base", "annotations"), ("derived", "annotationsDerived")):
        data = json.loads((cache / f"{lang}-{kind}.json").read_text(encoding="utf-8"))
        out.update(data[key]["annotations"])
    return out


EMOJI_GROUPS = {
    "Smileys & Emotion": "emoji_people", "People & Body": "emoji_people", "Component": "emoji_people",
    "Animals & Nature": "emoji_nature", "Food & Drink": "emoji_food", "Travel & Places": "emoji_travel",
    "Activities": "emoji_activity", "Objects": "emoji_objects", "Symbols": "emoji_symbols", "Flags": "flags",
}
# non-emoji symbols: classified by Unicode block
BLOCKS = [
    ("arrows", [(0x2190, 0x21FF), (0x27F0, 0x27FF), (0x2900, 0x297F), (0x2B00, 0x2B4F)]),
    ("math", [(0x2200, 0x22FF), (0x2A00, 0x2AFF), (0x27C0, 0x27EF), (0x2980, 0x29FF), (0x2070, 0x209F),
              (0x2150, 0x215F), (0xB1, 0xB1), (0xD7, 0xD7), (0xF7, 0xF7), (0xAC, 0xAC), (0xB2, 0xB3), (0xB9, 0xB9),
              (0xBC, 0xBE), (0x2030, 0x2031)]),
    ("greek", [(0x370, 0x3FF), (0x1F00, 0x1FFF)]),
    ("units", [(0x20A0, 0x20CF), (0x24, 0x24), (0xA2, 0xA5), (0x3380, 0x33FF), (0x2100, 0x214F),
               (0xA9, 0xA9), (0xAE, 0xAE), (0xB0, 0xB0)]),
    ("numbers", [(0x2460, 0x24FF), (0x2776, 0x2793), (0x2160, 0x218F), (0x3220, 0x325F), (0x3280, 0x32BF)]),
    ("punct", [(0x2000, 0x206F), (0x3000, 0x303F), (0xFF00, 0xFFEF), (0xA1, 0xBF), (0x2E00, 0x2E7F),
               (0xFE30, 0xFE4F), (0x21, 0x7E)]),
    ("shapes", [(0x2500, 0x25FF), (0x2600, 0x26FF), (0x2700, 0x27BF), (0x2B50, 0x2BFF)]),
]


def block_category(sym: str) -> str:
    cp = ord(sym[0])
    for cat, ranges in BLOCKS:
        if any(a <= cp <= b for a, b in ranges):
            return cat
    return "other"


def qualified(cache: Path) -> tuple[dict[str, str], list[str], dict[str, str]]:
    """Form without FE0F -> full form; standard order of emoji; emoji -> category."""
    full: dict[str, str] = {}
    order: list[str] = []
    group: dict[str, str] = {}
    current = "emoji_symbols"
    for line in (cache / "emoji-test.txt").read_text(encoding="utf-8").splitlines():
        if line.startswith("# group:"):
            current = EMOJI_GROUPS.get(line.split(":", 1)[1].strip(), "emoji_symbols")
            continue
        if "; fully-qualified" not in line:
            continue
        seq = "".join(chr(int(c, 16)) for c in line.split(";")[0].split())
        order.append(seq)
        group[seq] = current
        full.setdefault(seq.replace("\ufe0f", ""), seq)
    return full, order, group


def names_from(entry: dict | None, english: bool) -> tuple[list[str], list[str]]:
    if not entry:
        return [], []
    primary, keywords = [], []
    for tts in entry.get("tts", []):
        if "：" in tts or ":" in tts:  # 「旗子：台灣」→「台灣國旗」「台灣旗」; names of other combinations are used as keywords
            head, _, tail = re.split(r"[：:]\s*", tts, maxsplit=1)[0], "", re.split(r"[：:]\s*", tts, maxsplit=1)[1]
            if head in ("旗子", "flag"):
                primary += [f"{tail}國旗", f"{tail}旗"] if not english else [f"{tail} flag", f"flag {tail}"]
                keywords.append(tail)
            else:
                keywords.append(tts.replace("：", " ").replace(":", " "))
        else:
            primary.append(tts)
    keywords += entry.get("default", [])
    if english:  # multi-word English names also get a form without spaces (thumbs up → thumbsup)
        primary += [n.replace(" ", "") for n in primary if " " in n]
        keywords += [n.replace(" ", "") for n in keywords if " " in n]

    def clean(xs: list[str]) -> list[str]:
        seen, out = set(), []
        for x in xs:
            x = " ".join(x.split())
            if x and TYPABLE.match(x) and x.lower() not in seen and (english or not x.isascii() or len(x) > 1):
                seen.add(x.lower())
                out.append(x)
        return out

    p = clean(primary)
    return p, [k for k in clean(keywords) if k.lower() not in {x.lower() for x in p}]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, default=ROOT / "user_data" / "cldr")
    args = ap.parse_args()
    fetch(args.cache)
    zh, en = annotations(args.cache, "zh"), annotations(args.cache, "en")
    full, order, group = qualified(args.cache)
    rank = {s: i for i, s in enumerate(order)}
    gemoji: dict[str, tuple[list[str], list[str]]] = {}
    for e in json.loads((args.cache / "gemoji.json").read_text(encoding="utf-8")):
        aliases = []
        for a in e.get("aliases", []):  # ok_hand → ok_hand、ok hand、okhand
            aliases += [a, a.replace("_", " "), a.replace("_", "")]
        gemoji[e["emoji"].replace("\ufe0f", "")] = (aliases, e.get("tags", []))
    rows = []
    for sym in zh.keys() | en.keys():
        if SKIN.search(sym):
            continue
        shown = full.get(sym.replace("️", ""), sym)
        zp, zk = names_from(zh.get(sym), english=False)
        ep, ek = names_from(en.get(sym), english=True)
        ga, gt = gemoji.get(sym.replace("\ufe0f", ""), ([], []))
        seen = {x.lower() for x in zp + ep}
        ga = [a for a in dict.fromkeys(ga) if a.lower() not in seen]
        primary = zp + ga + ep
        seen |= {x.lower() for x in ga}
        keywords = [k for k in dict.fromkeys(zk + ek + gt) if k.lower() not in seen]
        if primary or keywords:
            cat = group.get(shown) or block_category(shown)
            rows.append((rank.get(shown, -1), ord(sym[0]), shown, primary, keywords, cat))
    # non-emoji symbols first by code point; emoji in the standard order (expressions, people, animals...)
    rows.sort(key=lambda r: (r[0] >= 0, r[0], r[1]))
    version = json.loads((args.cache / "package.json").read_text(encoding="utf-8"))["version"]
    header = (
        f"# Unicode CLDR {version} 的符號與 emoji 名稱（台灣正體中文＋英文），由 scripts/build_symbols.py 產生，不要手改\n"
        "# Copyright © 1991-2024 Unicode, Inc.（Unicode License v3）；英文短名來自 GitHub gemoji（MIT）。授權見 symbols_unicode.LICENSE\n"
        "# 格式：符號<Tab>主要名稱<Tab>關鍵字<Tab>類別（見 symbols.py 的 CATEGORIES）\n"
    )
    OUT.write_text(header + "".join(f"{s}\t{','.join(p)}\t{','.join(k)}\t{c}\n" for _, _, s, p, k, c in rows), encoding="utf-8")
    LICENSE_OUT.write_bytes(
        b"symbols_unicode.txt combines Unicode CLDR annotations and emoji-test.txt (Unicode License v3)\n"
        b"with GitHub gemoji aliases and tags (MIT License). Both notices follow.\n\n"
        + (args.cache / "LICENSE").read_bytes()
        + b"\n\n---------------------------------------------------------------------\n\ngemoji\n\n"
        + (args.cache / "gemoji-LICENSE").read_bytes()
    )
    print(f"{OUT.relative_to(ROOT)}: {len(rows)} symbols ({sum(r[0] >= 0 for r in rows)} emoji)")


if __name__ == "__main__":
    main()
