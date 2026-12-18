# 候選重排模型授權說明

本目錄的 `reranker.int8.onnx`（模型權重）與 `vocab.json`（字表）以
**創用 CC 姓名標示-相同方式分享 4.0 國際（CC BY-SA 4.0）** 授權釋出：
<https://creativecommons.org/licenses/by-sa/4.0/deed.zh-hant>

## 來源標示

- 訓練語料：[中文維基百科](https://zh.wikipedia.org/)，維基百科貢獻者，CC BY-SA 4.0。
  以 OpenCC 轉為台灣繁體、切成句子後，用於字級語言模型預訓練與候選重排資料（`train/` 內的腳本）。
- 微調語料：立法院公報委員會紀錄的發言（第 10、11 屆），原始資料為[立法院](https://www.ly.gov.tw/)公開資料，
  經 [LYAPI](https://v2.ly.govapi.tw/) 整理，CC BY 4.0。用於期望風險微調與成對題目（只差一字的、引擎會混淆的同音字詞）（`train/rl_finetune.py`、`train/pair_finetune.py`）。
- 蒸餾與成對題目評分用的老師模型：[Qwen2.5-7B](https://huggingface.co/Qwen/Qwen2.5-7B)（Apache License 2.0），
  只用來替候選評分；本模型不包含老師模型的權重。

## 修改說明

本模型不是維基百科或公報內容的原文，而是以上述語料訓練出的小型字級 Transformer（約 5M 參數），
經 int8 動態量化後匯出成 ONNX。是否屬於語料的改作在法律上沒有定論，本專案保守地視為改作，以 CC BY-SA 4.0 釋出。

## 與輸入法程式的關係

輸入法程式碼以 GPL-3.0-or-later 授權（見專案根目錄 `LICENSE`）。本模型是可選用的資料檔，
沒有模型時輸入法照常運作。CC BY-SA 4.0 單向相容於 GPLv3，可以與程式一起散布。
再散布本模型（含修改後的版本）時，須保留本說明、標示來源，並以 CC BY-SA 4.0 或相容授權提供。
