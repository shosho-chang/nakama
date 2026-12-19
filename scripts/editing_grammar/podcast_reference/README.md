# Podcast 參考片拆解管線（DOAC 文法研究）

產出 [`docs/research/editing-grammar/2026-12-05-doac-podcast-editing-analysis.md`](../../../docs/research/editing-grammar/2026-12-05-doac-podcast-editing-analysis.md)
的那套工具；也用來**驗收自己剪的成片**，見範本 §8。

> **全部只用 CPU，不要開 GPU。** 2026-12-05 用 GPU 跑 CLIP 批次推論時桌機黑屏（見記憶
> `project_pcie_link_instability_2026_05_01`），所以神經網路步驟都預設 `--device cpu`，子代理 brief
> 也都寫明不准用 GPU（不准 torch/CUDA、不准 `ffmpeg -hwaccel`）。跑之前 `export CUDA_VISIBLE_DEVICES=-1`。
> WhisperX large-v3 在 CPU 上一集要好幾小時，所以主樣本之後的集數改用 `asr_from_captions.py`（下表 4'）。

每支都用 `<直譯器> -I <script> ...` 跑，參數寫在各檔開頭的 docstring。`<A>` 指 `<episode>/analysis`。
`-I` 會忽略 `PYTHONIOENCODING`，要印中文就在程式裡 `sys.stdout.reconfigure(encoding="utf-8")`。

**直譯器有三個，不能混用**（下面各表寫的 `python` 指第一個）：

| 用途 | 直譯器 | 備註 |
|---|---|---|
| 一般腳本（切點、拼圖、統計、檢查） | `E:/nakama/.venv-v2/Scripts/python.exe`（Python 3.12，有 OpenCV、numpy、scikit-learn、PyYAML） | 系統 PATH 上的 `python`（3.14）不能用：它的 OpenCV 和 numpy 裝在使用者的 site-packages，`-I` 會把那裡關掉，一跑就是 `No module named 'cv2'` |
| 逐字稿與聲紋（`asr_diarize.py`、`asr_from_captions.py`、`spk_embed.py`） | `py -3.10` | WhisperX、wav2vec2、pyannote，是模型推論，只用 CPU |
| 聲音（`audio_scan.py`） | `E:/venvs/editing-audio310/Scripts/python.exe`（Python 3.10） | 見最後的「音訊環境」 |

**開跑前先跑 `preflight.py <video> <episode> [--json]`**：`CUDA_VISIBLE_DEVICES` 不是 `-1` 就擋（exit 2）、
`<episode>` 落在任何 git 工作樹裡就擋（exit 3；repo 是公開的，逐字稿和畫面不可以進 repo）、影片讀不到就擋
（exit 4）、Windows 上 `<episode>` 路徑含中文或其他非 ASCII 字元也擋（exit 5）：OpenCV 讀寫不了這種路徑的
圖檔，`imwrite` 不報錯、只是沒寫出檔案，關鍵幀和拼圖會整批沒有產出。影片檔本身的路徑可以有中文（ffmpeg、
ffprobe、`cv2.VideoCapture` 都讀得到）。同時有好幾個問題時回傳最小的那個代碼。通過時印出幀率（分數與小數）、
尺寸、橫直式、長度、總格數，幀率不固定或有旋轉 metadata 會警告。它不寫任何檔案。

## 支援的影片格式

幀率和尺寸都從影片本身讀（ffprobe），不再假設「每秒 24 格、橫式 16:9」。實測過三種：

| 格式 | 樣本 | 縮圖 `thumbs64.npy` | 關鍵幀、逐格掃描 |
|---|---|---|---|
| 訪談節目，24 fps、1920×1080 | DOAC（四集都是這個格式，回歸驗的是主樣本） | (N, 36, 64, 3) | 480×270 |
| 說書片，24000/1001 fps（23.976）、3840×2160 | 專注力協定 | (N, 36, 64, 3) | 480×270 |
| 直式短片，30 fps、1080×1920 | 鐘穎 Ep02 | (N, 64, 36, 3) | 270×480 |

24 fps、16:9 的輸出跟一般化之前逐值相同：主樣本用新舊兩版各跑一次，`thumbs64.npy`、`cuts.json`、`shots.json`、
`shotframes/` 全部一樣，逐格掃描抽 10 鏡也一樣。23.976 fps 如果照 24.0 算，18 分鐘的片到片尾會偏 1.1 秒。

- **`<A>/video_meta.json`**：`extract_features.py` 寫出，內容是 `fps_num`、`fps_den`、`fps`、`width`、`height`
  （解碼後的尺寸，有 90／270 度旋轉 metadata 時已對調）、`orientation`（`landscape`／`portrait`／`square`）、
  `portrait`、`duration`、`nb_frames`、`vfr`（`r_frame_rate` 和 `avg_frame_rate` 不一致）、`rotation`，以及
  縮圖和 `fps1` 的實際尺寸。讀寫都走同目錄的 `videometa.py`。
- **幀率取用順序：** 拿得到影片的腳本（`shot_frames.py`、`prep_review.py`、`micro_scan.py`、`contact.py --video`）
  直接問影片；只拿到 `<A>` 的 `detect_cuts.py` 讀 `video_meta.json`，沒有才用 `--fps`，再沒有才當 24.0 並印警告。
  `micro_summary.py` 讀 `video_meta.json`，沒有就用 `cuts.json` 裡的 fps，再沒有用 `--fps`，最後才是 24.0 加警告。
  時間一律是「格號 × `fps_den` ÷ `fps_num`」。
