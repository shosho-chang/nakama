# Podcast 字幕（Brook）

Podcast 訪談集的正式字幕由 Memo Dual-Audit Release V1 產出（[ADR-063](../../../docs/decisions/ADR-063-podcast-subtitle-production-simplification.md)）。
本目錄只放那條線執行時用到的 Memo 輔助模組，本身不是一條管線；編排入口在 `scripts/`。

> **2026-11-13**：Podcast Subtitle V2（[ADR-056](../../../docs/decisions/ADR-056-podcast-subtitle-v2.md)）已退役並刪除實作。
> 文末〈已退役的詞〉只供讀舊 receipt、舊文件時對照，不是現行詞彙。

## Language

**Memo Dual-Audit Release V1**:
Podcast 唯一的預設正式字幕契約（`podcast-subtitle-memo-dual-audit-release-v1`），產出放在 `<episode>/subtitle-release/memo-dual-audit-v1/`。
_Avoid_: Podcast Subtitle V2、degraded（ADR-063 明訂不得把這條線的產出標成 `degraded`）

**Memo**:
外部的桌面語音辨識應用程式；它的 large-v2 辨識結果是字幕文字與 cue 邊界的主要權威。
_Avoid_: WhisperX（那是 `subtitle-gen` 的路線，不是 podcast 訪談集的字幕）

**Normalized-audio handoff**:
正規化後的音檔加上它的驗證收據（`normalized-handoff.v1.json`），是整條線的時鐘與內容信任根。

**Recognition Evidence**:
被接受的那一份 **Memo** 辨識 manifest，原樣匯入後成為 replay 邊界；系統不假裝自己啟動或量測過 Memo 的私有 runtime。

**Memo cue authority**:
被接受為顯示邊界的 **Memo** 字幕 cue 集合。它和 **Recognition Evidence** 是兩份分開的 artifact，Memo 的原始 micro-segment 不會自動變成顯示邊界。
_Avoid_: Memo 原始分段（micro-segment 不是顯示邊界）

**Memo SRT repair**:
對 **Memo** 匯出的 SRT 做的確定性、fail-closed 修復：零長度 cue、最後一個 cue 超出音檔結尾、前兩者串接，以及在 VAD 空隙補插 cue。零長度與結尾超界各是一條單一 receipt 的 lineage。

**Text audit**:
對同一組完整、有序的 cue 做的全文稽核，一集要有兩份互相獨立的；缺漏、重複、順序錯或漂移的 cue 一律 fail closed。

**Arbitration**:
兩份 **Text audit** 沒有達成確定性共識時的有界裁決；不能引入稽核提案裡沒出現過的替換文字。
_Avoid_: 人工裁決（一般的模型意見不一致不會開人工關卡）

**Major-risk component**:
標成 `major_risk=true` 的待決片段，必須有 Faster-Whisper 與 Qwen3-ASR 兩個模型家族、可 replay 驗證的音訊證據。ADR-063 的 2026-12-04 修訂（Release v2）把音訊稽核擴到每一個 unresolved component。

**Memo retention**:
有衝突或未解決的片段保留 **Memo** 的原文並記進 ledger，不從語意去猜。
_Avoid_: 降級、degraded

**Release**:
一次提交的字幕產出：`release.srt`、`release-ledger.json`、`export-manifest.json` 與 **Stage 5 handoff**，彼此以相對路徑、大小與 SHA-256 綁定。

**Stage 5 handoff**:
交給 Stage 5 影片製作的契約（`podcast-subtitle-stage5-memo-dual-audit-handoff-v1`），由 `agents/brook/script_video/subtitle_handoff.py` fail-closed 開啟。
_Avoid_: Verified Projection handoff（ADR-062，已退役）

## 程式在哪裡

| 位置 | 內容 |
|---|---|
| `scripts/podcast_subtitle_release.py` | 正式 runner：`init`／`status`／`seal`／`prepare-major-audio`／`run-major-asr`／`build-audio-decisions`／`finalize` |
| `scripts/podcast_subtitle_v2_evidence.py` | 上游證據：封存 **Normalized-audio handoff**、執行 Memo bundled runner、**Memo SRT repair**、準備與接受 **Recognition Evidence** 及 cue |
| `scripts/podcast_subtitle_v2_simple_step7.py` | 兩份 **Text audit** 的確定性共識與 **Arbitration** |
| `adapters/normalized_handoff.py` | 驗證後原樣通過的正規化音檔邊界 |
| `adapters/memo_recognition.py` | 匯入被接受的 **Recognition Evidence**。**這個檔把自己的位元組雜湊進 `adapter_code_hash`，改一個字元都會改變 adapter 身分** |
| `memo_boundary.py`、`memo_projection.py` | **Memo cue authority** 與把校正後的 token 投影回 Memo 的 cue 邊界 |
| `memo_bundled_runner.py` | 執行 Memo 內建的 runner 並封存那一次執行 |
| `memo_srt_repair.py`、`memo_srt_tail_repair.py`、`memo_srt_chained_repair.py`、`memo_vad_gap_repair.py` | **Memo SRT repair** |
| `ports.py` | adapter 之間交換的 request／result 型別與錯誤階層 |
| `hashing.py`、`display_metrics.py` | 內容身分用的 canonical 序列化；固定的 Unicode 顯示與閱讀量測 |
| `shared/schemas/podcast_subtitles_v2.py` | 上面這些模組還在用的 Pydantic 契約 |

幾個檔名和 script 名還帶著 `v2`，那是沿用舊名，不代表 Podcast Subtitle V2 還在。

## 已退役的詞

以下屬於 Podcast Subtitle V2，實作已於 2026-11-13 刪除：Generation store、checkpoint、Canonical Generation、Semantic Units、Verified Projection、native resolution、full-audit attestation。

舊集數已經寫下的 checkpoint 與證據檔留在磁碟上，不可改名、改寫或刪除；本 repo 無法再重新驗證它們，需要時得 checkout 2026-11-13 之前的 commit。
