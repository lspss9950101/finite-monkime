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
  <a href="#特色">特色</a> ・ <a href="#安裝">安裝</a> ・ <a href="#原理">原理</a> ・ <a href="#隱私">隱私</a> ・ <a href="#開發">開發</a>
</p>

> 無限猴子定理說：給無限隻猴子無限台打字機，總有一隻會打出莎士比亞。
> 但猴子多香蕉少，
> 或許...**一隻懂機率的就夠了。**

## 先看看它怎麼打

| 你想打 | 實際按的鍵 | 說明 |
|---|---|---|
| 明天的 meeting | `au/6wu0 2k7 meeting` | 中英夾雜，不按切換鍵 |
| 幫我看一下這個function | `1; ji3d04u6vu845k4ek7function` | 英文直接接在中文後面 |
| 等我10分鐘 | `2/3ji310zp 5j/` | 數字直接打，後面接「分鐘」「年」「個」更準 |
| 廣大 src/main.py | `ej/3284 src/main.py` | 檔名、路徑、網址照原樣 |
| 你好 | `sucl` | 懶得打聲調也可以 |
| 今天 | `rw` | 只打聲母 ㄐㄊ |
| 我們 | `ji3a;p` | 手滑多按一個鍵，自動修正 |

## 特色

### 🔀 中英文不用切換

注音和英文共用同一組按鍵，它看整句判斷哪段是中文、哪段是英文。標點的全形半形、中英之間要不要空格，也會看情況和你的習慣決定。

### 🐒 打錯、少打，它看得懂

漏了聲調、按到隔壁鍵、ㄣㄥ 不分，都有機會直接轉對。英文拼錯（`teh`）時游標旁會出現修正，按 Tab 就換掉。

### 📈 越用越準

