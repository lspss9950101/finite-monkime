"""沒打聲調、沒打錯時，打錯校正把哪些句子改壞了：統計首選裡的校正種類（巴哈語料前 10 位使用者各 150 句）。

    uv run python scripts/analyze_notone_typo.py
"""
import json, collections, sys
from monkime import Dictionary, Engine, EnglishLexicon
from monkime.lm import BigramLM
from monkime.rerank import Reranker
from monkime.reverse import sentence_to_units, ReverseLookupError
from monkime.simulate import CORPUS

d = Dictionary.load(); e = Engine(d, EnglishLexicon.load()); e.lm = BigramLM.load(); e.reranker = Reranker.load()
man = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
users = [x["user"] for x in sorted(man["sim"], key=lambda x: -x["chunks"])][:10]
kinds = collections.Counter(); ex = collections.defaultdict(list); n = worse = better = 0
for u in users:
    for line in (CORPUS / "users" / f"{u}.tsv").read_text(encoding="utf-8").splitlines()[:150]:
        text = line.split("\t", 2)[2]
        try:
            units = sentence_to_units(text, d, with_tones=False)
        except ReverseLookupError:
            continue
        keys = "".join(k for _, k in units); ref = text.replace(" ", "")
        e.config.typo = True; e._memo_keys = None
        on = e.convert(keys, n=1)[0]
        e.config.typo = False; e._memo_keys = None
        off = e.convert(keys, n=1)[0]
        n += 1
        a, b = on.text.replace(" ", "") == ref, off.text.replace(" ", "") == ref
        if b and not a:
            worse += 1
            for s in on.segments:
                for t in s.typo:
                    key = (t[0], t[1], t[2]) if t[0] == "over" else (t[0],)
                    kinds[t[0]] += 1
                    if len(ex[t[0]]) < 12:
                        ex[t[0]].append(f"{s.text}{s.reading}{t}  ← {text[:30]}")
        elif a and not b:
            better += 1
print(f"句子 {n}：校正改壞 {worse}、救回 {better}")
for k, c in kinds.most_common():
    print(k, c)
    for x in ex[k]: print("   ", x)
