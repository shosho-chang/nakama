# data/doac-nate-soares

DOAC〈Nate Soares〉(RYn8d5hmKgw) 拆解的資料檔。產生方式見
[`scripts/editing_grammar/podcast_reference/`](../../../../../scripts/editing_grammar/podcast_reference/README.md)。

| 檔案 | 內容 |
|---|---|
| `shots_annotated.csv` / `.json` | 945 個鏡頭的 EDL：時間、區段、章節、版面、機位、畫面人物、主講者、是否反應鏡頭、元素、畫面字、對應台詞（≤12 字）、同步、動態、來源（auto_clip／vision_review） |
| `stats_timing.json` | 不靠機位標籤的節奏統計：ASL（分段、分章）、換人切點偏移、切點落在字中或停頓、長講段換畫面間隔 |
| `stats_edit.json` | 靠機位標籤的統計：版面時間佔比、圖卡事件、機位佔比、轉換矩陣、反應鏡頭、插話、長講段換畫面手段、圖卡進場 vs 觸發詞 |
| `zoom_scale.json` | 每個棚內鏡頭相對機位參考幀的縮放、鏡頭內首尾縮放（ORB＋RANSAC） |
| `xval_stats.json` | v1 淺層交叉用的四集節奏統計：主樣本、腦健康（FRoQOzZRcpw）、Cembalest、Montgomery，沒有 Eisman。只用切點與 YouTube 自動字幕（無說話者分離）。Montgomery 是較早一版的切點（1,096 鏡、廣告 ASL 4.71s），跟深挖用的 `stats_timing.json`（1,095 鏡、4.73s）略有出入 |
| `micro_summary.json` | 逐格動畫審查（330 個事件）的統計：每種進出場幾格、緩動、動態模糊、比觸發詞早多少、誤報比例 |
| `audio_summary.json` | 音樂床、壓低幾 dB、明顯音效的位置，以及圖卡進場和一般切點的非人聲音量比較（Demucs＋PANNs，CPU） |

**不在 repo 的東西**（nakama 是公開 repo，這些是原節目的內容或畫面）放在本機
`E:\video example\doac-20261130-nate-soares\analysis\`：

- `annotated_transcript.md`：全集逐字稿＋每個剪點標記
- `gallery/`：範例畫面拼圖、機位參考圖
- `review/`：逐鏡描述原檔
- 影片本體與抽幀

範本參數的機器可讀版已改成四集版，移到 [`../podcast_edit_template.v2.yaml`](../podcast_edit_template.v2.yaml)；
另 3 集的統計在 [`../doac-cross-episode/`](../doac-cross-episode/README.md)。

**鍵的口徑**（`stats_edit.json` 的反應密度與圖卡間隔、`micro_summary.json` 的 `caption_word` lead_s、長講段數為什麼有 94 與 95 兩個數）：
見 [`../doac-cross-episode/README.md`](../doac-cross-episode/README.md) 的「鍵的口徑」一節，四集共用同一套定義。
