---
name: youtube-rough-cut
description: >
  YouTube 照稿影片的初剪：修修錄好的一支錄影＋文字稿 → Auphonic 處理聲音 → 用拍手找出講錯重講的地方剪掉
  → 停頓超過 0.5 秒縮成 0.25 秒 → 在 DaVinci Resolve 鋪成「v1 初剪」時間軸＋給修修一份剪輯報告。
  Triggers: /youtube-rough-cut、「初剪」「錄好了」「幫我剪這集」「把錄影剪一剪」。
  不用在：podcast 訪談（podcast-pipeline）、短片（shortform-cut）、已經剪好的片子要排畫面（youtube-director）。
---

# youtube-rough-cut — 照稿影片初剪

**版本：v1.0（2026-12-01）**　規格：`docs/plans/2026-11-15-youtube-script-video-rough-cut-and-director.md` §2。

全流程（規格 §0）：寫稿 → 錄影 → **初剪（本 skill）** → Director → Bridge 畫面規劃表 → DP → 鋪時間軸 → 定版。

## 修修定的（不要自己改）

| 項目 | 定版 | 修修原話 |
|---|---|---|
| 輸入 | 一支錄影（聲音錄在影片裡）＋文字稿 | 「基本上錄影就只會有一個檔而已」 |
| 錄影方式 | 講錯就拍手，重講 | 「B，拍手觸發，用稿決定刪到段落開頭。」 |
| 聲音 | 整支**原始音軌**先送 Auphonic，再剪；處理後另存、原檔不動 | 「A 先處理原檔」 |
| 找拍手 | 用**原始音軌**（降噪可能把拍手濾掉） | 2026-11-15 擔心「它也可能把拍手直接濾掉」→ 拍手偵測改用原始音軌 |
| 對不到 | 不剪，列進剪輯報告 | 「對不到就不剪。」 |
| 停頓 | 超過 0.5 秒縮成 0.25 秒；0.5 秒以內不動 | 「初剪一定要縮短過長的停頓啊」「當然是預設把停頓全部剪掉」 |
| 鋪時間軸 | 原始影片＋處理後的聲音用同一組剪點，從 29.97 字幕模板建，不輸出、不轉檔 | 「我要的是原始檔經過剪輯之後，鋪在 timeline 上面」 |
| 補剪 | 修修照剪輯報告在 DaVinci 補剪 | 「A，我在 DaVinci 補剪。」 |
| 辨識 | Memo（本機 large-v2），不用 WhisperX | 「就直接用 Memo.ai 了，WhisperX 從以前到現在就是做校對而已。」 |
| 稿 | 開始處理時複製一份進集數資料夾，之後改 vault 不影響這集 | 「可以，直接寫」 |

### 稿的格式（規格 §2.1）

- 一段＝空行隔開的一塊（修修：「一段就是我有空行的，叫做一段。」）。
- 不唸、不比對：「標題:」那行、`##`／`###` 小標題、`---`、`## Reference` 底下。
- `## Outro` 標示正片結束；底下照唸。

## 怎麼跑

修修說「初剪」或「錄好了」時，先問清楚（缺了就問，不要猜）：

1. **集數資料夾**：`G:\Footages\<日期> <標題>`，錄影檔放在裡面（只能有一個影片檔；不只一個就用 `--media`）。
2. **稿**：Obsidian 裡那份 `.md` 的路徑。

然後跑（一般 python；venv-v2 沒有 rapidfuzz）：

```powershell
python -m agents.brook.youtube_video.rough_cut.run "G:\Footages\<集數>" --script "<稿.md>"
```

