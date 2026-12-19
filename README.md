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
  <a href="#功能">功能</a> ・ <a href="#安裝">安裝</a> ・ <a href="#原理">原理</a> ・ <a href="#隱私">隱私</a> ・ <a href="#開發">開發</a>
</p>

> 無限猴子定理說：給無限隻猴子無限台打字機，總有一隻會打出莎士比亞。
> 但猴子多香蕉少，
> 或許...**一隻懂機率的就夠了。**

<p align="center">
  <img src="docs/images/hero.gif" width="720" alt="示範：一口氣打完「週末的 brunch 改到 11:30」，中間不切換中英文">
</p>

## 先看看它怎麼打

| 你想打 | 實際按的鍵 | 說明 |
|---|---|---|
| 明天的 meeting | `au/6wu0 2k7 meeting` | 中英夾雜，不按切換鍵 |
| 下載 app 就有折扣 | `vu84y93 app ru.4u.35k6d.4` | 英文前後都是中文也一樣 |
| 等我10分鐘 | `2/3ji310zp 5j/` | 數字直接打，後面接「分鐘」「年」「個」更準 |
| 寄到 amy@example.com 就好 | `ru42l4 amy@example.com ru.4cl3` | 信箱、網址、路徑照原樣 |
| 你好 | `sucl` | 懶得打聲調也可以 |
| 今天 | `rw` | 只打聲母 ㄐㄊ |
| 我們 | `ji3a;p` | 手滑多按一個鍵，自動修正 |

## 功能

