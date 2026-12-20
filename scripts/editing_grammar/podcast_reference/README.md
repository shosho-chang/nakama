# Podcast 參考片拆解管線（DOAC 文法研究）

產出 [`docs/research/editing-grammar/2026-12-05-doac-podcast-editing-analysis.md`](../../../docs/research/editing-grammar/2026-12-05-doac-podcast-editing-analysis.md)
的那套工具；也用來**驗收自己剪的成片**，見範本 §8。

> **全部只用 CPU，不要開 GPU。** 2026-12-05 用 GPU 跑 CLIP 批次推論時桌機黑屏（見記憶
> `project_pcie_link_instability_2026_05_01`），所以神經網路步驟都預設 `--device cpu`，子代理 brief
> 也都寫明不准用 GPU（不准 torch/CUDA、不准 `ffmpeg -hwaccel`）。跑之前 `export CUDA_VISIBLE_DEVICES=-1`。
> WhisperX large-v3 在 CPU 上一集要好幾小時，所以主樣本之後的集數改用 `asr_from_captions.py`（下表 4'）。

每支都用 `python -I <script> ...` 跑，參數寫在各檔開頭的 docstring。`<A>` 指 `<episode>/analysis`。
`-I` 會忽略 `PYTHONIOENCODING`，要印中文就在程式裡 `sys.stdout.reconfigure(encoding="utf-8")`。

## 主樣本（逐鏡精審）

| 步驟 | 腳本 | 產出 |
|---|---|---|
| 1 抽特徵（一次解碼） | `extract_features.py <video> <A>` | `thumbs64.npy`（24fps 64×36）、`fps1/*.jpg` |
| 2 切點 | `detect_cuts.py <A>` | `cuts.json` |
| 3 鏡頭與關鍵幀 | `shot_frames.py <video> <A>` | `shots.json`、`shotframes/` |
| 4 逐字稿 | `asr_diarize.py <video> <A>`（WhisperX large-v3＋對齊；要 `py -3.10`） | `asr_aligned.json` |
| 5 說話者 | `spk_embed.py <A>` → `assign_speakers.py <A> --k 2` | `words.json`、`sentences.json` |
| 6 鏡位分群 | `cluster_shots.py <A> <sheet_dir>` → 人工看群寫 `cluster_map.json` → `classify_auto.py <A> cluster_map.json` | `clusters.json`、`auto_labels.json` |
| 7 非標準鏡頭人工判讀 | `prep_review.py <video> <A> <out> <ids.json>` → 視覺子代理依 [`review_brief.md`](review_brief.md) 逐批描述 | `out_batch*.yaml` |
| 8 小型疊加第二遍 | `overlay_scan.py <A> <out.json>` → `pass2_sheet.py <A> <cands.json> <out_prefix>` 拼圖人工看 | 候選秒數、`overlays.yaml`（`{shot, t0, t1 秒, type, text, description_zh}`） |
| 9 推近、拉遠 | `zoom_scale.py <A> <labels.json> <out.json>` | 每鏡縮放比 |
| 10 合併 | `build_transcript.py <episode> <review_dir> <overlays.yaml 或 -> <out>` | `shots_annotated.json/.csv`、`annotated_transcript.md` |
| 11 統計 | `stats_timing.py <episode> <out.json>`、`stats_edit.py <shots_annotated.json> <words.json> <out.json>` | 範本 §8 的指標 |
| 12 逐格動畫 | `micro_scan.py <video> <shots.json> <out_dir>` → `micro_prep.py <A> <micro_dir> <out_dir>` → 視覺子代理依 [`micro_brief.md`](micro_brief.md) → `micro_summary.py <A> <review_dir> <out.json>` | 每個圖卡進場／退場幾格、緩動、動態模糊、比口白早多少 |
| 13 音樂與音效 | `audio_scan.py <video> <A>`（另一個環境，見下）→ `audio_summary.py <episode>` | 音樂床、壓低幾 dB、音效位置 |
| 工具 | `contact.py` | 拼接檢視圖 |

## 之後的集數（初篩＋抽樣精審）

主樣本的逐格動畫全審（330 個事件）就用了約 130 萬子代理 token；之後每集改成「先初篩、再抽樣」：

