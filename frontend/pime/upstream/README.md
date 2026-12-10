# 準備送給 PIME 官方的修正（尚未送出）

- `fix-show-message-without-edit-session.patch`：對 PIME master（cb496f0）的修正。
  點語言列按鈕（onCommand / onMenu）時，後端回應裡的 showMessage 會在沒有編輯工作階段時
  `session->context()` 而讓程式當掉（Windows Terminal、檔案總管都遇過）。舊 issue #168 被誤判已修好而關閉。
  已確認在 master 上可以編譯。送出前要依 PIME 的 AGENTS.md 決定 AI 聲明的寫法。
