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

跟主樣本的差別：

- 逐字稿用 YouTube 自動字幕的字，再用 wav2vec2 重新對齊（`asr_from_captions.py`），不是 WhisperX。
- 機位靠 ORB 背景比對加分群，非棚內鏡頭只做初篩（看每鏡中間那一格），所以圖卡事件數是下限。
- 逐格動畫是抽樣，不是全審。

**不在 repo 的東西**（逐字稿、抽幀、拼圖、逐鏡描述）放在本機 `E:\video example\<集>\analysis\`。
