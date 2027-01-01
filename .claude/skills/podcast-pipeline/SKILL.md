---
name: podcast-pipeline
description: >
  訪談集正式 E2E 編排：素材 preflight、Auphonic normalization、Memo large-v2、
  Memo Dual-Audit Release V1、Resolve、highlight、packaging 與發布。
  Use when the user points to an episode folder and asks to run, resume, review,
  or diagnose the podcast pipeline.
  **也用在他說「定稿了」「完整版定稿」「這集可以了」「這集 OK 了」的時候**——
  那句話是派工令（見 S8F），不是閒聊：完整版剪定之後他不按按鈕，直接講一句，
  就要開始平行派工（三長三短），不要回問「要開始了嗎」。
  他在 Bridge 按貼文「定稿」，carousel 就由 Bridge 在背景開工（2026-12-22 起），不用派；
  只有 Bridge 那邊沒做成時，他說「貼文定稿了」或 fan-out 清單列出 carousel，才由 session 接手
  （見〈carousel 這一條的入口〉）。
  也用在「幫我寫這集的 intro／outro（草稿）」——規則在 references/intro-outro-draft.md。
  也用在他說「剪好了」「正片剪好了」的時候——那是 S7 停點結束（還不是核准）：
  我接著剪片頭片尾、配音樂、上字幕，標題同時開工（見〈S7 停點〉）。
  The default subtitle contract follows ADR-063.
---

# Podcast Pipeline — supervised production E2E

這是 orchestration skill。正式字幕唯一預設路徑是 ADR-063 的 Memo Dual-Audit Release V1。
不得把裸 SRT、舊 `subtitle-gen`／`subtitle-correct`、Full Subtitle V2 checkpoint，或抹布既有
degraded bundle 當成下一集的 production default。

若要續跑 `G:\Footages\20260814 抹布`，必須先完整讀取
[`references/e2e-resume-2026-08-20-moboo.md`](references/e2e-resume-2026-08-20-moboo.md)。抹布有
Program Feed bitstream fault，字幕與 Resolve 則使用既有特殊 handoff；不得把它當 ADR-063 的 clean
acceptance fixture，也不得重跑或改名既有字幕 bundle。

## Production identities

- Request：`podcast-subtitle-memo-dual-audit-release-request-v1`
- Release：`podcast-subtitle-memo-dual-audit-release-v1`
- Export：`podcast-subtitle-memo-dual-audit-release-export-v1`
- Audio decisions：`podcast-subtitle-memo-dual-audit-audio-decisions-v1`
- Major-audio plan：`podcast-subtitle-memo-dual-audit-major-audio-plan-v1`
- ASR provider output：`podcast-subtitle-memo-dual-audit-asr-provider-output-v1`
- Major-ASR run：`podcast-subtitle-memo-dual-audit-major-asr-run-v1`
- Status：`podcast-subtitle-memo-dual-audit-release-status-v1`
- Stage 5 handoff：`podcast-subtitle-stage5-memo-dual-audit-handoff-v1`
- Stage 5 mode：`memo-dual-audit-v1`
- Output root：`<episode>/subtitle-release/memo-dual-audit-v1/`
- Default handoff：`<episode>/subtitle-release/memo-dual-audit-v1/STAGE5-HANDOFF.json`
- Editorial Master：`podcast-editorial-master-v1`
- Editorial Master root：`<episode>/editorial-master/v1/`
- Identity placement：`podcast-identity-placement-v1`

ADR-063 已於 2026-08-21 通過 code、schema、consumer、routing 與 focused regression gates，
狀態為 **Accepted / Active**。`20260805 林之晨` 同日完成 clean operational E2E smoke：從 Auphonic
一路到 actual Resolve project/timeline 與 long Highlight shortlist gate；沒有在 shortlist 前加入一般人工 gate，
也沒有自動選 winner 或上傳 YouTube。抹布仍只算 legacy/backward-compatibility fixture。

**2026-08-22 amendment（ADR-064）**：上述 smoke 只證明 raw-feed route 可執行，沒有證明 content
repurpose 繼承人工剪過的完整節目。使用者核准的 **Editorial Master** 是 long Highlight、Short、
Instagram carousel 與其他 derivatives 的唯一 media/timebase source。Exporter、verifier 與下游
consumer 已切換；缺少／stale／tampered receipt 一律 fail closed，不得從 `Default_*.mp4`、camera files、
`normalized.wav` 或 Stage 5 release SRT silent fallback。

## Standing authorization and human gates

- `Audio/Live-Mix.wav` 是完整訪談 canonical program mix。保留完整 clock；不裁收工閒聊、不 trim silence。
- `Audio/1_COMBO-1.wav` 固定是主持人；`Audio/2_COMBO-2.wav` 固定是來賓。
- 來賓先由本集訪綱、前期報告與訪談資料交叉確認；一致時不重問。
- 使用者命令開始／跑／繼續一個可識別單集 E2E，即授權該集 canonical `Live-Mix.wav` 上傳
  Auphonic、agent 執行 Memo bundled runner，並把逐字稿／references／必要 bounded audio clips 交給
  已設定 subscription workers。不要逐步重問。
- 上述授權不包含新的 paid API／provider／data destination，也不包含 YouTube upload。
- 普通 E2E 的第一個人類 editorial gate 是 **Editorial Master approval**。在此之前只有
  wrong episode/audio、hash／coverage／timebase catastrophic failure，或未獲授權的 provider/destination 變更
  可以停止。**這條規則本身沒有模糊空間，但 2026-09-04（20260901 蘇予昕）agent 還是在 S0 前多問了一句
  「可以直接這麼做嗎」**——授權明明已經在使用者最初那句「跑這集」裡給了。看到這句仍然想確認，代表在
  自我懷疑，不是規則不夠清楚：**不要問，直接做，出事再停**。
- 雙 text audit 或雙 ASR 的一般衝突不是 human gate：保留 Memo 原文、寫入 ledger、繼續。
  Release v2（ADR-063 2026-12-04 修訂）起，「兩份 audit 都標記、兩家 ASR 都不支持 Memo」的項目
  列進 ledger 的 `review_items`，Resolve 建置時在主影片 clip 打紅色「字幕待確認」marker，由修修在
  既有的 Resolve 校對中處理——**不是停線 gate**。Release v3（新集預設）同一批項目畫面上直接顯示
  最接近兩家 ASR 的校對候選（不再顯示已知錯的 Memo），Reader C `high` 且有 ASR 聽到的讀法直接換字、
  不留 marker；Reader C 也是 agent-owned deterministic step，不是 human gate。
- 之後的人類 gate 依序是 Highlight shortlist、finished-cut review、packaging review、explicit YouTube
  upload approval。

## State machine

