# Podcast 參考片拆解管線（DOAC 文法研究）

產出 [`docs/research/editing-grammar/2026-12-05-doac-podcast-editing-analysis.md`](../../../docs/research/editing-grammar/2026-12-05-doac-podcast-editing-analysis.md)
的那套工具；也用來**驗收自己剪的成片**，見範本 §8。

> **全部預設 CPU。** 2026-12-05 用 GPU 跑 CLIP 批次推論時桌機黑屏（見記憶
> `project_pcie_link_instability_2026_05_01`），所以神經網路步驟都改成預設 `--device cpu`。
> 只有 WhisperX 在 CPU 上太慢；要用 GPU 跑時加 `--device cuda`，並先看近 7 天 WHEA 17 計數。

每支都用 `python -I <script> ...` 跑，參數寫在各檔開頭的 docstring。`<A>` 指 `<episode>/analysis`。

| 步驟 | 腳本 | 產出 |
|---|---|---|
| 1 抽特徵（一次解碼） | `extract_features.py <video> <A>` | `thumbs64.npy`（24fps 64×36）、`fps1/*.jpg` |
| 2 切點 | `detect_cuts.py <A>` | `cuts.json` |
| 3 鏡頭與關鍵幀 | `shot_frames.py <video> <A>` | `shots.json`、`shotframes/` |
| 4 逐字稿 | `asr_diarize.py <video> <A> [--device cuda]`（WhisperX large-v3＋對齊；要 `py -3.10`） | `asr_aligned.json` |
| 5 說話者 | `spk_embed.py <A>` → `assign_speakers.py <A> --k 2` | `words.json`、`sentences.json` |
| 6 鏡位分群 | `cluster_shots.py <A> <sheet_dir>` → 人工看群寫 `cluster_map.json` → `classify_auto.py <A> cluster_map.json` | `clusters.json`、`auto_labels.json` |
| 7 非標準鏡頭人工判讀 | `prep_review.py <video> <A> <out> <ids.json>` → 視覺子代理依 [`review_brief.md`](review_brief.md) 逐批描述 | `out_batch*.yaml` |
| 8 小型疊加第二遍 | `overlay_scan.py <A> <out.json>` → `pass2_sheet.py <A> <cands.json> <out_prefix>` 拼圖人工看 | 候選秒數、`overlays.yaml`（`{shot, t0, t1 秒, type, text, description_zh}`） |
| 9 推近、拉遠 | `zoom_scale.py <A> <labels.json> <out.json>` | 每鏡縮放比 |
| 10 合併 | `build_transcript.py <episode> <review_dir> <overlays.yaml> <out>` | `shots_annotated.json/.csv`、`annotated_transcript.md` |
| 11 統計 | `stats_timing.py <episode> <out.json>`、`stats_edit.py <shots_annotated.json> <words.json> <out.json>` | 範本 §8 的指標 |
| 交叉驗證（無說話者分離） | `xval_stats.py <ep...>`、`xval_cluster.py <ep> <sheet.jpg>` | 節奏統計、分群總覽圖 |
| 工具 | `contact.py` | 拼接檢視圖 |

**`fps1/` 的時間：** 第 k 張（`%05d.jpg` 的 k+1）畫面約在 k+0.5 秒（ffmpeg fps 濾鏡，在切點處量過）。
`classify_auto.py`、`overlay_scan.py` 只取鏡頭內離邊界 ≥0.25 秒的幀；沒處理這點會把下一個鏡頭的畫面算進來。

`build_transcript.py` 與 `stats_timing.py` 裡有 DOAC 這集的區段邊界：冷開場 <106s、主持人呼籲 106–131s；
廣告段讀章節名 “Ads”。換別集時要改。
