# 標竿手冊的條目格式

標竿手冊是拆解的交付物。一種影片類型一個檔，另有一份所有類型共用的指標登記表：

```
agents/brook/editing_standards/
  metrics.yaml          指標登記表：條目裡的指標名稱只能用這裡登記過的
  podcast_full.yaml     完整版訪談。標竿 DOAC
  explainer.yaml        照稿／教學。標竿 Ali Abdaal、Jeff Su、Vox
  short.yaml            直式短片
```

**現況（2026-12-06）：這個資料夾還不存在，下游也還沒有任何一支 skill 或腳本會讀它。** 第一批條目核准時才建，
同時補讀檔與格式檢查的程式和測試。在那之前，格式只靠這份文件與稽核把關。

放在 `agents/` 底下是因為它是製作線要讀的契約。研究報告與統計仍放 `docs/research/editing-grammar/`，條目用
`source_ref` 指回去。

## 誰會讀

`consumer` 欄位的每個值，對應到實際的 skill 與腳本：

| `consumer` | `podcast_full` | `explainer` | `short` |
|---|---|---|---|
| `director` | 還沒有（完整版目前只切機位，不排圖卡） | `youtube-director` | `shortform-director` |
| `dp` | 還沒有 | `youtube-dp` 與各分類的 `youtube-*` skill | `shortform-dp`、`scripts/run_shortform_titles.py` |
| `camera_script` | `multicam-director`、`scripts/run_multicam_full.py` | `youtube-rough-cut` | `shortform-cut` |
| `sound` | 還沒有 | 還沒有 | `sound-designer`、`scripts/run_short_sfx.py` |
| `acceptance` | 還沒做（見主手冊「還沒做的事」） | 同左 | 同左 |

Podcast 長精華（8–12 分鐘，`brook-director`／`brook-dp`／`longform-cut`）目前**沒有標竿**：DOAC 拆的是完整版，
不能直接套到精華。

每一種使用者都**只讀 `adopted: yes` 的條目**：

| 使用者 | 讀哪些欄位 |
|---|---|
| Director | `statement`、`trigger`、`spec`、`evidence.tier`、`spec_basis`；`makeable` 不是 `ready` 的排進去時標「待製作」 |
| DP、動畫樣板 | `spec`（格數、緩動、位置）、`spec_basis` |
| 機位與剪接腳本、聲音 | `spec`、`spec_basis` |
| 驗收 | `check`、`evidence.tier`。`level: hard` 不過就退回，`advisory` 只提醒；報告逐條印出 `pass_basis` |

`spec_basis` 與 `pass_basis` 一定要讓使用者看到：人訂的起點和量到的值，核准之後在檔案裡長得一樣，
只有這兩欄分得出來。

## 檔案結構

```yaml
standard: podcast_full        # podcast_full | explainer | short
version: 1                    # 每次修修核准一批就加一
updated: 2026-12-06
tolerance_version: 2026-12-06 # 等級用的是哪一版容許差（references/evidence.md）
sources:                      # 這份標竿拆過的參考片
  - id: doac-nate-soares
    creator: doac             # 創作者代號；seen_in 用它
    url: https://www.youtube.com/watch?v=RYn8d5hmKgw
    upload_date: 2026-11-30
    selected_by: 修修指定      # 選片條件。依條件查的寫條件原文，例：「近三個月觀看前三名、30 分鐘內」
    duration_min: 123
    fps: 24
    depth: full               # full＝逐鏡精審；triage＝初篩＋抽樣
    data_dir: docs/research/editing-grammar/data/doac-nate-soares
    report: docs/research/editing-grammar/2026-12-05-doac-podcast-editing-analysis.md
rules:
  - id: PF-CUT-01
    ...
```

## 指標登記表（`metrics.yaml`）

同一個名字在每一條規則、每一份報告、驗收腳本裡都是同一個算法。條目的 `measured[].metric` 與
`check.metric` 只能填登記過的名字。

```yaml
metrics:
  speaker_change_cut_within_1s_share:
    definition: 換人講話的交界裡，新講者第一個字的前後 1 秒內至少有一刀的比例
    unit: share               # sec | share | per_min | frames | db | count
    kind: share               # references/evidence.md 的種類表，決定等級怎麼判
    numerator: 前後 1 秒內有刀的交界數
    denominator: 交界總數（短附和不算交界）
    reference: 新講者第一個非語助詞的字的起點
    scope: main               # 哪個段落
    window_sec: [-1.0, 1.0]   # 對齊類才有；窗寬也要寫進名字
    min_events: 30            # 一支片至少要有幾個事件，這個值才算數
    source: align_baseline.json → speaker_change.within_-1.0_1.0.actual
```

