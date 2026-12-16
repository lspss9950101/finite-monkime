# /// script
# requires-python = ">=3.13"
# dependencies = ["wordfreq==3.1.1", "msgpack"]
# ///
"""Generate data/chinese/official_words.tsv: words libchewing does not have, from Taiwan's official word lists, and
data/chinese/excluded_words.txt: mainland-only and vulgar words that must not be added anywhere (dictionary, completion).

Usage: uv run --extra rerank --with wordfreq==3.1.1 --with msgpack python scripts/build_official_words.py --kaikki DIR [--sources DIR]

Sources (downloaded into --sources, user_data/sources by default, when missing):
- 教育部《重編國語辭典修訂本》 (g0v/moedict-data dict-revised.json.xz): words with their Taiwan readings. CC BY-ND 3.0 TW: the words and
  readings are taken as they are (no definitions), with attribution. Its own notes 「大陸地區指／用語／稱」 mark mainland usage.
- 國家教育研究院 學術名詞 (data.gov.tw, the institute's 141 term lists; 政府資料開放授權條款第1版): Taiwan's standard terms per field,
  no readings. Some lists have a column with the mainland name.
- OpenCC TWPhrases.txt (Apache-2.0): mainland term -> Taiwan term.
- Wiktionary (kaikki.org's Chinese JSON, already downloaded: --kaikki): Taiwan readings to check derived ones, senses tagged
  Mainland China only, and vulgar senses.

Excluded: OpenCC's mainland terms, the institute's mainland names that are not also a Taiwan term, words the MOE dictionary notes as
mainland usage, words whose Wiktionary senses are all Mainland China, words with a vulgar / offensive / slur sense, words the MOE
dictionary explains as an insult (罵人的話, 粗話, 蔑稱, 辱罵). Institute terms are also left out when any of its cross-strait lists gives
them as the mainland name of something Taiwan calls differently, even if another list has them (strict: a few Taiwan words go too).

Kept (first batch): words of 2+ characters not in libchewing, not excluded, that wordfreq knows (it is keyed by simplified characters:
converted with wordfreq's own table). The rest of the institute's terms (very specialized) are for field dictionaries later.
- MOE readings as given; 一 and 不 also get libchewing's tone-sandhi reading (不要 ㄅㄨˊ ㄧㄠˋ, 一起 ㄧˋ ㄑㄧˇ).
- Institute terms: Wiktionary's reading when it has the word (Taiwan one first); otherwise derived from the dictionary (libchewing + the
  MOE words): every single-character piece of the segmentation must have one clearly dominant reading, or the term is left out.
- Variant spellings are left out: wordfreq's frequency belongs to the simplified form, so 體製 / 製定 / 恢複 / 苹果 would get the
  frequency of 體制 / 制定 / 恢復 / 蘋果 and compete with them. A word whose simplified form is that of a libchewing word spelled
  differently, or of another new word, is not added.
- A word spelled with variant characters (Unihan) of a libchewing word with the same reading (炮塔 / 砲塔, 沉香 / 沈香) keeps at most
  OFFICIAL_VARIANT_CAP of that word's frequency: libchewing's spelling is Taiwan's choice. Other homophones keep their own frequency.
- Frequency: wordfreq per billion, converted to libchewing's scale by the median libchewing frequency of its words with about the same
  wordfreq frequency (like build_new_words.calibration); dictionary.py scales it down further (OFFICIAL_WORD_SCALE).

Columns of official_words.tsv: word, reading, frequency (libchewing scale), per billion, source (moe / naer), fields (institute lists).
"""

from __future__ import annotations

import argparse
import bisect
import csv
import gzip
import json
import lzma
import math
import re
import statistics
import sys
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict
from pathlib import Path

import msgpack
import wordfreq
from wordfreq import get_frequency_dict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from monkime.bopomofo import format_syllable, parse_syllable  # noqa: E402
from monkime.dictionary import OFFICIAL_VARIANT_CAP, OFFICIAL_WORD_SCALE, Dictionary  # noqa: E402