- **尺寸：** 都以長邊為準、另一邊照長寬比算。縮圖長邊 64、`fps1` 長邊 384、關鍵幀和逐格掃描長邊 480、
  精審用大圖長邊 960。`micro_scan.py` 裡以像素計的門檻（例如人物邊緣外擴 9 px）都是相對長邊 480。
- **以時間定義的常數：** 切點偵測的視窗（鄰近基準 1 秒、去抖 5/24 秒、漸變跨距 0.5 秒）、關鍵幀離鏡頭邊界
  1/8 秒、逐格掃描的前後墊片 0.5 秒與事件內可容許的安靜 2/24 秒，程式裡都寫成秒，再依影片幀率換成格數；
  24 fps 時剛好是原本寫死的格數。`micro_scan.py` 的 `--gap N` 和輸出的 `n_frames` 仍然是「這支影片的格數」，
  跨幀率比較時要先換成秒。`micro_summary.py` 的每一列在格數統計 `frames_p25_p50_p75` 旁邊另附
  `seconds_p25_p50_p75`（格數 ÷ fps，三位小數），輸出最後寫明用的 `fps` 和 `fps_source`；原有的鍵和數值不變。
- **`-I` 的 import：** 隔離模式下 `sys.path` 不含腳本所在目錄，同目錄的模組 import 不到。要用 `videometa.py`
  或 `episode_files.py` 的腳本開頭都自己加 `sys.path.insert(0, str(Path(__file__).resolve().parent))`，
  新腳本照做。

## 每集要自己寫的檔案

合併與統計不再拿主樣本（DOAC Nate Soares）的數值當預設：缺檔就停下來、印出需要的格式和產生方法，不會默默
算出一份套了別集邊界或別集人名的結果。讀檔邏輯在 `episode_files.py`。

| 檔案 | 內容 | 誰讀 | 沒有這個檔 |
|---|---|---|---|
| `<A>/segments.json` | `{"cold_open_end": 秒, "host_ask_end": 秒}`：開場預告片段結束、主持人呼籲結束的秒數 | `build_transcript.py`、`stats_timing.py`、`align_baseline.py`、`audio_summary.py` | 停下來（exit 1）。DOAC 類型的集數用 `find_segments.py <episode>` 產生，其他影片照鏡頭表手寫 |
| `<A>/speakers.json` | `{"0": "來賓名", "1": "主持人名"}`，鍵是 `words.json` 的說話者編號 | `build_transcript.py`、`stats_edit.py`（讀 `words.json` 旁邊那一份） | 停下來（exit 1） |
| `<A>/speaker_names.json`（選用） | `{"0": "標籤", "1": "標籤"}`，審閱單上想用跟 `speakers.json` 不同的標籤時才放 | `prep_review.py` | 改讀 `speakers.json`；兩個都沒有就標成 `SPK0`、`SPK1`…。名單沒列到的編號也是 `SPK<編號>` |

**重現主樣本（Nate Soares）的結果。** 主樣本的 `<A>` 沒有這三個檔，數值原本寫死在程式裡，現在要明講：

- `stats_timing.py <episode> <out.json> --doac-nate-segments`、`audio_summary.py <episode> --doac-nate-segments`、
  `align_baseline.py <episode> <out.json> --doac-nate-segments`：區段邊界用 106.0／131.0 秒。
- `stats_edit.py <shots_annotated.json> <words.json> <out.json> --doac-nate-speakers`：說話者名用 `NATE`／`STEVEN`。
- `build_transcript.py <episode> <review_dir> <overlays.yaml 或 -> <out> --doac-nate-segments --doac-nate-speakers`。
- 審閱單：在 `<A>/speaker_names.json` 放 `{"0": "NATE(guest)", "1": "STEVEN(host)"}` 再跑 `prep_review.py`，
  逐字稿的說話者標籤就跟原本的審閱單一樣。

旗標放在參數的哪個位置都可以。檔案存在時以檔案為準，旗標會被忽略並印一行提示。其他集數不要用這兩個旗標。
加旗標後主樣本的 `stats_timing.json`、`stats_edit.json`、`shots_annotated.json` 跟改動前相同（2026-12-06 比對過）。

## 主樣本（逐鏡精審）

