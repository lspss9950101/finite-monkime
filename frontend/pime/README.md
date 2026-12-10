# PIME 前端

`monkime/` 是 PIME 看到的輸入法定義（`ime.json`、圖示），由 `scripts/install_pime.py` 複製到
`C:\Program Files (x86)\PIME\monkime\input_methods\monkime\`。真正的處理在 `src/monkime/pime/`（後端行程）。

## 安裝
1. 安裝 PIME：https://github.com/EasyIME/PIME/releases
2. 在 repo 執行 `uv sync`
3. `uv run python scripts/install_pime.py`（會跳出 UAC）
4. Win+空白 切換到「有限猴子輸入法」；清單裡沒有的話，到「設定 > 時間與語言 > 語言與地區 > 中文（台灣）>
   語言選項 > 鍵盤」加入

移除：`uv run python scripts/install_pime.py --uninstall`（使用者資料保留在 `%APPDATA%\finite-monkime`）。
更新 PIME 後要重跑安裝腳本（PIME 安裝程式會覆蓋 `backends.json`）。

## 除錯
- 後端記錄：`%LOCALAPPDATA%\finite-monkime\pime.log`
- PIME 的記錄：`"C:\Program Files (x86)\PIME\PIMELauncher.exe" /console`（先 `/quit` 掉正在跑的）
- 後端可以單獨跑：`uv run python -m monkime.pime.server`，從 stdin 餵 `<client_id>|<JSON>`

## 圖示
`uv run python scripts/make_icons.py` 重新產生（用 GDI 畫微軟正黑體的字）。
