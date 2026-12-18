# 中文單字頻率

| 檔案 | 內容 | 來源／授權 |
|---|---|---|
| `char_freq.tsv` | 單字「單獨成詞」的頻率（`字<TAB>每十億詞次數`） | 由 `scripts/build_zh_freq.py` 從 [wordfreq](https://github.com/rspeer/wordfreq) 產生；詞頻資料 CC-BY-SA 4.0 |
| `bigram_wiki.tsv` | 維基的詞 unigram／bigram 次數（`bigram.tsv` 的來源，執行時不用） | 由 `scripts/build_bigram.py` 從中文維基百科句子統計；CC-BY-SA 4.0（維基百科貢獻者） |
| `bigram.tsv` | 詞的 unigram／bigram 次數（通用語言模型，引擎讀這個） | 由 `scripts/mix_bigram.py write` 產生：`bigram_wiki.tsv` + 3 × 立法院公報委員會紀錄的發言次數；CC-BY-SA 4.0（維基百科貢獻者；立法院公報，經 LYAPI 整理，CC BY 4.0） |
| `pairs.tsv` | 中文補完的搭配先驗：維基裡詞 1 後面接詞 2 的次數（≥ 100 次、合計 ≤ 4 字） | 由 `scripts/build_zh_pairs.py` 從 `bigram_wiki.tsv` 篩出；CC-BY-SA 4.0（維基百科貢獻者） |
| `wiki_words.tsv` | 詞庫沒有的新詞（賽季、聲優…） | 由 `scripts/build_new_words.py` 從中文維基百科發現；CC-BY-SA 4.0（維基百科貢獻者） |
| `forum_words.tsv` | 口語與遊戲用詞（詞庫與維基沒有的） | 由 `scripts/build_forum_words.py` 從論壇文字統計；只有詞、讀音與次數，沒有原文與作者。**在版控內** |
| `official_words.tsv` | 台灣官方詞表中 libchewing 沒有、wordfreq 有頻率的詞（約 2.9 萬詞，含醫學、資訊等學科詞） | 由 `scripts/build_official_words.py` 產生。**在版控內**。來源見下 |
| `corpus_words.tsv` | 從日常文字長出的候選詞（標註、召喚物…，也有「的時候」這類搭配），進詞庫當先驗，使用者的打字決定用不用 | 由 `scripts/build_corpus_words.py` 從論壇文字長出（不含評測與擬合用的作者）；只有詞、讀音與次數，沒有原文與作者。**在版控內** |
| `excluded_words.txt` | 不能加進詞庫或補完的詞：大陸用語與粗話（約 6.5 萬詞） | 同上。**在版控內** |

`official_words.tsv` 的來源與授權：

- `moe`：教育部《重編國語辭典修訂本》（[g0v moedict-data](https://github.com/g0v/moedict-data)），
  授權 [CC BY-ND 3.0 TW](https://creativecommons.org/licenses/by-nd/3.0/tw/)。詞與讀音照原樣收錄，
  沒有改寫；只多加了「不」「一」的變調讀音（另起一行，原讀音也保留）。
- `naer`：國家教育研究院「學術名詞」各學科資料集（政府資料開放平臺），授權
  [政府資料開放授權條款第1版](https://data.gov.tw/license)。名詞本身沒有讀音：Wiktionary 有台灣讀音就用，
  否則用詞庫斷詞推出（每個單字片段都要有一個佔 80% 以上的讀音，否則不收）。
- 頻率：[wordfreq](https://github.com/rspeer/wordfreq) 3.1.1（CC BY-SA 4.0），轉成 libchewing 的尺度；載入時再乘 0.5。
  與 libchewing 已有詞讀音相同、只差異體字的（炮塔／砲塔、沉香／沈香），頻率壓在 libchewing 那個詞的一半以下。
- 讀音對照與排除：[Wiktionary](https://en.wiktionary.org/)（經 [kaikki.org](https://kaikki.org/)，CC BY-SA 4.0）；
  [OpenCC](https://github.com/BYVoid/OpenCC) TWPhrases（Apache-2.0）；異體字：[Unihan](https://www.unicode.org/charts/unihan.html)（Unicode License）。

排除（`excluded_words.txt`）：OpenCC 的大陸詞、國教院對照表裡的「中國大陸譯名」（台灣名稱另有其詞的）、國語辭典註明
「大陸地區用語／指／稱」的詞、Wiktionary 所有義項都標 Mainland China 的詞、Wiktionary 標 vulgar／offensive／slur／obscene
的詞、國語辭典釋義為罵人話的詞。同一形式的繁體異寫（體製／體制）不收。

```
uv run --extra rerank --with wordfreq==3.1.1 --with msgpack python scripts/build_official_words.py --kaikki DIR
```

DIR 放 kaikki.org 的 `kaikki.org-dictionary-Chinese.jsonl`；其他來源自動下載到 `user_data/sources/`。

用途：libchewing 的單字頻率是人工排序值，很多同音同調的字完全相同（尤／油／游／由／遊 都是 8963），
解碼時無從選擇。載入詞庫時，同音同調的單字之間依這份頻率重新分配（總量維持 libchewing 的，
外部頻率佔 30%），見 `src/monkime/dictionary.py`。

`char_freq.tsv` **不放進版控**，需要時自行產生；沒有這個檔案時只用 libchewing 的數值。
散布時若附上這個檔案或由它轉出的詞庫，須註明來源並以 CC-BY-SA 4.0 提供該資料。

```
uv run scripts/build_zh_freq.py
```