| 步驟 | 腳本 | 產出 |
|---|---|---|
| 0 開跑前檢查 | `preflight.py <video> <episode>` | 只印結果，不寫檔 |
| 1 抽特徵（一次解碼） | `extract_features.py <video> <A>` | `video_meta.json`、`thumbs64.npy`（影片原生幀率每格一張，長邊 64）、`fps1/*.jpg`（每秒一張，長邊 384） |
| 2 切點 | `detect_cuts.py <A> [--fps N]`（有 `video_meta.json` 就不必給 `--fps`） | `cuts.json` |
| 3 鏡頭與關鍵幀 | `shot_frames.py <video> <A>` | `shots.json`、`shotframes/` |
| 4 逐字稿 | `asr_diarize.py <video> <A>`（WhisperX large-v3＋對齊；要 `py -3.10`） | `asr_aligned.json` |
| 5 說話者 | `py -3.10 -I spk_embed.py <video> <A>`（寫 `spk_emb.npy`、`spk_emb_times.npy`）→ `assign_speakers.py <A> --k 2`（`--k` 至少 2；只有一位講者改用 `single_speaker.py <A>`，見「單一講者的片」） | `words.json`、`sentences.json` |
| 6 鏡位分群 | `cluster_shots.py <A> <sheet_dir>` → 人工看群寫 `cluster_map.json` → `classify_auto.py <A> cluster_map.json` | `clusters.json`、`auto_labels.json` |
| 7 非標準鏡頭人工判讀 | `prep_review.py <video> <A> <out> <ids.json>`（說話者標籤讀 `<A>/speakers.json`，見上）→ 視覺子代理依 [`review_brief.md`](review_brief.md) 逐批描述（三格看不出圖卡何時進場、怎麼動時，`sync`、`motion` 填 `unknown`，不要猜） | `out_batch*.yaml` |
| 8 小型疊加第二遍 | `overlay_scan.py <A> <out.json>` → `pass2_sheet.py <A> <cands.json> <out_prefix>` 拼圖人工看 | 候選秒數、`overlays.yaml`（`{shot, t0, t1 秒, type, text, description_zh}`） |
| 9 推近、拉遠 | `zoom_scale.py <A> <labels.json> <out.json>` | 每鏡縮放比 |
| 10 合併 | `build_transcript.py <episode> <review_dir> <overlays.yaml 或 -> <out>`（要 `segments.json`、`speakers.json`；主樣本加 `--doac-nate-segments --doac-nate-speakers`） | `shots_annotated.json/.csv`、`annotated_transcript.md` |
| 11 統計 | `stats_timing.py <episode> <out.json>`（要 `segments.json`；主樣本加 `--doac-nate-segments`）、`stats_edit.py <shots_annotated.json> <words.json> <out.json>`（要 `speakers.json`；主樣本加 `--doac-nate-speakers`） | 範本 §8 的指標 |
| 11b 對齊的隨機基準 | `align_baseline.py <episode> <out.json> [--iters 1000] [--seed 20261206] [--subset <名字>=<json 檔>]...`（輸入同 `stats_timing.py`；主樣本加 `--doac-nate-segments`） | 「換人處附近有切點」「切在停頓」「切在句界」各自的實際值、隨機基準、是否 `deliberate`（見「對齊的隨機基準」） |
| 12 逐格動畫 | `micro_scan.py <video> <shots.json> <out_dir>`（一個鏡頭都沒選到會在 stderr 說明原因並以 exit 1 結束，不寫檔）→ `micro_prep.py <A> <micro_dir> <out_dir> [--with-context]`（預設不把逐鏡審閱寫的 `description_zh`、`on_screen_text` 傳給逐格審閱者，免得第二次看只是附和第一次；`--with-context` 才加回 `shot_description_zh`、`shot_on_screen_text`）→ 視覺子代理依 [`micro_brief.md`](micro_brief.md) → `micro_summary.py <A> <review_dir> <out.json>` | 每個圖卡進場／退場幾格與幾秒、緩動、動態模糊、比口白早多少 |
| 13 音樂與音效 | `audio_scan.py <video> <A>`（另一個環境，見下）→ `audio_summary.py <episode>`（要 `segments.json`；主樣本加 `--doac-nate-segments`） | 音樂床、壓低幾 dB、音效位置 |
| 工具 | `contact.py <out.jpg> <欄數> <小圖寬> ... [--split N]`，三種來源：圖檔清單、`--fps1 <fps1_dir> <t0> <t1> <step>`、`--video <video> <t0> <t1> <step>` | 拼接檢視圖。`--video` 直接從影片依格號取格，每張標真實時間（秒，兩位小數）和格號，給「每秒 1 → 5 → 10 格」逐步加密檢視用。`--split N`（三種來源都可用，放在參數的哪裡都行）：超過 N 格就分成多張，每張最多 N 格，檔名是 `<主檔名>_001.jpg`、`_002.jpg`…，這時 `<out.jpg>` 本身不寫；不超過 N 格或不給 `--split` 就是原本的一張 |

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
| 10–11b | 同上（`build_transcript.py <episode> <A>/review - <A>`；`align_baseline.py` 每集各跑一次） | `build_transcript.py`、`stats_timing.py`、`align_baseline.py`、`audio_summary.py` 讀 `segments.json`，`build_transcript.py`、`stats_edit.py` 讀 `speakers.json`；缺檔就停下來，不會套用主樣本的值（見「每集要自己寫的檔案」） |
| 12' 逐格動畫 | `micro_scan.py`（吃初篩轉出的 `shots_micro.json`）→ `micro_prep.py ... --sample 3` → 一個子代理看完 | 每種圖卡最多抽 3 鏡 |
| 14 跨集比對 | `xep_compare.py <out.json> <名字>=<有 stats_timing.json、stats_edit.json 的資料夾> ... --fps <這幾支片裡最低的幀率> [--tol-ratio 1.3] [--tol-share 0.10] [--tol-frames 3] [--tol-db 3.0] [--min-events 20] [--min-events-share 30]` | 每個指標列各集數值和 `evidence` 欄（種類、等級、夠格的集數、各集事件數，見下）。不給 `--fps` 時偏移類指標不評等 |
| 交叉驗證（無說話者分離） | `xval_stats.py <ep...>`、`xval_cluster.py <ep> <sheet.jpg>` | 只看節奏的淺層比對 |

### 跨集比對的證據等級

