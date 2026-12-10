# finite-monkime 有限猴子輸入法

> 無限猴子定理說：給無限隻猴子無限台打字機，總有一隻會打出莎士比亞。
> 我們覺得——**一隻就夠了。**

一個專注在「打字效率」的 Windows 智慧注音輸入法。

- **智慧整句轉換**：打完一串注音，直接得到通順的句子，少選字
- **中英混打**：不用切換，`au/6wu0 2k7 meeting` → 「明天的 meeting」
- **快捷鍵操作**：分段移動、修正斷詞、中英切換、撤銷學習，手不離鍵盤
- **學你的習慣**：記住你常用的詞、你的口頭禪、你在不同程式裡的用字

目前狀態：第 1 階段（詞庫 + unigram 整句轉換 + 評測），設計詳見 [DESIGN.md](DESIGN.md)。

## 開發
需要 [uv](https://docs.astral.sh/uv/)。

```
uv sync                                              # 建立環境
uv run python -m monkime "au/6wu0 2k7"               # 轉換一串大千按鍵（不給參數進入互動模式）
uv run python -m monkime.evaluate --errors --latency # 評測（加 --no-tone 測省略聲調）
uv run pytest                                        # 單元測試
```

## 資料
- 詞庫來自新酷音 libchewing-data（LGPL-2.1-or-later），見 [data/chewing/README.md](data/chewing/README.md)
