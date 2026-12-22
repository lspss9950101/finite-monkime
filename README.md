<p align="center">
  <img src="src/monkime/pime/ui/logo.svg" width="160" alt="戴著學士帽的綠色猴子">
</p>

<h1 align="center">finite-monkime 有限猴子輸入法</h1>

<p align="center">
  <b>只管打字，不用切換中英文的 Windows 注音輸入法</b><br>
  中文、英文、檔名一路打下去，它自己分辨。選錯了改一次，它就記住。
</p>

<p align="center">
  不連網 ・ 資料只在你的電腦 ・ 開源（GPL-3.0-or-later） ・ Windows 10／11 x64
</p>

<p align="center">
  <a href="https://github.com/lspss9950101/finite-monkime/releases"><b>下載</b></a> ・ <a href="#功能">功能</a> ・ <a href="#安裝">安裝</a> ・ <a href="#原理">原理</a> ・ <a href="#隱私">隱私</a> ・ <a href="#開發">開發</a>
</p>

> 無限猴子定理說：給無限隻猴子無限台打字機，總有一隻會打出 Shakespeare。
> 但猴子多 banana 少，
> 或許...**一隻懂機率的就夠了。**

<p align="center">
  <img src="docs/images/hero.gif" width="720" alt="示範：照打上面的引言，中英文之間不切換；「無限台」被轉成「無線臺」，用 Shift＋← 選起來改掉">
</p>

## 功能

