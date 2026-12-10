# 詞庫來源

- `tsi.csv`（詞庫，約 16 萬詞）、`word.csv`（字庫）
- 來源：新酷音 libchewing-data，https://codeberg.org/chewing/libchewing-data
  - 路徑 `dict/chewing/`，commit `f02d98c29aff9e0c471becad15b665d53aedcc77`（2026-12-08）
- 授權：LGPL-2.1-or-later（見各檔案開頭的 `dc:license`）。散布時需保留此說明與授權。

## 格式
`詞,頻率,注音`，注音以空白分隔音節；一聲不標，其餘用 ˊ ˇ ˋ ˙ 標在音節尾。

```
今天,25469,ㄐㄧㄣ ㄊㄧㄢ
的,1,ㄉㄧˋ
```
`word.csv` 的頻率全是 0，單字頻率請用 `tsi.csv` 裡的單字條目。
