# 前端與服務

[← 索引](README.md)

## PIME 前端（第 7 階段）
- 架構：PIME 的 TSF DLL（C++，載入到每個打字的程式）-> PIMELauncher（Rust）-> **我們自己的後端行程**
  （`backends.json` 加一個 "monkime" 後端，用 repo 的 .venv Python 執行 `-m monkime.pime.server`）
  - 不用 PIME 內建的 Python（3.15）：版本、onnxruntime 等選用依賴都不受限制；也不依賴 PIME 的 Python 檔案
  - 協定：stdin/stdout 一行一個 JSON（`<client_id>|<JSON>` -> `PIME_MSG|<client_id>|<JSON>`），
    每個 client（每個程式）一個 Session，引擎與使用者模型共用
  - TSF 按鍵事件會同步卡住程式的 UI：每個回覆都要快（p95 12 ms）；出錯時清掉組字、把按鍵交還給程式
- 連線：輸入法使用中時 DLL 會一直保持連線。連不上就每 0.5 秒重試，直到連上或切走輸入法；連上後每秒檢查一次，斷了就重連。
  原本試約 1.5 秒就放棄，要等下一次按鍵或切換視窗才再連，所以更新後有一段時間沒有工作列圖示的右鍵選單
- 安裝：`uv run python scripts/install_pime.py`（UAC；複製 ime.json 與圖示、改 backends.json、重新註冊 DLL、
  以一般身分重啟 PIMELauncher）。程式碼直接從 repo 執行，git pull 後切換一次輸入法即可
