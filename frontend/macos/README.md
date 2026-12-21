# macOS 殼層

Swift ＋ InputMethodKit。只負責按鍵、組字區和視窗；轉換都在後端（`src/monkime/pime/`），用 Unix domain socket 溝通。

    uv sync -p 3.13 --extra rerank --extra ui
    uv run python scripts/build_macos.py --install

要指定 Python 3.13：uv 會挑最新版，而 onnxruntime 還沒有 3.15 的版本，沒有它就沒有重排模型。
也要有不在版控的詞表（`data/generated.sha256` 列的檔案，從別台複製或照主 README 產生），少了選字會明顯變差；
記錄裡的 `general language model: True, reranking: True` 表示都載入了。

需要 Command Line Tools（`xcode-select --install`）。第一次安裝後，到「系統設定 > 鍵盤 > 輸入方式 > 編輯 > ＋ > 繁體中文」加入
「有限猴子輸入法」；清單裡沒有就登出再登入。repo 放在「文件」資料夾時，macOS 會問要不要讓它讀那個資料夾，要允許（引擎從 repo 執行）。

發 release 用的安裝檔（自帶 Python、程式和資料，不需要這個 repo）：

    uv run python scripts/build_macos.py --package

產生 `build/macos/finite-monkime-<版本>-macos-arm64.pkg`，和 Windows 的安裝檔一起放上 GitHub Release（檔名結尾要是 `-macos-arm64.pkg`，自動更新靠它找）。

| 檔案 | 內容 |
|---|---|
| `Sources/InputController.swift` | InputMethodKit 的部分：文字欄位、選單 |
| `Sources/Typing.swift` | 一個程式的打字：按鍵 -> 後端 -> 顯示 |
| `Sources/Keys.swift` | Mac 按鍵 -> 後端用的虛擬鍵碼 |
| `Sources/Connection.swift` | 啟動後端、socket |
| `Sources/AfterUnlock.swift` | 解鎖螢幕後切回這個輸入法（macOS 會停在鎖定畫面用的 ABC） |
| `Sources/Windows.swift` | 候選、提示、訊息視窗 |
| `Tests/main.swift` | 用假的程式和真的後端打字（`uv run pytest tests/test_macos_shell.py`） |

記錄：`~/Library/Logs/finite-monkime/`。移除：刪掉 `~/Library/Input Methods/Monkime.app`（使用者資料在 `~/Library/Application Support/finite-monkime`）。