會依序做（中間檔在 `<集數>\rough_cut_work\`，重跑時沿用，不會重送 Auphonic、不會重跑 Memo）：

1. **稿快照** → `script.md`
2. **聲音**：抽出原始音軌 → Auphonic（不裁頭尾靜音）→ `audio_processed.wav`。
   **硬檢查**：長度一樣、開頭中間結尾三處跟原始錄影差 10ms 以內，不然停下來（免費方案 jingle 裁不準
   時聲音會跟畫面錯開）。
3. **找剪點**（`rough_cut/claps.py`、`chunks.py`、`cuts.py`）：
   - 拍手：原始音軌高頻能量 20ms 內暴衝、80ms 衰減。
   - 用音量把錄影切成小段（每個拍手、每個超過 0.6 秒的停頓都切），一段一個小檔一次送 Memo 逐字辨識。
     整支一次送的話，拍手和長停頓附近的字時間會糊掉好幾秒，剪點就找錯。
   - 每個拍手：拍手後從哪一句重講，往前（最多 2 分鐘）找這一句上一次出現的位置，從那裡剪到拍手。
     錄影時修修常從講錯的那一句重講、不一定從段落開頭——兩種都剪得對。
   - 拍手前只有聽不出字的一小段（剛開口就拍手）：剪那一小段。
   - 對不到：不剪內容，只剪拍手聲本身，列進報告。
4. **縮停頓**：用原始音軌的音量量停頓（Memo 的字時間在停頓附近不準）；剪掉重講之後接縫兩邊的停頓合起來算。
   → `rough_cut.json`（剪點）＋`剪輯報告.md`。
5. **鋪「v1 初剪」**（要先開著 DaVinci Resolve；Resolve 只認 3.12 → venv-v2）：

```powershell
E:\nakama\.venv-v2\Scripts\python.exe -m agents.brook.youtube_video.timeline "G:\Footages\<集數>"
```

   V1 原始錄影（只放畫面）、A1 處理後的聲音，同一組剪點；從 29.97 字幕模板長出來（字幕軌是空的，
   字幕在補剪之後才做）。專案名稱＝集數資料夾名。

跑完把 `剪輯報告.md` 的「要你看的」唸給修修聽：時間是 **v1 初剪時間軸** 上的分:秒。

### 剪輯報告列的東西

- **有拍手但沒剪內容**：拍手後重講的句子在前面找不到（例：唸到小標題才拍手、重講時換了開頭、整句不要了）。
- **疑似重講**（沒拍手）：開頭講一半就重來、同一句連講兩次。只列不剪（規格 §2.4）。
- **唸到小標題**：錄影時把 `###` 小標題唸出來了。只列不剪。

## 實測紀錄

**2026-12-01《財富階梯》原始錄影 C5507（26 分鐘）對照修修手剪 B 版**：
- 拍手 52 個；剪掉重講 38 處，跟 B 版剪點的開頭大多差 1 秒內。初剪留 1029.9 秒，B 版 1016.5 秒。
- 對不到 5 處：2 處修修 B 版也沒剪內容（拍手後直接接下一段）；3 處是重講時換了開頭或整句不要。
- B 版有剪、但沒拍手的 8 處：沒拍手的重講 5 處（報告抓到）、唸到小標題 2 處（抓到 1 處，「策略一 百分之一
  法則」數字寫法不同沒抓到）、長停頓（縮停頓處理掉）。
- 報告誤抓 1 處：稿上本來就有的「萬分之一法則…百分之一法則」被當成連講兩次。
- Auphonic 處理後跟原始錄影三處比對都差 0.0ms（jingle 對齊裁切 6.409 秒）。
- 字幕：對稿 338 處不同，程式自動處理 220 處、Sonnet 判 118 處（約 1.5 分鐘）→ 384 句，最長 22 字。
  Sonnet 一開始把講的「跟」改成稿的「和」10 處——「跟／和」是換說法（唸起來不一樣），要 `heard`；
  只有同音不同寫法（甚麼／什麼、他／它、揹／背）才照稿。給 Sonnet 的說明要寫清楚這條。
- 註：這支錄影修修當時還沒照新的拍手規則錄（拍手了，但常從講錯那一句重講、有幾處沒拍手），
  所以只拿來驗證程式，真正的驗收是下一支新錄影。

## 補剪之後：字幕（規格 §2.3 第 6–9 步）