- 使用者模型：%APPDATA%\finite-monkime\user_model.sqlite（store.py；送出後 10 秒內只寫變動的鍵，之後沒再打字也會自己存、交易保護、WAL；備份輪替在 backups/；壞檔時保留並改讀備份；舊的 user_model.json 第一次啟動自動轉移，原檔改名 .migrated.json）
- 學習的「程式」層：後端自己查前景視窗的執行檔名稱（PIME 不提供）；**不用視窗標題**（可能有私人內容，模型會存檔）
- 標點：Ctrl+標點 -> 全形（見下面）；[ ] ' 依前文是「」、或半形（聰明標點，見[總覽與架構](overview.md)「定位：agent 友善」）；標點進組字區，跟整句一起轉換
  - Ctrl+按鍵（同微軟注音）：Ctrl+, ， Ctrl+. 。 Ctrl+/ ？ Ctrl+; ； Ctrl+' 、 Ctrl+[ ] 「」；
    加 Shift：《》 ： ！ 『』。中文模式下會蓋過程式的 Ctrl+, Ctrl+[ 等快捷鍵（Settings.ctrl_punct 可關）
- 模式：單按 Shift 切換中文／英數（組字中先送出）；Caps Lock 開著時新輸入直接當英數
  - 按著 Shift 時點了滑鼠（Shift＋點選取文字）不算單按：DLL 在放開時帶 `mouseClicked`（#3）
  - 沒在組字時顯示「中文／英數」提示不開組字：PIME 原本為了定位訊息視窗先開組字再結束，組字會蓋住選取的文字，
    很多程式結束時就把它刪掉（#3）。改成直接用游標位置定位訊息視窗。官方 DLL 仍有這個問題
- **按住 Alt 選字**（實測可用，包含遠端桌面）：
  - TSF 不會把 Alt（系統鍵）送給輸入法 -> 後端裝低階鍵盤攔截（althook.py），只在前景程式正在組字時
    把 Alt 換成 F24 送給輸入法；Alt 被攔下後，按住時的數字、方向鍵是一般按鍵，照常送到輸入法
  - 辨識自己送的鍵要用 SendInput 的 dwExtraInfo 標記，**不能用 LLKHF_INJECTED**：遠端桌面送進來的按鍵也帶這個旗標
  - 攔截回呼逾時會被 Windows 靜默移除：輸入法收到按鍵、攔截卻 2 秒沒事件就重裝（最多每 30 秒一次）
- **原始輸入**（像 ASUS 輸入法）：候選沒開時，候選視窗顯示實際打的注音與英文（被校正的段顯示原本打的鍵）。
  不用 PIME 的訊息視窗：它每次都重建視窗，打字時會閃；候選視窗是同一個視窗只換內容
- 候選字型：Microsoft JhengHei UI 12 點（PIME 預設是新細明體）
- **使用者設定**：`%APPDATA%\finite-monkime\settings.json`（字型、字級、主題色、深淺色、原始輸入、Ctrl 標點、選字鍵），
  第一次執行寫入預設值，存檔後最多 2 秒自動套用；格式錯的值略過並寫進記錄（見 `src/monkime/pime/settings.py`）
- **finite-monkime 版 PIME DLL**（`frontend/pime/patches/`，`scripts/build_pime_dll.py` 編譯）：PIME 的候選視窗外觀
  全寫死在 C++，後端只能設字型、字級。改了 libIME2 與 PIMETextService：
  - Windows 11 風格：DWM 圓角、扁平邊框、跟系統（或設定）的深淺色、雙緩衝繪製
  - 主題色預設 #279165：反白是淡主題色圓角底加左側主題色細條；選字鍵只畫灰色數字（不畫「1.」）；
    選字鍵全是空白（原始輸入）時不留選字鍵欄
  - 組字區：還沒確認的字用淡主題色底（主題色混程式背景，像半透明；細底線不明顯）；`compositionHighlight: [起, 迄]` 把目前分段標成主題色底、白字。
    試過粗底線：常被候選視窗蓋住、也會被程式覆寫（Claude Code 等會自己重畫）；底色最醒目，代價是有些程式塗滿整個行高。
    候選視窗和文字之間留 4px（隨 DPI）間距
    下方放不下時（打字的地方靠近螢幕底部）改放在文字上方（ImeWindow::moveNear；原本只往上推到螢幕內，會蓋住正在打的字，#11）。訊息視窗、拼字提示同樣
  - 外觀全部參數化：`customizeUI.candStyle`（DLL 的 ImeStyle：深淺兩套顏色、間距、圓角、反白樣式、組字區的底色與線）。
    預設值由後端從主題色推出（settings.py 的 default_style），使用者在 settings.json 的 style 覆蓋；改外觀不用重新編譯
  - CMake 加 `/utf-8`（中文註解；MSVC 預設照系統字碼頁讀，Big5 會把註解後一行吃掉）與 `PIME_DLL_ONLY`（不編 Rust 啟動器）
  - 官方 DLL 也能用：多的欄位會被忽略，只是外觀維持原樣
- ~~待實測：放開 Alt 會不會叫出選單列；各程式（Chrome、Office、VS Code、UWP）的組字與候選視窗位置~~ 已實測
- ~~標示被校正的分段~~ 試過不做（12/12）：DLL 加第三種顯示屬性（淡琥珀色底）標出自動校正過的字。量過（巴哈 600 句）：
  打得乾淨／沒聲調時只有 4%／11% 的句子有標記、而且全是誤改；打錯 10% 時 38% 的句子有標記、5 個有 4 個是改對的（雜訊）；
  選錯的句子裡 78–89% 的錯處（同音詞選錯）根本不是校正造成、標不到。只說「這裡改過」，對不對還是要自己看，沒提供有用的資訊
- 補完（12/12；12/17 起英文與中文都是 completion.py；設定 complete_en、complete_zh 各自可關；提示多寡是設定 hint_keys，
  設定視窗「提示多寡」）：游標旁小視窗提示（跟拼字提示同一個），Tab 採用。
  - 顯示（12/17 改）：補完的字用淡色接在游標後面（新版 DLL 在 init 帶 features ["ghost"]，Service.ghost；官方 DLL 與舊版照舊用小視窗）。
    拼字修正和符號維持小視窗。兩種模式都放進組字區：
    - 注音模式：組字字串後面接補完（compositionGhost = 從第幾個字開始是補完），游標不在最後面時改回小視窗。Enter／空白只送出打的部分
    - 英文模式：DLL 另開一段只有補完的組字（ghostHint），游標放在它前面；每個鍵在交給程式之前先清掉（filterKeyDown 同步清），
      所以程式看到的按鍵跟沒有補完時一樣。後端同時送 spellHint，終端機裡 DLL 改用小視窗（不開組字）
      淡色字等程式處理完那一鍵才建立（計時器：WM_TIMER 一定排在那一鍵的 WM_CHAR 後面）。太早建立時記事本、Word 會為了插入字元
      直接結束組字（12/17 記錄看到的）。同一個程式連續兩次一建立就被結束，DLL 在這個程式裡改用小視窗；這段組字結束時不通知後端
    - 補完不會被送出：libIME 結束組字時（endComposition、程式強制結束的 OnCompositionTerminated）先刪掉補完的部分
    - 淡色是主題的次要文字顏色（light／dark 的 subtext），沒有底色和底線；Chromium 系的程式也會畫文字顏色
  比預測下一詞實用：使用者已經打了開頭，猜的範圍小很多。量過（巴哈模擬）：重排模型、bigram 猜下一詞第一名只對 5%；
  只用使用者自己打過的搭配、看過 ≥3 次且佔 ≥80% 時，提示的 86–100% 是對的，但只省 0.3–0.7% 的字（保守：猜錯比沒提示煩）
  - 英文（12/17 改，completion.py）：補完和拼字修正是同一個模型。每個開頭一個 Dirichlet：先驗是打錯通道
    （照原樣往下補、錯一個字母、spell.py 的其他修正、就是打的這個字），詞頻用 words.tsv（只留拼字字典有的字），
    專案用詞與使用者英文詞的先驗約等於前 500 名的字；計數是這個開頭最後變成什麼字。提示是「打的字以它開頭」就算對，
    挑平均省最多鍵的；值得才提示（12/18 起：校準過的機率 × 採用比例 × 省的鍵 > 猜錯機率 × 設定 hint_keys，
    見 learning.md「補完提示的門檻」；先驗強度 K 等參數的來源見同檔「補完模型的先驗與遺忘」）。tomor → tomorrow（以前被修成 tumor）、
    untill → until、dont → don't。照原樣送出的字會學起來：看到提示還照原樣送出多算一次，2～3 次後不再提示
  - 中文（12/17，completion.py）：照讀音補詞，同一個模型，鍵是打的音節（不看轉出來的字）。詞表從輸入法詞庫建，詞頻用維基的次數
    （bigram.tsv 的 unigram；libchewing 的頻率讓長詞比開頭常見好幾倍：交通大學 66412、交通 8992，交通七成會被補成交通大學），
    維基沒有的詞用 libchewing 的頻率乘上同長度詞的兩者比例（中位數）。顯示過、沒被採用的提示在送出時學（completion.learn_chinese）：
    打的音節不是一個分段的開頭時（亞特 打成 亞＋特），在那個鍵記下實際打成什麼，不然錯的提示每次都會回來
  - 搭配：每個分段開頭記下「往後實際打了什麼」（整段分段，最多 4 音節：林鄭＋月娥 記成 林鄭月娥），打過幾次就會補；
    沒打過的用維基的詞對當先驗（pairs.tsv）。多分段的字記在 CompletionModel.texts，詞對的字在 Lexicon.texts
  - 串接：每一段（同上，最多 4 音節）結束時也記下「後面接的那一段」（鍵 →＋那段的注音，同一張計數表），下一段一個音都還沒打
    就提示（CompletionModel.suggest_chain）。只用使用者自己的計數，先驗全在 STOP：P = n/(n+K)，跟其他提示一樣校準後比門檻（串接自成一類：只靠計數的機率偏高）。
    常打的整句一段一段補出來，不受 4 音節限制（感謝各位 → 的協助）。論壇的模擬使用者幾乎不重複整句（300 句裡同一個接續 ≥4 次的只有 2 個），
    補完評測開關數字相同（8 個非評測使用者×600 句：提示 1764、對 68.4%、每 100 音省 2.65）
  - 識別字（set_pro、v2_）：只補專案用詞與使用者英文詞；程式碼片段裡的拼字修正照舊（spelling_fix）
  - 專案用詞只在 agent 的視窗有效：MCP 橋接程式要報到（agent.attach），舊的橋接程式沒報到時英文補完完全不會出現
  - 中文的詞表是輸入法詞庫加使用者的詞（Session.zh_lexicon：使用者詞換算到同一個尺度，詞有變動才重建），補完與轉換用同一份詞。
    採用時反查注音按鍵打進去、固定成補完的字，之後照常能改。
    以前另有「中文詞組」補完（complete.py：使用者打過的前兩個詞／前一個詞後面的搭配、phrases.tsv 的論壇短結構），12/17 拿掉：
    搭配改成上面那樣由同一個模型補（路線圖「補完」第 2 項）
  - Tab 換成符號（Session.symbol_fix，同一個小視窗，排在補完與拼字之後；跟著設定 spell_tab）：
    連續標點被轉成中文時（某日 → `a..b`、州區 → `..`），以及打到選過 2 次以上的符號名稱時（讚 → 👍，也要開 symbols）。
    沒選過的 emoji 不提示：很多常用詞都是某個 emoji 的關鍵字（開心、火、筆記），每次都跳會很煩。
    使用者改過的段不提示；同一個詞兩次沒採用就不再提示（spell_ignored）
  - 學習計數是加權的（接受一次 0.3、同情境再一倍）：換回「打過幾次」再比門檻
- 組字區的顏色（12/12）：Chrome 系不畫輸入法給的底色（一律透明），只照字色、底線；Windows Terminal 字色和底色都給才套用。
  所以底色＋同色系底線（目前分段粗實線、還沒確認的字虛線）都給，Chromium 系程式裡不給字色；組字區跟著系統的程式深淺色
- 不做：下一詞預測的顯示（2026-12-16 決定，改成開始打了以後補完，見[路線圖](roadmap.md)「不做：送出後預測下一個詞」）、數字鍵盤在組字中的輸入


## 本機服務與儲存
順序：SQLite 儲存（完成，store.py）→ named pipe API（完成，pipe.py、pime/api.py）→ 設定視窗（完成）→ stdio MCP 橋接（完成，mcp.py）。
MCP：專案用詞的正本是專案裡的 .monkime/（索引 index.md、每個分類一檔 terms/<分類>.txt、未分類 terms.txt；跟著 git 走，見 termfiles.py）；橋接程式在專案資料夾啟動，啟動時同步檔案給輸入法，
add_terms 同時寫檔案與輸入法；輸入法記錄每個詞是哪些專案加的（移除專案只拿掉因專案才加的詞），起始頻率低、用了才加分。
備份輪替：backups/ 每天一份、保留 7 天，更早的每週留一份、保留 4 週；匯入、還原、重設前另留 pre-*（最近 5 份）。
命令列：`uv run python -m monkime.pipe <方法> '{參數 JSON}'`（方法列表見 pime/api.py）。
只有無害的方法（ping、diag.brief、data.flush、settings.open）可以直接用；開發時要用全部方法，啟動後端前設環境變數 `MONKIME_DEV_API=1`（安裝版不理會）。

- **儲存改 SQLite**（標準庫 sqlite3）：不是為了查詢速度（解碼查的是記憶體裡的 dict，照舊），而是
  整份 JSON 每 10 秒重寫一次，檔案長大後會在主執行緒卡住打字（使用約 8 小時已經 70 KB）。
  SQLite 只寫變動的項目、有交易（當機不寫壞）、設定視窗與「我的輸入法」可以直接查；學習紀錄改成只追加的表
  （時間軸、逐筆撤銷）。啟動時載入記憶體，舊的 user_model.json 自動轉移
- **本機 API 用 named pipe**（不開 TCP 埠）：後端行程的背景執行緒開 `\\.\pipe\finite-monkime-<使用者>`，
  ACL 只允許目前的使用者（作業系統管權限，不用自己發 token、也不用擋瀏覽器的 CORS／DNS rebinding）。
  同一份引擎與學習資料，和按鍵處理共用一把鎖。訊息是 JSON（一個請求一個回應）。
  API：設定讀寫、中英模式、學到的詞與打錯習慣（查、加、忘記）、匯出入、備份還原、重設、診斷。
  後端由 PIME 在第一次用輸入法時啟動：之前連不上，呼叫端要說明「輸入法還沒啟動」
- **MCP 用 stdio 橋接**：`python -m monkime.mcp` 由 agent 啟動（`claude mcp add monkime -- uv run python -m monkime.mcp`），
  Codex、Gemini CLI 的指令在設定視窗的「Agent」頁（settings_ui.mcp_commands）。`--` 要加引號：npm 裝的 .ps1 在 PowerShell 會吃掉沒加引號的。
  透過 named pipe 轉給後端。先只給寫入、低風險的工具（加專案術語、匯入 CLAUDE.md／AGENTS.md 的詞彙表）；
  讀取使用者的學習資料與打字習慣是隱私，預設不開放給 agent，要在設定裡另外打開；MCP 整個預設關閉（後端拒絕 MCP 的請求）
- **誰能呼叫**：看連線另一端的行程編號（GetNamedPipeClientProcessId，Windows 提供），不看對方自稱是誰。
  只有後端自己啟動、還開著的設定視窗能用全部方法；其他連線一律當成 MCP，受兩個開關限制。開始功能表的「設定」是請後端開視窗。
  從設定視窗以外打開 mcp_enabled／mcp_read（例如直接改 settings.json）不會套用，會提示使用者到「Agent」頁確認。
  擋不住的：用同一個帳號執行的程式直接讀寫資料夾裡的檔案
- 之後真的需要 HTTP（例如網頁儀表板）再加一層轉接，API 不變
- 設定視窗直接呼叫 API；settings.json 仍保留檔案監看（給人手動改）

## 設定視窗（第一版完成：pime/settings_ui.py＋pime/ui/，pywebview 無邊框視窗、含新手教學、工作列圖示右鍵選單開啟；打錯校正與模糊音細項、預設模式、快速設定、打字狀況頁都已加上）

- 新手教學：17 關，可從任何一關開始，只記錄完成與否（不計時、不評分）。練習框有焦點時視窗通知後端（`practice`），
  而且那個視窗在最前面時，`Session.learning` 關閉：送出的字不學習、不計入打字狀況，重練時結果才會一樣。
  候選的位置會隨學過的內容改變，所以步驟寫「選字鍵」而不寫死數字。`tests/test_tutorial.py` 把每一關的按鍵實際打進輸入法檢查。
- 打字狀況匯出（stats.export，TypingLog.export）：預設只有數字（每天×版本的次數、各類問題的次數、提問回答），連問題的簽名都不含；
  勾「含例子」才列出問題與例子，存檔前可逐筆刪掉，只有留在清單裡的會寫出。`scripts/analyze_typing_log.py --json 檔案` 直接分析匯出的檔
原生視窗：tkinter（Python 內建）＋ sv-ttk（Windows 11 外觀的小套件）。pywebview 要 pythonnet（3.13 相容性風險），PySide6 太大。

- **開啟**：語言列圖示的選單「設定…」（PIME onMenu，後端用同一個 Python 另開行程，不擋住輸入法）；
  也可以 `uv run python -m monkime.pime.settings_ui`
- **和後端溝通用 named pipe API**（見「本機服務與儲存」）；視窗是獨立行程，後端沒啟動時只能改 settings.json
- **版面**：左側分頁（外觀／輸入／中英模式／資料／診斷），右側內容；改了就存（短暫延遲合併），每頁有「恢復預設」
- **外觀**：字型、字級、主題色（取色器）、淺色／深色／跟系統；即時預覽用 Canvas 照同一組 style 數值畫
  候選視窗（反白、選字鍵）、原始輸入、組字區（還沒確認的字、目前分段），淺色深色並排；
  進階（預設收合）是 style 的間距、圓角、反白樣式、組字區顏色與線（「用程式自己的顏色」是勾選框 → null）；
  試打框：直接用輸入法打字看實際效果
- **快捷鍵**：所有動作的按鍵都可以改（keymap.py；settings.json 的 keys），依情境分組、錄製按鍵、衝突檢查
- **輸入**：選字鍵、原始輸入、Ctrl 標點；打錯校正總開關與各種錯誤（隔壁鍵、模糊音、漏打、多打、顛倒、聲調、覆蓋）、
  模糊音各組、簡拼、省略聲調。後面這些要先把 EngineConfig／TypoConfig 接到 settings.json（引擎是所有 client 共用的，
  改了要在後端重建打錯表或更新設定）
- **中英模式**：各程式記住的模式列表（改、刪）、沒記錄時的預設模式
- **資料**：開資料夾、匯出／匯入（換電腦）、從備份還原、重設學習資料（確認兩次）
- **我的詞**：學到的詞分成自己加的、自動學的、英文、專案、常打的詞；可以搜尋、新增、刪除（words.list／add／forget）。專案用詞由專案檔案決定，這裡只顯示
- **診斷**：版本、目前的 PIME DLL 是官方版還是 finite-monkime 版、最近的記錄、最近 7 天的錯誤次數
- **當機記錄**（`crashlog.py`）：後端、設定視窗（含網頁裡的錯誤）、MCP 各寫自己的記錄檔（pime.log、settings.log、mcp.log）。
  Rust 核心或 onnxruntime 直接崩潰時，`faulthandler` 把位置寫到 crash-*.txt，下一個啟動的行程收進記錄檔。
  例外的文字可能帶到打過的字，所以只記種類和程式位置；DLL 在別的程式裡當掉要看 Windows 的事件檢視器
- **出錯不丟字**（`MonkimeService._safely`）：組字中處理按鍵出錯，就回到按這個鍵之前的樣子；連顯示都失敗時，把原始按鍵送進文件
- 第二版：「我的輸入法」（學到的詞、打錯習慣、常用搭配、學習時間軸、逐筆撤銷），見差異化方向 4

## 自動更新（pime/updater.py；設定 check_updates 預設開、update_channel；2026-12-16）
- 後端啟動 90 秒後、之後每 24 小時，向 `api.github.com/repos/<repo>/releases` 查一次（不用帳號，User-Agent `finite-monkime/<版本>`，不帶使用者資料）。
  從 git 原始碼跑的不自動檢查（設 `MONKIME_UPDATE_DEV=1` 例外）。失敗（離線、限流）安靜跳過，下次再查
- 版本照 semver 比（0.1.0-alpha < 0.1.0 < 0.2.0-alpha）。update_channel：auto＝裝的是預先發行版就含預先發行版；stable；prerelease。草稿、略過的版本不算
- 比較新的版本在背景下載到資料夾的 `updates\`，和 GitHub 給的 asset digest（SHA-256）比對：不符或沒有 digest 就刪掉、不提供安裝。
  安裝前再比對一次（下載後被換掉也不會執行）。同一個帳號底下的惡意程式本來就能做任何事，這一層擋的是下載損毀與被竄改的鏡像
- 提示：下載好之後，下一次送出時在游標旁提示一次（每個版本一次，不在組字中間跳出）；語言列圖示右鍵選單最上面多「安裝新版本 X」；設定視窗「更新」頁可立即檢查、安裝、略過、看更新內容
- 安裝：先存學習資料，再用 ShellExecute 啟動安裝檔 `/SILENT /SP- /NORESTART`（獨立行程，不是後端的子行程，因為安裝檔會停掉後端）。
  跳出系統權限確認，之後照一般更新：存檔、停 PIMELauncher、換檔、用檔案總管重新啟動 PIMELauncher，不用重開機
- API：update.status、update.check（背景執行，不佔打字的鎖）、update.install、update.skip；只有後端開的設定視窗能用（MCP 不行）

