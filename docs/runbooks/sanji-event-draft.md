# Sanji 建社群活動／開內部會議（Slack → freedom-fleet 執行）

> 2026-11-16 改寫：FCA 外掛退役，改用 FluentCommunity 2.14 內建的 FluentEvent。
> 分工依 ADR-071 修訂（分工 B）：nakama 只管 Slack 對話；開 Zoom、做封面、發活動都在
> freedom-fleet 執行（`python -m fleet.events`，經 `shared/fleet_events.py` 呼叫）。

## 兩個功能

| 功能 | 觸發詞 | 做什麼 | 程式 |
| --- | --- | --- | --- |
| 建社群活動 | 建活動／建立活動／新增活動／開活動／活動草稿／幫我開一場 | 確認卡（含封面預覽）→ 確認後開 Zoom（線上）→ 在社群發**待審核**活動 | `gateway/handlers/sanji_event.py` |
| 開內部會議 | 內部會議／開會議／約會議／開個會／排個會／開一場會，或一般說法（見下方） | 確認卡（含與會者）→ 確認後只開 Zoom、寄行事曆邀請，開會前 15 分鐘私訊每位與會者 | `gateway/handlers/sanji_meeting.py` |

兩個都有「建活動」字樣時走建活動。

開會的**一般說法**（2026-12-06 起）：「安排明天下午 2 點的週會」「幫我排週三的例會」「約曉宣明天開會」
「明天兩點的週會幫我排一下」「12/7 14:00 開會，與會者 曉宣、修修」也會進開會流程。提到紀錄／逐字稿／
摘要／筆記就不算（那是會議紀錄的事）。一般說法要先經過 freedom-fleet 的會議紀錄判斷，不是會議紀錄的事才開會；
只有上表六個詞會直接跳過那一步。規則在 `sanji_meeting.is_meeting_request`。

都沒對到的話是**純聊天模式，Sanji 沒有任何工具**：不會查行事曆、不會開會。它要是想假裝呼叫工具，
回覆會被整段換成「請用『開個會：…』重講」的提示（`gateway/handlers/sanji.py`）。

活動網址預設「日期＋類型」（例 `2026-11-28-book-club`），社群貼文與活動內頁共用；確認卡上會顯示，
說「網址改成 xxx」可改（只能英數和 -），撞名站上自動加 `-2`。

## 行事曆（兩個功能都有）

跟 Nami 同一套（`shared/google_calendar.py`，修修的主行事曆）：出確認卡前查時段衝突，有衝突就列出衝突與附近空檔，
「確認」會被擋下，要改時間或回「照排」；確認建立後把活動／會議寫進行事曆（idempotency key
`sanji-event-<feed_id>` / `sanji-meeting-<zoom_id>`，重試不會重複）。行事曆讀不到或寫不進去都不擋流程，只在訊息裡提醒。
只看得到修修的行事曆。程式：`gateway/handlers/sanji_calendar.py`。

## 開內部會議（2026-12-03 修修裁決）

- **誰都可以請 Sanji 開**：私訊 Sanji 或在頻道 @Sanji 說「開個會…」都行。請 Sanji 開會的人就是**發起人**。
  （前提是這個人本來就能叫 Sanji：gateway 只放行修修＋ `config.yaml` 的
  `gateway.slack.extra_allowed_users.sanji` 白名單，見 `gateway/access.py`。要讓新同事能開會，先把他的
  Slack user ID 加進白名單，再加進團隊名冊。）
- **開會時講與會者名字**：例如「明天 10 點開個會，內部週會，跟曉宣、修修」。名字逐一對**團隊名冊**
  （`SANJI_TEAM_ROSTER`，名字或別名要完全相符）：
  - 沒講任何與會者 → Sanji 追問「與會者（直接打名字…）」。「我」「我們」不算名字。
  - 講了但名冊對不到 → 列出對不到的名字和名冊上的名字，請她改。
  - 確認卡上可以說「加上小明」「拿掉修修」改名單。
  - 第一則訊息裡用 Slack 的 @ 標人會被 gateway 濾掉（`gateway/bot.py` 對 Sanji 拿掉所有 `<@…>`），
    請直接打名字；在討論串回覆裡 @ 標人可以，會用 Slack ID 對名冊。