| 打字 | 改字 | 配合你 |
|---|---|---|
| [中英文不用切換](#-中英文不用切換) | [選字與選範圍](#-選字與選範圍) | [越用越準](#-越用越準) |
| [少打、打錯都沒關係](#-少打打錯都沒關係) | [符號、emoji 與 →](#-符號emoji-與-) | [懂你的專案](#-懂你的專案) |
| [Tab 補完](#-tab-補完) | [快捷輸入](#-快捷輸入) | [設定與教學](#-設定與教學) |
| [網址、檔名、數字照打](#-網址檔名數字照打) | | |

<sub>圖都是輸入法引擎實際跑出來的結果（新使用者、沒有學習資料），外框是畫的。</sub>

### 🔀 中英文不用切換

注音和英文共用同一組按鍵，它看整句判斷哪段是中文、哪段是英文。一開始看錯也沒關係，後面打出來，前面會自己改對。

<p align="center"><img src="docs/images/mixed.gif" width="640" alt="示範：連續打出「明天的 meeting」"></p>

判斷錯了按 Tab 換回原本按的鍵；要打一整段英文就單按 Shift，每個程式會各自記住上次的模式。

### 💨 少打、打錯都沒關係

聲調可以不打（`sucl` 你好），常用的詞只打聲母也行（`rw` 今天）。按到隔壁鍵、漏按、多按、順序顛倒，也都有機會直接轉對。

<p align="center"><img src="docs/images/typo.gif" width="640" alt="示範：多按一個鍵，仍然轉成「我們」"></p>
<p align="center"><img src="docs/images/compare_typo.png" width="640" alt="對照：關掉自動修正時是「我忙恩」，開著是「我們」"></p>
<p align="center"><img src="docs/images/compare_lazy.png" width="640" alt="對照：關掉簡拼時 rw 照原樣，開著是「今天」"></p>

### ⌨ Tab 補完

打到一半，後面會用淡色字接出猜到的內容，按 Tab 採用，不理它就繼續打。中文、英文都會補，英文拼錯也會提示修正。

<p align="center"><img src="docs/images/complete.gif" width="640" alt="示範：淡色的補完提示，按 Tab 採用"></p>

### 💻 網址、檔名、數字照打

一般注音輸入法打網址、路徑前要先切英文。這裡直接打，它看得出來；已經送出的字也會一起算，詞分兩次打也沒關係。

<p align="center"><img src="docs/images/code.gif" width="640" alt="示範：時間與網址照原樣輸出"></p>
<p align="center"><img src="docs/images/compare_code.png" width="640" alt="對照：關掉檔名辨識時路徑被拆成注音"></p>
<p align="center"><img src="docs/images/compare_numbers.png" width="640" alt="對照：關掉數字辨識時「10」被讀成注音"></p>
<p align="center"><img src="docs/images/compare_context.png" width="640" alt="對照：單獨打是「是」「月」，接在「有」「音」後面是「事」「樂」"></p>

### 🔍 選字與選範圍

← → 移到要改的詞，按 ↓ 打開清單；選定的字固定下來，其餘重新找最好的結果。斷詞斷錯時，用 Shift＋← → 自己選要一起改的字。

<p align="center"><img src="docs/images/pick.gif" width="640" alt="示範：打開選字清單並展開成多欄"></p>
<p align="center"><img src="docs/images/range.gif" width="640" alt="示範：用 Shift 加方向鍵選取兩個字，改成「有事」"></p>

### 😀 符號、emoji 與 →

打名稱就找得到：「箭頭」有 → ←，「讚」有 👍。打 `->`、`!=`、`...` 這類組合，按 Tab 就換成 →、≠、…。

<p align="center"><img src="docs/images/combos.gif" width="640" alt="示範：打「設定->外觀」，-> 按 Tab 換成 →"></p>

### ⚡ 快捷輸入

信箱、地址這類常打的內容設一個觸發詞，打完按 Tab 就換掉。

<p align="center"><img src="docs/images/phrases.gif" width="640" alt="示範：打 email1 按 Tab，換成信箱"></p>

### 📈 越用越準

每送出一句就調整對你的認識，下一句就用上。送出後才刪掉重打，它也知道剛才選錯了。

<p align="center"><img src="docs/images/learn.gif" width="640" alt="示範：刪掉重打後換成另一個字"></p>

學到的詞都看得到、改得掉，也可以匯入筆記或聊天記錄先學你的用詞。模擬 12 個人各打 250 句，一個字都不用改的句子從 70% 提高到 79%。

### 🤖 懂你的專案

常跟 Claude Code、Codex、Gemini CLI 這類 AI agent 用中文溝通？agent 可以透過 MCP 把專案用語教給輸入法，用詞跟著專案的 git 走，隊友也能用。預設關閉，在設定視窗的「Agent」頁打開。

<p align="center"><img src="docs/images/compare_agent.png" width="640" alt="對照：教之前是「早鳥嫁」「極點卡」「滿額增」，教過之後打對"></p>

### 🎨 設定與教學

外觀、按鍵、學到的詞都在設定視窗裡改，還有 12 關新手練習。

<p align="center"><img src="docs/images/look.png" width="640" alt="設定視窗的「外觀」頁"></p>

### 常用按鍵

| 按鍵 | 作用 |
|---|---|
| Enter | 送出 |
| ← →，再按 ↓ | 移到要改的詞，打開選字 |
| Shift＋← → | 自己選要改的範圍 |
| Tab | 採用提示；沒有提示時換回原本按的鍵 |
| Ctrl＋Backspace | 撤銷剛才那次學習 |
| 單按 Shift | 切換中文與英數 |

## 安裝

到 [Releases](https://github.com/lspss9950101/finite-monkime/releases) 下載最新的 `finite-monkime-setup-<版本>.exe` 執行，裝好後按 Win＋空白鍵切到「有限猴子輸入法」。
需要的東西都在安裝檔裡。支援 Windows 10／11 x64（不支援 ARM64）。Mac 見[下面](#macos)。

安裝檔沒有數位簽章，Windows 可能會顯示「已保護您的電腦」：確認是從 Releases 頁下載的，再按「其他資訊」→「仍要執行」。

- 已經裝了官方 PIME：兩者不能並存，安裝時會先問，同意才移除
- 有其他人登入這台電腦：更新會停掉他們的輸入法，要重新登入才恢復，安裝時會先問
- 解除安裝不會刪除你的學習資料（`%APPDATA%\finite-monkime`）
- 之後有新版本時會提示，語言列「中／英」圖示按右鍵「安裝新版本」或到設定視窗「更新與診斷」頁按「安裝」才會下載並安裝，學習資料會保留

### macOS

下載 `finite-monkime-<版本>-macos-arm64.pkg`。支援 Apple 晶片、macOS 14 以上，只裝在自己的帳號（`~/Library/Input Methods`）。

- 安裝檔沒有 Apple 的簽章，第一次打開會被擋：確認是從 Releases 頁下載的，再到「系統設定 > 隱私權與安全性」最下面按「仍要打開」
- 裝好後到「系統設定 > 鍵盤 > 輸入方式 > 編輯 > ＋ > 繁體中文」加入「有限猴子輸入法」；清單裡沒有就登出再登入
- 移除：從輸入方式拿掉，再刪除 `~/Library/Input Methods/Monkime.app`。學習資料在 `~/Library/Application Support/finite-monkime`，不會跟著刪

## 原理

注音和英文用同一組按鍵，所以它不先猜「這是中文還是英文」，而是把每段按鍵的各種讀法都列出來，找一條從頭到尾總分最好的路。以 `au/6wu0 2k7 meeting` 為例：

```mermaid
flowchart LR
    A(( )) == "明天" ==> C(( ))
    A -- "名" --> B(( )) -- "天" --> C
    C == "的" ==> D(( ))
    C -- "得" --> D
    D == "meeting" ==> E(( ))
    D -- "原樣的按鍵" --> E
```

學習用的是貝氏更新：先假設你和一般人一樣，每送出一句就用你的用字修正，所以少見的詞打一次就學會，常見的詞不會被打亂。詳細流程見 [它怎麼運作](docs/how-it-works.md)。

## 隱私

- **不連網**：學到的東西只存在這台電腦。唯一會連網的是每天向 GitHub 檢查一次更新，不送出你的資料，可以關掉
- **密碼欄位**：程式有標明時，按鍵直接交給程式，不讀也不學
- **agent（MCP）、打字統計、診斷檔**：都要你同意或打開才會用

終端機、沒標明的密碼欄位等例外見[隱私的細節](docs/how-it-works.md#隱私的細節)。

## 開發
需要 [uv](https://docs.astral.sh/uv/) 與 [Rust](https://rustup.rs/)（引擎熱點在 `core/`，`uv sync` 時自動編譯；
Windows 另外要 Visual Studio Build Tools 的 C++ 工具）。設 `MONKIME_PURE=1` 改用 Python 版（結果一樣，慢約 4–5 倍）。

```
uv sync --extra ui --extra rerank                    # 建立環境（ui：設定視窗用的 pywebview；rerank：重排序用的 onnxruntime）
uv run scripts/build_english.py                      # 產生英文詞頻表（不在版控內，見下方「資料來源」）
uv run python -m monkime "au/6wu0 2k7"               # 轉換一串大千按鍵（不給參數進入互動模式）
uv run python -m monkime.evaluate --errors --latency # 評測（加 --no-tone 測省略聲調）
uv run pytest                                        # 單元測試（-m frontend 只跑前端；-m backend 只跑後端，需要「資料來源」產生的檔案）
uv run --with pillow python scripts/make_readme_images.py  # 重新產生 README 的圖片（見 docs/images）
```

建置安裝檔：`uv run python scripts/build_installer.py`（另外需要 [Inno Setup 6](https://jrsoftware.org/isinfo.php) 與下方「資料來源」產生的檔案），輸出在 `build/installer/`。
開始前會先檢查：不在版控的資料檔缺了、或和 `data/generated.sha256` 記的版本不同就停下來。重新產生資料後用 `--write-hashes` 更新這份清單，一起 commit。

## 授權

- **程式碼**：GNU General Public License v3.0 或其後版本（GPL-3.0-or-later），全文見 [LICENSE](LICENSE)。
  Copyright (C) 2026 tragicDilemma。修改後再散布（含放進其他產品）時，須以相同授權公開原始碼。
- **PIME 前端的修改**（`frontend/pime/patches/`）：PIME 與 libIME2 為 LGPL-2.1，修改依原授權公開。
- **資料與模型**：各自的授權列在下面，與程式碼分開標示。散布時請一併保留各自的授權說明。

<details>
<summary>資料與模型的授權</summary>

| 項目 | 授權 | 說明 |
|---|---|---|
| 詞庫 `data/chewing/` | LGPL-2.1-or-later | 新酷音 libchewing-data，見 [data/chewing/README.md](data/chewing/README.md) |
| 拼字字典 `data/english/spell.txt` | SCOWL（可自由散布） | 見 [data/english/SCOWL-LICENSE](data/english/SCOWL-LICENSE) |
| 符號表 `src/monkime/symbols_unicode.txt` | Unicode License v3、gemoji MIT | 見 [symbols_unicode.LICENSE](src/monkime/symbols_unicode.LICENSE) |
| 重排模型 `train/out_homo2_c/` | CC BY-SA 4.0 | 以中文維基百科與立法院公報的發言（經 LYAPI 整理，CC BY 4.0）訓練，見 [train/out_homo2_c/LICENSE.md](train/out_homo2_c/LICENSE.md) |
| 詞頻、bigram、新詞表（不在版控，自行產生） | CC BY-SA 4.0 | 由 wordfreq、中文維基百科產生；bigram 另外加入立法院公報的發言次數（經 LYAPI 整理，CC BY 4.0），見 `data/english/`、`data/chinese/` 的 README |
| 口語詞 `data/chinese/forum_words.tsv` | GPL-3.0-or-later | 從論壇文字統計的詞與次數，不含原文，見 [data/chinese/README.md](data/chinese/README.md) |

CC BY-SA 4.0 單向相容於 GPLv3，可以與程式一起散布；這些資料都是可選用的，沒有時輸入法照常運作。

</details>

### 資料來源
- 詞庫來自新酷音 libchewing-data（LGPL-2.1-or-later），見 [data/chewing/README.md](data/chewing/README.md)
- 英文詞頻表由 [wordfreq](https://github.com/rspeer/wordfreq) 產生（CC-BY-SA 4.0），不放進版控，需自行執行 `scripts/build_english.py`；沒有產生時只用手動維護的種子詞表。見 [data/english/README.md](data/english/README.md)