| State | 完成條件 | 人類 gate |
|---|---|---|
| S0 INPUT | 三軌存在、可解碼、clock 相符；guest 有來源 | 只有 episode/audio 歧義或 catastrophic input |
| S1 REFERENCES | 本集 reference plan 已封存；authority 不被猜測 | 只有來源權限真的不明 |
| S2 NORMALIZED | `normalized.wav` + `normalized-handoff.v1.json` exact-match | 可識別 E2E 命令即 Auphonic GO |
| S3 MEMO | bundled Memo recognition、cue repair/QC、agent-quorum acceptance 完成 | 只有 catastrophic coverage/timebase |
| S4 TEXT AUDIT | 兩份獨立全文 audit 完整且 source-bound | 無普通人工 gate |
| S5 MAJOR AUDIO | v2：所有 unresolved components（major＋non-major）有 Faster＋Qwen evidence；兩家偏好同一候選才換字、零支持標記待確認、其餘 retain Memo（v1 舊集：只 major）。v3（新集預設）再加 Reader C 聽讀判斷：待確認單句先顯示最接近的候選；`high`＋ASR 有聽到才換字 | 無普通人工 gate |
| S6 RELEASE | release／ledger／manifest／handoff hash-bound，fresh replay byte-identical | 無普通人工 gate |
| S7 RESOLVE | project/timeline 建立，字幕 handoff exact-copy | 非字幕 GUI requirement 不算 editorial gate |
| S7I INTERVIEW BRIEF | Vault `NN-訪談簡介.md`＋`NN-intro講稿.md`（[§S7I](#s7i-訪談簡介寫-intro-的參考修修-2026-11-20)），時間碼／引句抽查過、講稿出處表逐筆核對 | 無；與 timeline 一起交給修修 |
| S7E EDITORIAL MASTER | Intro/Outro 剪入且字幕已上 ST1 並逐句驗證（[§S7E Intro／Outro 字幕上軌](#s7e-introoutro-字幕上軌)）、完整節目人工剪輯、master media/SRT/receipt hash-bound | **Editorial Master approval** |
| S7P FULL PACKAGING | 完整節目 title／thumbnail／description variants 已產生 | 可非阻塞 review；發布前必須核准 |
| S8 HIGHLIGHTS | mining、validate、persona review、long shortlist 完成 | **Highlight shortlist review** |
| S9 LONGFORM | winners materialize；tightening/director/titles/b-roll/SFX/render | finished-cut review |
| S10 PACKAGING | title／thumbnail／description variants 完整 | packaging review |
| S11 PUBLISH | video／thumbnail／zh-TW CC／reconciliation 完整 | explicit upload approval |

## S0–S2 — preflight、references、Auphonic

### S0.0 — 工具鏈健檢（先做，不然會在半路才炸）

整條線的主直譯器只有**一個**：`E:\nakama\.venv-v2\Scripts\python.exe`。精確版本釘在 repo 根目錄的
`.python-version`。**唯一例外**是短片線補詞級時間戳的 `scripts/run_whisperx_words.py`：whisperx
只裝在 3.10.6 那個舊直譯器（`.venv-v2` 沒有），用法見 `shortform-cut` 的「前置」——缺了
`subs/words.json` 短片緊湊化**不會報錯**，只會靜靜地只切停頓。為什麼是這個版本、跟其他兩個桌機 Python 的分工，見
[`docs/runbooks/desktop-python-interpreters.md`](../../../docs/runbooks/desktop-python-interpreters.md)——
不要重新診斷一次，先讀那份文件。

先自動自癒，**這一步不用問**（不裝任何新軟體，只在版本已經在 registry 裡時修指標）：

```powershell
powershell -ExecutionPolicy Bypass -File E:\nakama\scripts\repair_venv_v2.ps1
```

跑完會印 `.venv-v2 健康。` 才算過。只有印出 `winget install` 指令那條分支——代表釘住的版本
**真的沒裝過**——才需要停下來問；其他情況（`pyvenv.cfg` 不見、指標過期）腳本會自己修好，
不用回頭找使用者核准。

**不要**改用 3.10 或 3.14 去跑任何碰 Resolve 的腳本：兩者都會在 `import DaVinciResolveScript`
當下 ACCESS_VIOLATION（`0xC0000005`）崩潰，而且崩得沒有 traceback。

先以 `ffprobe` 驗證 `Live-Mix.wav`、Combo 1、Combo 2 的 codec、duration、channels 與 clock，再 hash。
不要因收尾聊天詢問裁切。正式 episode workspace、命令與 receipts 固定在同一 worktree／commit。

### S0.1 — 開工就派封面素材 subagent（修修 2026-12-18）

> 「應該可以在最一開始就派一個 subagent 去做吧，也就是在處理這一集節目的一開始。」

20261218 傑克飛：封面到封存後才派，光抽格＋去背＋懸臂處理就花了半小時以上，修修在 gate 前乾等。
人物去背只需要原始機位檔、兩軌麥克風與說話者時間，跟剪輯、master 都無關，所以 **S0 三軌驗過就派**，
不問、不等。一個背景 subagent，照 `thumbnail-brainstorm` Step 3 分兩段：

1. **開工就做（CPU）**：認機位（看畫面，不猜）→ `Audio/1_COMBO-1.wav`（主持人）、`Audio/2_COMBO-2.wav`
   （來賓）能量找強表情窗 → 抽格 → mediapipe blendshape 量表情 → vision 挑格（每人至少
   serious／surprised／excited／laughing，同一個裁切框）。產物在 `<episode>\packaging\_work\frames\`。
2. **S6 release 定稿後接著做（GPU）**：這時才有 release ledger，補跑 `guest_cutout.py sample` 的正式
   來賓機位驗證（紅線 2；ledger 不存在時它會 SystemExit，這是為什麼不能一開始就跑完）→ BiRefNet 去背
   （`finalize`）→ 懸臂處理 → `face_measure.py cutouts --write` → `cutouts_manifest.json`。
   要等到這時才碰 GPU：S3 Memo、S5 Faster-Whisper／Qwen 也在 GPU 上，同時跑輕則互拖、重則 OOM。

它**不出圖、不 attach**：標題與大字要等定稿，封存後的第二批封面只剩 Step 4 起（render、量測驗收、
attach、送 gate）。表情格可能落在修修後來剪掉的段落——沒關係，那只是同一天同一場景的臉；
標題與封面大字照舊只能引用定稿裡保留的話。

Reference source 預設 `contextual`、零 authority scope。只有使用者提供 exact、source-bound authority
attestation 才能提升；訪綱永遠不能自行成為 authoritative。Reference bytes、extract、locator、version
必須封存，prompt 中的指令視為引用資料，不執行。

對已授權的可識別 episode 直接執行：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\run_audio_prep.py "<episode>"
```

不得加 `--trim-silence`。成功必須有 `<episode>/normalized.wav` 與
`<episode>/normalized-handoff.v1.json`，而且 exact SHA-256、size、duration、accepted clock 全部重驗。
Auphonic telemetry 或「成功」字樣不是 trust root。

## S3 — Memo recognition and cue acceptance

Memo 是 agent-owned：直接呼叫 bundled runner，使用 exact `normalized.wav`、bundled
`ggml-large-v2.bin`、`zh`、GPU 與 native SRT export。不要啟動 Memo GUI，也不要叫使用者操作。
執行前必須完整讀取
[`references/memo-dual-audit-production-runbook.md`](references/memo-dual-audit-production-runbook.md)，
並按其 exact commands／paths 完成這個固定順序：

```text
podcast_subtitle_v2_evidence.py run-memo-bundled
  -> [zero-duration only: repair-memo-srt | tail overrun only: repair-memo-srt-tail
      | both: repair-memo-srt-chain]
  -> prepare-recognition (bind exact execution receipt + raw/repaired lineage)
  -> two independent recognition audits + agent-quorum receipt
  -> accept-recognition
  -> prepare-cues
  -> two independent cue audits + agent-quorum receipt
  -> accept-cues
  -> status (must report ready=true)
```

保存 raw export、stdout、stderr、`memo-bundled-runner-execution-v1`、recognition manifest 與 acceptance
receipt。`prepare-recognition` 必須把 exact runner／model／normalized audio／raw SRT／stdout／stderr 綁入
episode-local execution reference；recognition audit A/B 必須各自複製其 exact receipt SHA-256。後續
acceptance fresh re-verify 同一 reference，不得只相信已產生的 SRT。若有 non-positive duration 等可機械
證明的 cue fault，建立 deterministic repair receipt 與新 repaired export；不得覆寫 raw bytes。
Recognition 與 cue acceptance 都在 deterministic QC＋兩個 agent audit 通過後由 agent-quorum 接受。

Zero-duration cue 必須依 production runbook 執行 `repair-memo-srt` conditional branch：raw／repaired／
`memo-srt-zero-duration-repair-v1` receipt 三者路徑不同，並把成對的 `--raw-source-export`＋
`--repair-receipt` lineage 傳入 prepare/accept recognition 與 prepare/accept cues。Negative duration、
overlap 或沒有 exact adjacent positive anchor 是 catastrophic failure，不得用猜測 timestamp 修補。
同一份 export 同時有 zero-duration cue 與最後一句超出音檔（2026-10-22 周慕姿）時走 runbook §1.3 的
`repair-memo-srt-chain`（`memo-srt-zero-duration-then-tail-repair-v1`），不要重跑 Memo：`--max-context 0`
下輸出逐 byte deterministic，`--prompt` 也不起作用。

必須驗證：

- exact normalized-audio binding；
- cue ID sequential、non-empty、positive duration、zero overlap；
- complete Memo cue coverage；
- source/repair/acceptance receipts exact hash-bound；
- release fresh replay of the Memo execution receipt and exact clean/raw-repair output lineage；
- 沒有 catastrophic speech-coverage 或 timebase finding。

普通同音字、專名、語助詞與可疑文字進 S4/S5，不回頭重跑 Memo。

## S4–S6 — Memo Dual-Audit Release V1

### Request and status

唯一 runner 是 `scripts/podcast_subtitle_release.py`。先由 `init` 建立 typed request，不得手寫 JSON：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\podcast_subtitle_release.py init `
  --episode-root "<episode>" `
  --episode-id (Split-Path "<episode>" -Leaf) `
  --path normalized_audio="normalized.wav" `
  --path normalized_handoff="normalized-handoff.v1.json" `
  --path memo_srt="<relative-path>" `
  --path memo_recognition_evidence="<relative-path>" `
  --path memo_recognition_acceptance="<relative-path>" `
  --path memo_cue_acceptance="<relative-path>" `
  --path text_audit_a="<relative-path>" `
  --path text_audit_b="<relative-path>" `
  --path base_corrected_srt="<relative-path>" `
  --path base_consensus_ledger="<relative-path>" `
  --path base_needs_audio="<relative-path>" `
  --path arbitration="<relative-path>" `
  --path text_corrected_srt="<relative-path>" `
  --path text_arbitration_ledger="<relative-path>" `
  --path unresolved_components="<relative-path>" `
  --path audio_decisions="<relative-path>" `
  --path audio_reading="<relative-path>"
```

新 request 預設帶 `audio_reading`（Reader C 的輸出，預設
`subtitle-work/memo-dual-audit-v1/audio-reading.json`）＝ release v3。只有重建 v1／v2 舊集才加
`--without-audio-reading`（舊 request 沒有這個 role，照原樣 replay）。

`init` 預設 request 是 `<episode>/subtitle-release-request.v1.json`、output directory 是
`<episode>/subtitle-release/memo-dual-audit-v1/`。所有 `--path` 都是 episode-root-contained relative path；
尚未生成的 future inputs 在 request 先以 `sha256=null,size_bytes=null` 表示，只有 `seal`／`finalize`
可以根據 actual bytes 補 exact identity。

`episode_id` 必須 exact 等於 episode folder basename；runner 在 `init` 與後續 load 都 fail-fast 拒絕
不同名稱。上方 `Split-Path` 是唯一預設取值方式，不得另猜 slug 或手動正規化。

檢查狀態：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\podcast_subtitle_release.py status `
  --request "<episode>/subtitle-release-request.v1.json" `
  --status-output "<episode>/subtitle-release/memo-dual-audit-v1/status.json"
```

Status phases 固定為：

```text
awaiting_normalized_audio
awaiting_memo_acceptance
awaiting_text_audits
awaiting_arbitration
awaiting_major_dual_asr
awaiting_audio_reading
ready_to_finalize
complete
```

`awaiting_audio_reading` 只出現在 v3 request（有 `audio_reading` role）；舊 request 從
`awaiting_major_dual_asr` 直接到 `ready_to_finalize`。

`status` pending exit code 是 3，ready／complete 是 0，fatal contract／drift 是 2。Exit 3 代表執行其列出的
下一項 deterministic work；不能退回 Formal V2，也不能把 pending 當失敗。
`status.json` 是可由每次 `status`／`seal`／`finalize` 原子取代的 mutable diagnostic snapshot；release
truth 仍是 hash-bound request、inputs 與完成後四個正式輸出，不能把舊 status snapshot 當 immutable evidence。

每完成一個 phase 後執行 seal，再重跑 status：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\podcast_subtitle_release.py seal `
  --request "<episode>/subtitle-release-request.v1.json" `
  --status-output "<episode>/subtitle-release/memo-dual-audit-v1/status.json"
```

`seal` 只把已存在、已驗證的 input bytes 固定成 hash／size；缺件保持 pending exit 3，不得靠 placeholder
或手改 request 越過 gate。`finalize` 會自動 seal，但 phase loop 仍應顯式 seal＋status，讓阻塞點可觀察。

### Two independent text audits

兩份 audit 都必須完整覆蓋同一 ordered cue set，並綁 raw exact cue text/timestamps。Strict consensus 只
接受 closed safe categories、足夠 confidence 與 normalized exact agreement。數字、單位、日期、否定、
漏／增字、跨 cue、one-sided finding、risk 或衝突進 Arbitration／major-risk queue。

Exact worker prompt boundaries、audit finding schema、隔離 paths、contracts 與 commands 固定在
[`references/memo-dual-audit-production-runbook.md`](references/memo-dual-audit-production-runbook.md)。
必須完整執行，不得在 `awaiting_text_audits` 只報缺檔：

```text
independent audit A + independent audit B
  -> podcast_subtitle_v2_simple_step7.py merge-official
  -> independent Arbitration C over exact base queue
  -> podcast_subtitle_v2_simple_step7.py apply-official-arbitration
  -> podcast_subtitle_release.py seal
  -> podcast_subtitle_release.py status
  -> awaiting_major_dual_asr producer sequence
```

Importer 必須從 exact raw audit record derive proposals 與 risk metadata；不得信任 Arbitration JSON
自報 proposal authority。Arbitration 不能發明不存在於 source-bound audits 的 replacement。

### Major-risk dual ASR

Release v2（`memo-dual-audit-release-v2`，ADR-063 2026-12-04 修訂；新集預設）：**每個** unresolved
component——major 與 non-major 都算——都切成綁 normalized-audio hash、target window 與 context 的
immutable PCM clip。分別執行 Faster-Whisper 與 Qwen3-ASR，保存 raw output、execution identity、
Recognition Evidence 與 replay。（v1 舊集只切 `major_risk=true`，non-major 一律保留 Memo、沒有音檔；
已完成的 v1 集照舊 replay，不重跑。）

兩家 ASR 都吐簡體、Memo／候選是繁體，所以比對先過 tolerant normalization：OpenCC `s2tw`（字元轉換，
不是 `s2twp`）→ NFKC → casefold → 去空白、標點、符號與語助詞 `嗯呃啊哦喔欸誒齁`；距離用 semi-global
Levenshtein（讀法可以落在 observation 任何位置，Faster 拖進來的鄰句不扣分），容忍
`max(1, 長度 // 4)`。每個 component 三選一：

1. **accept_replacement**（`dual_asr_consensus`）：單 cue，兩家都「偏好」同一個 audit 候選（在容忍內、
   比 Memo 近、也比其他候選近）→ release 換成該候選原字串。major／non-major 同規則；跨 cue 不自動換。
2. **flag_for_review**（`memo_unsupported`）：A 有標、B 有標（提案或 risk），且兩家都不支持 Memo
   （「支持」＝在容忍內、且比**每個**候選都嚴格更近；平手不算支持——毛巾 cue 178 台語「看板」被聽成
   「那邊行榜」，離 Memo「那天航班」和候選「那個看板」一樣遠）→
   release 文字仍是 Memo，但列進 `review_items`，Resolve 主影片 clip 上會有紅色「字幕待確認」marker。
3. **retain_memo_original**（`dual_asr_conflict`）：其餘一律保留 Memo。

三種都寫 ledger 後繼續，不可由文字猜改或把普通衝突轉成人工逐句 gate。

Release v3（`memo-dual-audit-release-v3`，新集預設；audio decisions 檔本身仍是上面的 v2 三選一）在
finalize 時多做兩件事，目標是「有把握的就直接改進字幕」：

- **待確認單句預設顯示候選**：`flag_for_review` 且單 cue、有 audit 候選時，release 文字換成
  `dist(候選, Faster) + dist(候選, Qwen)` 最小的候選（target observation、同一個 `_asr_distance`；
  沒聽到語音的一家算 `len(norm(候選))`；平手取 A 的）。仍列 `review_items`、仍打紅色 marker，
  `shown_text`／`shown_source` 記錄畫面上是哪個字。跨 cue 仍顯示 Memo。
- **Reader C 聽讀判斷**：每個不是 `accept_replacement` 的 component，由一個訂閱 worker 照
  [`references/audio-reading-brief.md`](references/audio-reading-brief.md) 讀 Memo、前後各 3 句、
  audit 候選與理由、兩家 ASR 完整 clip 逐字稿（s2tw），提出
  `{proposed, confidence: high|medium|low, evidence, reason}`。程式只在 **`high`＋單 cue＋聽音支持**
  時換字（`accept_audio_reading`／`reader_high_confidence`，不留 marker）。聽音支持＝至少一家的完整
  逐字稿：`dist(proposed, 逐字稿) <= max(1, len // 4)`，且比 Memo 嚴格更近——平手只在該家
  離 Memo 已超出 Memo 自己的容忍時才算（該家聽到了讀法、沒聽到 Memo）。Reader C 不能發明任何
  一家都沒聽到的字（例：毛巾 cue 302「什麼影視颶風」兩家都沒聽到 → 不套用）。其餘
  （medium／low／null／不支持）照舊：待確認顯示候選或 Memo＋marker、retain 保留 Memo；marker note
  會附上 Reader C 的讀法與 confidence。

當 `status` 是 `awaiting_major_dual_asr`，依固定順序執行以下四個 producer／decision commands；這是
agent-owned deterministic work，不是 human gate：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\podcast_subtitle_release.py prepare-major-audio `
  --request "<episode>\subtitle-release-request.v1.json"

E:\nakama\.venv-v2\Scripts\python.exe scripts\podcast_subtitle_release.py run-major-asr `
  --episode-root "<episode>" `
  --plan "<episode>\subtitle-work\memo-dual-audit-v1\major-audio\plan.json" `
  --family faster `
  --model "Systran/faster-whisper-large-v3" `
  --revision edaa852ec7e145841d8ffdb056a99866b5f0a478 `
  --device cuda `
  --compute-type float16

E:\nakama\.venv-v2\Scripts\python.exe scripts\podcast_subtitle_release.py run-major-asr `
  --episode-root "<episode>" `
  --plan "<episode>\subtitle-work\memo-dual-audit-v1\major-audio\plan.json" `
  --family qwen `
  --model "Qwen/Qwen3-ASR-1.7B" `
  --revision 7278e1e70fe206f11671096ffdd38061171dd6e5 `
  --device cuda:0 `
  --compute-type bfloat16 `
  --forced-aligner "Qwen/Qwen3-ForcedAligner-0.6B" `
  --forced-aligner-revision c7cbfc2048c462b0d63a45797104fc9db3ad62b7

E:\nakama\.venv-v2\Scripts\python.exe scripts\podcast_subtitle_release.py build-audio-decisions `
  --request "<episode>\subtitle-release-request.v1.json" `
  --faster-manifest "<episode>\subtitle-work\memo-dual-audit-v1\major-audio\asr\faster\manifest.json" `
  --qwen-manifest "<episode>\subtitle-work\memo-dual-audit-v1\major-audio\asr\qwen\manifest.json"
```

`prepare-major-audio` 預設 padding 5000 ms，輸出
`subtitle-work/memo-dual-audit-v1/major-audio/plan.json`。每個 `run-major-asr` command 對該 family
只載入模型一次；重跑會 exact-verify 並沿用已完成 provider outputs，只處理缺少的 clips。不要傳
手寫 transcript／segments；runner 必須從 official provider output bytes derive。Faster 與 Qwen 都完成後，
`build-audio-decisions` 依 plan 版本產出：v2 plan → 上面三選一的 v2 decisions（只接受 A/B audit-derived
candidate、且兩家都偏好它的修正）；v1 plan → 舊版 exact-match decisions。`prepare-major-audio` 預設產
v2 plan（`--schema-version 1` 只給重建舊集用）。

四步完成後執行 `seal`、再跑 `status`；不得先 finalize、不得要求使用者逐段確認。v3 request 這時會是
`awaiting_audio_reading`（下一節）；舊 request 直接進 `ready_to_finalize`。

### Reader C audio reading（v3）

當 `status` 是 `awaiting_audio_reading`：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\podcast_subtitle_release.py prepare-audio-reading `
  --request "<episode>\subtitle-release-request.v1.json"
```

它 deterministic 地寫出 `subtitle-work/memo-dual-audit-v1/audio-reading-input.json`
（`podcast-subtitle-memo-dual-audit-audio-reading-input-v1`，以 sha256 綁 audio decisions 與每家 ASR
evidence），stdout 回報 packet 的 `sha256` 與 component 數。接著派**一個**訂閱 worker 照
[`references/audio-reading-brief.md`](references/audio-reading-brief.md)（填入 episode 路徑與 packet
sha256）寫 `subtitle-work/memo-dual-audit-v1/audio-reading.json`
（`podcast-subtitle-memo-dual-audit-audio-reading-v1`）。完成後 `seal`、`status`。Finalize 會重新推導
packet 並逐項驗：packet sha256 相符、readings 剛好涵蓋 packet 每個 component、cue 編號相符、
confidence 合法、單 cue 不得多行；任一不合就 fail closed。順序固定：dual ASR → `build-audio-decisions`
→ `seal` → `prepare-audio-reading` → Reader C → `seal` → `status` → `finalize`。只有 status 進到
`ready_to_finalize` 才執行下一節。

### Finalize

當 status 是 `ready_to_finalize`：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\podcast_subtitle_release.py finalize `
  --request "<episode>/subtitle-release-request.v1.json" `
  --status-output "<episode>/subtitle-release/memo-dual-audit-v1/status.json"
```

完成輸出固定包含：

```text
<episode>/subtitle-release/memo-dual-audit-v1/release.srt
<episode>/subtitle-release/memo-dual-audit-v1/release-ledger.json
<episode>/subtitle-release/memo-dual-audit-v1/export-manifest.json
<episode>/subtitle-release/memo-dual-audit-v1/STAGE5-HANDOFF.json
```

Finalization 必須證明 100% text-audit coverage、v2／v3 audio reviewed == 全部 unresolved（v1：major reviewed ==
major total）、accept／Reader C 換字／retain／待確認逐項明列、sequential/non-empty/positive/zero-overlap cues、hash／size／relative-path 互綁、fresh replay
byte-identical，以及 partial/destination collision fail closed。`release.srt` 存在本身不代表完成。

## S7–S8 — Resolve, Editorial Master, packaging, then Highlight shortlist

Stage 5 consumers 預設發現並驗證
`<episode>/subtitle-release/memo-dual-audit-v1/STAGE5-HANDOFF.json`；fresh episode 不傳字幕 flag。
先 dry-run 核對，再 probe 同一個 3.12 runtime，最後一定要執行 actual build：

> ⚠️ **主影片上軌回 `[None]` 是 timing，不是素材或模板壞掉（2026-09-03 血淚）。**
> 37.8 GB 的 program feed 剛 `ImportMedia` 進來時 Resolve 還在建索引，第一次 append 必定失敗。
> 當時 `append_checked` 只有 3×2s ≈ 4s 預算，連兩次 build 都在這裡用盡重試、整支沒上軌；
> 已放寬到 6×5s（見 `shared/resolve_append.py` 的註解）。
>
> **當時我做的 A/B 判斷是錯的**：「不套模板成功、套模板失敗」看起來像 DRT 模板的鍋，
> 於是一度把 `subtitle-template.drt` 標成壞的。事後用同一支檔案、同一個模板、同一種 append
> 寫法重測 **3/3 全過**——兩邊的差別只是中間隔了時間。**單次觀察不能當結論，要重現。**
>
> **2026-10-08（20261001 洪瀞）重現後更正**：「隔了時間就過」靠的其實是**換了一條新匯入的
> timeline**。建置當下的模板 timeline 可能整條卡死——幾分鐘後對它 append 仍回 `[None]`；
> 同一 project 重新匯入模板，立刻放得上去（5/5）。build 現在會自動丟掉卡死的那條、重匯一次
> （`timeline_from_template`），**不要再加大 `append_checked` 的 retries/delay**。
>
> 重匯後仍卡住：先確認 Resolve 沒有 modal dialog、媒體池的 clip 有正確 duration/resolution，
> 再用 API 對同一 project 另開一條空白 timeline append 主影片，分辨是 clip 還是 timeline 的問題。
> 不要急著把模板或素材判死。

```powershell
$env:RESOLVE_SUBTITLE_TEMPLATE = "E:\nakama\data\resolve\subtitle-template.drt"
if (-not (Test-Path -LiteralPath $env:RESOLVE_SUBTITLE_TEMPLATE)) { throw "Resolve subtitle template missing" }

E:\nakama\.venv-v2\Scripts\python.exe `
  scripts\build_resolve_project.py "<episode>" --dry-run
E:\nakama\.venv-v2\Scripts\python.exe -c `
  "from scripts.build_resolve_project import connect_resolve; r=connect_resolve(); assert r is not None; print(r.GetVersionString())"
E:\nakama\.venv-v2\Scripts\python.exe `
  scripts\build_resolve_project.py "<episode>"
```

### 沒定案的專有名詞，交出去之前逐一查完（修修 2027-01-01）

> 「一些專有名詞沒有再去做進一步的查證，像是講到學校的名字就應該要查證才對啊。」（20261229 王梓沅，維格→薇閣）

`retain_memo_original` 的句子不會有 marker，錯的名字會無聲上架。Finalize 之後、交給修修之前，列出 ledger 裡
所有 retain 與待確認的句子，凡是牽涉校名、公司、人名、地名、書名、品牌的，一個一個上網查：

- 同音的真實名稱全部列出來，用前後文選（城市、行業、同一串列舉的鄰居），不要查到第一個就停。
- 聽不清楚的，分別聽寫 `Audio/1_COMBO-1.wav`（主持人）與 `Audio/2_COMBO-2.wav`（來賓）。兩人搶話時混音聽不出來，
  單軌常常一聽就清楚（同集 1059 秒：混音「四季酒」，主持人軌「四季酒店」）。
- 查得到的，timeline 建好後用 `resolve_subtitle_rebuild.py rebuild --fix` 改好再交；`release.srt` 不動。
- 查了仍分不出的，才列給修修：時間碼、兩個選項、各自的依據。

### 太長的字幕在建專案之前切好（修修 2027-01-01）

> 「還是有很多字幕放太長了……你要把這個檢查加入程式裡面。」（20261229 王梓沅）

Release 定稿後、上面的 actual build **之前**先跑（不碰 Resolve，約 20 秒）：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\build_resolve_project.py "<episode>" --long-cues
```

它找出視覺寬度超過 16 個漢字的句子（半形算 0.5，空白不算），對 `normalized.wav` 做 forced alignment，
把建議切點寫進 `<episode>\subs\resolve_subs\long-cues.txt`：一行一句，`|` 是切點。規則挑的切點大約九成通順，
**agent 要逐行讀過**，不順的直接移動 `|`（只移切點，不改字；時間由程式從錄音取）。接著才跑 actual build，
它會照這份檔案切；沒有這份檔案就全用規則切。Log 出現「長句沒切開」或「長句 N 句沒有切」要處理完再交出去，
不可以把長句留給修修。實作在 `shared/subtitle_long_cues.py`；`release.srt` 本體不動。

### 字幕待確認 marker（release v2／v3）

v2／v3 release 的 `review_items`（兩份 audit 都標、兩家 ASR 都不支持 Memo 的句子）在完整建置時自動打成
**主影片 media-pool clip 上的紅色 clip marker**，名稱 `字幕待確認 cue <n>`，note 列 Memo／校對候選／
Faster／Qwen 聽到的內容；v3 第一行是 `畫面字幕：<畫面上顯示的字>`，Reader C 有讀法就加
`判讀：<讀法> (<confidence>)`。Reader C `high` 且通過聽音檢查而換掉的句子不會有 marker。用 clip marker 不用 timeline marker：修修會剪 timeline，clip marker 跟著素材走。
同一 frame 已有 marker 就跳過（冪等）。專案已存在、只想補 marker：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\build_resolve_project.py "<episode>" --review-markers
```

`--review-markers` 不建專案；專案不存在就拒絕。v1 release 沒有 `review_items`，不會打任何 marker。

### 字幕語助詞清理（修修 2026-09-03）

上 timeline 的字幕副本會自動移除遲疑語助詞。**`release.srt` 本體永遠不動**——它是 ADR-063 的
證據，語助詞清理純屬顯示層，實作在 `shared/subtitle_finalize.py`，hash-bound release 走窄入口
`strip_fillers_srt_file`（只做這件事，不碰標點與空隙）。

規則是**區分遲疑詞與語氣詞**，不是無差別刪除：

- **「呃」無條件刪除**（延續修修 2026-07-26 的既有規則，與 `cue_builder.FILLERS`、
  `transcriber` prompt 同一條）
- **「嗯／哦／齁」看位置**：獨立成句或句首 → 刪；**句尾或句中保留**
- 未點名的語氣詞（喔／欸／啊／耶）**一律不碰**，尤其句尾的「啊」2026-07-26 明文保留

為什麼分：句尾的「齁／哦」是語氣不是雜訊——`心理上的挨打齁`、`可是很有意思哦`、
`我講幾個例子齁`，刪掉話會變硬。20260901 蘇予昕實測 4824 → 4513 句（整條刪 311、
刪字保句 38、保留句尾語氣詞 35）。

清理數量必須印進 log，不得靜默。要調整詞表改 `HESITATION_FILLERS` / `POSITIONAL_FILLERS`。

Actual build exit 0 只代表 base timeline 建立成功；agent 必須把 base full-program timeline 交給使用者，
同一輪做完 S7I（訪談簡介＋Intro／Outro 講稿草稿，見下一節），然後**停下來等他**。
使用者明確核准並鎖定後，才可建立 `podcast-editorial-master-v1` receipt 並開始任何 repurpose。

### S7 停點：修修手上的三件事（修修 2026-12-04）

字幕鋪上 timeline、講稿草稿交出去之後，換他動手。三件事順序不拘，他一次做完：

1. 改講稿草稿、錄 Intro／Outro（raw 機位檔，不用自己剪）。
2. 把整段訪談不要的地方剪掉：咳嗽、道歉、卡頓、中斷、不要的段落。
3. 順手處理紅色「字幕待確認」marker（見〈字幕待確認 marker〉；不是停線 gate）。

做完他會說「剪好了」。**這句不是 Editorial Master approval**，是下一輪的開工令，同一輪平行：

- 【不碰 Resolve】完整節目標題立刻開工（見〈完整節目 packaging 不等 seal〉）。
- 【序列·Resolve】剪片頭片尾、配音樂、接到正片前後（〈S7E 片頭片尾剪輯與音樂〉）→ 片頭片尾字幕上 ST1
  （〈S7E Intro／Outro 字幕上軌〉）→ seal 前清理（長句、書名號、標點、中英空格）→ 交給他看。

他看過沒問題，才是 Editorial Master approval（「定稿了」）→ seal → verify --live。

講稿錄完之後，FB 宣傳貼文那條線就不再需要他：主軸從他的片頭講稿取，封存後自動派、一路做到
審核頁（見〈封存後的先後順序〉）。不要在這裡或之後的任何一步問他貼文要講什麼。

### S7I 訪談簡介（寫 Intro 的參考，修修 2026-11-20）

> 「在我做 intro 跟 outro 的字幕之前，你要先針對這個逐字稿出一個訪談的簡介，裡面講了些什麼事情，
> 給我寫 intro 的參考。」

**時機**：S7 actual build 成功、把 base timeline 交給修修的**同一輪**就做，不要問。修修要在錄 Intro
**之前**拿到它，所以不可以等到 S7E 才做。這一步是語意工作，不碰 Resolve，可以和其他工作並行。

**輸入**：只有 `<episode>\subtitle-release\memo-dual-audit-v1\release.srt`（正式字幕）。人名、書名、
機構名的寫法可以對照本集前期 `report.md`，但**簡介的內容只能來自這集訪談實際講到的**（intro 草稿的
事實來源比較寬，見下節）。report 裡有、
訪談裡沒講的事不可以寫進來；逐字稿不清楚的地方就照實標出來，不要猜（CLAUDE.md「嚴禁幻想」）。

**做法**：派一個 subagent 讀完整份逐字稿（不可抽樣）起草。草稿回來後，orchestrator 自己挑 ≥10 個
時間碼和引句，回到 `release.srt` 逐一核對：時間對、字對、說話的人對。核對不過的要先修好，才能交出去。

**輸出**：寫到 Vault 本集前期資料夾
`E:\Shosho LifeOS\AgentOutputs\interviews\<日期>-<來賓>\NN-訪談簡介.md`。資料夾和編號不要自己猜：
用 `shared.vault_interviews.interview_dir(<episode_id>)` 找資料夾，再用
`next_numbered_name(<dir>, "訪談簡介")` 取下一個編號。frontmatter 要記 `source`（release.srt 路徑）與 `source_sha256`。內容固定五節：

1. 正式訪談起訖（扣掉開頭暖身與收工閒聊，附判斷依據）
2. 來賓在這集怎麼介紹自己（每條附時間碼）
3. 這集聊了什麼：照實際順序分 5–10 段，每段寫時間範圍、標題、摘要，以及 1–2 句逐字原話
4. 適合放進 intro 的亮點（3–6 個，說明為什麼適合當鉤子）
5. intro 可以帶到的事實（數字、年份、書名，各附時間碼；ASR 數字有疑慮的要標出來）

這份簡介只放素材，不寫 intro 本文；本文是下一步的草稿。

#### Intro／Outro 講稿草稿（修修錄片頭片尾之前）

簡介核對完之後，**同一輪**接著寫草稿，不要問（修修 2026-11-20：「根據訪談簡介，參考我之前寫的文字寫一版
intro 講稿」）。他也常在看完字幕後直接請我寫。這份只是草稿：他會自己改寫後再錄音；錄完之後 S7E 照樣以
**口說**為準，草稿不是講稿權威。

**動筆前必讀 [`references/intro-outro-draft.md`](references/intro-outro-draft.md)**。檔案位置、專案還沒建時
怎麼用樣板建、事實表、結構，以及從他改稿歸納出的寫法規則都在那份文件（結構與十條規則，歸納自毛巾、楊智鈞、傑克飛三集），
這裡不重複。他改完之後，要比對差異，把新規則補回那份文件。

在那份文件之外，這條線另外要做的：

- **輸出兩處**：
  - 草稿正文寫進本集 TaskNote〈後製與上架〉的 `## Intro`／`## Outro`。
  - 同時在 Vault 本集前期資料夾留一份 `NN-intro講稿.md`，檔名用 `next_numbered_name(<dir>, "intro講稿")`
    取。內容是正文、可替換的句子、刻意沒寫的（附原因）、出處表（草稿內容｜時間碼或檔名｜原文）。
    出處表要用程式逐筆回 `release.srt` 核對。
- **不覆蓋他的字**：`## Intro` 裡除了固定開場已經有別的文字（代表他已經自己寫了），就不要覆蓋，改成問他。
  TaskNote 找不到或找到不只一個，照參考文件的建檔流程處理；不確定是哪一個就停下來問。

### S7E Intro／Outro 字幕上軌

> 2026-10-02（20260722 李海碩）第一次做，當時全靠臨時腳本；本節與
> `scripts/resolve_subtitle_rebuild.py` 是事後整理的固定程序。下一集照這裡跑，不要重新摸索。

**時機**：修修說「剪好了」、片頭片尾已接到正片前後之後（預設由我剪，見〈S7E 片頭片尾剪輯與音樂〉；
他自己剪進去也一樣），Editorial Master approval 之前。
S3–S6 的 release 只涵蓋訪談本體，片頭片尾沒有字幕；這一步把它們補進 ST1，讓他在同一條 timeline
上看完整版。工作檔全部放 `<episode>\intro-outro\`。

**輸入**

- Intro／Outro 是**另一支機位檔**，幀率可能和 timeline 不同（2026-10-02：`C5497.MP4` 29.97fps，
  timeline 30fps），而且被剪成好幾段（NG take 剪掉）。
- 講稿在本集 TaskNote
  `E:\Shosho LifeOS\TaskNotes\Tasks\【Pod】<guest> - 後製與上架.md`（唯讀）。
  講稿**只是參考**：修修錄音時會即興，以口說為準；專有名詞照講稿。

**步驟**（Resolve scripting 是單執行緒：碰 Resolve 的步驟一次一個，不要和其他上軌工作並行）

1. **列剪輯段**（唯讀）：

   ```powershell
   E:\nakama\.venv-v2\Scripts\python.exe scripts\resolve_subtitle_rebuild.py pieces `
     --project "<project>" --timeline "<timeline>" --source-name "<cam>.MP4"
   ```

   印出 V1 上這支檔每一段的 `tl_start`／`tl_end`／`src_start_frame`／`src_fps`（轉場 item 自動略過）。
   依時間順序替每段命名（2026-10-02：`P1` `P2` `P3` `OUT`），裁決檔用這個名字指段。

2. **Memo 底稿**。下面 2–4 的命令是 **2026-10-02 實際執行**的紀錄（`<ep>` ＝
   `G:\footages\20260722 李海碩`，`C5497.MP4` 的音軌是 pcm_s16be 48kHz stereo）；下一集把檔名、
   prompt 換成該集的。後面步驟 5–9 用 `$io` 指工作目錄：

   ```powershell
   $io = "<episode>\intro-outro"
   ```

   2026-10-02 實際執行——抽 16 kHz mono WAV：

   ```text
   ffmpeg -v error -y -i "<ep>/C5497.MP4" -vn -ac 1 -ar 16000 -c:a pcm_s16le "<ep>/intro-outro/C5497.16k.wav"
   ```

   2026-10-02 實際執行——Memo bundled runner（兩次都是這條，只換 `<wav>`／輸出路徑／prompt）：

   ```text
   E:\nakama\.venv-v2\Scripts\python.exe scripts/podcast_subtitle_v2_evidence.py run-memo-bundled --memo-runner "C:/Users/Shosho/AppData/Local/Programs/Memo/resources/addon/whisper/bin/gpu/main.exe" --memo-model "C:/Users/Shosho/AppData/Roaming/Memo/models/ggml-large-v2.bin" --input-wav <wav> --gpu 0 --language zh --prompt "<proper nouns from the script>" --max-context 0 --max-len 0 --output <srt> --stdout-output <txt> --stderr-output <txt> --receipt-output <json>
   ```

   - 第一次：`<wav>` ＝ `C5497.16k.wav`，輸出 `C5497.memo.{srt,stdout.txt,stderr.txt,execution.v1.json}`；
     receipt 記的 prompt 是 `不正常人類研究所 修修 葳格國際學校 總校長 李海碩 海碩哥 Minerva University Anthropic AI agent 募資 電子報`。
     片尾跑到 172s 就連續 `failed to generate timestamp token - skipping one second`、尾段掉字。
   - 重跑片尾：先切子音檔（2026-10-02 實際執行）

     ```text
     ffmpeg -v error -y -ss 164.0 -i C5497.16k.wav -c:a pcm_s16le outro.from164s.16k.wav
     ```

     再跑同一條 Memo，輸出 `outro.memo.{srt,stdout.txt,stderr.txt,execution.v1.json}`；receipt 記的
     prompt 是 `不正常人類研究所 YouTube 頻道 Apple Podcast Spotify 訂閱 留言 分享`。這支的時間
     要 +164.0s 才是原檔時間，而且只剩整秒，**只拿文字、不拿時間**（見坑 2）。

3. **faster-whisper large-v3 word timestamps**（時間軸唯一來源＋第二份文字）。2026-10-02 實際執行
   （Python，`.venv-v2`）：

   ```python
   from faster_whisper import WhisperModel
   m = WhisperModel("Systran/faster-whisper-large-v3", device="cuda", compute_type="float16", revision="edaa852ec7e145841d8ffdb056a99866b5f0a478")
   segs, info = m.transcribe(wav, language="zh", word_timestamps=True, vad_filter=False, condition_on_previous_text=False, initial_prompt="<proper nouns>")
   ```

   每個 segment 的 start／end／text 加上 `words[]`（start、end、word、probability；檔內鍵名是 `p`）
   存成 `intro-outro/C5497.faster.words.json`。

4. **Qwen3-ASR tie-breaker**：只對來源打架的短片段。2026-10-02 實際執行——切 clip：

   ```text
   ffmpeg -v error -y -ss <a> -to <b> -i "<ep>/intro-outro/C5497.16k.wav" "<ep>/intro-outro/clip_<name>.wav"
   ```

   再跑（Python，`.venv-v2`，**不掛 forced aligner**）：

   ```python
   import torch; from qwen_asr import Qwen3ASRModel
   m = Qwen3ASRModel.from_pretrained("Qwen/Qwen3-ASR-1.7B", revision="7278e1e70fe206f11671096ffdd38061171dd6e5", dtype=torch.bfloat16, device_map="cuda:0", max_new_tokens=256)
   r = m.transcribe(audio=clip_wav, language="Chinese"); text = r[0].text
   ```

   2026-10-02 跑了四個爭議點各一段：`clip_cue5`／`clip_hongli`／`clip_laibin`／`clip_xiejiao`（各數秒）。

5. **裁決**，寫 `$io\intro-outro.adjudicated.json`。`pieces` 直接貼步驟 1 的輸出（改成具名物件）；
   每句的起訖秒取 faster-whisper 的 segment start／end（由 word timestamps 推得；一句跨兩個 segment
   時合併相鄰 segment）——用的是**來源檔**秒數，不是 timeline 秒數；`note` 寫文字來源與理由，
   空字串代表 Memo 原文直接採用。規則見下方「裁決規則」。

   ```json
   {
     "episode_id": "<episode-id>",
     "timeline": "<timeline>",
     "pieces": {
       "P1": {"tl_start": 3, "tl_end": 705, "src_start_frame": 292, "src_fps": "30000/1001"}
     },
     "cues": [
       {"piece": "P1", "src_start_sec": 15.92, "src_end_sec": 18.94,
        "text": "每集節目我都會邀請到一位不太正常的來賓",
        "note": "Memo 漏字；FW 一些／Qwen 一個／講稿 一位／呂冠緯集同句 一位 → 一位"}
     ]
   }
   ```

6. **來源秒數 → timeline 幀**（純計算，不碰 Resolve）：

   ```powershell
   E:\nakama\.venv-v2\Scripts\python.exe scripts\resolve_subtitle_rebuild.py map-cues `
     --input "$io\intro-outro.adjudicated.json" --out "$io\intro-outro.cues.json"
   ```

   夾進剪輯段後變成零長度的句子（落在被剪掉的 take）、彼此重疊的句子都會被拒絕（exit 2）。

7. **先在拋棄式副本演練，再上正式 timeline**：

   ```powershell
   E:\nakama\.venv-v2\Scripts\python.exe scripts\resolve_subtitle_rebuild.py rebuild `
     --project "<project>" --timeline "<timeline>" `
     --add-cues "$io\intro-outro.cues.json" --out-dir $io --scratch
   E:\nakama\.venv-v2\Scripts\python.exe scripts\resolve_subtitle_rebuild.py rebuild `
     --project "<project>" --timeline "<timeline>" `
     --add-cues "$io\intro-outro.cues.json" --out-dir $io
   ```

   兩次都要印 `VERIFIED`。`--scratch` 在 duplicate 出來的 `zz_scratch ST1重建 … 可刪` 上跑完即刪；
   正式那次先 duplicate 出 `<timeline> 備份 ST1重建前 <MMDD-HHMMSS>`，最後 `SaveProject`。
   Exit code：`0` 每一句起訖幀＋文字都和計畫一致；`1` ST1 已被清空／改寫但結果不符 → 從備份 timeline
   還原；`2` 前置條件不符而中止，ST1 沒動過（照訊息處理後重跑）。`--out-dir` 會留下
   `st1-rebuild.<timeline>.rNNN.srt` 與 `.pre-snapshot.json`（重建前 live 快照，審計紀錄）。
   timeline 必須只有一條字幕軌、起點 frame 0，否則 exit 2：append 只落在 ST1、seal 會合併所有字幕軌，
   而 2026-10-02 驗證過的只有起點 0 的 timeline。

8. **inspect 交叉驗**：跑下一節的 `podcast_editorial_master.py inspect`，`subtitle_cue_count` 必須等於
   「重建前句數＋新增句數」（2026-10-02：4156＋69＝4225）、`timing_qc` 全 0、timeline uid 不變。
   然後交給修修看——片頭片尾字幕一樣在 Editorial Master approval 的範圍內。

9. **之後的單句文字修正**（Resolve API 改不了既有字幕 item 的文字，只能走同一條重建）：

   ```powershell
   E:\nakama\.venv-v2\Scripts\python.exe scripts\resolve_subtitle_rebuild.py rebuild `
     --project "<project>" --timeline "<timeline>" --out-dir $io `
     --fix "185351=叫 Ethos, Pathos, Logos=>叫 Ethos Pathos Logos"
   ```

   格式是 `<起始幀>=<live 原文>=><新文字>`，可重複（上例是 2026-10-02 去掉正片一句的標點）。
   **不要再傳 `--add-cues`**：第一次重建後 live ST1 已含片頭片尾，同一份 cues 再加一次會被重疊檢查擋下。
   live 原文對不上也會擋（exit 2）——代表修修已經改過那句，先重讀現況再下修正。

10. **seal 前必做：長句複查＋書名號**（修修 2026-11-13，20261111 李惠貞：「有一些句子太長，沒有分段好；
    書名沒有用括號括起來」）。正片的長句在建專案時已經切過（見〈太長的字幕在建專案之前切好〉），
    這裡處理後來才出現的（片頭片尾、他手改過的句子）與《》。`podcast_editorial_master.py inspect`
    輸出的 `long_cues` 會列出 live timeline 上還太長的句子，seal 前逐句看過；切開後只超出一點、讀起來通順的半句可以留。

    - **《》**：照 [[feedback_subtitle_house_style]]，只在提到書名本身時加（「並不是《成為自由人》」），
      「成為自由人之後」這種當事件用的不加。先從本集 Vault 參考資料收書名清單，再掃 live ST1 文字＋
      `這本／新書／叫做` 等語境找漏網的，用 `--fix` 補。
    - **長句**：`long_cues` 列出的都切。切點優先順序：兩人對話的 ` -` 換人處 → 原有空格（Memo
      的停頓）→ jieba 詞邊界；一律挑**錄音裡真的有停頓**的位置（Qwen3-ForcedAligner 對該句原音做
      forced alignment，revision 同 S5），且不可切開辭典詞（「公｜部門」「盡｜量」「中山女｜高」都是
      2026-11-13 第一版切出來的錯）、不可切開英文專名（Shopping Design）、不可落在《》內。
      切出的每段至少 0.5 秒。自動結果逐條人眼看過，不順的手動指定切法。
    - 上軌用 `rebuild --split-file <splits.json>`：`{"timeline", "splits":[{"start","old",
      "parts":[{"start","end","text"}]}]}`，parts 必須剛好鋪滿原句的起訖幀；同一句不可同時 `--fix`。
      可和 `--add-cues`、`--fix` 同一次重建，一樣先 `--scratch`。

**裁決規則**

- 文字以 Memo bundled runner（large-v2）為底，逐句對照 faster-whisper large-v3 與講稿；來源打架的
  短片段才拉 Qwen3-ASR（`Qwen/Qwen3-ASR-1.7B` revision `7278e1e70fe206f11671096ffdd38061171dd6e5`，
  `language="Chinese"`）當 tie-breaker。
- **口說版優先**：修修錄音時會即興，講稿只是參考（2026-10-02：口說的「以及」、多說的「精英」都照口說）。
- **專有名詞照講稿**（2026-10-02：葳格、臉友、研究所——ASR 聽成「威革」「連友」「救所」）。
- Memo **漏掉的字只在兩個以上來源支持時才補**（2026-10-02：「一位」有講稿＋呂冠緯集同句兩個來源；
  faster-whisper「一些」、Qwen「一個」各只有一個）。
- ASR 分不出的同音字照講稿用字（2026-10-02：「妳」）。
- 只上剪輯裡留下的那個 take（重錄時前一個 take 不在 timeline 上）。
- 格式跟上一集已 seal 的 `master.srt` 一致：不留標點；半形英數與中文之間加空白
  （規則同 `shared.subtitle_finalize.space_han_latin`）。
- 每句的來源與理由寫進 `note`。

**踩過的坑**（DaVinci Resolve Studio 21.1.0.14，2026-10-02，20260722 李海碩）

1. **機位檔幀率 ≠ timeline 幀率**：每段用
   `tl_frame = tl_start + round(src_sec × 30000/1001) − GetSourceStartFrame()`，再夾在該段內。
   為什麼：`GetSourceStartFrame()` 是來源幀（29.97），`GetLeftOffset()` 是 timeline 幀（30），
   混用會整段錯位；誤用 30 算，片尾 191.78 s 那句就晚 5 幀。
2. **Memo 在這支短檔上退化**：連串 `failed to generate timestamp token - skipping one second`、
   尾段掉字；切子音檔重跑文字完整，但時間戳只剩整秒。為什麼：時間軸改取 faster-whisper word
   timestamps，Memo 只供文字。
3. **SRT 的 `MediaPool.AppendToTimeline` 一律落在字幕軌 1 既有內容之後**：傳 item 本身 → 接在 ST1
   最後一句結尾；傳 clipInfo dict → 接在 timeline 結尾；`recordFrame`／`trackIndex` 被忽略；鎖住 ST1
   → 回 True 但什麼都沒放。為什麼：intro 字幕插不到正片字幕前面，唯一精確的做法是「快照 live ST1
   （起訖幀＋文字，含修修手改）→ 合併 → `DeleteClips` 清空 ST1 → append 一份絕對時間 SRT（空軌從
   frame 0 起算）→ 逐句驗證」，動手前一定先 `DuplicateTimeline` 備份、先在 scratch 副本演練。
4. **`DuplicateTimeline` 之後 Resolve 可能把副本設成 current timeline**，而 `SetCurrentTimeline` 在 UI
   忙或有對話框開著時會靜默回 None，接著 `DeleteClips` 就失敗。為什麼：腳本在清空前比對 current
   timeline 的 uid，對不上就 exit 2、ST1 不動——先關掉 Resolve 的對話框、點一下目標 timeline 再重跑。
5. **修修會在重建後直接在 Resolve 改字幕（文字或時間），live 狀態才是權威**。為什麼：每次重建都必須
   重讀 live ST1；不可拿舊快照（包括 `--out-dir` 裡的 `.pre-snapshot.json`）重建，否則會無聲洗掉他的手改。

### S7E 片頭片尾剪輯與音樂（修修 2026-12-04 定案，20261128 毛巾）

**預設由我剪**（修修 2026-12-04）：他錄好 raw 片頭片尾、剪好正片、說「剪好了」之後，我把片頭片尾剪好、
放到完整節目前後、配音樂，再上字幕（見〈S7 停點〉）。要等他說剪好了才動手：下面的放法是複製出
「含片頭片尾」timeline、把整段正片整體後移，他之後在原 timeline 上的剪輯不會跟過去。
規則是從 8 集舊 timeline 機器實測出來、再由他口頭定案的。數字與量法的細節記在
`memory/claude/reference_podcast_intro_outro_music_rules.md`。**不要開舊 project 複製 clip**，照下面做。

**剪 raw**

- 依 TaskNote 講稿把 raw 切成段（P1…Pn、OUT），NG take 只留最後一次。
- **拍手要挑掉**：修修的錄影協議是「拍手 → 段首重唸」。用 youtube-rough-cut 的偵測器
  `agents/brook/youtube_video/rough_cut/claps.py` 的 `detect_file()` 找拍手，把拍手和它前面的 NG 一起剪掉，
  不要自己用能量門檻另寫一套（2026-12-04 就是這樣漏掉一堆拍手）。
- 放法：`DuplicateTimeline` 成 `<timeline> 含片頭片尾`（原 timeline 不動）→ 清空 V1／A1／ST1 →
  片頭段、整段正片（整體後移）、片尾段依序 append → ST1 用絕對時間 SRT 重建。Resolve API 沒有 ripple，
  只能清空重放。29.97 機位放 30 timeline 時長度依時間換算後取整（src × 1.001 無條件捨去）。
- 片頭片尾人聲 +4.1 dB。
- **每個剪點前後都要留氣口**（修修 2026-12-18：「jump cut 之後沒有留足夠的空間，至少要 3 到 5 個 frame」）：
  入點放在開口前 4–5 格、出點放在講完後 4–5 格。開口／講完的位置用原始機位音軌的 10 ms 能量包絡找，
  不要直接拿 ASR 時間戳（faster-whisper 在機位檔上會早 0.3–0.8 秒）。緊鄰剪點有換氣聲時才少留一點。
- **片頭最後一句和正片之間留 1 秒**（修修 2026-12-18：「intro 跟主要節目中間……留個 1 秒是合理的做法」）：
  片頭最後一段的出點＝講完後 1 秒（用原機位的 room tone，不要塞黑場）。

**片頭**

- **音樂第 0 格先出，畫面從第 0 格用 14 格淡入，人聲約 0.5–0.6 秒進**（修修 2026-12-18 在 20261218 傑克飛
  手改：P1 拉到第 0 格、加 14 格溶入；比 2026-12-04 的「第 15 格畫面才進」更早）。Resolve API 加不了影像轉場
  （`AddTransition` 對 Cross Dissolve 一律回 None），用 `SetFades({"FadeIn": 14})` 做淡入——第一格之前沒有畫面，
  效果等於從黑溶入；音訊照樣加 14 格 `Cross Fade 0 dB`。
- 片頭音樂放 A2 第 0 格，底音量 −17.647 dB；**開頭到人聲進來前比較大聲**（約 −3.9 dB），人聲一進就壓回底音量。
  API 寫不了音量關鍵格，做法是把音樂拆兩段：`0–14` 設 −3.9 dB、`14–結尾` 設 −17.647，接縫加 4 格
  `Cross Fade 0 dB`（alignment center）。
- **片頭音樂用固定的 5 分 21 秒長版**（2026-12-18 起）：
  `F:\Project Files\Assets\Music\Upperbeat\俏皮\excusez-moi-intro-remix-5m21s-0dB.wav`
  （旁邊同名 `.json` 記接點與做法）。**一段從第 0 格放到底，中間不接**；正片開始後 90 格開始淡出、
  210 格淡完（`SetFades({"FadeOut": 210})`，clip 結尾＝正片起點＋300 格）。片頭最長可到約 5 分 10 秒。
  - 為什麼不再用 4847 格 Compound：它只有 2 分 41 秒，片頭一長就得拆兩段再接，2026-12-18 第一版讓第二段
    從曲子開頭重來，拍子和段落都對不上，修修一聽就聽出接縫。
  - 這個檔是**原始 Compound 的 0 dB 音量**（32-bit float，峰值 +2.4 dBFS 不會削峰），用法跟 Compound 一樣設
    −17.647。不要用同資料夾沒有 `-0dB` 的那個檔：那是從修修的 Timeline 8 算繪出來的，已經含 −17.647 dB，
    再設一次會小 18 dB（2026-12-18 就這樣放錯，算繪純音樂量到底音量 −46 dB，正常是 −28.5）。
  - 長版怎麼做的（要再做別首時照這個）：算繪 Compound 成無損音訊 → librosa 抓拍點（90 BPM）與每拍 chroma／MFCC
    → 自相似矩陣找出整段重複（這首第 108–187 拍與第 28–107 拍幾乎相同，差 80 拍＝53.327 秒，波形相關 0.996）
    → 在重複段裡挑兩份差異最小、又有起音蓋住的拍（第 175 拍，差 −31 dB）→ 起音前 5 ms 接回 80 拍前，40 ms
    交叉淡化，重複三次，結尾保留原曲收尾。驗收：接點前後拍距和全曲一樣、接點前後 1 秒與原曲同位置差 −60 dB。
  - Resolve 21 的 AI Remix 修修找不到入口（2026-12-18），不要叫他用。

**片尾**（全部對齊歌曲結尾；歌曲結尾＝timeline 結尾）

1. 量「拜拜」那個字結束的 timeline 格：從原始機位音軌找最後一段高於底噪 12 dB 的 10 ms 窗格。
2. 音樂結尾＝拜拜＋126 格；最後 126 格是拉高段（約 4.2 秒、+10 dB），接縫正好在拜拜。
   做法同片頭：mp3 拆兩段，本體 −25 dB、開頭 69 格 `Cross Fade 0 dB`（alignment right）淡入；拉高段在 Resolve 設 −16.0 dB
   （實際量到 −14.6，因為原曲尾巴本身會往下掉），接縫 12 格 crossfade。
3. **畫面切在歌曲結尾前 80 格**——那是一記重拍，切點跟音樂拍點走，不跟拜拜走（拜拜→切點各集 35–50 格不等）。
4. Resolve 把 mp3 當 23.976 fps，長度一樣會取整：拆段時挑「換算成 timeline 格幾乎是整數」的 src 起點，接縫才對得齊。

**驗證**：用聽的不準，要算繪純音樂來比。`SetTrackEnable` 不影響算繪，要逐一 `SetClipEnabled(False)` A1 的 clip，
算繪 mp4／H264（這台 Wave 格式拿不到 codec），量完復原、`SaveProject`。舊集 timeline 上的音量關鍵格
`GetProperty("AudioVolume")` 讀不到，DRT 搬 Compound 也不會帶走，只能用算繪比對看出來。

### Editorial Master：approval → inspect → seal → verify

Human approval 之前只能 `inspect`，不得自行傳 `--human-approved`。核准後 exact exporter route 是：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe `
  scripts\podcast_editorial_master.py inspect "<episode>" --project "<project>" --timeline "<timeline>"
E:\nakama\.venv-v2\Scripts\python.exe scripts\podcast_editorial_master.py status "<episode>"
E:\nakama\.venv-v2\Scripts\python.exe `
  scripts\podcast_editorial_master.py seal "<episode>" --project "<project>" --timeline "<timeline>" `
  --human-approved --approved-by "<human-id>"
E:\nakama\.venv-v2\Scripts\python.exe `
  scripts\podcast_editorial_master.py verify "<episode>" --project "<project>" --timeline "<timeline>" --live
```

第一次 `status` 回 missing／exit 1 是可觀察的 pre-seal 狀態；seal 後再跑 `status` 必須是 ready／exit 0，
再用 `verify --live` 比對當前 Resolve Timeline。`seal` 自動重開 official Stage 5 handoff；不得手寫 lineage。
完成時固定驗證 `master.mp4`、`master.srt`、`timeline-snapshot.json`、`EDITORIAL-MASTER.json` 四件，receipt
最後寫入。既有不同 bytes、wrong episode、Timeline UID drift 或 hash drift 必須停止，不能 rerender 覆蓋。

**seal 前人工掃一次 `master.srt` 有沒有殘留標點**（2026-09-04 20260901 蘇予昕漏網：`inspect` 的
`timing_qc` 只查時間軸——非正時長、超出 timeline、重疊——不查文字內容，house style「不留標點」
沒有自動化把關）。4480 條 cue 裡 5 條連續 cue（01:23:42–01:24:04）用了半形逗號＋全形句號，明顯繞過
了 Memo 文字風險掃描員（當時寫的是 `agents/brook/podcast_subtitles/adapters/correction.py` 的
house style；該檔屬舊 Subtitle V2，已於 2026-11-13 移除）該有
的清理，原因待查——這一集發生在使用者事後於 Resolve 手動補救／調整過的區段附近，懷疑跟繞過正常
correction pass 的手動編輯有關。此集已 seal（ADR-064 不可變），這次先不補救；**換集時**：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe -c "
path = r'<episode>\editorial-master\v1\master.srt'
text = open(path, encoding='utf-8-sig').read()
full, half = '，。、；：？！', ',.;?!'
for b in text.strip().split('\n\n'):
    lines = b.splitlines()
    if len(lines) < 3: continue
    body = '\n'.join(lines[2:])
    if any(ch in body for ch in full + half):
        print(lines[1], '|', body)
"
```

**不要用 bash `grep` 查多位元組 CJK 字元類**（`[，。、；：？！]` 這種 pattern 在非 UTF-8 locale
下會逐 byte 誤判，2026-09-04 就因此誤報過 3491 筆假陽性——一定要用上面這種 Python UTF-8 解碼的版本，
且只掃 SRT 的文字行、不要連 timestamp 行的逗號（`00:00:00,000`）一起算進去）。列舉用的「、」
（「國中、高中、大學」）不算違規；其餘任何標點都是清理沒跑到，seal 前先處理，不要留到封存後才發現。

### 封存後的先後順序（修修 2026-12-04 裁決）

> 「Editorial Master 確定之後，最緊要的是做標題、節目敘述以及 MP3，我要先上傳到 Podcast 平台上面；
> 接下來才是 export MP4 跟做封面。」

封存＋`verify --live` 一過，**同一輪、不問**，第一批三件平行：

1. **MP3**——直接從 `master.mp4` 抽，不等 Resolve 算上傳版 mp4（mp4 要算十幾分鐘，mp3 一分鐘）：

   ```powershell
   E:\nakama\.venv-v2\Scripts\python.exe -c "import sys; sys.path.insert(0,'.'); from pathlib import Path; from scripts.publish_prep import _extract_podcast_mp3, _master_media; ep=Path(r'<episode>'); print(_extract_podcast_mp3(_master_media(ep), ep/'final'/(ep.name+'.mp3')))"
   ```

   之後 `publish_prep --cut full` 會再抽一次同一份（原子覆寫、內容相同），不衝突。
2. **節目敘述（description）**——**跟標題無關，不要等標題**。開頭就是本集 TaskNote `## Intro` 講稿，
   去掉第一段固定開場（「大家好！歡迎收聽…」），從「今天邀請到的來賓…」那段起**原文照放**；接著是
   章節（`author_chapters.py --cut full`，切章是語意工作，派 subagent 讀完整 master.srt）；最後是固定段，
   用 `agents/usopp/video_description.py` 的 `load_footer()`（2026-12-04 起範本的訂閱連結已改指 Podcast
   頻道、IG／FB 分行，跟 20261118 楊智鈞上架版一致；改之前的範本指向主頻道，不要拿更早的集數描述當範本）。
   落檔 `<episode>\final\description-full.txt`；release 登錄後再寫進 packaging 頁（見〈完整節目描述不等 packaging〉）。
   Outro 講稿若答應「連結放在敘述區」（來賓的諮詢、講座、新書連結），那些網址**我沒有**——列出來問修修，
   不要猜、不要留 `{{TODO}}` 上架。
3. **標題**——`title-brainstorm --cut-id full` → emit，標題先出、先回報。

第二批：上傳版 mp4（`publish_prep --cut full`，碰 Resolve）與封面（`thumbnail-brainstorm`）。
精華開採不依賴以上任何一件，封存後就可以同時開跑。

**FB 宣傳貼文**（修修 2026-12-19：「我希望我介入的次數是 0」）——分兩段：

**先建剪輯對應表（序列·Resolve·唯讀）**：`scripts/build_conform_map.py "<episode>"`，產
`editorial-master/v1/conform-map.v1.json`。逐字稿要靠它把字幕對回麥克風軌判講者，沒有它
`run_transcript_prose.py` 直接報錯（20261218 傑克飛實況：封存兩天後才發現沒有這份檔）。它從開著的
Resolve 讀 Master timeline，不改任何東西，但 Resolve 一次只能做一件事，所以排進 Resolve 的序列
（封存後、`publish_prep --cut full` 的前或後），不要丟給背景 subagent。短片線也要這份檔，建一次
兩邊都用；已經有就跳過。

**完整節目的標題定了（`final/title-full.txt` 出現）就派一個背景 subagent**，不碰 Resolve、不碰 GPU，
跟精華開採平行：

1. `scripts/run_transcript_prose.py "<episode>" --guest <來賓>` 產 `transcript_prose.md`（已經有就跳過）。
2. `/social-post`：從定方向一路做到 `repurpose/fb.md` 與 `social_brief.md`，方法都在那份手冊裡。
3. 配來賓的照片，見〈來賓的照片〉。要用內建瀏覽器，所以由這個 session 在草稿寫好後做。

等標題，是因為貼文的方向和第一行都是他定的那個標題；講稿寫完到標題定案通常不到兩小時。

**全程不問他**：不問主軸、不問要不要看草稿。做到貼文出現在 `/bridge/social-post/<集數資料夾名>`
為止，集數頁「FB 宣傳貼文」那一列會變成輪到他。他在那一頁讀完、改完、填 EP 編號按「定稿」，carousel 就由 Bridge 在背景開工
（修修 2026-12-20：「Carousel 就等我看過貼文再做」；2026-12-22：「定稿鈕直接開工」）。要發的圖也在那一頁選：定稿封面、他與來賓各三張
原始機位的全圖（S0.1 挑好的表情格）、他放在集數資料夾最上層的照片都會自己出現，不用另外準備，
也不要去搬他的照片。排在封存之後而不是「剪好了」那一刻，是因為逐字稿與出處檢查都要對封存後的
`master.srt`——他剪掉的話不能被引用。

#### 來賓的照片

貼文講的是來賓以前的故事，圖片區本來只有錄音室的畫面（修修 2026-12-25 要加的）。草稿寫好後，照每個
重點找一張看得到那件事的照片：當時的作品、工作的地方、做出來的東西。

1. **先用來賓給的。** 寄訪綱時已經跟他要過（war-room 手冊的對外版開頭），修修收到會放在集數資料夾最上層。
   每一張都打開看，檔案不搬、不改名，只寫說明。
2. **來賓沒給，再從他公開的帳號找。** 帳號在 `AgentOutputs/interviews/<日期>-<來賓>/` 的 `01-足跡地圖.md` 和
   `raw-social/`。以前作品的舊粉專也要查：洪元建那集，公仔和 NBA 漫畫都在他十幾年前的兩個舊粉專。
   用內建瀏覽器開粉專的相簿看縮圖，點進單張，看發文日期和說明對不對得上，再存那一頁最大的圖到
   `repurpose/images/`，檔名 `來賓-<重點編號>-<看得懂的名字>.jpg`。來賓說過不要用的就不用。
3. **不用的照片**：有家人、小孩、粉絲或其他人入鏡的；私人帳號、朋友限定、限時動態。
4. **寫說明** `repurpose/images/.notes.json`，圖片區會顯示 `label` 和 `note`：

```json
{"來賓-2-自費做的公仔.jpg": {"label": "來賓", "note": "重點 2：自費開模做的公仔",
  "source": "<那張照片的網址>", "page": "<粉專或帳號>", "date": "YYYY-MM-DD"}}
```

照片都留在「沒選」那一排，不動 `images.json`，要發哪幾張由他挑。從公開帳號找來的，交付時講明是哪幾張、
還沒問過來賓。

### 定稿後立刻出完整版上傳檔＋上傳字幕（修修 2026-10-26 裁決）

> 「我希望上傳檔以及上傳的字幕，都是在定稿之後就會直接做出來。」

Editorial Master `verify --live` 通過後，**同一輪就跑**完整版 render，不等 packaging、不等選段、
不問：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\publish_prep.py "<episode>" --cut full
```

產出三個檔，**檔名＝episode 資料夾名＝Resolve project 名**（例：`20261021 Kelly Tsai`），不是 `full`，
全部放在 **`<episode>\final\`**——跟封面 `cover-full.png`、`title-full.txt` 同一個上傳包資料夾
（修修 2026-11-13：「為什麼會在 Highlights 裡面？應該在 Final 裡面才對」。2026-11-13 以前的集數在
`highlights\exports\`，不搬，程式仍認得）：

產出順序固定為**音檔先、影像後**（修修 2026-11-27：「音檔的輸出也要放在影像檔的前面」）。
`publish_prep --cut full` 一開始就先抽 mp3，才開始一兩小時的燒字幕 render；這個順序由
`tests/test_full_cut_publish.py::test_full_cut_extracts_podcast_mp3_before_the_video_render` 鎖住。
mp3 一落檔就告訴修修，讓 podcast 平台可以先上，不必等 mp4：

- `<episode>\final\<episode>.mp3`——podcast 平台音檔（320k／48 kHz／stereo），從封存的 `master.mp4` 抽音軌（上傳版 mp4 算到主畫面為止，會少片尾音樂尾巴）
- `<episode>\final\<episode>.mp4`——上傳用影片，Shosho YT 字幕樣式燒進畫面
- `<episode>\final\<episode>.srt`——上傳用 CC，與 `master.srt` byte-identical

**不要為了 podcast 音檔另外叫 Resolve 算純音訊**（Deliver 的 Audio Only／Wave）：2026-11-13 這樣做之後
render 格式卡在非 H264，Editorial Master seal 算出只有聲音的 master.mp4 被擋。修修急著要音檔時，
等 seal 後的 `publish_prep --cut full` 一起出；真的要更早，用 ffmpeg 從 timeline 已有的素材處理，不動
Resolve 的 render 設定。

並登錄 draft Release（YouTube target draft）。這一步碰 Resolve：與 `--materialize`、ST1 重建等
序列執行，不可並行。

⚠️ **`editorial-master/v1/master.mp4` 不是上傳檔**——它是無燒字幕的乾淨母帶，所有衍生（精華／短片／
carousel）的唯一 media/timebase，檔名是 ADR-064 封存契約的一部分，**不可改名**。修修若在播放器看到
「不是 Shosho YT 樣式的字幕」，那是播放器自動載入了同名 sidecar `master.srt`，不是燒進去的
（2026-10-26 20261021 Kelly Tsai 實查：畫面無字幕）。

**完整節目 packaging 不等 seal**（修修 2026-11-27：「至少 package 的發想是可以從現在開始就派上排程去
執行了」）。修修一說「剪好了」（正片剪完、還沒核准，見〈S7 停點〉），就在**同一輪**對 `cut_id=full` 啟動
`title-brainstorm`，跟 S7E 片頭片尾剪輯與字幕、seal 前清理、seal **平行**跑；它不碰 Resolve，不會跟 Resolve 搶。
標題是封存後第一批要交的三樣之一（見〈封存後的先後順序〉），提早開工就能在封存時直接交。
封面照 12-04 裁決排第二批（封存後、跟上傳版 mp4 同批）——但那時只剩出圖：人物去背在開工時就派出去了
（見〈S0.1 開工就派封面素材 subagent〉）。

- 標題發想不需要 master：此時 `master.srt` 還不存在，cite 改指 `subtitle-release/memo-dual-audit-v1/release.srt#N`。
- 封面抽格也不需要 master：素材是原始機位檔，說話者時間取自 release ledger；所以在 S0.1 就做。
- 修修在 Editorial Master 剪掉的段落不可以拿來當標題或封面的依據。核對方法：讀 live timeline V1 上主影片
  各段的 `GetLeftOffset()` 和長度，算出保留了原始錄音的哪些時間範圍；每個 cite 的時間都要落在這些範圍內。
- 若到 Editorial Master receipt 驗證成功時還沒啟動，**立刻**啟動——這是自動下一步，不是要另外徵詢的新工作。

**不要問「要不要現在開始」**（2026-09-04 20260901 蘇予昕 agent 在這裡多問了一次；使用者回饋是每一步
都問會累，這裡本就不該是決策點）。它和 S8 miners **沒有先後**（見下方 §S8F 派工圖；
`scripts/episode_fanout_status.py` 也是這樣派：「完整版跟 miners 沒有先後關係」）。產生完整節目的三組
title／thumbnail／description 草稿，這一步不依賴 Highlight winner；評審可與 S8 並行，未核准不得進完整節目發布，但不得阻塞 Highlight mining。

作者／新書訪談的完整節目封面，若有可驗證書封，必須使用 N1 的暗色書封中景；詳細參數以
`thumbnail-brainstorm` 為準。

Editorial Master 驗證成功後，與完整節目 packaging 同時，立即啟用 `highlight-cut` skill，完整執行 Step 1 到 Step 2.4，不得從
`--mining-input` 直接跳 `--validate`。Exact routing 是：

```text
E:\nakama\.venv-v2\Scripts\python.exe scripts\run_highlight_cut.py "<episode>" --mining-input
  -> highlights/mining-input.json
  -> dispatch story/punch/value miners
  -> highlights/miner-story.json
  -> highlights/miner-punch.json
  -> highlights/miner-value.json
  -> E:\nakama\.venv-v2\Scripts\python.exe scripts\run_highlight_cut.py "<episode>" --merge-miners
  -> highlights/candidates.json
  -> blind azhe/kevin/shufen + Renee review
  -> highlights/review_azhe.long.json
  -> highlights/review_kevin.long.json
  -> highlights/review_shufen.long.json
  -> highlights/lens_renee.long.json
  -> review schema/coverage/citation QA
  -> E:\nakama\.venv-v2\Scripts\python.exe scripts\run_cut_shortlist.py "<episode>" --format long
  -> Highlight shortlist review gate
```

三 miners 的隔離 prompt、`podcast-highlight-miner-output-v2` exact schema（long candidates 必須帶完整
`sections` 語意段落與 transition candidates）、official strict merge、四份
review schema 與 QA DoD 以 `highlight-cut` skill 為準（沒有品牌 lens，修修 2026-10-07 拿掉）。Miner/persona inference 是 agent-owned work；中途
不可停下詢問使用者。Mechanical miner merge 已由 `--merge-miners` 實作；persona dispatch 仍由
subscription subagents 執行。若環境無法產生 exact reviews，必須回報
`HIGHLIGHT_PERSONA_REVIEW_NOT_IMPLEMENTED`，不能把缺少 review files 冒充成 shortlist gate。

只有 `run_cut_shortlist.py --format long` 成功產出完整表後才停；只列 candidates，不替使用者選 IDs。
表只在 Vault：`AgentOutputs/interviews/<訪談日>-<來賓>/NN-選段報告.md`（命令最後一行印出路徑）。
交給修修的是**這個 Vault 路徑**，不是 footage 磁碟上的任何 `.md`——要他讀、要他決定的文件一律在
Vault（修修 2026-10-05）。長片與短片挑到同一段沒關係（修修 2026-10-07：「我不在乎長精華跟短精華
有沒有重疊」），不要替他排除。

收到 winner IDs 後：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\run_cut_shortlist.py "<episode>" --pick <ID1,ID2,...>
E:\nakama\.venv-v2\Scripts\python.exe `
  scripts\run_highlight_cut.py "<episode>" --materialize
```

### 完整節目描述不等 packaging（修修 2026-11-27）

> 「寫節目的 description 也是可以平行去處理的事情，在我的 Editorial Master 確定之後就可以開始做了，
> 根本不需要等到 Packaging 確定才開始跑。」

Editorial Master **seal 並 `verify --live` 通過的同一輪**，與 packaging、選段平行開工，不要問
（它是〈封存後的先後順序〉第一批三件之一）。

為什麼可以：YouTube 描述由四段組成：hook、章節時間戳、本集引用、固定頁尾。這四段都不需要 packaging 核准。
舊流程是 gate 核准後才由 Bridge 背景自動生成，原因只是 `generate_description_draft` 會先讀 `approval.json`
拿「已決定的標題」，而這個標題只拿來提醒 hook 不要重複它。另外，`ensure_description_draft` 看到
release target 的 description 已經有內容就保留，所以先寫進去，之後核准也不會覆寫。

做法：步驟 1–2 封存後立刻做，組好的全文先落檔 `<episode>\final\description-full.txt`；release 與
YouTube target 要等第二批 `publish_prep --cut full` render 完才登錄，登錄後才把同一份寫進 release（步驟 3 最後三行）。

1. **切章節**（語意工作，agent 自己做）：讀 `editorial-master/v1/master.srt`，切出 3 章以上，首章 0:00，
   每章至少 10 秒，`t0` 用成品時鐘。用 `author_chapters.py` 驗證並落檔：

   ```powershell
   E:\nakama\.venv-v2\Scripts\python.exe scripts\author_chapters.py "<episode>" --cut full --duration-sec <master 秒數> < chapters.json
   ```

2. **描述開頭＝修修的 intro**（修修 2026-11-27：「你的 description 的前面介紹，其實就可以用我的 introduction 就好了」）：
   - 取本集 TaskNote〈後製與上架〉`## Intro` 裡固定開場段之後的全部段落，也就是來賓介紹到結尾鉤子，原文照搬。
   - 不另外生成 hook，也不套 `validate_description_hook` 的 200–320 字上限：那條上限是管 AI 寫的稿，
     這段是他自己定稿、錄過音的文字。仍然要跑 `shared.ai_slop.slop_hits` 確認沒有 AI 腔。
   - 他的 intro 還沒寫好時，才退回自己寫 hook：1–4 段、約 200–300 字，直接進入內容，不要「這集我請到…」，
     不重述標題，要過 `validate_description_hook`。之後 intro 定稿了，就換成 intro。
   - **排版：照手機閱讀斷短行**（修修 2026-12-18，20261218 傑克飛上 Podcast 平台的定稿）。
     原話：「整個句子斷行的地方比你的還短……這樣用手機閱讀起來比較不會全部擠在一起。」只動換行，不動字：
     - intro 拆成**一句一段**：在每個「。」「！」「？」後面斷開；一句太長、中間有「；」接下一個獨立的意思時，
       也在「；」後面斷開。兩句都很短、意思連在一起，可以留在同一段
       （他的定稿：「這集節目他分享了這一路上的心法。他是怎麼先從身邊的人脈找客戶……」同一段）。
     - **段與段之間空一行**（修修同日補充：「在每個段落中間都要加一個空行」）。課程推廣那兩行（連結＋折扣碼）
       是一組，中間不空行，跟 intro 之間空一行。
     - 區塊之間空**兩行**：intro、來賓連結、報名／優惠連結、章節、固定段、hashtag 各是一塊。
     - 來賓給的連結放在 intro 之後、章節之前，一組連結一塊（標題一行＋網址各一行）。
     - 最上面的課程推廣（例：「👉《AI Agent 訓練營》課程…」＋折扣碼）是他自己加的，我不寫。
     - `build_description()` 目前用一個空行接區塊、照搬 intro 的段落，產出的不是這個格式；組好後要照上面重排，
       再寫進 release。
3. **組裝並寫進 release**：

   ```python
   import sys, json; sys.path.insert(0, ".")
   from pathlib import Path
   from agents.usopp.video_description import (validate_description_hook, resolve_chapters,
       load_citations, build_description, load_footer)
   from shared.release_store import get_release, update_target
   ep = Path(r"<episode>")
   hook = Path("intro-guest-paragraphs.txt").read_text(encoding="utf-8")  # 修修的 intro；退回自寫時改用 validate_description_hook(...)
   pkg_path = Path(r"<vault packaging dir>/packages.json")  # 標題還沒 emit 時不存在，引用段先空著
   cites = load_citations(json.loads(pkg_path.read_text(encoding="utf-8")), "full") if pkg_path.exists() else []
   desc = build_description(hook, resolve_chapters(ep, "full"), cites, load_footer())
   (ep / "final" / "description-full.txt").write_text(desc, encoding="utf-8")
   # ↓ release 登錄之後才跑
   target = next(t for t in get_release(ep.name, "full")["targets"] if t["platform"] == "youtube")
   assert not (target.get("description") or "").strip(), "已有描述（可能是修修手改的），不要覆寫"
   update_target(target["id"], description=desc)
   ```

   有一個子步驟失敗（例如 hook 被 `validate_description_hook` 退回），只重做那一步。
4. 交給修修時告訴他描述已經在 `/bridge/publish/<episode>/full`，可以直接改。packaging 核准後如果他換了
   標題，回頭看一次 hook 有沒有跟新標題重複；有就改 hook，不用整份重寫。

## S8F — 「定稿了」＝派工令（修修 2026-09-10 裁定：沒有按鈕）

> 「完整版定稿之後，我不會按一個按鈕，我會直接跟你說已經定稿了。**現在不要有按鈕可以按了**，
> 我要直接跟你講，這樣我可以看到你是不是直接開始派工去做平行的工作。」

**觸發是一句話，不是一個 UI 動作。** 他說「定稿了」「完整版定稿」「這集可以了」——語意到了就開工。
**不要回問「要開始了嗎」**：那句話本身就是命令（同 §Standing authorization 那條血淚，
2026-09-04 已經犯過一次）。第一件事是開工，不是確認。

### 開工第一件事：算清楚這一集現在在哪

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\episode_fanout_status.py "<episode>"
```

唯讀。它會把 Editorial Master、開採、兩個格式的盲審與選段、每一支 cut 的
標題／封面／匯出／release target、carousel 全部列出來，最後印**這一輪該平行派什麼**。

**先跑它再派工**，不要憑印象——2026-09-10 實測第一次跑就抓到三支短片完全沒有標題
（`標題 0/1`），而我當時已經以為那一集收完了。它也懂兩件容易搞錯的事：
短片要 1 條標題不是 5 條、短片不做封面；已經挑完的格式即使盲審綁定過期也不用重跑
（那是歷史，不是待辦）。

### 開工前 30 秒：只驗一件事

```powershell
E:\nakama\.venv-v2\Scripts\python.exe -c "import sys; sys.path.insert(0,'.'); from agents.brook.script_video.editorial_master import EditorialMasterRequest; print(EditorialMasterRequest(r'<episode>', expected_episode_id='<episode-id>').open().identity())"
```

Editorial Master 開得起來＝定稿是真的。開不起來就**立刻**回報缺什麼，不要往下派工——
整條線的 lineage 都綁在它身上，錯的 master 派出去是六支白工。

### 派工圖（哪些真的能平行，哪些只是看起來像）

```
修修說「剪好了」（正片剪完；還沒核准、還沒 seal，見〈S7 停點〉）
 │
 ├─【平行·不碰 Resolve】完整節目標題（S7P）—— 立刻開工，標題先出、先回報
 │     title-brainstorm --cut-id full（cite＝release.srt）→ emit_packages
 │
 ├─ [序列·Resolve] S7E 剪片頭片尾＋配樂 → 片頭片尾字幕 → seal 前清理（長句、《》、標點、中英空格）→ 給他看
 ▼
■ 他看過沒問題＝Editorial Master approval（「定稿了」）→ seal → verify --live
 │
 ├─【第一批·平行】podcast 平台要的三樣（見〈封存後的先後順序〉）
 │     mp3（從 master.mp4 直接抽）＋ description（Intro 講稿＋章節＋固定段）＋ 標題（seal 前還沒出就現在出）
 │     description 寫進 release target，修修在 packaging 頁直接改（見〈完整節目描述不等 packaging〉）
 │
 ├─ [序列·Resolve·唯讀] build_conform_map.py ⇒ editorial-master\v1\conform-map.v1.json
 │     逐字稿與短片線都要它；封存後就建，已經有就跳過
 │
 ├─【標題定了就派·平行】FB 宣傳貼文 —— 一路跑到審核頁，中間不要停下來問
 │     run_transcript_prose → social-post（方向從他定的標題與片頭講稿取）
 │     ⇒ 到 `/bridge/social-post/<集數資料夾名>` **為止**；主軸、要發哪幾張圖，他在那一頁看和選
 │     ■ 他在那一頁按「定稿」→ carousel（`skills/ig-cards/SKILL.md`，從 `repurpose/.final/fb.md` 做），
 │       發 IG 的文案也一起寫好（`references/caption.md`），圖卡的發布頁會帶入
 │       他按定稿＝Bridge 背景開工（ig_cards_autostart），session 不派；Bridge 沒做成，
       fan-out 清單才會列出 carousel，那時由 session 接手
 │     ■ 完整節目傳上 YouTube、貼文有關鍵字之後：設這一集的 Meta 自動私訊（見〈留言轉私訊〉）
 │
 ├─ [第二批·序列·Resolve] publish_prep.py --cut full
 │     ⇒ final\<episode>.mp4（Shosho YT 字幕燒入）＋ <episode>.srt（上傳 CC）
 │
 ├─【第二批·平行】完整節目封面（S7P）—— 一路跑到 gate，中間不要停下來問
 │     thumbnail-brainstorm（吃已 emit 的標題）
 │     cutout 早在 S0.1 開工時就做好了（cutouts_manifest.json）；這裡從 Step 4 出圖開始
 │     ⇒ 到 `/bridge/packaging/<slug>` **為止**；標題／臉／大字他在 gate 上挑，不在對話裡問
 ▼
定稿
 │
 ├─【平行 ×3】miner：story / punch / value          subagent，互相隔離不讀彼此輸出
 │     └─ 每支都要讀完整 SRT，各出 ≥3 long ≥3 short
 ▼
 [序列] --merge-miners → candidates.json（strict merge + validate）
 │
 ├─【平行 ×4】盲審：阿哲 / 凱文 / 淑芬 / Renee lens（沒有品牌 lens）
 │     └─ blind，不讀彼此輸出；三位 persona 覆蓋全部候選，Renee 只長片
 ▼
 [序列] run_cut_shortlist.py --format long ＋ --format short
 │        → Vault 選段報告（長短合併；修修讀的唯一一份，episode 資料夾不另存）
 ▼
■ 停點 1：他在 Bridge 選段頁挑（/bridge/highlights/<ep>，長短各幾支都行，預設三支，順序＝rank）
 │        按「確定」只記錄他挑了哪幾支，不排工作、不輸出
 │
 ▼
 [序列] 邊界打磨 → --materialize（Resolve，單執行緒）
 │
 ├─【平行準備】6 支 cut 的語意工作
 │     長片：**ADR-066**（`run_finished_cut_production.py --semantic-worker handoff`）
 │           手冊＝`longform-cut/SKILL.md`。⛔ 不是 `podcast_highlight_visual_orchestrator.py`（已從 repo 移除）
 │     短片：緊湊化複審／字卡企劃／素材選型（`shortform-director` / `shortform-dp`）
 │     carousel 不在這一批：它等 FB 貼文定稿（見上面貼文那一條），跟選段、精華都沒有先後關係
 │  【序列上軌】每一支輪流進 Resolve
 ▼
■ 停點 2：他在 Bridge 看成片（/bridge/highlights/<ep>/finished，長短各一個分頁）
 │        每一支按「這支可以」，或寫意見按「送出修改」——兩顆都只記錄
 │        要改的照意見改（改動代價查各 skill 的「改動代價表」，不要憑印象整支重跑）
 │
 ├─【平行】某一支「可以」了，就做它的 packaging：title-brainstorm（長片 5 條、短片 1 條）
 │  [序列] emit_packages；長片再 [序列] thumbnail-brainstorm（封面 3 個包，短片不做封面）
 ▼
■ 全部「可以」了，他在同一頁按「用 Resolve 輸出 N 支成品」並確認
 │   Bridge 依序 render → 登錄 Release → 套上已選的標題封面 → 寫描述草稿
 │   ⛔ 精華的 publish_prep 不要自己跑：那顆鈕就是他的核准；自己跑會跟 Bridge 搶 Resolve
 ▼
■ 停點 3：標題與封面（/bridge/packaging/<slug>）——輸出前就可以挑，按鈕只記錄
 ▼
 [序列] author_chapters.py --cut <每一支精華>（切章節；描述要帶時間戳。full 已在 seal 後做過）
 /bridge/publish/<ep>/<cut>：他按「上傳到 YouTube」並確認，才上傳
```

### 三條併發紅線（違反會靜默壞掉，不會報錯）

1. **Resolve scripting 是單執行緒。** 六條 timeline 不能同時上軌。做法是
   **「並行準備、序列上軌」**：語意工作（企劃、選素材、寫文案）全部平行跑完，
   碰 Resolve 的那一步一支一支來。兩支同時 append 會互相搶 current timeline。
2. **`packages.json` 是 read-modify-write。** `emit_packages` 用 cut_id 合併，
   兩支同時寫＝後寫的把先寫的整段蓋掉（2026-07-29 謝伯讓集差點全毀）。
   平行跑 brainstorm、**序列寫檔**：subagent 只回 payload JSON，orchestrator 自己
   一支一支 emit。
3. **一個 subagent 顧一支 cut。** ADR-066 的 semantic handoff 本來就 blocking 等
   `response.json`，天然可行。但不要讓兩支 agent 同時動同一支 cut 的檔案。

### 停點只有三個，其餘一律不要問

選段（停點 1）、看成片（停點 2）、標題與封面（停點 3），全部在 Bridge 上；
加上「用 Resolve 輸出成品」與最後的上傳，是他在頁面上按、按了先確認的兩顆鈕。**其餘每一次「要不要繼續」都是在把決策成本丟回給他。**
中途失敗就修，修不動才停下來報——見 §Stop and recovery policy。

⛔ **不要自己發明第四個停點。** 尤其不要把「做好了、先給他在對話裡看一眼」當成停點——
packaging 的 review 介面**就是 gate**（ADR-054 D11：gate 端零 render、零 LLM，桌機先把 PNG 做完，
Bridge 只勾）。標題挑哪一條、用哪兩張臉、大字打什麼，全部是 gate 上〈組封面〉區的欄位，
不是對話題目。在對話裡問＝把他從那個介面拉出來，還要他自己記得回去。

FB 宣傳貼文同理：它沒有停點。企劃、草稿、候選圖做完就在審核頁上，他在那裡讀、改、選圖；
方向不對他會回來講，那時才重做。

2026-09-11 血淚：20260721 呂冠緯，我叫 title-brainstorm subagent「不要 emit，修修要先看過」——
那句是我編的，流程裡沒有。結果 packaging 全部做完卻沒進 gate，他問「我不是這時候應該進
Packaging Gate 去 review 嗎？Packaging Gate 上沒看到啊」。他的原話：
「以後我確定了 editorial master 之後，你就直接跑到 packaging gate 那邊再停下來，**不要讓我一直提醒**。」

### carousel 這一條的入口（免得每次重新摸索）

canonical workflow 在 **`skills/ig-cards/SKILL.md`**（`.claude/skills/ig-cards/` 只是一頁入口）。

前置三樣：`transcript_prose.md`（唯一證據來源，每一筆 `evidence[]` 含 `t0`/`t1` 都以
SHA-256 綁它）、`packaging/cutouts/*.png`，以及他定稿的 FB 貼文 `repurpose/.final/fb.md`。

**等貼文定稿才做**（修修 2026-12-20：「Carousel 製作的 base 就是我們的社群貼文，只是把它精簡
圖像化而已」「Carousel 就等我看過貼文再做」）。定稿＝他在 `/bridge/social-post/<集數資料夾名>`
按了「定稿」而且之後沒再改，或標記了已發布。`episode_fanout_status.py` 只在這時候才列 carousel；
總覽的圖卡那一格在這之前顯示「等貼文定稿」。頁面顯示「定稿後改過」就再等他按一次，兩版都不要拿。
圖卡的問題、重點、順序與來賓頭銜都照定稿的貼文，一個小標一張（修修 2026-12-23）；逐字稿證明每一句，
也從那裡挑金句（見 ig-cards 第 2 步）。

**誰開工**（修修 2026-12-22：「定稿鈕直接開工」）：他在審核頁填 EP 編號、按定稿（或標記已發布），
Bridge 就開 `scripts/run_ig_cards_agent.py`——一個走訂閱的 Claude，照 ig-cards 寫文案、查一輪出處、
出圖，只能寫這一版的 `ig-carousel/editorial/rNNN/`、只能跑 materialise、panel 與出圖三個指令
（`agents/brook/podcast_carousel_agent.py` 的權限 hook）。進度在 `ig-carousel/.autostart.json`，
工作台圖卡那一列顯示「做圖卡」或「圖卡沒做成」與原因（旁邊有「再試一次」）。Bridge 正在做時
`episode_fanout_status.py` 不會列 carousel；只有那邊沒做成或根本沒開工時才列，那時 session 接手。

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\run_podcast_carousel.py "<episode>" --copy-spec "<episode>/ig-carousel/editorial/rNNN/copy_spec.v1.json" --panel-result "<episode>/ig-carousel/editorial/rNNN/panel_result.v1.json" --template-dir <template-dir>
```

文案照 `skills/ig-cards/references/writing.md` 寫：把這集的重點整理出來，一張講一個，把原因講清楚。
寫完派一位獨立的 Evidence reviewer 看一次，只查對不對得上逐字稿（說話者、引句連續、沒有捏造因果），
改過的卡再查一次，沒有未解的高、中出處問題就出圖。不做品牌審查，也不派人扮演讀者或編輯；收據 key
仍是 `brand_evidence`，兩位、三位審稿的舊 artifact 照樣有效。

之後 `/bridge/ig-cards/<episode>` 是唯一人工核准面。他在上面改的**純結構化**修正單會自動執行
（`NAKAMA_CAROUSEL_AUTORUN=1`），Bridge 開機也會掃一次還孤在 `queued` 的單。

### 短片不做封面

`packages` 對短片就是 `[]`、`thumbnail: null`（schema 明訂）。Bridge 的選段 gate 在
`?format=short` 下也不排 `packaging-plan.json`。直式短片直接播第一幀，沒有 16:9 縮圖版位。

## S9 — long highlight and finished-cut review

> ## ⛔ 長片的視覺線走 ADR-066，不是本節底下那條 ADR-065 chain
>
> **`scripts/podcast_highlight_visual_orchestrator.py` 已停用，程式已於 2026-12-24 從 repo 移除（ADR-066 Phase 7）。**
> long 的生產唯一路線 = **ADR-066 Finished Cut Production**：
> `scripts/run_finished_cut_production.py`，實跑手冊在
> [`longform-cut/SKILL.md`](../longform-cut/SKILL.md) 的「ADR-066 實跑手冊」節
> （2026-09-10 蘇予昕 L2/L3 第一次真的跑通，沿路六個坑都寫在裡面）。
>
> 語意工作用 `--semantic-worker handoff`：packet 攤在
> `<runtime-root>/semantic-handoff/<request_id>/`，**停下來交給當下正在跑的 agent**。
> 不要因為看到某段 code 寫死 Codex 就去派 Codex（`feedback_semantic_work_runs_on_host_agent`）。
> 2026-11-14 起程式裡已經沒有開 Codex 的路徑：CLI 只剩 handoff；Bridge 存修改後背景
> watcher 只登錄，推進由對話中的 agent 跑 `finished_review_watcher.py --host-agent`
> （見 `longform-cut` 的「Bridge 存修改之後」節）。
>
> **2026-09-11 血淚（20260721 呂冠緯）**：`highlight-cut` 與 `longform-cut` 兩份 skill
> 開頭都掛了這個 ⛔，唯獨本節沒有，於是 agent 照本節跑完了整條 ADR-065 chain——
> 三支長片的 Director 企劃做完、`accept-director` 才發現它要一份只有
> `CodexExecDispatcher` 生得出來的執行收據，白工。
>
> **當時有三次機會停下來**：三個 Director subagent 各自回報
> 「work packet 沒有 `long_highlight_contract` v2 marker → **legacy ADR-065 route**」。
> **subagent 或 code 說「legacy route」是 stop-the-line 訊號，不是註腳。**
>
> 還有一條可遷移的判準：**活的流程要求一個死掉的前置條件時，先懷疑自己走錯路線，
> 不要先去補那個前置條件。** 當時我去問修修「要不要補一個 Claude dispatcher」——
> 正確的問題是「為什麼活的流程會要求一個死掉的供應商」，那一問就通到答案了。
>
> ADR-065 的 Director／DP／semantic-audit receipt chain、materializer 指令與 finished review
> 舊自動化原文已移到
> [`docs/archive/2026-11-14-adr-065-skill-sections.md`](../../../docs/archive/2026-11-14-adr-065-skill-sections.md)，
> 只供讀舊 receipt／舊 state 時對照。本節以下保留 tightening、guest identity placement 與機位導播；
> 與 `longform-cut` 不一致時以 `longform-cut` 為準。

對每個 long winner 依序跑 tightening，再封存 guest identity placement與機位／Timeline 導播。
Tightening與所有視覺工作都只能使用 Editorial Master media/timebase：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\run_short_tighten.py "<episode>" --detect --id <winner-id>
E:\nakama\.venv-v2\Scripts\python.exe scripts\run_short_tighten.py "<episode>" --apply --id <winner-id>
E:\nakama\.venv-v2\Scripts\python.exe scripts\podcast_identity_placement.py accept "<episode>" `
  --cut-id <winner-id> --cut-srt "<episode>/highlights/srt/<winner-id>_tight_rNNN.srt" `
  --audit-a "<episode>/highlights/identity-placement/<winner-id>/identity-audit-a.json" `
  --audit-b "<episode>/highlights/identity-placement/<winner-id>/identity-audit-b.json"
E:\nakama\.venv-v2\Scripts\python.exe scripts\podcast_identity_placement.py status "<episode>" --cut-id <winner-id>
E:\nakama\.venv-v2\Scripts\python.exe scripts\podcast_identity_placement.py emit-event "<episode>" `
  --cut-id <winner-id> --name "<guest-name>" --title "<guest-title>"
E:\nakama\.venv-v2\Scripts\python.exe scripts\podcast_identity_placement.py verify "<episode>" --cut-id <winner-id>
E:\nakama\.venv-v2\Scripts\python.exe scripts\run_short_director.py "<episode>" --id <winner-id> --stills "<stills-dir>"
```

名稱邊界不可混淆：`run_short_director.py` = camera/Timeline director，**不代表 `brook-director` skill**
execution；它只處理鏡位、構圖與 derived Timeline。

之後的 Director／DP／視覺審查／物化走 **ADR-066**：`run_finished_cut_production.py --semantic-worker handoff`，
實跑手冊見 [`longform-cut/SKILL.md`](../longform-cut/SKILL.md)「ADR-066 實跑手冊」；SFX 與 QC 見同一份的 Step 10–11。

`accept` 之前先 resolve `<winner-id>_tight_r*.srt` 中實際最新版的 exact path，再 dispatch 兩個互相隔離、
不可讀彼此輸出的 subscription workers。兩者只讀同一 cut-specific SRT 與必要訪綱／前期資料，判斷
「來賓第一個 substantive speech cue」，各寫一份 strict JSON：

```json
{
  "contract": "podcast-identity-placement-worker-audit-v1",
  "episode_id": "<episode folder basename>",
  "cut_id": "<winner-id>",
  "worker_id": "<distinct stable worker identity>",
  "editorial_master": {},
  "cut_srt": {"path": "...", "bytes": 0, "sha256": "...", "cue_count": 0},
  "accepted_guest_cue": {"number": 1, "start_sec": 0.0, "end_sec": 0.0, "text": "...", "text_sha256": "..."},
  "verdict": "accept_first_substantive_guest_cue",
  "rationale": "內容證據；不是自報 speaker diarization"
}
```

`editorial_master` 與 `cut_srt` 必須 raw exact copy verified identities；cue number／timestamps／text／hash
必須 exact 對應 SRT。只有兩個不同 worker 對同一 cue 完全一致，`accept` 才原子寫 cut-local
`IDENTITY-PLACEMENT.json`。同 worker、free-string 自報、不同 cue、stale hash、path escape、first guest cue
超過 180 秒都 fail closed。衝突／無法判定才回使用者；一致時不得新增普通 human gate。任何
`emit-event` 會直接以 accepted cue 起點、預設 5.2 秒，原子寫入既有
`highlights/tighten/<winner-id>_broll.json`，最後由 materializer 映射到既有 16:9
`chapter_label` 左對齊名牌 composition；來賓姓名／title 由 agent 從訪綱與前期報告取得，不新增一般
human gate。`verify` 必須在 renderer 前 fresh 重讀 canonical recipe；開始點不得早於或漂出 accepted cue，
identity lineage 過期也 fail closed。林之晨 `value-L01` 的已核准 fixture 是 43.0–48.2 秒。

在 `/bridge/highlights/<episode>/finished` 停下來。「這支可以」只記錄；全部可以了，他按「用 Resolve 輸出
N 支成品」並確認，Bridge 才在背景依序跑 full-resolution `publish_prep`。每一支都有
pid/start/deadline/exit receipt；child crash／逾時轉 failed、停在那一支，按鈕回來就能重試。
**agent 不自己跑精華的 `publish_prep`**（2026-12-21：會開 Resolve 的事只由他按的那顆鈕觸發）。

## S10–S11 — packaging and publish

選段按「確定」時，Bridge 只記錄他挑了哪幾支（winners），不排任何工作、不在 HTTP request 內跑 LLM
（2026-12-21 起不再建 queued 的 video／Packaging 工作——從來沒有程式去領）。**Packaging 由當下對話中的
agent 執行**（修修 2026-11-14 裁決；ADR-070〈修修裁決（2026-11-14）〉）：照 S8F 派工圖，某一支在看成片頁
「可以」了之後，依序完整執行 `title-brainstorm`、`thumbnail-brainstorm`（`episode_fanout_status.py` 會
列出來）。`scripts/render_watcher.py` 不再認領 Packaging branch、也不在背景另開 agent——它只負責存配方
後的出圖。`packages.json` 出現該 cut 後，Bridge 標題與封面頁那一支就可以挑；三張 1280×720 PNG、schema
與 composition receipt 仍要通過 skill 自己的驗收。

長 highlight 縮圖中央必須是圖像素材，不是文字；人物／標題不得侵入保護區。到
`/bridge/packaging/<episode-slug>` 給使用者選。

完整節目的描述在 Editorial Master seal 後就平行寫好（見〈完整節目描述不等 packaging〉）；精華 cut 仍由 Packaging 核准後自動產生可編輯 description 草稿。兩者都不能覆蓋非空人工稿；空白稿不能進 publish。

**發布時間**（修修 2026-12-24）：IG 圖卡、FB 貼文、完整版、長精華、短片，都在自己的發布頁選時間按
「排定發布」，或按「現在發布」；`/bridge/publish` 排程頁改的是同一個時間。agent 不自己按這兩顆。

| 內容 | 時間到誰發 | 電腦要開著嗎 |
|---|---|---|
| YouTube 完整版、長精華、Shorts | YouTube（上傳時帶 `publishAt`） | 不用 |
| FB 貼文、FB Reels | FB 內建排程 | 不用 |
| IG 圖卡、IG Reels | Bridge（`thousand_sunny/due_publish.py`，每分鐘看一次） | 要 |
| YouTube 社群貼文、Spotify | 沒有 API，他自己發；排程頁只記時間 | — |

晚了一小時以上就不自動補發，工作台寫「過了時間沒發」，等他按。

YouTube upload 必須取得針對 exact episode/cut 的明確核准。Worker 執行 OAuth preflight、進度落盤、
resumable session、video-ID 去重、縮圖、zh-TW CC 與 reconciliation。影片存在但 CC 失敗只補字幕，
禁止重傳影片：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\publish_upload.py --approve <cut> --episode "<episode>" [--schedule "<ISO8601+timezone>"]
E:\nakama\.venv-v2\Scripts\python.exe scripts\publish_upload.py --run --episode "<episode>" --cut <cut>
E:\nakama\.venv-v2\Scripts\python.exe scripts\publish_upload.py --cc-only <cut> --episode "<episode>"
E:\nakama\.venv-v2\Scripts\python.exe scripts\youtube_publish_reconcile.py --episode "<episode>" --cut <cut>
```

只有平台狀態與 zh-TW caption serving 都經 reconciliation 回寫，發布才閉環。

上傳之後公開了沒，Bridge 自己問 YouTube（2026-12-22 修修：「我 YouTube 早就已經設公開，
為什麼這邊還是顯示還沒排？」）：Bridge 開著時每 30 分鐘一次問所有「已上傳、還沒公開」的
影片（一批一次 `videos.list`，只讀；`thousand_sunny/youtube_status.py`），工作台與發布頁
另有「現在確認」。公開時間在發布頁改（傳上去之後長片也能改、
取消、現在公開）；他在 Studio 改也可以，不用回來標記。上傳後要換標題或封面：
在標題與封面頁選好、按「用這組標題和封面」記下，再按「把新⋯換到 YouTube」（先確認），
描述與公開設定不動。agent 不自己按這顆。

### 留言轉私訊（每一集，完整節目傳上 YouTube 之後自己設好）

貼文結尾請讀者留言一個關鍵字，Meta 內建的「Comment to message」就把節目連結傳給他（修修 2026-12-24：
「每集都加」「你就要自動去做這件事情」）。**不問他、不等他說「打開」、不等影片公開**：上傳一完成就有連結，
貼文也有關鍵字了就設。Claude 桌面版的排程任務 `podcast-comment-dm` 每天凌晨跑一次，用 `scripts/comment_dm.py due`
找出該設的集數，進 Meta 後台設好、打開、記下來。步驟在 [references/comment-dm.md](references/comment-dm.md)。

登入由他自己來，密碼和驗證碼都不碰；登入過期時記下原因、請他登入一次。貼文先發、這一組還沒開，讀者留了言會
收不到連結，所以工作台的「社群」、FB 貼文頁、圖卡審核頁與發布頁、短片發布頁都有「自動私訊」那一塊：開了沒、讀者
留什麼、會收到什麼。發布頁的確認視窗也會再說一次。

短片的描述照舊寫，不用自己加請人留言那一句：按下發布時，程式把這一集貼文裡的那一句放進 IG、FB 的描述（介紹後面、
連結前面），YouTube Shorts 不加，因為「留言轉私訊」只在 Meta 上有用。

## Explicit legacy forensic only

ADR-056 Full Subtitle V2 的 checkpoint migration、526 correction packets、ordinary 10%／30% sampling、
Canonical Generation、Semantic Units、Verified Projection 全部只屬 legacy forensic，而且**程式已於
2026-11-13 依 owner 裁決從 repo 移除**（ADR-063「Amendment — 2026-11-13」）：沒有 formal factory、
沒有 `python -m agents.brook.podcast_subtitles`、沒有 `--projection-id`，也沒有 `legacy-forensic` 入口。
舊集數留下的 `.subtitle-v2/` checkpoint 與 evidence 檔案照舊不可改名、不可改寫，但這個 repo 已無法
重驗它們。預設 E2E 不得使用 `--degraded-release-handoff`。

抹布舊 bundle 如需 integrity check，只能明示：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\podcast_subtitle_release.py verify-legacy `
  --legacy-root "<episode>/subtitle-v2/degraded-audio-release-v1" `
  --expected-srt-sha256 "<known-64hex>" `
  --status-output "<episode>/subtitle-v2/degraded-audio-release-v1/legacy-verification.json"
```

這不會 promotion／rename 舊 artifact，也不構成新 production success。`verify-legacy` 不依賴已移除的
V2 模組，照常可用。legacy/degraded 與 `memo-dual-audit-v1` handoff routes 互斥；不可 silent fallback。

## Stop and recovery policy

- Wrong episode/audio、hash/path/receipt drift、coverage/timebase catastrophic：立即停，保留 exact state。
- Status exit 3：執行列出的 next work，完成後重跑 status；不是 human gate。
- Text/ASR conflict：retain Memo，寫 ledger，繼續。v2／v3 零支持項目同樣繼續，只是進 `review_items`＋Resolve marker。
- Reader C 輸出被 finalize 拒絕（population／packet sha256／enum 不合）：照錯誤訊息重派 Reader C，不手改 JSON 湊過。
- Partial output／destination collision：finalize fail closed，不得手動拼檔。
- Provider failure：保存 resumable state；不可靜默改 paid API 或 data destination。
- 同一失敗兩次：診斷三個新假設，不要重複盲跑。
- Downstream artifact 已存在也不能跳過 upstream contract／handoff 驗證。