- **發起人一定算與會者**：用 Slack ID 對名冊；不在名冊上也照樣記他的 Slack ID、照樣私訊提醒，只是沒有
  email、收不到行事曆邀請（確認卡會註明）。
- **行事曆**：一律寫在修修的 Google 行事曆（Sanji 只有修修的權杖），邀請寄給所有有 email 的與會者。
- **Obsidian Task**：只有修修（`SLACK_USER_ID_SHOSHO`）在與會者名單裡才建（「會議邀請誰，就寫進那個人的
  行事曆與 Obsidian」）。
- **提醒**：開會前 15 分鐘，對每位與會者各自開私訊（`conversations.open`）排一則
  `chat.scheduleMessage`，**不再發 #freedom-fleet 頻道**。離開會不到 15 分鐘就不排。
  有人沒排成時流程保留，回「確認」只補沒排成的人，已排的不重複。提醒是最後一步，排失敗不會擋行事曆與 Task。
- **交給 freedom-fleet**：開 Zoom 時 payload 多帶 `creator`（發起人 Slack ID）與 `attendees`
  （與會者 Slack ID 陣列，含發起人），讓 freedom-fleet 記錄、之後會議紀錄審核給開會的人。舊版
  freedom-fleet 會忽略多的欄位。
- 舊對話（2026-12-03 前開的確認卡，state version 1）回「確認」時會先被追問與會者，不會照舊名單直接開。

## 建社群活動：誰在哪一關審

0. **必填，缺了 Sanji 就追問**（2026-12-02 修修選「方案 A：範本＋缺了就追問」）。一場活動在社群上是兩樣東西，
   範本也分兩段填，每一格都必填：
   - **【社群貼文】**發在哪個討論區、貼文標題（也是公告信主旨）、要不要寄公告信、貼文內文
   - **【活動】**活動名稱、日期與開始時間、結束時間（或長度）、實體還是線上（實體一定要有地點）、活動介紹

   例外：**線上活動沒講結束時間／長度就算 1.5 小時**（修修 2026-12-03），確認卡時間後面會註明「先抓 1.5 小時」；
   實體活動照舊追問。之後改成實體時，這個預設會收回、改成追問結束時間（`duration_defaulted`）。

   公告信是 FluentCommunity 原生的「send announcement email to space members」，修修要求一定要她選要或不要，
   沒講不會預設不寄；只差這一項時回一個字「要」「不要」就好。報名方式一律 RSVP（修修 2026-12-02），不讓她選。
   貼文和活動要用同一段時，她要明講（「貼文標題：同活動名稱」「貼文內文：跟活動介紹一樣」），
   沒講而模型拿活動的欄位來填會被擋下來追問。只講「建活動」時 Sanji 直接回範本：

   ```
   建活動
   【社群貼文】
   發在：（討論區名稱）
   貼文標題：（也是公告信的主旨）
   公告信：（要或不要，一定要選一個）
   貼文內文：
   （整段貼上，我會一字不改照用）

   【活動】
   活動名稱：
   時間：（例：12/20（六）20:00–22:00；線上沒寫結束就算 1.5 小時）
   形式：（線上或實體）
   地點：（實體才填，場地＋地址）
   活動介紹：
   （整段貼上，我會一字不改照用）
   ```

   範本裡的括號提示沒改掉就貼回來時，Sanji 會先拿掉（`_TEMPLATE_HINTS`），不會把「線上或實體」「要或不要」
   當成她的答案，該格會被追問。貼文內文、活動介紹都逐字照抄；模型改寫了就不採用、改成追問
   （正在追問的那一段，她回的整則訊息就是答案）。
   貼文標題送給 freedom-fleet `post` 的 `post_title`（外掛 2026-12-02 起支援；舊外掛會忽略它、改用活動名稱）。
   報名方式固定送 FluentEvent `entry_type=rsvp`（會員按「會去」；線上活動按了才看得到會議連結）。
   FluentEvent 自己必填的是 title／start_at／end_at／venue_type／entry_type（`EventRequest::RULES`），
   「實體要有地點」是我們加的。人數上限（`capacity`）目前艦隊外掛白名單沒放行，Sanji 送不過去。