判法（一個數字的三種狀態、各種類的容許差、夠格的片、貼線、`without`、寫成界線）寫在
`.claude/skills/editing-grammar/references/evidence.md` 的一、二節；這裡只記 `xep_compare.py` 的命令列和輸出
欄位。容許差的預設值是 `xep_compare.py` 開頭的常數（`TOL_RATIO`、`TOL_SHARE`、`TOL_FRAMES`、`TOL_DB`、
`MIN_EVENTS`、`MIN_EVENTS_SHARE`），要改就跟 evidence.md 那張表一起改。

| 旗標 | 預設 | 意思 |
|---|---|---|
| `--fps N` | 無 | 這幾支片裡最低的幀率，用來把 `--tol-frames` 換成秒。不給時偏移類指標的 `tier` 是 `null`、`spread_basis` 是 `abs_frames_needs_fps`，並在 stderr 印一行提醒 |
| `--tol-ratio` | 1.3 | 時間長度、每分鐘次數：最大 ÷ 最小的上限 |
| `--tol-share` | 0.10 | 比例：最大 − 最小的上限 |
| `--tol-frames` | 3 | 偏移：最大 − 最小的上限，單位是格 |
| `--tol-db` | 3.0 | 音量：最大 − 最小的上限 |
| `--min-events` | 20 | 一集的統計值背後至少幾個事件才算夠格 |
| `--min-events-share` | 30 | 同上，比例類用這個 |

`--const-spread`（舊的相對離散度門檻）已經拿掉，給了會印一句說明並結束，說明裡列出上面的旗標。舊輸出的
`spread_rel` 欄、拿各集四分位距比的判法也一起拿掉了。打錯的旗標同樣會停下來。

`<out.json>` 最上層有一個 `_meta`，其餘每個指標一筆 `{values, min_max, evidence}`。列是各集指標鍵的聯集，照
第一次出現的順序；某一集沒有的鍵，那一格是 `null`。

- `_meta`：`tolerance_version`（`2026-12-06`）、這次用的 `tol_ratio`、`tol_share`、`tol_frames`、`tol_db`、
  `min_events`、`min_events_share`、`fps`，另有 `borderline_band`（`[0.8, 1.2]`）和 `episodes`（命令列上的名字）。
- `values`：`{名字: 數值、0 或 null}`。`0` 是量了、沒有；`null` 是沒量（那一塊統計不在 JSON 裡）。例：統計檔
  有 `graphic_events_main`、但這一集沒出現過某種版面，`events_per_main_min_<版面>` 是 `0.0`；沒做逐格比對的
  集數，`graphic_minus_trigger_p50` 是 `null`。
- `min_max`：有數值那幾集的最小、最大，不論夠不夠格；有數值的不到兩集就沒有這一欄。
- `evidence`：

| 欄位 | 意思 |
|---|---|
| `kind` | 指標的種類：`duration`、`rate`、`share`、`offset`、`level`、`count`。登記在 `xep_compare.py` 的 `REGISTRY`，不從數值猜；沒登記的是 `null` |
| `tier` | `constant`、`bound`、`varies`、`pair`、`single`、`insufficient` 或 `null`，見下表 |
| `n` | 夠格的集數（沒登記種類的指標：有數值的集數） |
| `n_events` | `{名字: 事件數}`，那一集這個統計值背後有幾個事件。時間佔比是字串 `time_share`，不受最低事件數限制；統計檔裡查不到事件數的是 `null` |
| `min_events_checked` | `false` 表示至少有一集查不到事件數：那一集沒辦法驗最低事件數，照樣算進 `n`。目前只有 `cold_open_s`（一集一個長度，不是對事件做的統計） |
| `excluded_low_events` | 有數值、但事件數不到下限而沒算進 `n` 的集 |
| `not_measured` | 值是 `null` 的集 |
| `spread_basis` | `ratio`、`abs_share`、`abs_frames`、`abs_db`、`exact`；不評等時是原因：`kind_not_registered`、`abs_frames_needs_fps` |
| `spread` | 夠格那幾集的差距，單位跟著 `spread_basis`：`ratio` 是最大 ÷ 最小，其餘是最大 − 最小（偏移是秒）。夠格的不到兩集、或 `ratio` 類裡有 0 時是 `null` |
| `tolerance` | 這次用的容許差，單位同上（偏移是 `tol_frames ÷ fps` 秒） |
| `borderline` | 差距落在容許差的 0.8–1.2 倍（含兩端）。`ratio` 類拿「最大 ÷ 最小 − 1」跟「容許差 − 1」比 |
| `without` | 夠格四集以上且 `varies` 時：單獨拿掉哪一集，其餘就落在容許差內而且不貼線。可能不只一集，每一集各自成立 |
| `extreme_share` | 比例類，夠格的各集都 ≥ 0.90 或都 ≤ 0.10 |
| `bound` | `tier` 是 `bound` 時才有：`{"max": 最大值}` 或 `{"min": 最小值}` |

| tier | 條件 |
|---|---|
| `null` | 沒有任何一集有數值；種類沒登記；或偏移類沒給 `--fps` |
| `insufficient` | 有數值，但沒有一集夠格 |
| `single` | 夠格 1 集 |
| `pair` | 夠格 2 集 |
| `constant` | 夠格 3 集以上，差距在容許差內而且不貼線 |
| `bound` | 比例類本來會是 `constant`，但中位數低於 0.10 或高於 0.90。十個百分點的容許差在 0 或 1 附近沒有意義（0.4% 與 3.4% 也算「差不到十個百分點」），所以不說一致，只說「各集都 ≤ 最大值」或「都 ≥ 最小值」 |
| `varies` | 夠格 3 集以上的其他情況（超出容許差，或貼線） |

