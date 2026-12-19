# README 的圖片

全部由 `scripts/make_readme_images.py` 產生，改了輸入法的行為後重跑就好：

```
uv run --with pillow python scripts/make_readme_images.py              # 全部
uv run --with pillow python scripts/make_readme_images.py typo combos  # 其中幾張
```

需要 Microsoft Edge 或 Google Chrome（用無頭模式拍下每一格畫面）。

- **動圖**（`*.gif`）：把按鍵一個個送進輸入法的服務（`MonkimeService`，和輸入法載入同樣的引擎與模型，新使用者、沒有學習資料），把它回的組字、反白、淡色補完、選字視窗和提示小窗畫成編輯器的樣子。畫面內容是真的輸出，外框是畫的，不是螢幕錄影
- **對照圖**（`compare_*.png`）：同一個引擎，一邊關掉一項功能（`EngineConfig`），一邊開著；`compare_agent.png` 是加入專案用詞（`UserModel.add_term`，和 MCP 的 `terms.add` 同一個方法）前後
- **設定視窗**（`words.png`、`look.png`、`tutorial.png`）：真的設定頁與它的 `JsApi`，後端呼叫直接接到本機 API，不用開著輸入法

範例都要是新使用者實際打得出來的：換範例時先確認腳本跑出來的結果是對的。

| 檔案 | 內容 |
|---|---|
| `hero.gif` | 一口氣打完中英數字夾雜的一句 |
| `mixed.gif` | 中英混打，前面的字跟著後面改對 |
| `lazy.gif` | 不打聲調、只打聲母 |
| `typo.gif` | 多按一個鍵照樣轉對 |
| `complete.gif` | 補完按 Tab 採用；英數模式的拼字修正 |
| `context.gif` | 分兩次打的詞 |
| `learn.gif` | 送出、刪掉重打，換成另一個字 |
| `pick.gif` | ↓ 開候選、→ 展開成多欄 |
| `range.gif` | Shift＋← 自己選範圍改斷詞 |
| `phrases.gif` | 快捷輸入 |
| `symbols.gif` | 打名稱找符號與 emoji |
| `combos.gif` | 打 `->` 按 Tab 換成 → |
| `code.gif` | 時間與網址照原樣 |
| `compare_*.png` | 簡拼、自動修正、接著前面的字、檔名、數字、專案用詞的對照 |
| `words.png` `look.png` `tutorial.png` | 設定視窗的「我的詞」「外觀」「新手教學」 |
