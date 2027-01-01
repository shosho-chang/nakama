# data/doac-cross-episode

DOAC 另 3 集的深挖統計，加上和主樣本〈Nate Soares〉的四集比對。用來判斷哪些剪法是頻道常數、哪些只是單集特例。
報告見 [`../../2026-12-05-doac-podcast-editing-analysis.md`](../../2026-12-05-doac-podcast-editing-analysis.md) §8，
產生方式見 [`scripts/editing_grammar/podcast_reference/`](../../../../../scripts/editing_grammar/podcast_reference/README.md)
的「之後的集數」。

| 資料夾 | 集數 | 上架 | 長度 | 鏡頭數 |
|---|---|---|---|---|
| `cembalest/` | Michael Cembalest（H09zz0PMOIQ） | 2026-12-03 | 7098 秒 | 984 |
| `montgomery/` | Ryan Montgomery（Uj81Qo15wBc） | 2026-11-26 | 6312 秒 | 1095 |
| `eisman/` | Steve Eisman（4Unch--PmW0） | 2026-11-23 | 5639 秒 | 989 |

主樣本的同名檔案在 [`../doac-nate-soares/`](../doac-nate-soares/README.md)。

| 檔案 | 內容 |
|---|---|
| `xep_compare.json` | 四集逐項指標並列：各集數值與離散度（`xep_compare.py` 輸出） |
| `<集>/stats_timing.json` | 不靠機位標籤的節奏統計：分段、分章 ASL，換人切點偏移，切點落在字中或停頓，長講段換畫面間隔 |
| `<集>/stats_edit.json` | 靠機位標籤的統計：版面時間佔比、圖卡事件、機位佔比、轉換矩陣、反應鏡頭、插話 |
| `<集>/micro_summary.json` | 逐格動畫抽審（每種圖卡最多抽 3 鏡）：進出場幾格、緩動、動態模糊、比觸發詞早晚、誤報比例 |
| `<集>/audio_summary.json` | 音樂床、壓低幾 dB、明顯音效的位置，圖卡進場和一般切點的非人聲音量比較 |
| `qc.yaml` | 2026-12-06「數字前後一致」稽核的逐項紀錄：35 項的位置、嚴重度、處理結果，以及目前無法從落檔資料重現的數字清單 |

跟主樣本的差別：

- 逐字稿用 YouTube 自動字幕的字，再用 wav2vec2 重新對齊（`asr_from_captions.py`），不是 WhisperX。
- 機位靠 ORB 背景比對加分群，非棚內鏡頭只做初篩（看每鏡中間那一格），所以圖卡事件數是下限。
- 逐格動畫是抽樣，不是全審。

**不在 repo 的東西**（逐字稿、抽幀、拼圖、逐鏡描述）放在本機 `E:\video example\<集>\analysis\`。

## 鍵的口徑（容易看錯的幾個）

2026-12-06 稽核時補的說明；逐項紀錄在 [`qc.yaml`](qc.yaml)。

- `xep_compare.json` 的 `host_reaction_while_guest_per_min`、`reaction_shots_per_min`：分母是**正片分鐘數**（各集 `stats_edit.json` 的 `main_minutes`），
  不是來賓講話分鐘數。前者 = 來賓講話時的主持人反應鏡頭數 ÷ 正片分鐘數。
- `xep_compare.json` 的 `studio_time_G_FRONT_MS`、`studio_time_H_FRONT_MS`、`guest_speaking_angle_G_FRONT_MS`：過肩構圖已經併進正面機
  （`xep_compare.py` 的 `PHYS`：過肩看來賓 → 來賓正面、過肩看主持人 → 主持人正面），所以比報告 §8.3 依構圖分列的值高。
  依構圖分列的值在各集 `stats_edit.json` 的 `camera_main`；過肩構圖自己的佔比在 `xep_compare.json` 的 `framing_OTS_TO_GUEST`、`framing_OTS_TO_HOST`。
- `<集>/stats_edit.json` 的 `reaction_shots_main.host_reactions_per_min_guest_speech`：分母是全片來賓每個字的發音時間加總（不含字與字之間的停頓，
  冷開場的字也算），不是來賓講話分鐘數。報告沒有用這個鍵。
- `<集>/stats_edit.json` 的 `graphic_events_main.gap_between_events_p25_p50_p75_max`：事件起點到下一個事件起點，不是「前一個結束到下一個開始」，也沒有扣掉廣告。
- `<集>/stats_edit.json` 的 `graphic_event_list[].dur` 與 `by_layout.*.dur_p50`：事件所在鏡頭的跨度，會高估圖卡實際停留的時間。
- 長講段數：`<集>/stats_edit.json` 的 `long_turn_change_mix` 用鏡頭標記分段，`<集>/stats_timing.json` 的 `long_turns_>=20s` 用章節時間分段，
  廣告口播附近會差 1 段（主樣本、Eisman 前者多 1 段，Cembalest 後者多 1 段）。只算來賓的長講，兩者相同。
- `<集>/micro_summary.json` 的 `lead_s_by_change.caption_word`：量的是「這一批字幕開始出現的那一格」減「審查者挑的觸發詞開口時間」，
  不是每個字比口白早多少。