夠格：有數值，而且事件數達到下限、或是時間佔比、或查不到事件數。每分鐘次數與次數類的 `0` 不看事件數就算
夠格（「量了、沒有」本來就沒有事件）。`ratio` 類有的集是 0、有的不是，判 `varies`；全部是 0 判 `constant`。

螢幕上每個指標印一行：各集數值、`kind`、`tier`、`n`，後面是註記（`borderline`、`without …`、`extreme_share`、
`low events: …`、`not measured: …`、`events not checked`）。

**鍵名改過（2026-12-06）**，新的鍵名看得出分母或窗寬。對照寫在 `xep_compare.py` 的 `ALIASES`（舊 → 新），讀舊的
`xep_compare.json` 時照這張表對：

| 舊鍵 | 新鍵 |
|---|---|
| `spk_change_share_with_cut` | `spk_change_share_with_cut_m3_p6s`（窗是新講者第一個字的前 3 秒到後 6 秒） |
| `reaction_shots_per_min` | `reaction_shots_per_main_min` |
| `host_reaction_while_guest_per_min` | `host_reaction_while_guest_per_main_min` |
| `graphic_events_per_min` | `graphic_events_per_main_min` |
| `events_per_min_<版面>` | `events_per_main_min_<版面>`（`SPLIT_GRAPHIC`、`STUDIO_OVERLAY`、`FULL_BROLL`、`FULL_GRAPHIC`、`STUDIO_CAPTION` 五個） |

統計多了新指標時，先在 `REGISTRY` 登記它的種類和事件數從哪裡讀，否則那一列不評等（`kind_not_registered`）。
`tier` 只代表「這幾集」，同一個頻道的四集說不了別的頻道。

### 對齊的隨機基準（`align_baseline.py`）

「落在停頓」「切在句界」「換人處附近有切點」這類說法要跟隨機基準比，規則在 evidence.md 第三節；這支腳本只
負責把基準算出來、寫進 JSON。

`align_baseline.py <episode> <out.json> [--iters 1000] [--seed 20261206] [--subset <名字>=<json 檔>]... [--doac-nate-segments]`

- 輸入跟 `stats_timing.py` 相同（`<episode>/meta.json`、`<A>/{shots,words,sentences,segments}.json`）。正片、發言
  輪次、換人的定義直接呼叫 `stats_timing.py` 的函式，沒有另寫一份；四集的實際值跟各自 `stats_timing.json` 裡
  同一個數字相同（`share_with_cut`、`share_in_pause>=0.15s`、`share_near_sentence_boundary`）。
- 基準：正片的切點整串平移同一個隨機量（0 到正片長度之間均勻抽），超出段尾的繞回段首，講話不動。做 `--iters`
  次，亂數是 `numpy.random.default_rng(--seed)`，同一個種子寫出同一份輸出。
- 廣告章節不屬於正片，所以平移是在「拿掉廣告的正片時間軸」上做的（輸出的 `main_intervals`、`span_s`），
  平移後的切點不會落進廣告。如果把廣告留在時間軸上，DOAC 四集「前 3 秒到後 6 秒」那個窗的基準會低
  0.023–0.037，因為落進廣告的切點對不到任何換人處。
- `--subset <名字>=<json 檔>`：檔案內容是一串切點秒數（例如切進反應鏡頭的那些刀），可以給好幾個。那一類自己
  平移、自己抽亂數，只算 `cut_in_pause` 和 `cut_near_sentence_boundary`；不在正片裡的秒數不算（`n_given` 是給的
  個數，`n_cuts` 是算進去的個數）。

輸出最上層：`episode`、`segment`（`[正片起點, 最後一個鏡頭的結束]`）、`main_intervals`、`span_s`、`method`
（`circular_shift`）、`iters`、`seed`、`n_cuts`，以及下表各組。每個統計量有八個欄位：`actual`、
`baseline_mean`、`baseline_p2_5`、`baseline_p97_5`、`n_events`、`outside_interval`（實際值落在基準的
2.5–97.5 百分位之外）、`diff_from_mean`（實際值減基準平均）、`deliberate`（在區間外，而且跟基準平均差 0.10
以上）。每一組另有 `deliberate_all`：組內每個窗（或門檻）都是 `deliberate` 才是 `true`。

| 組 | 鍵 | 量什麼 | `n_events` |
|---|---|---|---|
| `speaker_change` | `within_-3.0_6.0`、`within_-1.0_1.0`、`within_-0.5_0.5`（開區間），`within_-0.5_0.0`（閉區間）；另有 `n_changes` | 換人處（新講者第一個字）起算，這個窗裡至少有一個切點的比例 | 換人次數 |
| `cut_in_pause` | `ge_0.15s`、`ge_0.30s` | 切點不在字裡面、而且前後兩個字相隔至少這麼久的比例。0.15 秒是 `stats_timing.py` 用的門檻 | 切點數 |
| `cut_near_sentence_boundary` | `end_0.35s_start_0.25s`、`end_0.175s_start_0.125s` | 切點在句尾前後 a 秒、或句首前後 b 秒之內的比例。第一個是 `stats_timing.py` 的窗，第二個是它的一半 | 切點數 |
| `subsets.<名字>` | 跟 `cut_in_pause`、`cut_near_sentence_boundary` 相同 | 只算那一類切點 | 那一類的切點數 |

只有一位講者、或正片裡沒有換人時，`speaker_change` 是 `{"skipped": 原因}`，另外兩組照算。正片沒有切點時三組
都是 `{"skipped": ...}`。

