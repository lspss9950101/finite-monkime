# 待實測項目

自動測試（`uv run pytest`）涵蓋邏輯，但下面這些要在真的輸入法裡試過才算完成。
試過就把那項刪掉；有問題記在項目下面。改了之後要先重啟 PIMELauncher（或重新登入）。

## 程式碼片段的拼字修正

- [ ] 中文模式打 `DESGIN.md`，游標移到那段按 ↓：清單有 DESIGN.md，選了送出是 DESIGN.md
- [ ] 打 `monkmie`（專案用詞打錯）按 ↓：清單有 monkime；英數模式打 monkime 不會跳出拼字提示

## 專案範圍（MCP 報到）

- [ ] 在這個專案開 Claude Code 後，`uv run --no-sync python -m monkime.pipe agent.list '{}'`：列出這個專案、host 有 windowsterminal.exe；切到終端機再跑一次，current 有這個專案
- [ ] 終端機裡打 `monkime的`：英文照留；到記事本打同樣的鍵：不再當成專案用詞（可能被轉成別的）
- [ ] 關掉 Claude Code 後幾秒再跑 agent.list：這個 agent 不見了

## 中文模式的拼字提示與記住英文字

- [ ] 中文模式打 `teh`：游標旁小視窗「teh → the　Tab」，按 Tab 變成 the；沒提示時 Tab 照舊換回按鍵
- [ ] 打 `DESGIN.md`：提示 DESIGN.md，Tab 採用；小視窗和組字區、候選視窗的位置不打架
- [ ] 中文模式打一個不認得的英文字（例如 Zorbex）送出兩次：第二次問要不要記住，F1 記住後第三次不再問
- [ ] 設定 →「英文拼字修正」有「問我要不要記住沒見過的英文字」開關，關掉就不問

## 字型清單

- [ ] 設定 →「外觀」的字型下拉選單：列出所有系統安裝的字型，分「可顯示中文」「其他」兩組，點開不會卡；選「微軟正黑體」這類中文名稱，預覽和實際候選視窗都套用