| 打字 | 改字 | 配合你 |
|---|---|---|
| [中英文不用切換](#-中英文不用切換) | [選字](#-選字) | [越用越準](#-越用越準) |
| [少打也可以](#-少打也可以) | [自己選範圍](#-自己選範圍) | [懂你的專案](#-懂你的專案) |
| [打錯自動修正](#-打錯自動修正) | [符號與 emoji](#-符號與-emoji) | [各程式分開記](#-各程式分開記) |
| [Tab 補完與拼字修正](#-tab-補完與拼字修正) | [快捷輸入](#-快捷輸入) | [外觀與快捷鍵](#-外觀與快捷鍵) |
| [接著前面的字算](#-接著前面的字算) | | [新手教學](#-新手教學) |
| [網址、檔名、數字](#-網址檔名數字) | | |

> 這裡介紹的是目前的原始碼，安裝檔 0.2.0-alpha 比較舊：打 `->` 按 Tab 換成 → 這類功能要等下一個版本。
>
> 動圖是用輸入法實際的引擎逐鍵跑出來的結果（新使用者、沒有學習資料），外框是畫的，不是螢幕錄影；對照圖的兩邊也是同一個引擎，只差一項功能開或關。產生方式見 [docs/images](docs/images/README.md)。

### 🔀 中英文不用切換

注音和英文共用同一組按鍵，它看整句判斷哪段是中文、哪段是英文。一開始看錯也沒關係，後面的字打出來，前面會自己改對。

<p align="center"><img src="docs/images/mixed.gif" width="640" alt="示範：連續打出「明天的 meeting」"></p>

- 中英之間要不要空格，照你平常的習慣；也可以固定成照打的、一律加或一律不加
- 判斷錯了按 Tab，就換回原本按的鍵
- 要打一整段英文時，單按 Shift 切到英數模式

### 💨 少打也可以

聲調可以不打，常用的詞甚至只打聲母。

<p align="center"><img src="docs/images/lazy.gif" width="640" alt="示範：不打聲調與只打聲母"></p>

| 按鍵 | 結果 | 少打了什麼 |
|---|---|---|
| `qi1jru29` | 迫不及待 | 全部的聲調 |
| `sucl` | 你好 | 全部的聲調 |
| `rw` | 今天 | 只打聲母 ㄐㄊ |

<p align="center"><img src="docs/images/compare_lazy.png" width="640" alt="對照：關掉簡拼時 rw 照原樣，開著是「今天」"></p>

打得越完整越準；只打聲母主要適合你常用的詞。

### 🐒 打錯自動修正

按到隔壁鍵、漏按、多按、順序顛倒、聲調打錯，都有機會直接轉對。

<p align="center"><img src="docs/images/typo.gif" width="640" alt="示範：多按一個鍵，仍然轉成「我們」"></p>

- ㄣㄥ、ㄓㄗ、ㄔㄘ、ㄕㄙ 這類分不清的音，打哪個都可以；分得清楚的可以在設定裡關掉
- 它會看你最近打得準不準：打得準就少改，手滑多就多改
- 你常犯的錯會記住；沒自動修正的，選字清單裡也找得到可能的正解

<p align="center"><img src="docs/images/compare_typo.png" width="640" alt="對照：關掉自動修正時是「我忙恩」，開著是「我們」"></p>

### ⌨ Tab 補完與拼字修正

打到一半，後面會用淡色字接出猜到的內容，按 Tab 採用；不理它就繼續打。

<p align="center"><img src="docs/images/complete.gif" width="640" alt="示範：淡色的補完提示，按 Tab 採用"></p>

| 按鍵 | 提示 | 按 Tab 之後 |
|---|---|---|
| `bp6ej/ 54`（ㄖㄣˊ ㄍㄨㄥ ㄓˋ） | 人工智慧 | 人工智慧 |
| `docum` | document | document |
| `recieve` | recieve → receive | receive |

- 中文、英文、專案名稱和你常接著打的詞都會補，英數模式也有
- 猜得夠準、省得夠多才提示；提示多寡可以調，也可以各自關掉
- 同一個拼字修正兩次沒採用，就不再提示

### 🔗 接著前面的字算

詞分兩次打也沒關係。已經送出的字會和新打的一起算，游標點到文件中間接著打也一樣。

<p align="center"><img src="docs/images/context.gif" width="640" alt="示範：「有」送出後再打「事」"></p>

<p align="center"><img src="docs/images/compare_context.png" width="640" alt="對照：單獨打是「是」「月」，接在「有」「音」後面是「事」「樂」"></p>

詞的後半也行：文件裡有「迫不」，接著打 `ru6294` 是「及待」，單獨打是「極大」。

游標前的字要由程式提供，終端機這類程式拿不到，只能接著剛送出的字算。

### 💻 網址、檔名、數字

注音鍵盤上的英文字母、數字和 `, . / ; -` 都是注音，一般輸入法打網址或路徑要先切英文。這裡直接打，它看得出來。

<p align="center"><img src="docs/images/code.gif" width="640" alt="示範：時間與網址照原樣輸出"></p>

- `example.com/meet`、`amy@example.com`、`Photos/2026/trip`、`12:30` 直接打
- 寫程式的人常打的 `src/main.py`、`git_status`、`arr[0]`、`--help` 也一樣
- 標點自動選全形或半形：中文句子裡用全形，接在英文或程式碼後面用半形
- 選過另一種寫法，它就跟著改；在標點上按 Tab 可以輪流換

<p align="center"><img src="docs/images/compare_code.png" width="640" alt="對照：關掉檔名辨識時路徑被拆成注音"></p>
<p align="center"><img src="docs/images/compare_numbers.png" width="640" alt="對照：關掉數字辨識時「10」被讀成注音"></p>

### 🔍 選字

← → 移到要改的詞，按 ↓ 打開清單。選定的字固定下來，其餘部分重新找最好的結果。

<p align="center"><img src="docs/images/pick.gif" width="640" alt="示範：打開選字清單並展開成多欄"></p>

- 選完接著按 ↓，直接跳到下一個詞
- 在清單裡按 →，展開成多欄一次看更多
- **按住 Alt 選字**：按住時用數字或方向鍵挑，放開就確定
- 清單裡也有打錯的可能正解、英文拼字修正、注音符號和原本的按鍵

### 🎯 自己選範圍

斷詞斷錯時，用 Shift＋← → 把要一起改的字選起來，再按 ↓，不受原本的斷詞限制。

<p align="center"><img src="docs/images/range.gif" width="640" alt="示範：用 Shift 加方向鍵選取兩個字，改成「有事」"></p>

例如「有是」被當成兩個詞：按兩次 Shift＋←，再從清單選「有事」。

- 選好的範圍就算不選字，游標移開後也會留成一個詞
- 選好後按 Tab，整段一起換回原本按的鍵，再按一次換成注音符號

### ⚡ 快捷輸入

信箱、地址、公司名稱這類常打的內容，設一個觸發詞。打完觸發詞會出現提示，按 Tab 換掉；不按就照平常轉換。

<p align="center"><img src="docs/images/phrases.gif" width="640" alt="示範：打 email1 按 Tab，換成信箱"></p>

- 在設定視窗的「快捷輸入」頁設定，觸發詞中英文都可以
- 內容不會被學習，也不會放進診斷檔。它以明文存在你的電腦，請不要放密碼

### 😀 符號與 emoji

打名稱就找得到：打「箭頭」按 ↓，清單裡就有 → ←；「讚」有 👍，「打勾」有 ✓。

<p align="center"><img src="docs/images/symbols.gif" width="640" alt="示範：打「箭頭」選出 →"></p>

- 同一個符號選過一次，下次打到名稱旁邊就會提示，按 Tab 直接換
- 用不到的種類可以個別關掉

**打 `->` 按 Tab 變成 →**：常見的符號組合打完會跳出提示，按 Tab 換掉；不按就照原樣。中文、英數模式都可以。

<p align="center"><img src="docs/images/combos.gif" width="640" alt="示範：打「設定->外觀」，-> 按 Tab 換成 →"></p>

| 打 | 變成 | 打 | 變成 |
|---|---|---|---|
| `->` `<-` `<->` | → ← ↔ | `!=` `<=` `>=` | ≠ ≤ ≥ |
| `=>` `<=>` | ⇒ ⇔ | `~=` `+-` | ≈ ± |
| `-->` `<--` `<-->` | ⟶ ⟵ ⟷ | `...` `--` | … — |
| `==>` `<==` `<==>` | ⟹ ⟸ ⟺ | `(c)` `(r)` `(tm)` | © ® ™ |

中文模式裡 `>` 要按 Shift 才算，所以打 ㄦㄡ（`-.`）不會被當成箭頭。

### 📈 越用越準

每送出一句，就用[貝氏更新](#它怎麼學你的習慣貝氏更新)調整對你的認識，不用訓練、不用等，下一句就用上。

<p align="center"><img src="docs/images/learn.gif" width="640" alt="示範：刪掉重打後換成另一個字"></p>

- 記住你的用詞、前後搭配和打錯的習慣，也分得出你在不同程式裡的說法
- **先送出、再刪掉重打，也算改錯**：它會知道剛才選錯了，重打時不再先給你一樣的字
- 常打的新詞和英文單字會自動學起來，分兩次送出的也算
- 學錯了，送出後馬上按 Ctrl＋Backspace 撤銷；設定視窗「我的資料」的「學習紀錄」還能逐筆撤銷以前的
- 不想從零開始，可以匯入筆記、文章或 LINE 聊天記錄，先學會你的用詞

學到哪些詞，在設定視窗「我的資料」的「我的詞」都看得到，也能自己新增或刪除。

<p align="center"><img src="docs/images/words.png" width="640" alt="設定視窗的「我的詞」頁"></p>

用論壇文章模擬 12 個人各打 250 句，一個字都不用改的句子，從不學習時的 70% 提高到 79%。
<!--- <sub>（模擬結果，量法見 [docs/evaluation.md](docs/evaluation.md)）</sub> --->

### 🤖 懂你的專案

常跟 Claude Code、Codex、Gemini CLI 之類的 AI agent 用中文溝通？agent 可以透過 MCP 把專案用語教給輸入法。

<p align="center"><img src="docs/images/compare_agent.png" width="640" alt="對照：教之前是「早鳥嫁」「極點卡」「滿額增」，教過之後打對"></p>

- 用詞放在專案的 `.monkime/` 裡，依主題分類，跟著 git 走，隊友也能用
- 它從你打的字判斷你正在做哪個專案，相關的詞自動排前面
- 檔名和程式裡的名稱會自動加入

這項功能預設關閉。到設定視窗的「Agent」頁打開，再複製那裡的指令到終端機執行一次（Claude Code、Codex、Gemini CLI 各有一行）。

### 🪟 各程式分開記

每個程式各自記住上次用中文還是英數，切換視窗後不用重按 Shift。

在設定視窗的「中英模式」頁可以改各程式記住的模式，也可以選新程式從中文還是英數開始。

### 🎨 外觀與快捷鍵

深淺色、主題色、字型和大小都能改，設定視窗裡直接看得到預覽，改完馬上套用。每個動作的按鍵也都可以換。

<p align="center"><img src="docs/images/look.png" width="640" alt="設定視窗的「外觀」頁"></p>

### 🎓 新手教學

設定視窗裡有 12 關小練習，會亮出要按的鍵，從第一個詞教到選字、改斷詞和打符號。練習時打的字不會被學習。

<p align="center"><img src="docs/images/tutorial.png" width="640" alt="設定視窗的「新手教學」頁"></p>

### 常用按鍵

| 按鍵 | 作用 |
|---|---|
| Enter | 送出 |
| ← →，再按 ↓ | 移到要改的詞，打開選字 |
| 按住 Alt | 選字，放開就確定 |
| Shift＋← → | 自己選要改的範圍 |
| Tab | 採用提示；沒有提示時換回原本按的鍵 |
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

    OK -- "按 Tab" --> TAB["<b>有提示：採用</b><br/>快捷輸入<br/>單字與常用詞補完<br/>拼字修正<br/><b>沒提示：換回原本的按鍵</b>"]
    OK -- "改字" --> MOVE["← → 移到要改的詞<br/>Shift＋← → 自己選範圍"]
    MOVE -- "↓ 或按住 Alt" --> LIST["<b>⑤ 選字清單</b><br/>同音詞<br/>詞庫沒有的組合<br/>打錯校正、英文拼字修正<br/>符號與 emoji<br/>注音符號、原本的按鍵<br/>Ctrl＋Delete 忘記這個詞"]
    LIST -- "選定的固定，其餘重算" --> SCORE

    OK -- "Enter" --> OUT(["✅ 送出<br/>中英之間的空格照你的習慣"])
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