每送出一句，就用[貝氏更新](#它怎麼學你的習慣貝氏更新)調整對你的認識，不用訓練、不用等，下一句就用上。

- 記住你的用詞、前後搭配和打錯的習慣，也分得出你在不同程式裡的說法
- **先送出、再刪掉重打，也算改錯**：它會知道剛才選錯了，重打時不再先給你一樣的字
- 常用的新詞和英文單字會自動學起來；學錯了，送出後馬上按 Ctrl＋Backspace 撤銷學習
- 學到哪些詞，在設定視窗「我的資料」的「我的詞」都看得到，也能自己新增或刪除
- 不想從零開始，可以匯入筆記、文章或 LINE 聊天記錄，先學會你的用詞

用論壇文章模擬 12 個人各打 250 句，一個字都不用改的句子，從不學習時的 70% 提高到 79%。
<!--- <sub>（模擬結果，量法見 [docs/evaluation.md](docs/evaluation.md)）</sub> --->

### 🤖 懂你的專案

常跟 Claude Code、Codex、Gemini CLI 之類的 AI agent 用中文溝通？agent 可以透過 MCP 把專案用語教給輸入法：

- 用詞放在專案的 `.monkime/` 裡，依主題分類，跟著 git 走，隊友也能用
- 它從你打的字判斷你正在做哪個專案，相關的詞自動排前面
- 檔名和程式裡的名稱會自動加入

這項功能預設關閉。到設定視窗的「Agent」頁打開，再複製那裡的指令到終端機執行一次（Claude Code、Codex、Gemini CLI 各有一行）。

### ⚡ 更多順手的小功能

| 功能 | 說明 |
|---|---|
| **符號與 emoji** | 打「箭頭」開選字，就有 → ← |
| **Tab 補完** | 打到一半的英文單字、專案名稱和你的常用詞 |
| **自己選範圍** | Shift＋← → 選取要一起改的字，不受原本斷詞限制 |
| **游標前後也算** | 接著文件裡已有的字，組成正確的詞 |
| **各程式分開記** | 每個程式記住上次用中文還是英數 |
| **外觀** | 深淺色、主題色、字型大小、快捷鍵都能改 |

### 常用按鍵

| 按鍵 | 作用 |
|---|---|
| Enter | 送出 |
| ← →，再按 ↓ | 移到要改的詞，打開選字 |
| Tab | 採用提示；沒有提示時換回原本按的鍵 |
| Ctrl＋Enter | 送出，並把整段記成一個詞 |
| Ctrl＋Backspace | 撤銷剛才那次學習（文字留著） |
| 單按 Shift | 切換中文與英數 |

## 安裝

下載最新的 `finite-monkime-setup-<版本>.exe` 執行，裝好後按 Win＋空白鍵切到「有限猴子輸入法」。
需要的東西都在安裝檔裡。支援 Windows 10／11 x64（不支援 ARM64）。

- 已經裝了官方 PIME：兩者不能並存，安裝時會先問，同意才移除
- 有其他人登入這台電腦：更新會停掉他們的輸入法，要重新登入才恢復，安裝時會先問
- 解除安裝不會刪除你的學習資料（`%APPDATA%\finite-monkime`）
- 之後的新版本會自動下載，語言列「中／英」圖示按右鍵「安裝新版本」或設定視窗「更新與診斷」頁就能裝，學習資料會保留

## 原理

### 為什麼不用切換中英文

注音和英文用的是同一組按鍵，所以輸入法不先猜「這是中文還是英文」，而是把每一段按鍵的各種讀法都列出來，
再找一條從頭走到尾、總分最好的路。以 `au/6wu0 2k7 meeting` 為例（只畫出一部分）：

```mermaid
flowchart LR
    A(( )) == "明天" ==> C(( ))
    A -- "名" --> B(( )) -- "天" --> C
    C == "的" ==> D(( ))
    C -- "得" --> D
    D == "meeting" ==> E(( ))
    D -- "原樣的按鍵" --> E
```

粗線是選中的路。拆得越碎、越少見的讀法分數越差；改字等於指定其中一段，其他部分照樣重新找最好的路。

### 它怎麼學你的習慣：貝氏更新

一開始，它假設你和一般人一樣（**先驗**）；你每送出一句就是新的**證據**，它用證據修正原本的假設，得到更像你的機率（**後驗**）：

> 你打這個詞的機率 ≈ 一般人打這個詞的機率 ＋ 你打過的次數 ÷ 10000

同樣是打過一次，對不同的詞影響差很多：

| | 一般人的機率 | 你打過一次之後 | 變成幾倍 |
|---|---|---|---|
| 少見的詞 | 0.0001% | 0.0101% | 約 100 倍 |
| 很常見的詞 | 4% | 4.01% | 幾乎不變 |

所以：

- **少見的詞學得快**：你打過一次「組字區」，就很能說明你會用這個詞
- **常見的詞幾乎不變**：多打一次「的」，說明不了什麼
- **前後搭配也這樣算**：「某個詞後面接什麼」，以你自己的用詞機率當先驗，再用你實際接過的詞修正
- **自己選的比較算數**：你動手選的字，份量是直接送出的 10 倍
- **專案用詞也是這樣算**：打出越獨特的專案詞，越能確定你正在做那個專案
- 久沒用的習慣會慢慢淡掉

### 從按鍵到文字

從按下一個鍵到文字送出，主要功能都在這張圖裡。

```mermaid
flowchart TD
    KEY(["⌨️ 按鍵"]) --> PW{"密碼欄位？"}
    PW -- 是 --> PASS["直接交給程式<br/>不讀、不學"]
    PW -- 否 --> MODE{"中文或英數？"}
    MODE -- 英數 --> EN["<b>英數模式</b><br/>字母直接進程式<br/>游標旁提示拼字修正、補完<br/>按 Tab 採用"]
    MODE -- 中文 --> READ

    READ["<b>① 解讀所有可能</b><br/>注音（可省略聲調）<br/>簡拼（只打聲母）<br/>打錯校正、模糊音<br/>英文單字<br/>檔名、路徑、網址等程式碼<br/>標點（自動選全形半形）"]
    SCORE["<b>② 整句評分</b><br/>詞頻、前後詞搭配<br/>游標前後已有的文字<br/>你的習慣（依程式區分）<br/>最近的打錯率"]
    RERANK["<b>③ 重排前幾名</b><br/>小型語言模型參考前文"]
    SHOW["<b>④ 顯示最好的一句</b>"]
    READ --> SCORE --> RERANK --> SHOW --> OK{"對嗎？"}

    OK -- "按 Tab" --> TAB["<b>有提示：採用</b><br/>拼字修正、單字補完<br/>常用詞補完<br/><b>沒提示：換回原本的按鍵</b>"]
    OK -- "改字" --> MOVE["← → 移到要改的詞<br/>Shift＋← → 自己選範圍"]
    MOVE -- "↓ 或按住 Alt" --> LIST["<b>⑤ 選字清單</b><br/>同音詞<br/>詞庫沒有的組合<br/>打錯校正、英文拼字修正<br/>符號與 emoji<br/>注音符號、原本的按鍵<br/>Ctrl＋Delete 忘記這個詞"]
    LIST -- "選定的固定，其餘重算" --> SCORE

    OK -- "Enter" --> OUT(["✅ 送出<br/>中英之間的空格照你的習慣"])
    OK -- "Ctrl＋Enter<br/>整段記成一個詞" --> OUT
    TAB --> OUT
    OUT --> LEARN["<b>⑥ 學習（只存在本機）</b><br/>用過的詞與搭配<br/>改掉的字扣分<br/>常打的組合<br/>常打的英文單字、打錯習慣<br/>Ctrl＋Backspace 撤銷"]
    OUT -- "刪掉重打" --> REDO["<b>送出後才改</b><br/>比對刪掉的和重打的讀音<br/>同音：剛才選錯了"]
    REDO -- "剛刪掉的往後排" --> SCORE
    REDO --> LEARN
    TEXT["匯入自己的文字<br/>筆記、文章、LINE 聊天記錄"] -.-> LEARN
    MCP["agent 透過 MCP<br/>教專案用詞"] -.-> LEARN

    classDef io fill:#1f8f63,stroke:#1f8f63,color:#ffffff
    classDef ask fill:#f2c14e,stroke:#c79a2b,color:#1b1b1b
    class KEY,OUT io
    class PW,MODE,OK ask
```

- 每多按一個鍵，①到④就整句重做一次，所以前面的字會隨著後面打的內容自己改對。
- ⑥學到的東西，下一句在②就用上；也可以在設定視窗「我的資料」的「學習紀錄」逐筆撤銷。
- 單按 Shift 切換中文與英數，每個程式各自記住上次用的模式。

### 怎麼組成的

```mermaid
flowchart LR
    APP["你正在用的程式"] <--> DLL["輸入法元件<br/>（PIME，有修改）"]
    DLL <--> BACK["後端<br/>（Python）"]
    BACK --> CORE["找最佳路徑<br/>（Rust）"]
    BACK --> MODEL["小型語言模型<br/>（ONNX）"]
    BACK <--> DB[("學習資料<br/>只在本機")]
    UI["設定視窗"] <--> BACK
    AGENT["Claude Code、Codex、Gemini CLI"] -- "MCP，預設關閉" --> BACK
```

<!--- 設計決定與評測數字見 [docs/](docs/README.md)。 --->

## 隱私

- **學習資料不上網**：學到的東西只存在這台電腦，可以在設定視窗備份、匯出、重設
- **檢查更新**：唯一會連網的地方。每天向 GitHub 查一次版本清單，有新版就下載安裝檔，核對 GitHub 給的 SHA-256 後才會提供安裝。不送出任何你的資料（GitHub 看得到 IP），可以在設定視窗「更新與診斷」頁關掉
- **密碼欄位**：程式有標明是密碼欄位時，按鍵直接交給程式，輸入法不讀也不學。少數程式沒有標明，輸入法分辨不出來，打密碼前請先切到其他鍵盤
- **終端機**（含 VS Code 這類內建終端機的編輯器）：輸入法照常使用，只是不會記住英數模式打的字，因為可能是密碼
- **打字狀況**（次數與出問題的片段）：問過你、同意才記，隨時可以關掉或清除
- **診斷檔**：不含打過的字，要不要寄出由你決定
- **agent（MCP）**：預設關閉，讀取學到的詞要另外開啟。開關管的是連線，擋不住用你的帳號執行的程式直接讀檔案

## 開發
需要 [uv](https://docs.astral.sh/uv/) 與 [Rust](https://rustup.rs/)（引擎熱點在 `core/`，`uv sync` 時自動編譯；
Windows 另外要 Visual Studio Build Tools 的 C++ 工具）。設 `MONKIME_PURE=1` 改用 Python 版（結果一樣，慢約 4–5 倍）。

```
uv sync --extra ui --extra rerank                    # 建立環境（ui：設定視窗用的 pywebview；rerank：重排序用的 onnxruntime）
uv run scripts/build_english.py                      # 產生英文詞頻表（不在版控內，見下方「資料來源」）
uv run python -m monkime "au/6wu0 2k7"               # 轉換一串大千按鍵（不給參數進入互動模式）
uv run python -m monkime.evaluate --errors --latency # 評測（加 --no-tone 測省略聲調）
uv run pytest                                        # 單元測試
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