OUT = ROOT / "data" / "chinese" / "official_words.tsv"
EXCLUDED = ROOT / "data" / "chinese" / "excluded_words.txt"
MOE_URL = "https://raw.githubusercontent.com/g0v/moedict-data/master/dict-revised.json.xz"
OPENCC_URL = "https://raw.githubusercontent.com/BYVoid/OpenCC/master/data/dictionary/TWPhrases.txt"
DATASETS_URL = "https://data.gov.tw/datasets/export/csv"
UNIHAN_URL = "https://www.unicode.org/Public/UCD/latest/ucd/Unihan.zip"
_VARIANT_FIELDS = {"kSemanticVariant", "kSpecializedSemanticVariant", "kZVariant", "kTraditionalVariant", "kSimplifiedVariant"}
UA = {"User-Agent": "finite-monkime-build"}
_HAN = re.compile(r"^[㐀-鿿豈-﫿]{2,8}$")
_SPLIT = re.compile(r"[;；,，、/()（）\s]+")
_MAINLAND_NOTE = re.compile(r"大陸地區(用語|指|稱|對)")
_INSULT = re.compile(r"罵人|粗話|髒話|蔑稱|辱罵")
_VULGAR = {"vulgar", "offensive", "slur", "obscene"}
DOMINANT = 0.8  # a single character's reading must have this share of its frequency
TONE_MARK = {1: "", 2: "ˊ", 3: "ˇ", 4: "ˋ", 5: "˙"}


def fetch(url: str, dest: Path) -> Path:
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        print(f"downloading {url}", flush=True)
        quoted = urllib.parse.quote(url, safe=":/?=&%")  # the institute's file names are Chinese
        with urllib.request.urlopen(urllib.request.Request(quoted, headers=UA), timeout=120) as r:
            dest.write_bytes(r.read())
    return dest


def variants(src: Path) -> dict[str, set[str]]:
    """Character -> its variant characters, from Unihan."""
    with zipfile.ZipFile(fetch(UNIHAN_URL, src / "Unihan.zip")) as z:
        text = z.read("Unihan_Variants.txt").decode("utf-8")
    out: dict[str, set[str]] = defaultdict(set)
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) != 3 or parts[1] not in _VARIANT_FIELDS:
            continue
        a = chr(int(parts[0][2:], 16))
        for m in re.findall(r"U\+([0-9A-F]+)", parts[2]):
            b = chr(int(m, 16))
            out[a].add(b)
            out[b].add(a)
    return out


def naer_lists(src: Path) -> list[tuple[str, Path]]:
    """(list name, csv file) for every term list of the institute on data.gov.tw."""
    index = fetch(DATASETS_URL, src / "data_gov_tw_datasets.csv")
    csv.field_size_limit(10**9)
    out = []
    with index.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if "國家教育研究院" not in r["提供機關"] or "名詞" not in r["資料集名稱"]:
                continue
            for i, url in enumerate(u.strip() for u in r["資料下載網址"].split(";")):
                if url.lower().endswith(".csv"):
                    name = r["資料集名稱"].removeprefix("國家教育研究院-")
                    out.append((name, fetch(url, src / "naer" / f"{r['資料集識別碼']}-{i}.csv")))
    return out