| 步驟 | 腳本 | 說明 |
|---|---|---|
| 1–3 | 同上 | |
| 4' 逐字稿 | `asr_from_captions.py <video> <video.en.json3> <A>`（`py -3.10`，CPU） | YouTube 自動字幕的字＋wav2vec2 重新對齊每個字。主樣本驗證：97% 的字跟 WhisperX 一致，起點差中位數 0.003 秒 |
| 5 說話者 | 同上，然後寫 `A/speakers.json`，如 `{"0": "MICHAEL", "1": "STEVEN"}` | `assign_speakers.py` 依講話時間排序，0 通常是來賓；先確認主持人呼籲那句是 1 |
| 6' 機位 | 挑每台機 2–4 個乾淨鏡頭寫 `refs.json` → `camera_orb.py <A> refs.json <A>/camera_orb.json` → `cluster_cam.json`（ORB 認不出的近景用分群補）→ `triage_sheets.py <A> cluster_cam.json` | `cams.json`、`triage/sheet_XX.jpg` |
| 7' 版面初篩 | 視覺子代理依 [`triage_brief.md`](triage_brief.md) 看全部拼圖 → `triage_to_review.py <A> triage.yaml <A>/review` | 只列「不是純棚內」的鏡頭和機位修正；一集約 25–35 萬 token |
| 區段 | `find_segments.py <episode>`（從主持人呼籲那句找），或依初篩的鏡頭編號手寫 | `A/segments.json` `{cold_open_end, host_ask_end}` |
| 10–11 | 同上（`build_transcript.py <episode> <A>/review - <A>`） | `build_transcript.py`、`stats_timing.py` 讀 `segments.json`；沒有這檔就用主樣本的邊界 |
| 12' 逐格動畫 | `micro_scan.py`（吃初篩轉出的 `shots_micro.json`）→ `micro_prep.py ... --sample 3` → 一個子代理看完 | 每種圖卡最多抽 3 鏡 |
| 14 跨集比對 | `xep_compare.py <out.json> <名字>=<有 stats_timing.json、stats_edit.json 的資料夾> ...` | 每個指標列各集數值和離散度，用來判斷是頻道常數還是單集特例 |
| 交叉驗證（無說話者分離） | `xval_stats.py <ep...>`、`xval_cluster.py <ep> <sheet.jpg>` | 只看節奏的淺層比對 |

## 已知的準確度限制

- **切點：** 主樣本前 10 分鐘 147 個硬切，142 個落在正確的那一格。漸變或模糊轉場偵測到的起點約晚 6 格；
  鏡頭連續推軌、滑動時會多切出假切點（Cembalest 那集抽查找到 8 處）。
- **機位：** ORB 背景比對在主樣本 774 個有標的鏡頭裡錯 3 個。參考幀**不能跨集沿用**，即使同一個棚
  （用 Cembalest 的參考去認 Montgomery，1095 鏡只認得 26 鏡），每集要從分群重挑。背景虛化的近景特徵點
  太少，靠分群補。
- **`fps1/` 的時間：** 第 k 張（`%05d.jpg` 的 k+1）畫面約在 k+0.5 秒（ffmpeg fps 濾鏡，在切點處量過）。
  `classify_auto.py`、`overlay_scan.py` 只取鏡頭內離邊界 ≥0.25 秒的幀；沒處理這點會把下一個鏡頭的畫面算進來。
- **逐格掃描：** `micro_scan.py` v2 從格子中間 seek，並用 passthrough 計時，時間直接取切點那一格。v1 多
  算 1 格，又靠重新對齊掩蓋，遇到模糊轉場會偏 2–3 格。
- **音效：** 人聲會漏進 Demucs 的非人聲軌，約 −46 dB，所以「明顯的音效」門檻設 −38 dB。

## 音訊環境（`audio_scan.py` 專用）

跟其他腳本分開，用 Python 3.10 venv：

```
torch==2.0.1+cpu torchaudio==2.0.2+cpu（--index-url https://download.pytorch.org/whl/cpu）
demucs==4.0.1 panns_inference torchlibrosa librosa soundfile numpy==1.26.4 "opencv-python-headless<4.11"
```

第一次跑會下載模型權重：htdemucs（Meta），以及 PANNs `Cnn14_DecisionLevelMax.pth`（約 327 MB，Zenodo
record 3987831）和 `class_labels_indices.csv`，放在 `~/panns_data/`。一集在 CPU 上約一小時。
