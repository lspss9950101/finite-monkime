"""PIME 前端的後端（第 7 階段）。

PIME（https://github.com/EasyIME/PIME）的 TSF 文字服務把按鍵事件經由 PIMELauncher 轉成一行一個 JSON，
寫進後端行程的 stdin；後端把回覆（組字字串、候選、送出字串……）寫回 stdout。

這個套件就是那個後端：用我們自己的 Python（.venv）執行，不依賴 PIME 內建的 Python 與它的 Python 檔案。
安裝見 scripts/install_pime.py。

- keys.py：Windows 虛擬鍵碼、按鍵事件
- service.py：按鍵 -> Session 動作，產生 PIME 回覆（不碰 I/O，可以直接測試）
- server.py：stdin/stdout 協定、共用的引擎與使用者模型、存檔
- winctx.py：前景程式名稱（學習的情境層）
"""
