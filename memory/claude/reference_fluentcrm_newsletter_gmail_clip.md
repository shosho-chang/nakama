---
name: reference_fluentcrm_newsletter_gmail_clip
description: 電子報在 Gmail 結尾被截斷＝寄出的 HTML 超過約 102 KB，不是字數上限；FluentCRM 區塊編輯器每段多 0.8 KB；含估算式、量法、修法
metadata:
  type: reference
---

**電子報在 Gmail 結尾被截斷，是整封 HTML 超過約 102 KB，不是字數上限。**
FluentCRM 的區塊編輯器會把每個段落區塊各包一層 table＋行內樣式，一段固定多出約
0.8 KB，跟那段寫幾個字無關。這是寫死在外掛裡的（3.3.5，
`fluent-crm/app/Services/GutenbergEmailParser.php` 的 `la-default` 包裝），沒有開關。

**Why**：2026-12-11 修修寫完一封電子報，手機和電腦收到的測試信結尾都被截掉，他以為
是超過字元限制。實測（Simple 版型）：

| 版本 | 一般段落 | 寄出的 HTML | Gmail 顯示 |
|---|---|---|---|
| 原稿（約 5,200 字、6 圖、3 標題） | 87 | 120,783 bytes | 結尾被截（連取消訂閱連結一起） |
| 併段落後，文字完全相同 | 50 | 93,662 bytes | 修修確認完整 |

文字本身只佔 15 KB，六成是段落的隱藏包裝。這次也順便證實門檻是照**解碼後的 HTML**
算：93.7 KB 那封在 Gmail 裡存的整封信（quoted-printable 編碼＋標頭）是 143 KB，照樣
沒被截。所以量大小要量 HTML 本身，不要看 Gmail API 的 `sizeEstimate`。

**估算式**（Simple 版型）：

> 總大小 ≈ 19 KB（版型頭尾）＋ 0.81 KB × 段落數 ＋ 1.15 KB × 圖片數 ＋ 1 KB × 標題數
> ＋ 文字本身（中文 3 bytes／字）

好記的版本：一般段落 60 段以內、全文 5,500 字以內、圖片 6 張左右，約 95 KB。目標抓
100 KB 以下；正式寄送會因追蹤連結再略大一點（未實測）。

**How to apply**：

- 修修說電子報「後面被卡掉／被截斷」→ 先量寄出的 HTML 大小，不要從字數猜。
  FluentCRM 在 `fleet.shosho.tw`，存取方式見 freedom-fleet repo 的
  `memory/fleet_community_stack.md`。
- **量法一**：FluentSMTP 寄信紀錄表（`fsmpt_email_logs`）的 `LENGTH(body)`，測試信也
  會記。只留約 8 天，所以沒辦法回頭比舊期數。查的時候用 subject 篩，不要把收件人欄位
  印出來（那是訂閱者個資）。
- **量法二（不寄信）**：`wp eval-file` 照 `CampaignController::sendTestEmail` 的步驟
  跑到 `Mailer::send` 之前（`BlockParser::parse` → `fluent_crm/parse_campaign_email_text`
  → `fluent_crm/email-design-template-<版型>` filter → 替換頁尾），`strlen` 就是寄出
  大小。2026-12-11 驗過：跟實際寄出的那封逐 byte 相同，只差每次隨機的 block id。要
  載入外掛，不能加 `--skip-plugins`。
- **修法**：不刪字。把相鄰的短段落併成同一個 paragraph 區塊，中間用 `<br>​<br>`
  （兩個 `<br>` 夾一個零寬空白，修修的草稿裡原本就有這種段內空一行的寫法，版面不會
  出現新樣子）。每併一處省約 0.73 KB。問候、署名、粗體小標、標題、圖片、引言不動。
- **寫回**：`Campaign::findOrFail(id)->fill(['email_body' => …])->save()`，跟編輯器存檔
  同一條路（`Sanitize::campaign` 不處理 `email_body`）。只動 `draft`；先備份原文；寫入
  前比對 sha 確認草稿沒被改過；提醒修修重新整理編輯器分頁，否則舊分頁一存檔就蓋回去。
- **驗證**：改完比對可見文字、連結、圖片網址逐一相同，再寄測試信。有沒有被截只有
  修修看得到（Gmail API 看不出來），要請他拉到信尾確認。
