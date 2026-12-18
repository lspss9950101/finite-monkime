# 第 6 階段：候選重排模型（蒸餾）

引擎先產生候選句（輸入法裡是前 12 名，訓練資料 8 名），小模型依前文重新排序，處理在／再、的／地／得這類需要語意的選擇。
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
| bigram | 用本專案詞庫斷詞，統計詞 bigram | `data/chinese/bigram_wiki.tsv` | 10–20 分鐘 |
| mix | 加進立法院公報的發言次數（先跑 `scripts/fetch_ly_gazette.py`、`scripts/build_ly_corpus.py`） | `data/chinese/bigram.tsv` | 1 分鐘 |
| data | 維基句子模擬打字（完整聲調、省略聲調、打錯），引擎取前 8 名候選 | `user_data/rerank/` | 依 CPU 核心數，約數小時 |
| teacher | Qwen2.5-7B 替每個候選算 log P(候選 \| 前文) | `user_data/rerank_teacher/` | 1–3 小時 |
| student | 訓練學生（老師分布 KL + 正解 CE + 語言模型損失） | `train/out/student.pt` | 約 1 小時 |
| export | ONNX + int8，並與 PyTorch 比對分數、量 CPU 延遲 | `train/out/reranker*.onnx` | 1 分鐘 |

常用選項：

- 顯示卡記憶體 16 GB：`--8bit`（老師 7B 用 8-bit 載入，需另外 `uv add bitsandbytes`），或 `--teacher Qwen/Qwen2.5-3B`
- 資料量：`--examples 3000000`
- 只重跑某一步：`--only student`；從某一步開始：`--from teacher`；強制重跑：`--force`

## 目前的模型（`train/out_homo2_c/`）

在 `out_pt_s13`（下一節）之後再微調四次，大小與介面不變。2026-12-19 起使用；評測見 docs/evaluation.md「重排模型微調」各節。
前兩步的結果是 `out_pair_r2`（12/18），前三步是 `out_homo_a`（12/19 稍早）；都在版控，可以退回（`rerank.py` 的 `MODEL_DIRS`）。

1. **期望風險微調**（`rl_finetune.py --init out_pt_s13/student.pt --out out_rl2`）：直接降低輸入法實際排序的期望扣分
   （錯幾個字，常混淆的字加倍）。候選資料由 `scripts/build_rerank_data.py` 從維基與公報各產生 60 萬筆，放 `user_data/rerank_rl2/`
2. **只差一字的成對題目**：
   ```
   python build_pairs.py          # 約 10 萬題：七成是在／再，其餘是是／事、對／隊等 15 對
   python teacher_score.py --in-dir ../user_data/rerank_pairs --out-dir ../user_data/rerank_pairs_teacher --batch 256
   python pair_finetune.py --init out_rl2/student.pt --out out_pair_r2 --ratio 2
   python export_onnx.py --out out_pair_r2
   ```
   目標是老師對兩個字的偏好；老師明顯反對原文的題目不用。同時用一般候選題約束，讓其他判斷不變差。
   `--ratio` 是「在」比「再」的權重：題目兩者各半，不加權會過度偏向「再」
3. **引擎會混淆的同音字詞**：原文配「現在的模型眼中最強的競爭者」，同一種混淆最多 150 題，共 128,815 題。先用現在的候選數產生候選，再挑題，
   和第 2 步的題目合起來練（避免忘掉在／再）：
   ```
   # 在專案根目錄
   uv run python scripts/build_rerank_data.py --k 12 --batch 500 --jobs 6 --out-dir user_data/rerank_homo/wiki --exclude 2700000-3100000 --stride 120 --examples 300000
   uv run python scripts/build_rerank_data.py --k 12 --batch 500 --jobs 6 --out-dir user_data/rerank_homo/ly --sentences user_data/corpus/ly/sentences.txt --stride 1 --examples 300000
   # 驗證：val_wiki（--skip-lines 2749000 --stop-line 3063000 --stride 8）、val_ly（--sentences .../sentences_val.txt --stride 2），各 15,000 筆
   uv run --extra rerank python train/build_pairs.py --homophones 150   # 挑題時 rerank.py 用的要是 out_pair_r2
   # 在 train/
   python teacher_score.py --in-dir ../user_data/rerank_homo_pairs --out-dir ../user_data/rerank_homo_pairs_teacher --batch 256
   python pair_finetune.py --pairs ../user_data/rerank_pairs_teacher ../user_data/rerank_homo_pairs_teacher --init out_pair_r2/student.pt --out out_homo_a --ratio 2 --eval-every 600
   python export_onnx.py --out out_homo_a
   ```
   `--init` 的目錄要有 `confused.tsv`（從 out_rl2 複製）
   出題可以換打法的比例與題目位置：`build_rerank_data.py --mix 35,15,25,25 --noise 0.06`（全聲調、不打聲調、打錯、只漏部分聲調），
   `build_pairs.py --homophones 150 --sets 候選題目錄 --out 題目目錄`