## 單一講者的片（解說片）

一位主講者（或只有旁白）、靠圖卡和素材推進的片，沒有「誰在講」和「哪一台機」可以分。流程在
`.claude/skills/editing-grammar/references/explainer.md`；這裡記的是工具這一側逐項讀原始碼確認過的事。
實跑的範圍（2026-12-06）：Jeff Su 一支 24 fps、920 秒的片跑到出拼圖（181 鏡、10 張）；`single_speaker.py`、
`stats_timing.py` 是拿主樣本的 `asr_aligned.json` 當成單一講者跑的。這類片還沒有一支從頭到尾跑完。

**照跑的：** 步驟 0–3（`preflight.py`、`extract_features.py`、`detect_cuts.py`、`shot_frames.py`）、4' 的
`asr_from_captions.py`，然後是下面的 `single_speaker.py`、`shot_sheets.py`、`stats_timing.py`、`align_baseline.py`、`micro_scan.py`、
`audio_scan.py` → `audio_summary.py`、`contact.py`。

**不跑的：**

| 腳本 | 原因 |
|---|---|
| `spk_embed.py`、`assign_speakers.py` | 分兩位講者用的。`assign_speakers.py --k 1` 會停下來並指向 `single_speaker.py` |
| `cluster_shots.py`、`classify_auto.py`、`camera_orb.py`、`triage_sheets.py`、`zoom_scale.py`、`overlay_scan.py` | 認棚內固定機位、在乾淨的棚內鏡頭裡找疊加用的。`triage_sheets.py` 沒有 `camera_orb.json`、`clusters.json` 開不了檔，`overlay_scan.py` 要 `auto_labels.json` |
| `find_segments.py` | 要一個標題叫 Intro 的章節，加上主持人呼籲訂閱的那句話。沒有 Intro 章節、或找不到那句話時，它印一句說明並以 exit 1 結束，不寫檔；分段檔改成手寫（見下） |
| `build_transcript.py`、`stats_edit.py` | 解說片這條線不餵 `build_transcript.py`：它讀的是訪談審閱的紀錄（鍵是 `id`），拿解說片的 `out_batch{k}.yaml`（鍵是 `shot`）餵它會 `KeyError`；它還要 `speakers.json` 有 0、1 兩位講者。`stats_edit.py` 吃的是它寫的 `shots_annotated.json` |
| `micro_prep.py`、`micro_summary.py` | 兩支都要讀 `shots_annotated.json`，這條線沒有這個檔。`micro_scan.py` 自己的 `events.json` 和拼圖可以用 |
| `xep_compare.py` | 每個資料夾都要同時有 `stats_timing.json` 和 `stats_edit.json` |

**逐字檔：`single_speaker.py <A>`。** 讀 `<A>/asr_aligned.json`，寫 `words.json`（`{w, s, e, seg, spk: 0,
conf: 1.0}`）和 `sentences.json`（`{id, s, e, spk: 0, text, w0, w1}`，`w0`、`w1` 是 `words.json` 的頭尾索引）。
斷句跟 `assign_speakers.py` 是同一個函式（`word_sentences.split_sentences`）：換 ASR 段就斷；遇到句尾標點、
而且這一句已經有三個字，也斷。跟兩位講者的輸出比，少了 `best_sim`（那是跟講者聲紋中心的相似度，這裡沒有
聲紋）和 `spk_clusters.json`；沒有別的腳本讀這兩樣。`<A>/words.json` 已經有兩位講者時它會停下來，確定要蓋掉
才加 `--force`。驗證（主樣本）：22487 個字的內容、時間、所屬 ASR 段跟 `assign_speakers.py` 的輸出全同；斷出
1467 句，等於「把原輸出的講者全改成 0 再斷一次」，也等於另外照規則重寫的第二份實作；兩位講者時的 1487 句
多出來的 20 個句界全是換人的地方。

**分段檔手寫。** `<A>/segments.json` 的兩個邊界填同一個值，就是 Hook 結束的秒數：
`{"cold_open_end": 41.5, "host_ask_end": 41.5}`。這樣 `stats_timing.py` 的 `by_segment` 只會有 `cold_open`
（就是 Hook）、`main`，以及標題叫 Ads 的章節（不分大小寫）對應的 `ads`，不會出現 `host_ask`。

**鏡頭拼圖：`shot_sheets.py <A> <out_dir> [--per 20] [--tile 240]`。** 只需要 `shots.json` 和 `shotframes/`。
每批一張 `sheet_{k:02d}.jpg`（k 從 0 起），一列一個鏡頭：列首是 `#編號`、起–訖秒數、長度，後面固定三欄
a｜b｜c（開頭、中間、結尾），每格上方標 `<編號><字母>`。短於 0.75 秒的鏡頭只有 b，a、c 兩欄留空。`--tile` 是
每格的長邊。一疊列超過 2576 px 高就切成左右並排的幾塊（先讀完左邊那塊，再讀右邊），因為代理看圖的工具
只顯示到長邊 2576 px，更高的會被縮小：16:9、一批 20 鏡是 1748×1510（兩塊各 10 列），9:16 是 1118×2560。
同時寫 `batch{k}.json`：`{batch, sheet, answer, shots: [{id, start, end, dur, frames, speech}]}`。`frames` 是這個
鏡頭有的格（`["a", "b", "c"]` 或 `["b"]`），`answer` 是子代理要交回的 `out_batch{k}.yaml` 的路徑，`speech`
是鏡頭時間內講的字（跨過切點的字兩邊都算），只有 `<A>/words.json` 存在時才有。`shots.json` 列了、`shotframes/`
卻沒有的圖會讓它停下來，不補黑格。