比率一定寫分子與分母；對齊類一定寫窗寬與參考點。名字裡帶單位，比率的名字帶分母（`..._per_main_min`）。

## 一條規則的欄位

| 欄位 | 必填 | 說明 |
|---|---|---|
| `id` | 是 | 永久代號：類型前綴（`PF`／`EX`／`SH`）＋面向＋流水號。作廢的不重複使用 |
| `lens` | 是 | `structure`、`rhythm`、`cut_timing`、`camera`、`graphics`、`title_motion`、`sound` 之一 |
| `segment` | 是 | 適用的段落，值見下表。同一支片不同段落的規則分開寫 |
| `consumer` | 是 | 清單：`director`、`dp`、`camera_script`、`sound`、`acceptance` |
| `creator` | 是 | 這條描述的是哪一位創作者的做法。一條規則只寫一位 |
| `group` | 否 | 幾位創作者對同一件事各有做法時，各寫一條、填同一個 `group`。修修在同一組裡選一條，或都不選 |
| `statement` | 是 | 一句話講他怎麼做。量詞照資料寫（「這四集有 83–92%」），不寫「一定」「都」「從不」 |
| `trigger` | 是 | 什麼內容觸發這條規則，結構見下 |
| `spec` | 是 | 要照做的目標。鍵見下表；沒有數字的規則寫 `{kind: qualitative, text: ...}` |
| `spec_basis` | 是 | `spec` 裡每個數字的來歷：`measured`、`measured_rounded`、`starting_point`（人訂的起點）。各鍵不同就逐鍵寫；沒有數字的寫 `qualitative` |
| `spec_note` | `spec_basis` 不是 `measured` 時 | 怎麼從量測值得到這個數字 |
| `measured` | 是 | 清單。每筆：`metric`（登記名）、`values`（每支片一個值，鍵是 `sources` 的 `id`）、對齊類再加 `baseline` |
| `evidence` | 是 | 見下 |
| `check` | 是 | 驗收怎麼算：`metric`、`level`、`pass`、`pass_basis`。算不出來寫 `null`，並在 `check_note` 說明 |
| `adopted` | 是 | `pending`（預設）、`yes`、`no`。只有修修的裁決能改 |
| `adopted_note` | 裁決後 | 修修的原話與日期 |
| `makeable` | 是 | 做不做得出來，見下 |
| `current` | 否 | 現行值寫在下游哪裡：`[{file, where, value}]`。差距表從這裡出 |
| `source_ref` | 是 | 研究報告的檔案與章節，或統計 JSON 的路徑與鍵 |

### `segment` 的值

| 類型 | 值 |
|---|---|
| `podcast_full` | `cold_open`、`host_ask`、`ident`、`main`、`ads`、`outro`、`all` |
| `explainer` | `hook`、`chapter`、`sponsor`、`outro`、`all` |
| `short` | `all`（還沒有分段定義；第一次需要時在 `recon.md` 定，再補進這張表） |

### `trigger`

```yaml
trigger:
  basis: inferred          # always | measured | inferred
  signal: transcript       # transcript | picture | structure（段落或章節的位置）
  any_of: [來賓開始解釋有結構的概念, 唸出觀眾可能不懂的專有名詞]
  not_when: [辯論段, 個人故事段]
  note: 只從有圖卡的鏡頭回頭歸納，沒有量過分母
```

- 沒有觸發條件的規則寫 `{basis: always}`。
- `inferred`＝只從「有做的地方」歸納；`statement` 要寫成「出現圖卡時，內容多半是……」。
- `measured`＝量過分母（符合條件的時刻有幾成真的做了），那個比例要出現在 `measured`。量法見
  [`evidence.md`](evidence.md) 第四節。
- 門檻用秒寫。字數是英文的口徑，中文節目不能直接套。

### `spec` 的鍵

起始表。新的鍵先加進這張表再用；第一批條目寫完後會增修。