4. **用現在的設定重出一般候選題**（每個音 8 個同音詞、前 12 名；打錯與漏聲調的比例較高），成對題目沿用第 2、3 步的：
   ```
   # 在專案根目錄；兩個來源各 30 萬筆，驗證各 15,000 筆
   G="uv run python scripts/build_rerank_data.py --jobs 4 --k 12 --batch 500 --mix 35,15,25,25 --noise 0.06"
   $G --exclude 2700000-3100000 --skip-lines 30000 --stride 120 --examples 300000 --out-dir user_data/rerank_homo2/wiki
   $G --sentences user_data/corpus/ly/sentences.txt --skip-lines 130000 --stride 1 --examples 300000 --out-dir user_data/rerank_homo2/ly
   $G --skip-lines 2749200 --stop-line 3063000 --stride 8 --examples 15000 --out-dir user_data/rerank_homo2/val_wiki
   $G --sentences user_data/corpus/ly/sentences_val.txt --skip-lines 500 --stride 2 --examples 15000 --out-dir user_data/rerank_homo2/val_ly
   # 在 train/（約 8 分鐘）
   python pair_finetune.py --pairs ../user_data/rerank_pairs_teacher ../user_data/rerank_homo_pairs_teacher --sets ../user_data/rerank_homo2 --init out_homo_a/student.pt --out out_homo2_c --ratio 2 --eval-every 600
   python export_onnx.py --out out_homo2_c
   ```
   另外照第 3 步用 `out_homo_a` 重新挑了 127,047 題成對題目，加進去沒有更好，沒有用

文字來自維基與公報的早期會議，不含評測發言者；論壇文字只用來選版本與評測。

`build_pairs.py --candidates N`（從引擎候選挑「在／再」選錯的，旁邊的字也可能不同）試過，沒有比較好。

## 起點模型（`train/out_pt_s13/`）

`pipeline.py` 之外多做了兩件事，結果比只蒸餾好：

1. **預訓練**：`pretrain_lm.py` 先在維基句子上做字級語言模型（約 7.7 億字、1 個 pass，A5500 約 20 分鐘），
   排除驗證分片 `data-0009` 的來源句子（第 2,749,000–3,063,000 行）
2. **蒸餾**：`train_student.py --init out_pt/student.pt --epochs 5 --out out_pt_s13`，老師評分過的 14 片
   （`data-0000`–`0008`、`0010`–`0014`，共 280 萬筆；`0010`–`0014` 取自維基第 3,100,000 行之後）

驗證用整片 `data-0009`（前 2 萬筆，`teacher_score.py --limit 20000` 評分），不參與訓練：
相鄰幾筆來自同一篇文章的連續句子，從訓練分片隨機抽驗證會高估正確率。

| 模型 | data-0009 首選正確率 |
|---|---|
| 引擎原本的排序 | 49.7% |
| 只蒸餾（6 片、8 epoch） | 81.9% |
| 只預訓練（尚未蒸餾） | 84.9% |
| 預訓練 + 蒸餾 6 片（舊版 out_pt_s6） | 86.8% |
| **預訓練 + 蒸餾 14 片（out_pt_s13）** | **89.1%** |
| 老師 Qwen2.5-7B | 93.6% |

14 片時驗證正確率在第 4–5 epoch 已持平（88.8 → 89.0 → 89.1）。訓練分片正確率 93.4%、驗證 87.9%（各 6000 筆），
落差約 5 個百分點（6 片時約 10），且訓練正確率已低於老師，不再死背。再加資料的效益遞減。

int8 與 fp32 首選一致 99.0%（2000 筆），正確率相同；7.4 MB，單執行緒中位數約 1.7 ms。

### ONNX 介面

同一組候選打包成一條序列（`student.build_packed`）：`<bos> 前文 候選1 候選2 ...`，前文只算一次，
每個候選只看得到前文與自己前面的字。輸入（batch 維 = 1）：

| 名稱 | 形狀 | 內容 |
|---|---|---|
| `ids` | (1, T) int64 | 字 id |
| `pos` | (1, T) int64 | 位置；每個候選從前文長度重新起算 |
| `attn_bias` | (1, T, T) float32 | 0 = 看得到、-inf = 看不到 |
| `pred_idx` | (1, N) int64 | 預測第 n 個候選字的位置 |
| `tgt` | (1, N) int64 | 第 n 個候選字 |
| `assign` | (1, K, N) float32 | 第 n 個候選字屬於第 k 個候選時為 1 |

輸出 `scores` (1, K)：每個候選的字 log 機率總和，取最大者。前文取最後 32 字；字不在 `vocab.json` 時用 `<unk>`（id 2）。

## 帶回開發機

```
data/chinese/wiki_words.tsv
data/chinese/bigram.tsv
train/out_homo2_c/reranker.int8.onnx  （在版控）
train/out_homo2_c/vocab.json          （在版控；預訓練的字表，與 train/out/ 的不同）
```

兩台機器請用同一個 commit：候選由引擎產生，引擎版本不同時學生看到的候選分布會不一樣。

## 資料與授權

- 立法院公報的發言（經 LYAPI 整理，CC BY 4.0）加進 bigram.tsv，散布時註明出處
- 維基百科內容 CC-BY-SA 4.0：bigram.tsv 與訓練資料不進版控；散布時標示來源並以 CC-BY-SA 提供。
  學生權重在說明文件標示資料來源：`train/out_homo2_c/` 的模型以中文維基百科
  （HF `wikimedia/wikipedia` 20231101.zh，CC-BY-SA 4.0）與立法院公報的發言（LYAPI，CC BY 4.0）訓練，散布時須標示這兩個來源
- 老師 Qwen2.5（Apache-2.0）只用來評分，不隨產品散布
- 巴哈姆特論壇資料**不用於訓練**，只用來評測