**回收檢查：`shot_sheets.py --check <A> <review_dir>`。** 讀 `<review_dir>/out_batch{k}.yaml`（每個檔是一份
紀錄清單）和 `<A>/shots.json`，不需要 OpenCV 也不需要影片。規則：

| 欄位 | 要求 |
|---|---|
| `shot` | 整數；`shots.json` 的每個編號恰好出現一次（缺的、重複的、`shots.json` 沒有的都列出來） |
| `layout` | `host_full`、`canvas_pip`、`graphic_full`、`screen_recording`、`stock`、`archival`、`split`、`other` |
| `host` | `full`、`pip`、`none` |
| `text_amount` | `none`、`word`、`line`、`multi`、`dense` |
| `motion` | `static`、`builds`、`animated`、`camera`、`unknown` |
| `confidence` | `high`、`mid`、`low` |
| `continues_prev` | 布林 |
| `elements` | 清單（內容不檢查） |
| `description_zh` | 非空字串 |

合法值寫在 `shot_sheets.py` 開頭的常數，要跟子代理拿到的說明書
`.claude/skills/editing-grammar/references/brief-explainer-shots.md` 一致，改的時候兩邊一起改（測試會比對）。
全部通過：exit 0，寫出 `<review_dir>/explainer_shots.json`（所有紀錄依 `shot` 排序，每筆補上 `shots.json` 的
`start`、`end`、`dur`）。有任何一項不過：逐條印出來、exit 1、不寫合併檔。

**`stats_timing.py` 的輸出，單一講者時哪些能引用。** 它另外要 `<episode>/meta.json`（`id`、`duration`、
`chapters`）。

| 欄位 | 單一講者時 |
|---|---|
| `overall`、`by_segment`、`by_chapter`、`main_hist` | 可以引用：只看鏡頭長度、分段和章節 |
| `main_cut_context` 的 `share_in_word`、`share_in_pause>=0.15s`、`share_near_sentence_boundary` | 可以引用：正片的切點落在字中間、落在 0.15 秒以上的停頓、落在句界附近的比例 |
| `long_turns_>=20s` 的 `n`、`sec_per_shot_p25_p50_p75`、`items` | 可以引用，但意思不同：這裡的一段是「中間沒有 2.5 秒以上停頓的連續講話」，量的是連續講話時幾秒換一次畫面。段數通常很少（主樣本當成單一講者跑是 13 段，其中一段長 3858 秒），四分位數只是這幾段的 |
| `turns` | 不可以當「發言輪次」引用：`n_turns`、`n_interjections` 只是被 2.5 秒以上的停頓切開的講話段數 |
| `speaker_change_vs_cut`、`speaker_change_bounds` | 不可引用：沒有換人，`n_boundaries` 是 0；`share_with_cut` 的 0.0 是 0 除以 1，不是量到的 |
| `main_cut_context` 的 `share_near_speaker_change`、`share_mid_turn`、`mid_turn_cuts_near_sentence_boundary` | 不可引用：前兩個固定是 0 和 1，第三個跟 `share_near_sentence_boundary` 同值 |
| 各處的 `by_spk`、`turn_dur_by_spk`、`by_target_speaker`、`spk_at_cut` | 不可引用：只有講者 0，講者 1 那一格是 `null` |

正片一個切點都沒有時（Hook 之後整段只有一個鏡頭，或 `host_ask_end` 之後已經沒有鏡頭），`main_cut_context` 的六個比例是 `null`、`n_cuts` 是 0；正片連一個鏡頭都沒有時 `main_hist` 各格的 `time_share` 也是 `null`、`by_segment` 沒有 `main`。腳本照樣跑完，不會除以零停下來。

**`align_baseline.py` 在單一講者時**照跑：`speaker_change` 那一組是 `{"skipped": 原因}`，`cut_in_pause`、`cut_near_sentence_boundary` 兩組照算（拿主樣本當成單一講者跑過）。

**`audio_summary.py` 的分組是照訪談寫的。** 依序判斷：`cold_open_end` 之前是 `cold_open`；再來到
`host_ask_end` 加 6 秒為止是 `host_ask+intro`（訪談的片頭音樂緊接在主持人呼籲之後）；標題叫 Ads 的章節
（不分大小寫）是 `ads`；最後 60 秒是 `last_60s`；其餘是 `main`。所以兩個邊界填同值時，Hook 結束後的 6 秒會被歸到 `host_ask+intro`、片尾 60 秒自成一組，引用時只用
`cold_open` 和 `main`。`nonvocal_rise_at_cuts` 那一塊要有 `shots_annotated.json` 才算，這條線不會有。

**`micro_scan.py` 要給 `--all`。** 這條線餵給它的是 `shot_frames.py` 的 `shots.json`，鏡頭沒有 `layout`，預設
一個都不會選；`--only` 只是在已選的鏡頭裡再縮小，單獨給也還是選不到。要掃指定的鏡頭寫
`micro_scan.py <video> <A>/shots.json <out_dir> --all --only 6,8,19`。選到 0 個鏡頭時它會在 stderr 說明原因與
解法並以 exit 1 結束；`--only` 裡有沒選到的編號會印警告。沒有 `layout` 時只有判成 `graphic_like` 的事件會出
拼圖。它的偵測假設畫面上有一個在講話的人，滿版動畫不適用。

