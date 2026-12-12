# finite-monkime 有限猴子輸入法

> 無限猴子定理說：給無限隻猴子無限台打字機，總有一隻會打出莎士比亞。
> 我們覺得——**一隻就夠了。**

一個專注在「打字效率」的 Windows 智慧注音輸入法。

- **智慧整句轉換**：打完一串注音，直接得到通順的句子，少選字
- **中英混打**：不用切換，`au/6wu0 2k7 meeting` → 「明天的 meeting」
- **符號與 emoji**：打名稱、開選字清單，「箭頭」「讚」「台灣國旗」「heart」都找得到，名稱記不清楚也行（模糊比對）；可以加自己的表
- **快捷鍵操作**：分段移動、修正斷詞、中英切換、撤銷學習，手不離鍵盤
- **學你的習慣**：記住你常用的詞、你的口頭禪、你在不同程式裡的用字

- **用你的文字起步**：在設定視窗「資料」頁選自己的筆記、文章或 LINE 匯出的聊天記錄，先學會你的用詞；只在本機分析，原文不存

設計與評測紀錄見 [DESIGN.md](DESIGN.md)。

## 安裝
下載 `finite-monkime-setup-<版本>.exe` 執行即可（Windows 10/11 x64；不支援 ARM64，因為 ARM64 程式載入不了 x64 的輸入法元件）。安裝檔內含精簡版 PIME、Python 與所有模型，
不用另外安裝任何東西；裝好後用 Win＋空白鍵切到「有限猴子輸入法」。

- 已經裝了官方 PIME 的話，按下安裝後會先問，同意才移除（兩者共用同一個 TSF 元件，不能並存）；靜默安裝不會自己移除，會停下來
- 電腦上有其他人登入中的話，更新會停掉他們的輸入法，到他們重新登入為止（安裝時會先問）
- 使用者資料在 `%APPDATA%\finite-monkime`，解除安裝不會刪除

自己建置安裝檔：`uv run python scripts/build_installer.py`（需要 Visual Studio Build Tools、Rust、
[Inno Setup 6](https://jrsoftware.org/isinfo.php)，以及下方「資料」產生的檔案），輸出在 `build/installer/`。

### 隱私
所有資料都只存在這台電腦，輸入法不連網。
- **學到的詞與習慣**：`%APPDATA%\finite-monkime`，設定視窗可以備份、匯出、重設
- **打字狀況**（次數與出問題的片段）：第一次使用時會問，同意才記；隨時可以關掉、清除
- **診斷檔**：設定視窗「診斷」頁或開始功能表「匯出診斷檔」，存成桌面上的 zip，不含打過的字，要不要寄出由你決定
- **密碼欄位**：按鍵直接交給程式，輸入法不讀也不學；終端機裡用英數模式打的字也不學
- **MCP**：預設關閉；讀取學到的詞要另外開啟。開關管的是連線，擋不住用你的帳號執行的程式直接讀檔案

## 開發
需要 [uv](https://docs.astral.sh/uv/) 與 [Rust](https://rustup.rs/)（引擎熱點在 `core/`，`uv sync` 時自動編譯；
Windows 另外要 Visual Studio Build Tools 的 C++ 工具）。設 `MONKIME_PURE=1` 改用 Python 版（結果一樣，慢約 4–5 倍）。

```
uv sync --extra ui                                   # 建立環境（ui：設定視窗用的 pywebview，選用）
uv run scripts/build_english.py                      # 產生英文詞頻表（不在版控內，見下方「資料」）
uv run python -m monkime "au/6wu0 2k7"               # 轉換一串大千按鍵（不給參數進入互動模式）
uv run python -m monkime.evaluate --errors --latency # 評測（加 --no-tone 測省略聲調）
uv run pytest                                        # 單元測試
```

## 授權

- **程式碼**：GNU General Public License v3.0 或其後版本（GPL-3.0-or-later），全文見 [LICENSE](LICENSE)。
  Copyright (C) 2026 tragicDilemma。修改後再散布（含放進其他產品）時，須以相同授權公開原始碼。
- **PIME 前端的修改**（`frontend/pime/patches/`）：PIME 與 libIME2 為 LGPL-2.1，修改依原授權公開。
- **資料與模型**：各自的授權如下表，與程式碼分開標示。散布時請一併保留各自的授權說明。

| 項目 | 授權 | 說明 |
|---|---|---|
| 詞庫 `data/chewing/` | LGPL-2.1-or-later | 新酷音 libchewing-data，見 [data/chewing/README.md](data/chewing/README.md) |
| 拼字字典 `data/english/spell.txt` | SCOWL（可自由散布） | 見 [data/english/SCOWL-LICENSE](data/english/SCOWL-LICENSE) |
| 符號表 `src/monkime/symbols_unicode.txt` | Unicode License v3、gemoji MIT | 見 [symbols_unicode.LICENSE](src/monkime/symbols_unicode.LICENSE) |
| 重排模型 `train/out_pt_s13/` | CC BY-SA 4.0 | 以中文維基百科訓練，見 [train/out_pt_s13/LICENSE.md](train/out_pt_s13/LICENSE.md) |
| 詞頻、bigram、新詞表（不在版控，自行產生） | CC BY-SA 4.0 | 由 wordfreq、中文維基百科產生，見 `data/english/`、`data/chinese/` 的 README |
| 口語詞與短結構 `data/chinese/forum_words.tsv`、`phrases.tsv` | GPL-3.0-or-later | 從論壇文字統計的詞與次數，不含原文，見 [data/chinese/README.md](data/chinese/README.md) |

CC BY-SA 4.0 單向相容於 GPLv3，可以與程式一起散布；這些資料都是可選用的，沒有時輸入法照常運作。

## 資料
- 詞庫來自新酷音 libchewing-data（LGPL-2.1-or-later），見 [data/chewing/README.md](data/chewing/README.md)
- 英文詞頻表由 [wordfreq](https://github.com/rspeer/wordfreq) 產生（CC-BY-SA 4.0），不放進版控，需自行執行 `scripts/build_english.py`；沒有產生時只用手動維護的種子詞表。見 [data/english/README.md](data/english/README.md)
