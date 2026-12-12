# 中文單字頻率

| 檔案 | 內容 | 來源／授權 |
|---|---|---|
| `char_freq.tsv` | 單字「單獨成詞」的頻率（`字<TAB>每十億詞次數`） | 由 `scripts/build_zh_freq.py` 從 [wordfreq](https://github.com/rspeer/wordfreq) 產生；詞頻資料 CC-BY-SA 4.0 |
| `bigram.tsv` | 詞的 unigram／bigram 次數（通用語言模型） | 由 `scripts/build_bigram.py` 從中文維基百科句子統計；CC-BY-SA 4.0（維基百科貢獻者） |
| `wiki_words.tsv` | 詞庫沒有的新詞（賽季、聲優…） | 由 `scripts/build_new_words.py` 從中文維基百科發現；CC-BY-SA 4.0（維基百科貢獻者） |
| `forum_words.tsv` | 口語與遊戲用詞（詞庫與維基沒有的） | 由 `scripts/build_forum_words.py` 從論壇文字統計；只有詞、讀音與次數，沒有原文與作者。**在版控內** |
| `phrases.tsv` | 常見短結構（打了前半、後半幾乎固定），用於補完 | 同上。**在版控內** |

用途：libchewing 的單字頻率是人工排序值，很多同音同調的字完全相同（尤／油／游／由／遊 都是 8963），
解碼時無從選擇。載入詞庫時，同音同調的單字之間依這份頻率重新分配（總量維持 libchewing 的，
外部頻率佔 30%），見 `src/monkime/dictionary.py`。

`char_freq.tsv` **不放進版控**，需要時自行產生；沒有這個檔案時只用 libchewing 的數值。
散布時若附上這個檔案或由它轉出的詞庫，須註明來源並以 CC-BY-SA 4.0 提供該資料。

```
uv run scripts/build_zh_freq.py
```
