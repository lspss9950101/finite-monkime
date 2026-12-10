# 英文詞表

| 檔案 | 內容 | 來源／授權 |
|---|---|---|
| `seed.txt` | 中英混打常見詞，無頻率，使用預設成本 | 本專案手動維護 |
| `words.tsv` | 一般英文詞頻（`詞<TAB>每十億字次數`） | 由 `scripts/build_english.py` 從 [wordfreq](https://github.com/rspeer/wordfreq) 產生；詞頻資料 CC-BY-SA 4.0 |

`words.tsv` **不放進版控**（.gitignore 已排除），以免 repo 帶著 CC-BY-SA 資料；需要時自行產生。
腳本鎖定 `wordfreq==3.1.1`，每個人產生的詞表相同，評測數字可以互相比較。
散布輸入法時若附上 `words.tsv` 或由它轉出的詞庫，須註明來源並以 CC-BY-SA 4.0 提供該資料。

`words.tsv` 尚未產生時，引擎只用 `seed.txt`；不在詞表的英文片段仍會以較高成本當成英文。

產生方式：

```
uv run scripts/build_english.py --top 50000
```
