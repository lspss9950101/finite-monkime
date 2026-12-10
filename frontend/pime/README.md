# PIME 前端

`monkime/` 是 PIME 看到的輸入法定義（`ime.json`、圖示），由 `scripts/install_pime.py` 複製到
`C:\Program Files (x86)\PIME\monkime\input_methods\monkime\`。真正的處理在 `src/monkime/pime/`（後端行程）。

## 安裝
1. 安裝 PIME：https://github.com/EasyIME/PIME/releases
2. 在 repo 執行 `uv sync`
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

移除：`uv run python scripts/install_pime.py --uninstall`（使用者資料保留在 `%APPDATA%\finite-monkime`）。
更新 PIME 後要重跑安裝腳本（PIME 安裝程式會覆蓋 `backends.json`）。

## 除錯
- 後端記錄：`%LOCALAPPDATA%\finite-monkime\pime.log`
- PIME 的記錄：`"C:\Program Files (x86)\PIME\PIMELauncher.exe" /console`（先 `/quit` 掉正在跑的）
- 後端可以單獨跑：`uv run python -m monkime.pime.server`，從 stdin 餵 `<client_id>|<JSON>`

## 圖示
`uv run python scripts/make_icons.py` 重新產生（用 GDI 畫微軟正黑體的字）。
