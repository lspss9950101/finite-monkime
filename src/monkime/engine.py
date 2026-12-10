"""整句轉換引擎：按鍵串 -> lattice -> k-best Viterbi。

Lattice 以「按鍵位置」為節點（0..len(keys)），邊有：
- zh：一段按鍵 -> 一個或多個音節 -> 詞庫裡的詞
- en：一整段連續英文字母（前後都不是字母）-> 英文詞；保留使用者打的大小寫
- space：沒被當成一聲的空白，原樣輸出一個空白
- raw：單一按鍵原樣輸出，成本很高，保證一定有路徑
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from .bopomofo import KEY_TO_SYMBOL, KEY_TO_TONE, MAX_SYLLABLE_SYMBOLS, format_syllable
from .dictionary import Dictionary
from .english import EnglishLexicon

# (結束位置, base, tone 或 None)
SyllableEdge = tuple[int, str, int | None]


@dataclass(frozen=True, slots=True)
class Segment:
    start: int  # 按鍵位置（含）
    end: int  # 按鍵位置（不含）
    text: str
    kind: str  # "zh" | "en" | "space" | "raw"
    reading: tuple[str, ...] = ()  # 使用者實際打的音節（未打聲調的不帶聲調符號）
    cost: float = 0.0


@dataclass(slots=True)
class Candidate:
    text: str
    cost: float
    segments: list[Segment] = field(default_factory=list)


@dataclass(slots=True)
class EngineConfig:
    toneless_penalty: float = 2.0  # 每個沒打聲調的音節的懲罰（評測調出來的值）
    raw_cost: float = 25.0  # 原始按鍵邊的成本
    beam: int = 8  # 每個節點保留幾條路徑
    max_words_per_span: int = 4  # 同一段按鍵最多保留幾個同音詞進入解碼
    # 英文
    en_penalty: float = 2.0  # 每個英文詞額外成本（切換語言的代價）
    en_oov_base: float = 14.0  # 不在詞表的小寫英文片段
    en_oov_per_char: float = 2.0
    en_upper_base: float = 4.0  # 含大寫字母（按了 Shift）的片段，幾乎一定是英文
    space_cost: float = 1.0  # 空白原樣輸出


class Engine:
    def __init__(
        self,
        dictionary: Dictionary,
        english: EnglishLexicon | None = None,
        config: EngineConfig | None = None,
    ):
        self.dict = dictionary
        self.english = english if english is not None else EnglishLexicon({})
        self.config = config or EngineConfig()

    # ---- lattice ----

    def syllable_edges(self, keys: str) -> list[list[SyllableEdge]]:
        """每個起點可以切出哪些合法音節。"""
        n = len(keys)
        valid = self.dict.syllables
        edges: list[list[SyllableEdge]] = [[] for _ in range(n)]
        for i in range(n):
            symbols = []
            for j in range(i, min(n, i + MAX_SYLLABLE_SYMBOLS)):
                sym = KEY_TO_SYMBOL.get(keys[j])
                if sym is None:
                    break
                symbols.append(sym)
                base = "".join(symbols)
                if base not in valid:
                    continue
                end = j + 1
                if end < n and keys[end] in KEY_TO_TONE:
                    edges[i].append((end + 1, base, KEY_TO_TONE[keys[end]]))
                    # 空白可能是一聲，也可能只是分隔（例如省略聲調時，在英文詞前打的空白）
                    if keys[end] == " ":
                        edges[i].append((end, base, None))
                else:
                    edges[i].append((end, base, None))
        return edges

    def word_edges(self, keys: str) -> list[list[Segment]]:
        """每個起點可以接哪些詞（同一段同一個字只留最便宜的讀音）。"""
        syl = self.syllable_edges(keys)
        d = self.dict
        penalty = self.config.toneless_penalty
        out: list[list[Segment]] = [[] for _ in range(len(keys))]

        for start in range(len(keys)):
            best: dict[tuple[int, str], Segment] = {}
            # DFS：(位置, 已收集的音節)
            stack: list[tuple[int, tuple[SyllableEdge, ...]]] = [(start, ())]
            while stack:
                pos, path = stack.pop()
                if pos >= len(keys):
                    continue
                for edge in syl[pos]:
                    new_path = path + (edge,)
                    bases = tuple(e[1] for e in new_path)
                    if bases not in d.prefixes:
                        continue
                    entries = d.by_bases.get(bases)
                    if entries:
                        tones_in = [e[2] for e in new_path]
                        toneless = sum(t is None for t in tones_in)
                        end = edge[0]
                        for entry in entries:
                            if any(t is not None and t != et for t, et in zip(tones_in, entry.tones)):
                                continue
                            cost = d.cost(entry.freq) + penalty * toneless
                            key = (end, entry.word)
                            if key not in best or cost < best[key].cost:
                                best[key] = Segment(
                                    start, end, entry.word, "zh",
                                    tuple(format_syllable(e[1], e[2]) for e in new_path),
                                    cost,
                                )
                    if len(new_path) < d.max_word_len:
                        stack.append((edge[0], new_path))
            # 同一段 (start, end) 的同音詞只留最好的幾個；其餘只會出現在很後面的候選
            by_end: dict[int, list[Segment]] = defaultdict(list)
            for seg in best.values():
                by_end[seg.end].append(seg)
            cap = self.config.max_words_per_span
            for segs in by_end.values():
                segs.sort(key=lambda s: s.cost)
                out[start].extend(segs[:cap])
        return out

    def english_edges(self, keys: str) -> list[list[Segment]]:
        """每段前後都不是字母的連續英文字母，產生一條英文邊。"""
        cfg = self.config
        out: list[list[Segment]] = [[] for _ in range(len(keys))]
        n = len(keys)
        i = 0
        while i < n:
            if not _is_letter(keys[i]):
                i += 1
                continue
            j = i
            while j < n and _is_letter(keys[j]):
                j += 1
            word = keys[i:j]
            known = self.english.cost(word)
            if any(c.isupper() for c in word):
                # 大寫字母不是注音鍵，沒有中文能跟它競爭；只需比 raw 便宜
                cost = cfg.en_upper_base if known is None else min(known, cfg.en_upper_base)
            elif known is not None:
                cost = known
            else:
                cost = cfg.en_oov_base + cfg.en_oov_per_char * len(word)
            out[i].append(Segment(i, j, word, "en", (), cost + cfg.en_penalty))
            i = j
        return out

    # ---- 解碼 ----

    def convert(self, keys: str, n: int = 5) -> list[Candidate]:
        """回傳最多 n 個整句候選（依成本低到高，文字不重複）。"""
        if not keys:
            return [Candidate("", 0.0, [])]
        edges = self.word_edges(keys)
        en_edges = self.english_edges(keys)
        beam = max(self.config.beam, n)
        size = len(keys)
        # hyps[pos]: text -> (cost, 分段 linked list)
        hyps: list[dict[str, tuple[float, tuple | None]]] = [{} for _ in range(size + 1)]
        hyps[0][""] = (0.0, None)

        for pos in range(size):
            if not hyps[pos]:
                continue
            current = sorted(hyps[pos].items(), key=lambda kv: kv[1][0])[:beam]
            extra = [Segment(pos, pos + 1, keys[pos], "raw", (), self.config.raw_cost)]
            if keys[pos] == " ":
                extra.append(Segment(pos, pos + 1, " ", "space", (), self.config.space_cost))
            for seg in (*edges[pos], *en_edges[pos], *extra):
                target = hyps[seg.end]
                for text, (cost, chain) in current:
                    new_text = text + seg.text
                    new_cost = cost + seg.cost
                    old = target.get(new_text)
                    if old is None or new_cost < old[0]:
                        target[new_text] = (new_cost, (seg, chain))

        final = sorted(hyps[size].items(), key=lambda kv: kv[1][0])[:n]
        results = []
        for text, (cost, chain) in final:
            segs: list[Segment] = []
            while chain is not None:
                segs.append(chain[0])
                chain = chain[1]
            segs.reverse()
            results.append(Candidate(text, cost, segs))
        return results


def _is_letter(ch: str) -> bool:
    return ch.isascii() and ch.isalpha()