| `lens` | 鍵 | 單位 |
|---|---|---|
| `structure` | `order`（段落順序）、`duration_sec`、`present` | 秒、true／false |
| `rhythm` | `shot_len_median_sec`、`cuts_per_min`、`max_hold_sec` | 秒、次／分 |
| `cut_timing` | `reference`（參考點的定義）、`offset_sec`（負＝早於參考點）、`window_sec`、`share_min`、`share_max` | 秒、0–1 |
| `camera` | `angle`、`time_share`、`max_run_sec`、`reaction_len_sec`、`per_min` | 0–1、秒、次／分 |
| `graphics` | `layout`、`events_per_min`、`hold_sec`、`max_gap_sec`、`position` | 次／分、秒 |
| `title_motion` | `enter`、`exit`：各是 `{frames, fps, direction, easing, blur}`；`hold_sec`、`size` | 格＋幀率、秒 |
| `sound` | `level_db`、`duck_db`、`fade_sec`、`sfx` | dB、秒 |

- 時間用秒。用格數的一律連幀率一起寫（`{frames: 10, fps: 24}`）：參考片的幀率各不相同（DOAC 與 Jeff Su
  是 24、Ali Abdaal 是 25 與 30、Vox 是 23.976 與 24），只寫格數會被用錯。
- `easing` 只有類別：`ease_out`（先快後慢）、`ease_in`（先慢後快）、`linear`、`unknown`。曲線參數沒有量。
- 範圍寫 `{min: , max: }`，只有一邊就只寫一邊。
- **`spec` 是目標，`check.pass` 是驗收的允許範圍，兩個分開。** 驗收直接用目標值時寫 `pass: spec`，
  不要把同一個數字抄兩次。

### `evidence`

| 鍵 | 說明 |
|---|---|
| `tier` | `constant`、`bound`、`varies`、`pair`、`single`、`insufficient`，判法見 [`evidence.md`](evidence.md) |
| `basis` | `measured` 或 `inferred` |
| `n` | 夠格的影片數 |
| `n_events` | 每支片這個統計值背後的事件數，鍵是 `sources` 的 `id`。時間佔比寫 `time_share` |
| `seen_in` | `{創作者: [過了幾支, 量了幾支]}`。分子＝拿這條的 `check` 去量那支片，過了幾支；沒有 `check` 的在 `seen_note` 寫用什麼判 |
| `spread_basis` | `ratio`、`abs_share`、`abs_frames`、`abs_db`、`exact` |
| `borderline` | 差距貼著容許差（0.8–1.2 倍）時寫 `true` |
| `without` | 拿掉哪一支就一致（四支以上才有） |
| `not_measured` | 哪幾支沒量（`null` 的那幾支） |
| `instrument` | 用什麼量；主樣本與其餘的片量法不同要寫出來 |
| `error` | 這個量自己的已知誤差與口徑敏感度。沒量過就寫 `not_measured`，不要貼一個不相干的誤差 |

### `makeable`

沿用照稿影片分類表的六個值（`agents/brook/youtube_video/categories.py` 的 `READINESS`）：

| 值 | 意思 |
|---|---|
| `ready` | 現在做得出來 |
| `partial` | 部分做得出來 |
| `unverified` | 還沒查證 |
| `user` | 要修修提供素材或到場拍 |
| `future` | 現在做不出來 |
| `none` | 不需要製作（例：純粹的切點規則） |

另外寫 `makeable_ref`（元件代號或腳本路徑）與 `makeable_note`。要查證：去看 DP 現在有哪些元件（照稿影片在
`agents/brook/youtube_video/categories.yaml`），不要憑印象填。查不到就寫 `unverified` 並說明查了哪裡。

## 寫的時候的規矩

1. **新條目一律 `adopted: pending`。** 你不能替修修核准。
2. **`measured` 的每個數字都要能從 `data_dir` 的 JSON 重算出來**，隨機基準也一樣。臨時在對話裡算的不算。
3. **`spec` 裡每個數字都標來歷。** 沒寫 `spec_basis` 等於宣稱它是量到的。
4. **上限不能取自下限量測。** 初篩量到的圖卡數是下限，不能拿它的最大值當允許範圍的上限。
5. **`check.level: hard` 要同時滿足五件事**，否則一律 `advisory`：
   - `tier` 是 `constant`，而且 `adopted: yes`；
   - 是有無類或比例類的規則，不是範圍類的統計；
   - `pass_basis` 不是 `starting_point`；
   - 驗收腳本拿每一支標竿片自己跑都會過；
   - 先當 `advisory` 在修修至少兩支已上線的成片跑過，結果給他看過。

   理由：範圍取自三四支片時，同一位創作者的下一支有四到五成會落在範圍外；追著這種數字去修，會把片子修成
   數字像、但不好看。
