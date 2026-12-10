# 第 6 階段：候選重排模型（蒸餾）

引擎先產生前 8 名候選句，小模型依前文重新排序，處理在／再、的／地／得這類需要語意的選擇。
做法是蒸餾：大型預訓練語言模型（老師，Qwen2.5-7B）替候選評分，小型字級 Transformer（學生，約 5M 參數）
學老師在候選之間的偏好。學生匯出 ONNX、int8 量化，在輸入法裡用 CPU 跑。

大量的資料處理與訓練都在有 GPU 的機器上跑，開發機只負責接回引擎與評測。

## 在 GPU 機器上

需要：[uv](https://docs.astral.sh/uv/)、NVIDIA 驅動（CUDA 12.4 以上）、約 30 GB 磁碟、顯示卡記憶體 16–24 GB。

```
git clone <repo> finite-monkime
cd finite-monkime/train
uv sync
uv run python pipeline.py --jobs 32
```

`pipeline.py` 依序執行下列步驟，做完的會跳過，中斷後重跑同一個指令即可續跑：

| 步驟 | 內容 | 輸出 | 估計時間 |
|---|---|---|---|
| english | 英文詞頻表 | `data/english/words.tsv` | 1 分鐘 |
| charfreq | 中文單字頻率 | `data/chinese/char_freq.tsv` | 1 分鐘 |
| wiki | HF `wikimedia/wikipedia` 20231101.zh -> OpenCC 台灣繁體 -> 句子 | `user_data/wiki/sentences.txt` | 30–60 分鐘 |
| newwords | 新詞發現（次數、結合度、自由度；頻率依既有詞換算） | `data/chinese/wiki_words.tsv` | 10–20 分鐘 |
| bigram | 用本專案詞庫斷詞，統計詞 bigram | `data/chinese/bigram.tsv` | 10–20 分鐘 |
| data | 維基句子模擬打字（完整聲調、省略聲調、打錯），引擎取前 8 名候選 | `user_data/rerank/` | 依 CPU 核心數，約數小時 |
| teacher | Qwen2.5-7B 替每個候選算 log P(候選 \| 前文) | `user_data/rerank_teacher/` | 1–3 小時 |
| student | 訓練學生（老師分布 KL + 正解 CE + 語言模型損失） | `train/out/student.pt` | 約 1 小時 |
| export | ONNX + int8，並與 PyTorch 比對分數、量 CPU 延遲 | `train/out/reranker*.onnx` | 1 分鐘 |

常用選項：

- 顯示卡記憶體 16 GB：`--8bit`（老師 7B 用 8-bit 載入，需另外 `uv add bitsandbytes`），或 `--teacher Qwen/Qwen2.5-3B`
- 資料量：`--examples 3000000`
- 只重跑某一步：`--only student`；從某一步開始：`--from teacher`；強制重跑：`--force`

## 帶回開發機

```
data/chinese/wiki_words.tsv
data/chinese/bigram.tsv
train/out/reranker.int8.onnx
train/out/vocab.json
```

兩台機器請用同一個 commit：候選由引擎產生，引擎版本不同時學生看到的候選分布會不一樣。

## 資料與授權

- 維基百科內容 CC-BY-SA 4.0：bigram.tsv 與訓練資料不進版控；散布時標示來源並以 CC-BY-SA 提供。
  學生權重以維基訓練，在說明文件標示資料來源
- 老師 Qwen2.5（Apache-2.0）只用來評分，不隨產品散布
- 巴哈姆特論壇資料**不用於訓練**，只用來評測
