# PIME 前端

`monkime/` 是 PIME 看到的輸入法定義（`ime.json`、圖示），由 `scripts/install_pime.py` 複製到
`C:\Program Files (x86)\PIME\monkime\input_methods\monkime\`。真正的處理在 `src/monkime/pime/`（後端行程）。

## 安裝
1. 安裝 PIME：https://github.com/EasyIME/PIME/releases
2. 在 repo 執行 `uv sync --extra ui`（ui：設定視窗用的 pywebview；不裝的話輸入法照常，只是不能開設定視窗）
3. `uv run python scripts/install_pime.py`（會跳出 UAC）
4. Win+空白 切換到「有限猴子輸入法」；清單裡沒有的話，到「設定 > 時間與語言 > 語言與地區 > 中文（台灣）>
   語言選項 > 鍵盤」加入

### 外觀（finite-monkime 版 PIME DLL）
PIME 原本的候選視窗外觀寫死在 C++。`patches/` 是對 PIME v2.0.0-beta6 的修改（Windows 11 風格、主題色、選字範圍標示）：

    uv run python scripts/build_pime_dll.py            # 需要 Visual Studio 2022（C++ 桌面開發）
    uv run python scripts/install_pime.py --dll build/pime-dll

已經開著的程式要重開才會載入新 DLL。換回官方版：`--restore-dll`（移除時也會換回）。PIME 是 LGPL-2.1，修改公開在 `patches/`。

### 設定
`%APPDATA%\finite-monkime\settings.json`，存檔後自動套用：

| 鍵 | 預設 | 說明 |
|---|---|---|
| font | "Microsoft JhengHei UI" | 字型 |
| font_size | 12 | 字級（點） |
| accent_color | "#279165" | 主題色（需要 finite-monkime 版 DLL） |
| theme | "system" | system / light / dark（需要 finite-monkime 版 DLL） |
| show_reading | true | 顯示實際打的注音／英文 |
| ctrl_punct | true | Ctrl+按鍵輸入標點 |
| sel_keys | "123456789" | 選字鍵 |
| mcp_enabled | false | 允許 agent 透過 MCP 呼叫本機 API（只有加詞等低風險的寫入） |
| mcp_read | false | 另外允許 agent 讀學到的詞（隱私） |
| style | {} | 外觀細節（需要 finite-monkime 版 DLL），見下面 |

**style**：DLL 的外觀全部是參數，改了存檔就套用，不用重新編譯。只要寫想改的鍵，其他照預設（預設由主題色推出）。
完整的鍵與目前的值在同資料夾的 `settings.reference.json`（每次啟動重寫）：
- `light`／`dark`：各自的顏色。`bg` `border` `text` `subtext` `hilite`（反白底）`accent`；
  組字區（程式自己畫的）`compBg` `compText` `compLine`（還沒確認的字）、`targetBg` `targetText` `targetLine`（目前分段）、
  `ghostText` `ghostBg` `ghostLine`（接在游標後面的淡色補完），可以是 `null`（用程式自己的顏色）。
  記事本、Windows Terminal 要文字和底色都給才會套用，只給文字顏色時記事本會畫成看不見
- 間距（96 DPI 像素）：`margin` `padX` `padY` `rowSpacing` `colSpacing` `selKeyGap` `windowGap` `msgPadX` `msgPadY`
- 反白：`radius` `hiliteFill` `hiliteBar` `barWidth` `barHeightPct`；視窗圓角 `corner`（0 系統、1 不圓、2 圓、3 小圓）
- 組字區的線：`compLineStyle` `targetLineStyle` `ghostLineStyle`（0 無、1 實線、2 點、3 虛線、4 波浪）、`compLineBold` `targetLineBold`

例：`"style": {"radius": 6, "hiliteBar": false, "light": {"compBg": null, "compLine": "#279165"}, "compLineStyle": 1}`

移除：`uv run python scripts/install_pime.py --uninstall`（使用者資料保留在 `%APPDATA%\finite-monkime`）。
更新 PIME 後要重跑安裝腳本（PIME 安裝程式會覆蓋 `backends.json`）。

## 符號與 emoji

打名稱再開選字清單（↓），符號就在清單裡：「箭頭」→ → ← ⇒…、「度」→ °、「讚」→ 👍、「台灣國旗」→ 🇹🇼、`heart` → ♥ ❤️。
名稱不用記得很準：「右箭頭」找得到「朝右箭頭」、「約等於」找得到「約略等於」、`thumb`、`arow` 也行；
「哈哈」這類關鍵字對到的排在清單最後。英文也收大家熟悉的短名（`smile`、`joy`、`+1`、`tada`，來自 GitHub gemoji）。

不會淹沒一般選字：第一頁最多兩個、放在第一頁最後（首選是單字時只放一個），其餘排在所有一般選字後面。
會照習慣調整：emoji 和其他符號分開算，一直沒選的（第一頁出現 20 次都沒選）就不放第一頁，常選的放三個；選過的符號以後排前面。
設定的「輸入」頁可以整個關掉。

- 內建：手寫的 `src/monkime/symbols.txt`（常用符號、台灣慣用說法）＋ Unicode CLDR 的名稱與關鍵字
  `src/monkime/symbols_unicode.txt`（約 2300 個符號與 emoji，`scripts/build_symbols.py` 產生，Unicode License v3）
- 自己的表放在資料夾的 `symbols.txt`（格式：`符號<Tab>名稱,名稱<Tab>關鍵字,關鍵字`），排在內建的前面，存檔就生效

## 英文拼字修正

- 注音模式：英文段打錯（teh、recieve、dont），開選字清單時修正就在首選後面
- 英數模式：打錯的字在游標旁的小視窗顯示「teh → the　Tab」，按 Tab 換掉；不理它就照打的，
  同一個字兩次沒接受就不再提示。需要 finite-monkime 版 DLL（DLL 會先確認游標前面真的是那個字才換，點到別處不會刪錯）
- 只修有把握的：用 SCOWL 字典判斷拼得對不對（字典裡的字不自動修），差一個字母、修正後的字常見很多；
  縮寫和識別字（cfg、json、camelCase）不動。設定的「輸入」頁可以分別關掉

## 打字狀況

輸入法會記錄打字的統計與值得分析的問題，存在 `%APPDATA%\finite-monkime\typing_log.sqlite`（只在這台電腦，可在設定關掉、清除）：

- **統計**：每天 × 版本的次數，不存文字。首選直接送出的比例、每句修正次數、每字按鍵。版本是 git commit 加上 `+lm`（通用語言模型）、`+rr`（重排模型），改版前後可以比較
- **問題**：同樣的合併計數，只存出問題那一小段的按鍵與字
  - 沒見過的打錯：刪掉重打、按鍵只差 1–2 個，但校正表沒有這種錯法
  - 打錯沒校正對：校正表有，首選卻沒轉對（已經學成習慣的不記）
  - 校正被改掉、分段不對（要改分段長度）、候選排太後面（第二頁以後）、改了還是放棄（Esc）
  - 不記：直接送出、第一頁的正常選字、還沒打完聲調就改掉、差很多的重打（換了說法）、選符號

**自動提問**：一句裡出了嚴重問題（沒見過的打錯、改分段、校正被換掉、改很多次…），送出後在游標旁問「影響大嗎？」，`F1` 很卡、`F2` 還好、`F3` 這類別再問；繼續打字或 10 秒沒回答就消失（只有提問顯示時才攔 F1–F3）。一開始幾乎每次都問，每次回答或忽略後變少（最低約 12 分鐘一次、一天最多 6 次）；同一類回答得夠一致就不再問。回答用來排定先修哪類問題（分析報告的「使用者感受」）。

設定視窗的「打字狀況」頁顯示這些數字；完整報告：`uv run python scripts/analyze_typing_log.py`（問題依次數 × 嚴重程度排序）。

## 設定視窗
`uv run python -m monkime.pime.settings_ui [--page 教學]`：新手教學（八關互動練習，照著打、過關拿星星）、外觀（含淺色／深色即時預覽、進階的 style 參數）、輸入、
各程式的中英模式、Agent（MCP 開關）、資料（匯出入、備份還原、重設）、診斷（DLL 版本、記錄）。
透過本機 API（named pipe）和後端溝通；輸入法還沒啟動時只能改設定與中英模式（直接寫檔）。

本機 API 也可以從命令列呼叫：`uv run python -m monkime.pipe <方法> '{參數 JSON}'`（方法見 src/monkime/pime/api.py）。

## 除錯
- 後端記錄：`%LOCALAPPDATA%\finite-monkime\pime.log`
- PIME 的記錄：`"C:\Program Files (x86)\PIME\PIMELauncher.exe" /console`（先 `/quit` 掉正在跑的）
- 後端可以單獨跑：`uv run python -m monkime.pime.server`，從 stdin 餵 `<client_id>|<JSON>`

## 圖示
`uv run python scripts/make_icons.py` 重新產生（用 GDI 畫微軟正黑體的字）。

工作列的「中」跟著主題色：後端把 chi.ico 重新上色存到 `%LOCALAPPDATA%\finite-monkime\icons`（icons.py），
同一個資料夾的 `chi.txt` 寫著目前該用哪個檔案。送圖示時帶 `iconFollows`（chi.txt 的路徑），DLL 每秒檢查連線時，
每個程式都順便看 chi.txt 有沒有變（不只前景程式：在工作列按右鍵時前景是檔案總管，它的圖示要已經是新的），所以在設定視窗換色，
不用按鍵就會換。英數模式的圖示不跟（`iconFollows` 是空字串）。

DLL 照路徑記住圖示，程式開著就不會重讀。所以工作列的圖示（英數模式的也是）都複製到同一個資料夾，檔名帶圖的校驗碼：
更新改了圖示，已經開著的程式（包括工作列所在的檔案總管）也會換。

下載好新版本時，圖示右上角多一個橘點（`chi-new.ico`、`eng-light-new.ico`、`eng-dark-new.ico`）。後端最多每秒看一次，
變了就隨下一個回應換圖示，也改寫 chi.txt 讓其他程式的「中」跟著變；安裝或略過這個版本後橘點消失。