def sandhi(syls: list[str], word: str) -> list[list[str]]:
    """libchewing writes 不 and 一 with their tone sandhi; give that reading too."""
    out = [syls]
    alt = list(syls)
    for i, ch in enumerate(word[:-1]):
        nxt = parse_syllable(syls[i + 1])
        if nxt is None:
            continue
        if ch == "不" and syls[i] == "ㄅㄨˋ" and nxt[1] == 4:
            alt[i] = "ㄅㄨˊ"
        elif ch == "一" and syls[i] == "ㄧ":
            alt[i] = "ㄧˊ" if nxt[1] == 4 else "ㄧˋ"
    if alt != syls:
        out.append(alt)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kaikki", type=Path, required=True, help="folder with kaikki.org-dictionary-Chinese.jsonl")
    ap.add_argument("--sources", type=Path, default=ROOT / "user_data" / "sources")
    args = ap.parse_args()

    freqs = get_frequency_dict("zh")
    with gzip.open(Path(wordfreq.__file__).parent / "data" / "_chinese_mapping.msgpack.gz") as f:
        t2s: dict[int, str] = msgpack.load(f, raw=False, strict_map_key=False)

    def simp(w: str) -> str:
        return "".join(t2s.get(ord(c), c) for c in w)

    def per_billion(w: str) -> float:
        return freqs.get(simp(w), 0.0) * 1e9

    # libchewing alone (no other word lists): what is new is decided against it
    base = Dictionary.load(wiki_words=None, forum_words=None, official_words=None)
    have = set(base.word_freq)

    # MOE
    moe: dict[str, str] = {}
    mainland: set[str] = set()
    insults: set[str] = set()
    raw = lzma.decompress(fetch(MOE_URL, args.sources / "dict-revised.json.xz").read_bytes())
    for x in json.loads(raw):
        t = x.get("title", "")
        if not _HAN.match(t):
            continue
        defs = " ".join(d.get("def", "") for h in x.get("heteronyms", []) for d in h.get("definitions", []))
        if _MAINLAND_NOTE.search(defs):
            mainland.add(t)
        if _INSULT.search(defs):
            insults.add(t)
        for h in x.get("heteronyms", []):
            b = (h.get("bopomofo") or "").replace("（讀音）", "").replace("（語音）", "").split()
            if len(b) == len(t) and all(parse_syllable(s) for s in b):
                moe.setdefault(t, " ".join(b))
                break
    n_moe_note = len(mainland)

    # the institute's term lists
    naer: dict[str, set[str]] = defaultdict(set)
    naer_cn: set[str] = set()  # given as the mainland name of something Taiwan calls differently, in some cross-strait list
    for name, path in naer_lists(args.sources):
        with path.open(encoding="utf-8-sig", errors="replace") as f:
            for r in csv.DictReader(f):
                tw = {p for p in _SPLIT.split(r.get("中文名稱") or r.get("化學物質中文名稱") or "") if _HAN.match(p)}
                for part in tw:
                    naer[part].add(name)
                for part in _SPLIT.split(r.get("中國大陸譯名") or ""):
                    if _HAN.match(part) and part not in tw:
                        naer_cn.add(part)
    naer_cn_strict = naer_cn - set(moe)  # for institute terms: even if another list has them
    naer_cn -= set(naer)  # for everything: only those no list gives as a Taiwan term

    # OpenCC
    opencc = set()
    for line in fetch(OPENCC_URL, args.sources / "TWPhrases.txt").read_text(encoding="utf-8").splitlines():
        if "\t" in line:
            cn, tw = line.split("\t", 1)
            if cn not in tw.split():
                opencc.add(cn)

    # Wiktionary: mainland-only and vulgar senses, Taiwan readings
    wk_cn: set[str] = set()
    vulgar: set[str] = set()
    wk_reading: dict[str, str] = {}
    with (args.kaikki / "kaikki.org-dictionary-Chinese.jsonl").open("rb") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            w = e.get("word", "")
            if e.get("lang_code") != "zh" or not _HAN.match(w):
                continue
            tags = [set(s.get("tags", [])) for s in e.get("senses", [])]
            if tags and all("Mainland-China" in t and "Taiwan" not in t for t in tags):
                wk_cn.add(w)
            if any(_VULGAR & t for t in tags):
                vulgar.add(w)
            found = sorted(
                (("Taiwan" not in s.get("tags", [])), s["zh_pron"]) for s in e.get("sounds", [])
                if {"Mandarin", "Bopomofo"} <= set(s.get("tags", [])) and s.get("zh_pron")
            )
            for _, r in found:
                syls = r.split()
                if len(syls) == len(w) and all(parse_syllable(s) for s in syls):
                    wk_reading.setdefault(w, " ".join(syls))
                    break

    excluded = opencc | naer_cn | mainland | wk_cn | vulgar | insults
    print(f"excluded {len(excluded)}: OpenCC {len(opencc)}, institute mainland names {len(naer_cn)}, MOE notes {n_moe_note}, "
          f"Wiktionary mainland {len(wk_cn)}, vulgar {len(vulgar)}, MOE insults {len(insults)}")

    # readings of institute terms derived from libchewing + MOE words
    aug = Dictionary(
        [(w, tuple(parse_syllable(s)[0] for s in r.split()), tuple(parse_syllable(s)[1] for s in r.split()), 1)
         for w, r in moe.items() if w not in have and w not in excluded]
        + [(w, b, t, f) for w, rs in base.readings.items() for b, t, f in rs]
    )

    def derive(word: str) -> str | None:
        from monkime.reverse import ReverseLookupError, sentence_to_words

        try:
            pieces = sentence_to_words(word, aug)
        except ReverseLookupError:
            return None
        out = []
        for piece, syls in pieces:
            if len(piece) == 1:
                rs = [r for r in aug.readings.get(piece, []) if len(r[0]) == 1]
                total = sum(r[2] for r in rs)
                if not rs or total <= 0 or rs[0][2] / total < DOMINANT:
                    return None
            out += [format_syllable(b, t) for b, t in syls]
        return " ".join(out)

    # frequency calibration: wordfreq per billion (log2 bins) -> median libchewing frequency
    bins: dict[int, list[int]] = defaultdict(list)
    for w, f in base.word_freq.items():
        pb = per_billion(w) if len(w) >= 2 else 0
        if pb > 0 and f > 0:
            bins[int(math.log2(pb))].append(f)
    table = [(k, statistics.median(v)) for k, v in sorted(bins.items()) if len(v) >= 20]
    ks = [k for k, _ in table]

    def to_freq(pb: float) -> int:
        b = math.log2(pb)
        i = bisect.bisect_left(ks, b)
        if i <= 0:
            return max(1, int(table[0][1]))
        if i >= len(table):
            return int(table[-1][1])
        (k0, f0), (k1, f1) = table[i - 1], table[i]
        t = (b - k0) / (k1 - k0)
        return max(1, int(round(math.exp(math.log(f0) * (1 - t) + math.log(f1) * t))))

    # simplified form -> spellings: libchewing's words and the new candidates
    spellings: dict[str, set[str]] = defaultdict(set)
    for w in have:
        if len(w) >= 2:
            spellings[simp(w)].add(w)
    new = [w for w in sorted(set(moe) | set(naer)) if w not in have and w not in excluded and per_billion(w) > 0]
    for w in new:
        spellings[simp(w)].add(w)

    var = variants(args.sources)

    def variant_freq(word: str, syls: list[str]) -> int:
        """Frequency of the libchewing word with the same reading spelled with variant characters of `word`, or 0."""
        parsed = [parse_syllable(s) for s in syls]
        bases, tones = tuple(b for b, _ in parsed), tuple(t for _, t in parsed)
        best = 0
        for e in base.by_bases.get(bases, ()):
            if e.tones == tones and e.word != word and len(e.word) == len(word) and all(
                    a == b or b in var.get(a, ()) for a, b in zip(word, e.word)):
                best = max(best, e.freq)
        return best

    rows = []
    stats = defaultdict(int)
    for word in new:
        pb = per_billion(word)
        if len(spellings[simp(word)]) > 1:
            stats["variant"] += 1
            continue
        if word in moe:
            source, reading = "moe", moe[word]
        else:
            source = "naer"
            if word in naer_cn_strict:
                stats["naer_cross_strait"] += 1
                continue
            reading = wk_reading.get(word) or derive(word)
            if reading is None:
                stats["naer_no_reading"] += 1
                continue
            stats["naer_wiktionary" if word in wk_reading else "naer_derived"] += 1
        stats[source] += 1
        fields = ",".join(sorted(naer.get(word, ())))
        for syls in sandhi(reading.split(), word):
            freq = to_freq(pb)
            vf = variant_freq(word, syls)
            if vf:
                stats["capped"] += 1
                freq = max(1, min(freq, int(vf * OFFICIAL_VARIANT_CAP / OFFICIAL_WORD_SCALE)))
            rows.append((word, " ".join(syls), freq, pb, source, fields))

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8", newline="\n") as f:
        f.write("# 台灣官方詞表中 libchewing 沒有的詞（由 scripts/build_official_words.py 產生）：詞、讀音、頻率（libchewing 尺度）、每十億詞、來源、學科\n")
        f.write("# 來源 moe：教育部《重編國語辭典修訂本》（CC BY-ND 3.0 TW，詞與讀音照原樣）；naer：國家教育研究院學術名詞（政府資料開放授權條款第1版）；"
                "頻率：wordfreq 3.1.1（CC BY-SA 4.0）；讀音對照：Wiktionary（CC BY-SA 4.0）\n")
        for word, reading, freq, pb, source, fields in rows:
            f.write(f"{word}\t{reading}\t{freq}\t{pb:.1f}\t{source}\t{fields}\n")
    with EXCLUDED.open("w", encoding="utf-8", newline="\n") as f:
        f.write("# 不能加進詞庫或補完的詞：大陸用語與粗話（由 scripts/build_official_words.py 產生；來源見該檔說明）\n")
        f.write("\n".join(sorted(excluded)) + "\n")
    print(f"wrote {OUT.relative_to(ROOT)}: {stats['moe']} MOE words, {stats['naer']} institute terms "
          f"({stats['naer_wiktionary']} read by Wiktionary, {stats['naer_derived']} derived, {stats['naer_no_reading']} left out: "
          f"no clear reading); {stats['variant']} variant spellings and {stats['naer_cross_strait']} mainland names in cross-strait lists left out; {len(rows)} lines with tone-sandhi readings, {stats['capped']} capped below a variant spelling")
    print(f"wrote {EXCLUDED.relative_to(ROOT)}: {len(excluded)} words")


if __name__ == "__main__":
    main()