修修在 DaVinci 照報告補剪好、說「補剪好了」，依序跑（`subtitles.py`；動到 Resolve 的兩步用 venv-v2，
其他用一般 python——venv-v2 沒有 rapidfuzz）：

```powershell
# 6. 讀回目前的時間軸 → versions/v<N>.json（要開著 Resolve）
E:\nakama\.venv-v2\Scripts\python.exe -m agents.brook.youtube_video.rough_cut.subtitles readback "<集數>"
# 7. 照最新一版剪點接出處理後的聲音 → 切段送 Memo 逐字辨識
python -m agents.brook.youtube_video.rough_cut.subtitles recognize "<集數>"
# 8a. 對齊稿 → subs/v<N>/diffs.json
python -m agents.brook.youtube_video.rough_cut.subtitles diff "<集數>"
```

- **讀回**用 `GetLeftOffset`（2026-12-01 實測 145 段一格不差；`GetSourceStartFrame` 有 63 段少 1 格），
  再用每段實際秒數交叉核對。V1 上不是原始錄影的段不算剪點，記在 `others`。
- **聲音**不叫 Resolve 算繪：照讀回的剪點直接從 `audio_processed.wav` 切出來接起來（A1 就是它，用同一組
  剪點），字幕時間＝時間軸時間。修修若在 DaVinci 動了音量、淡入淡出，辨識不受影響。
- **辨識**一樣切段送 Memo `-ml 1`（文字跟整句模式一樣，字時間比較準，斷句才切得準）。

### 8. 校對（agent 判斷）

`diffs.json` 每一處是「Memo 聽到的」跟「稿上的」不一樣的地方。程式已經自動處理、填好 `decision` 的不用管：
一樣的字（簡繁、英文大小寫不同；英文大小寫照稿）、稿上沒寫的語助詞（拿掉）、只有講的（臨場加講，保留）、
數值一樣的數字（照稿的寫法）、稿上有沒講的（不出）。

`decision` 是 null 的每一處，照規格 §2.5 判斷，寫 `subs/v<N>/judgments.json`：
`{"d001": "script"}`（用稿）／`"heard"`（用講的）／`"<自己寫的字>"`（兩邊都不對時）。

- 辨識錯字、專有名詞 → `script`。換了說法、臨場加講 → `heard`。拿不準就看 `before`／`after` 上下文。
- 同音不同寫法（甚麼／什麼、他／它）→ `script`；**唸起來不一樣的就是換說法**（跟／和、處於／站在）→ `heard`。
- **判斷者預設 Sonnet**：開一個 `model: "sonnet"` 的 subagent，給它 diffs.json 的路徑、稿的路徑和上面規則，
  叫它只寫 judgments.json。
- **第一集多一步**：同一份 diffs.json 另開 `model: "haiku"` 的 subagent，寫 `judgments.haiku.json`，然後：

```powershell
python -m agents.brook.youtube_video.rough_cut.subtitles compare "<集數>"
```

  把 `subs/v<N>/對照.md`（兩邊意見不同的每一處：Memo 聽到／稿上／Sonnet／Haiku）給修修裁決，
  他的裁決寫回 judgments.json。Haiku 跟修修一致的比例跟 Sonnet 差不多 → 之後改用 Haiku；
  明顯較差 → 續用 Sonnet、不再對照（修修：「可以」）。

```powershell
# 8b. 套用判斷 → transcript.srt（書名《》、術語「」照稿；斷句用 shared/cue_builder；字幕間不留空隙）
python -m agents.brook.youtube_video.rough_cut.subtitles apply "<集數>"
# 9. 最新一版剪點＋字幕鋪新的一條「v<N+1> 字幕」，舊版收進「舊版時間軸」bin（要開著 Resolve）
E:\nakama\.venv-v2\Scripts\python.exe -m agents.brook.youtube_video.rough_cut.subtitles place "<集數>"
```

transcript.srt 就是交給 Director 的那一份（`youtube-director`）。