6. **不採用的條目留著。** `adopted: no` 加上他的理由，下一輪才不會重提同一件事。
7. **不同創作者不平均。** 做法不同就各寫一條，用 `group` 綁在一起讓修修選。

## 範例

數字取自 DOAC 四集的統計檔（2026-12-06 重算）；`adopted`、`makeable` 是寫法示意。

```yaml
  - id: PF-CUT-01
    lens: cut_timing
    segment: main
    consumer: [camera_script, acceptance]
    creator: doac
    statement: 這四集換人講話時，83–92% 在新講者開口前後 1 秒內有切點（隨機基準 22–31%）；最近那一刀的中位數在開口前 0.10–0.22 秒
    trigger:
      basis: measured
      signal: transcript
      any_of: [換人講話，而且新講者連續講至少 1.2 秒]
      not_when: [對方講話中間不到 1.2 秒的短附和]
    spec:
      reference: 新講者第一個非語助詞的字的起點
      offset_sec: -0.2
      window_sec: [-1.0, 1.0]
      share_min: 0.8
    spec_basis: {offset_sec: measured_rounded, window_sec: measured, share_min: starting_point}
    spec_note: offset 取四集中位數的中間值、取到 0.1 秒；share_min 是人訂的起點，比四集最低的 0.83 略低
    measured:
      - metric: speaker_change_cut_offset_median_sec
        values: {doac-nate-soares: -0.22, doac-cembalest: -0.22, doac-montgomery: -0.10, doac-eisman: -0.15}
      - metric: speaker_change_cut_within_1s_share
        values: {doac-nate-soares: 0.833, doac-cembalest: 0.919, doac-montgomery: 0.826, doac-eisman: 0.842}
        baseline: {method: circular_shift, iters: 1000, mean: {min: 0.22, max: 0.31}}
    evidence:
      tier: varies
      borderline: true            # 中位數差 0.12 秒，容許差 3 格＝0.125 秒
      basis: measured
      n: 4
      n_events: {doac-nate-soares: 204, doac-cembalest: 236, doac-montgomery: 190, doac-eisman: 228}
      without: [doac-montgomery]
      seen_in: {doac: [4, 4]}
      spread_basis: abs_frames
      instrument: 切點偵測＋字級對齊逐字稿（主樣本用 WhisperX，其餘三集用字幕重新對齊）
      error: 逐字稿留不留語助詞，主樣本的中位數差 0.11 秒；切點落點與說話者交界的誤差還沒有對過答案
    check: {metric: speaker_change_cut_within_1s_share, level: advisory, pass: {min: 0.8}, pass_basis: starting_point}
    adopted: pending
    makeable: none
    makeable_ref: scripts/run_multicam_full.py
    makeable_note: 純切點規則，現有三機就能做
    source_ref: docs/research/editing-grammar/data/doac-cross-episode/ 各集的 stats_timing.json

  - id: PF-GFX-07
    lens: graphics
    segment: main
    consumer: [director]
    creator: doac
    statement: 這四集正片的圖卡每分鐘至少 0.31–0.89 次（三集是初篩，只知道下限）；出現圖卡時，內容多半是來賓在解釋有結構的概念
    trigger:
      basis: inferred
      signal: transcript
      any_of: [來賓開始解釋有結構的概念, 唸出觀眾可能不懂的專有名詞, 現場示範]
      note: 只從有圖卡的鏡頭回頭歸納，沒有量「出現這種內容時有幾成上圖卡」
    spec: {kind: qualitative, text: 圖卡跟著解釋出現，不是固定間隔}
    spec_basis: qualitative
    measured:
      - metric: graphic_events_per_main_min
        values: {doac-nate-soares: 0.31, doac-cembalest: 0.43, doac-montgomery: 0.89, doac-eisman: 0.77}
    evidence:
      tier: varies
      basis: measured
      n: 4
      n_events: {doac-nate-soares: 36, doac-cembalest: 48, doac-montgomery: 88, doac-eisman: 67}
      seen_in: {doac: [4, 4]}
      seen_note: 四集都有圖卡
      spread_basis: ratio
      instrument: 主樣本逐鏡精審；其餘三集每鏡一格初篩
      error: 初篩的漏檢率還沒量；三集的數字是下限
    check: null
    check_note: 上限沒有量到，訂不出允許範圍
    adopted: pending
    makeable: future
    makeable_note: Podcast 完整版目前只切機位，沒有排圖卡的流程
    source_ref: docs/research/editing-grammar/2026-12-05-doac-podcast-editing-analysis.md §8.5
```