## 已知的準確度限制

- **切點：** 主樣本前 10 分鐘 147 個硬切，142 個落在正確的那一格。漸變或模糊轉場偵測到的起點約晚 6 格
  （24 fps，約 0.25 秒）；
  鏡頭連續推軌、滑動時會多切出假切點（Cembalest 那集抽查找到 8 處）。
- **機位：** ORB 背景比對在主樣本 774 個有標的鏡頭裡錯 3 個。參考幀**不能跨集沿用**，即使同一個棚
  （用 Cembalest 的參考去認 Montgomery，1095 鏡只認得 26 鏡），每集要從分群重挑。背景虛化的近景特徵點
  太少，靠分群補。
- **`fps1/` 的時間：** 第 k 張（`%05d.jpg` 的 k+1）畫面約在 k+0.5 秒（ffmpeg fps 濾鏡，在切點處量過；
  30 fps 和 23.976 fps 的樣本拿縮圖比對，量到 k+0.46～0.50 秒，所以這半秒跟幀率無關）。
  `classify_auto.py`、`overlay_scan.py` 只取鏡頭內離邊界 ≥0.25 秒的幀；沒處理這點會把下一個鏡頭的畫面算進來。
  `contact.py --fps1` 的標籤也有這半秒；要準確時間改用 `contact.py --video`。
- **逐格掃描：** `micro_scan.py` v2 從格子中間 seek，並用 passthrough 計時，時間直接取切點那一格。v1 多
  算 1 格，又靠重新對齊掩蓋，遇到模糊轉場會偏 2–3 格。`contact.py --video` 用同一種 seek；24、23.976、
  30 fps 三個樣本各抽幾個位置，跟從頭依序解碼的同一格逐位元相同。
- **音效：** 人聲會漏進 Demucs 的非人聲軌，約 −46 dB，所以「明顯的音效」門檻設 −38 dB。
- **精審大圖：** `prep_review.py` 的 `hires/` 跟 `micro_scan.py` 一樣從格子中間 seek，拿到的就是
  `shot_frames.py` 選的那一格（主樣本抽 60 鏡 176 個位置，縮到縮圖尺寸後全部跟依序解碼的目標格逐位元相同）。
  2026-12-06 之前是把格的起點四捨五入到毫秒去 seek，毫秒進位的位置會拿到下一格：那 176 個位置裡有 63 個
  （36%），新舊圖檔不同的也正好是這 63 個（其中前後格畫面分得出來的 34 個，舊圖都是下一格）。所以之前產的
  DOAC 大圖約三分之一比現在晚一格。輸出資料夾裡已經有同名大圖時不會重抓，要新圖就換一個輸出資料夾。
- **切點門檻只在 24 fps 的訪談節目上校準過：** 專注力協定（23.976 fps 說書片）切出 320 鏡，七月用另一個方法是 268 鏡，哪個對還沒判定；新類型的片要抽查切點。
- **快節奏短片的逐格掃描：** `micro_scan.py` 的「人物在動」遮罩會蓋掉大半個畫面（鐘穎 Ep02 三段的 `busy_frac` 是 0.79／0.888／0.889），能偵測事件的區域只剩一到兩成，漏了多少沒有驗過。
- **逐格掃描的像素門檻只在 16:9 和 9:16 上跑過**（都相對長邊 480），其他長寬比沒有驗過。
- **`xval_cluster.py` 少於 50 鏡會失敗**（PCA 固定取 50 維，樣本數不夠就報錯）。
- **`assign_speakers.py` 每次跑的 `best_sim`、`conf` 不保證一樣：** KMeans 多執行緒時浮點加總的順序會變。主樣本重跑一次，22487 個字裡 863 個 `best_sim`、95 個 `conf` 跟原檔不同（最多差 0.086），兩個群的編號也對調；每個字分給誰、`sentences.json` 完全相同。設 `OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1` 連跑兩次，三個輸出檔位元組相同。
- **`asr_diarize.py`、`asr_from_captions.py` 寫死英文，`xval_stats.py` 寫死讀 `video.en.json3`**，非英文的片不能直接用。
- **幀率不固定（VFR）和帶旋轉 metadata 的影片都沒有實測過：** VFR 用平均幀率換算時間，只是近似；旋轉片的尺寸會換成旋轉後的寬高，但沒驗過 ffmpeg 和 OpenCV 解出來的方向是否一致。`preflight.py` 兩種都會警告。

## 音訊環境（`audio_scan.py` 專用）

跟其他腳本分開，用 Python 3.10 venv，固定放在 `E:/venvs/editing-audio310`。從 repo 根目錄：

```
"E:/venvs/editing-audio310/Scripts/python.exe" -I scripts/editing_grammar/podcast_reference/audio_scan.py <video> <A>
```

接著的 `audio_summary.py <episode>` 只要 numpy，用一般腳本的直譯器跑。環境的內容：

```
torch==2.0.1+cpu torchaudio==2.0.2+cpu（--index-url https://download.pytorch.org/whl/cpu）
demucs==4.0.1 panns_inference torchlibrosa librosa soundfile numpy==1.26.4 "opencv-python-headless<4.11"
```

第一次跑會下載模型權重：htdemucs（Meta），以及 PANNs `Cnn14_DecisionLevelMax.pth`（約 327 MB，Zenodo
record 3987831）和 `class_labels_indices.csv`，放在 `~/panns_data/`。一集在 CPU 上約一小時。