1. **內容審核在 Slack 確認卡**：也分【社群貼文】（討論區、貼文標題、公告信、貼文內文全文）和【活動】
   （名稱、時間、地點／Zoom、報名方式、網址、封面預覽連結、活動介紹全文）兩段。
   社群上看不到待審核活動的內頁（FluentEvent `CommunityEvents::canViewFeed` 只放行
   published／unlisted），所以內容一定要在這裡看清楚。
2. 回「確認」後，活動以「待審核」發到 space：一般會員看不到。
3. **上線開關在社群**：打開那篇貼文 → Review → Approve Post（FluentCommunity Pro 內建審核）。
   核准那一刻才觸發「新貼文」通知；勾了公告信的話，核准後約 5 分鐘寄給 space 全部成員。

**封面依類型配色**（2026-12-03）：讀書會＝暖米色底、主題直播＝天空底＋小標前綠色直播點、實體聚會＝深藍底白字；
日期膠囊最前面的 icon 表示線上（攝影機）或實體（地圖針）。nakama 只送 `kind`／`is_online`，畫圖在 freedom-fleet
`fleet/events/cover/render.py`。

**AI 插圖可以重畫**（2026-12-03 修修）：直播、實體聚會的確認卡主圖那行會教她兩種說法——「插圖改成 ……」＝換主題重畫（模型把中文寫成英文場景；`_resolve_illustration_topic` 守門：這次訊息沒提到插圖／畫，模型改的主題不採用，改時間之類不會害封面重畫）；「重畫插圖」「再畫一張」＝同主題再畫一張（不叫模型，`illustration_round` +1 進封面快取鍵）。兩種都會丟掉她之前附的圖、改用 AI 插圖。讀書會回重畫會被告知「封面放書封，沒有 AI 插圖」。

**讀書會要有書封**（2026-11-17）：讀書會沒附書封時，確認卡主圖那行會標「還沒有書封」，回「確認」也會先被問一次；
把書封圖貼在同一串就會重做封面，不放書封要回「不用書封」。

**作者是發起人**（2026-11-17）：貼文仍由 sanji 帳號建立（權限、審核紀錄、公告信都照舊），建好後由艦隊外掛把
社群貼文、活動內頁、動態紀錄的作者改成發起人（`SANJI_EVENT_AUTHORS` 對照；網站端只接受該 space 的成員或站長）。
沒改成時，成功訊息會寫「發文者：這次還是 Sanji」和原因。

## 設定

| env（nakama `.env`） | 說明 |
| --- | --- |
| `SANJI_EVENT_AUTHORS` | 誰請 Sanji 建活動，社群上就掛誰的名字。格式 `Slack user ID:網站 user id`，逗號分隔（例 `U0CFJS8A8K1:92`＝曉宣）。對不到的人照舊由 sanji 發 |
| `SANJI_TEAM_ROSTER` | 團隊名冊（開內部會議對與會者用）。格式 `名字/別名/別名\|email\|Slack user ID`，多人用 `;` 分隔，別名可省略（例 `曉宣/小宣\|xs@…\|U0CFJS8A8K1`）。含 email，只放 VPS `.env`。沒設時退回讀舊的 `SANJI_MEETING_ATTENDEES`（同格式、沒有別名） |
| `SLACK_USER_ID_SHOSHO` | 修修的 Slack ID（gateway 本來就要）；內部會議用它判斷修修有沒有參加、要不要建 Obsidian Task。沒設就不建 Task |
| `FREEDOM_FLEET_DIR` / `FREEDOM_FLEET_PYTHON` | freedom-fleet 位置（預設 `/home/freedom-fleet`、`<dir>/.venv/bin/python`）；本機開發要自己設 |
| `SANJI_SLACK_BOT_TOKEN` | 下載附圖、排提醒 |

可以發活動的討論區不是 env，是 **`config/sanji-event-spaces.yaml`**（slug＋名稱；gateway 每次建活動都重讀，
改了不用重啟）。站上新增或改名討論區時改這份。只能放 type=community 的 space（FluentEvent 不接受課程 space）。
舊的 `SANJI_EVENTS_SPACE` / `SANJI_EVENTS_SPACE_LABEL`（2026-12-02 前每場活動寫死發同一個 space）已不再讀取，
VPS `.env` 裡留著也沒影響，可以刪。
`SANJI_MEETING_CHANNEL`（2026-12-03 前內部會議提醒發的頻道）已不再讀取（提醒改成私訊），留著沒影響，可以刪。
`SANJI_MEETING_ATTENDEES` 在 `SANJI_TEAM_ROSTER` 設好之後也不再讀取。

Zoom／OpenAI／WP（sanji 帳號）金鑰都在 **freedom-fleet 的 `.env`**，nakama 不再需要；子行程只拿最小環境變數，
nakama 的金鑰不會流過去。

Slack 前提：Sanji app 要有 `files:read`（下載附圖）、`chat:write`（排提醒）與 `im:write`（`conversations.open`，開會前私訊與會者）。

## 在 VPS 手動自測（不經 Slack）

Sanji 在 gateway 裡的 Claude 呼叫走**訂閱額度**（Agent SDK）：`gateway/__main__.py` 啟動時
`set_runtime_group("gateway")`，`shared/llm.py` 的 `L1_CUTOVER_GROUPS` 才會把呼叫切到 L1。
自己寫腳本跑 `SanjiHandler` 時**一定要先** `set_runtime_group("gateway")`，否則會掉到 Anthropic API
（按量計費）路徑。

## 安全設計

- 貼文內文、活動介紹逐字照抄：LLM 解析出的若不是使用者原文的片段就不採用、改成追問（不再把整則訊息塞進去，兩段會混在一起）。
- 討論區、實體／線上、結束時間（線上除外，預設 1.5 小時）、公告信沒講就追問，不依活動類型猜；確認那一刻再檢查一次必填（討論區清單改過也擋得住）。
  模型給的討論區要使用者真的講了、公告信要這則訊息真的提到公告信／寄信才採用（文案裡的字不算）。
- 中途失敗保留進度：封面做過不重做、Zoom 開過不重開。發活動那步若是逾時／5xx／站上已建但缺審核紀錄
  （freedom-fleet 回 `maybe_created`），回覆會提醒先到該 space 看有沒有那篇待審核貼文，避免重複。
- 封面預覽在確認前就上傳到網站媒體庫；取消不會自動刪。

## 排錯

| 症狀 | 原因 |
| --- | --- |
| 「這則活動資訊我沒整理成功」 | LLM 呼叫失敗或沒回 JSON；看 gateway log `event_parse ask failed`。 |
| 確認卡「預覽：這次沒產生成功」 | freedom-fleet `cover` 失敗；看訊息，常見是字型（VPS 要有 fonts-noto-cjk-extra）。 |
| 封面沒有 AI 插畫 | freedom-fleet `.env` 沒有 `OPENAI_API_KEY`（2026-11-16 已補上並實測生圖成功）；錯誤訊息會寫「缺 OpenAI API key」。HTTP 400 `does not exist`＝模型被 OpenAI 下架，改 `fleet/events/cover/illustration.py` 的 `MODEL`（2026-12-03 起 `gpt-image-2.6-sunburst`；要支援透明背景）。 |
| 「找不到 freedom-fleet 目錄」「無法啟動 freedom-fleet」 | `FREEDOM_FLEET_DIR` / `FREEDOM_FLEET_PYTHON` 錯。 |
| 卡在「發待審核活動」，HTTP 403 | sanji 帳號缺 `fleet_community_events` 權限，或不是該 space 成員。 |
| 內部會議卡在「排私訊提醒」，`missing_scope` | Sanji app 缺 `im:write`，到 Slack app 設定加 scope 後重新安裝。 |
| 內部會議卡在「排私訊提醒」，某人 `user_not_found` | 團隊名冊上那個人的 Slack ID 打錯。改 `SANJI_TEAM_ROSTER` 後回「確認」只補那個人。 |
| 內部會議一直問「名冊上找不到」 | 名字沒有完全相符；把常用叫法加成別名（`名字/別名`）。 |
| 卡在「開 Zoom 會議」 | Zoom S2S 憑證錯誤或過期（freedom-fleet `.env`）。 |
