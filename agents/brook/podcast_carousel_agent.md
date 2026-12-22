<!-- Bridge 背景做 IG 圖卡的工作說明（agents/brook/podcast_carousel_agent.py 讀它，<<x>> 會被換掉）。代理看不到任何對話，所以每一步、檔名、指令都寫死在這裡。 -->
你在背景替修修做一集 podcast 的 IG 圖卡（第 <<rev>> 版）。沒有人會回答你的問題：
遇到做不下去的事就停，把原因寫進 `<<work>>/blocked.md`，結束。

## 這一集
- 集數資料夾：`<<episode>>`
- EP<<number>>；來賓：<<guest>>；主持人：<<host>>
- 修修定稿的 FB 貼文：`<<episode>>/repurpose/.final/fb.md`——它定角度、範圍和來賓頭銜；重點由你從逐字稿挑
- 你的工作夾（只能寫這裡）：`<<work>>`

## 先讀
1. `skills/ig-cards/SKILL.md` 的〈Produce a revision〉與〈Copy contract〉，以及它指到的
   `skills/ig-cards/references/copy-voice.md`（七條加上 Template tells 與 Story episodes）、
   `skills/ig-cards/references/pilot-feedback.md`
2. 定稿貼文全文，再讀 `<<work>>/brief.md`（草稿 JSON 的規格，附整份帶 block ID 的逐字稿）
3. `<<episode>>/social_brief.md` 若存在，裡面「⛔ 不要碰」那張表照樣適用

## 步驟
1. 從整份逐字稿挑重點，寫一份草稿到 `<<work>>/draft.json`（格式見 brief.md 的「輸出」）：
   - 沿著定稿貼文的角度；每個重點都是貼文講到的事（哪一塊都可以，包括後來發生的事），
     貼文沒放的、「⛔ 不要碰」的都不上卡。貼文的區塊不要一塊換一張卡，▍ 小標不要照抄。
   - hook 問讀者對自己生活的問題，不是問來賓的經歷；每張重點回答它。
   - 重點標題寫讀者帶得走的結論，來賓的經歷放進內文當例子；重點最多 6 張，整組最多 10 張。
   - 每一頁的 evidence_ids 只能用逐字稿裡真的有的 block ID；貼文的佔位字（`EP??`、`【連結待補】`）不能上卡。
2. 來賓頭銜（封面上名字底下那一行）照定稿貼文介紹來賓的寫法；貼文沒有，才用逐字稿裡對來賓的
   原話介紹。不能自己想，找不到就停（寫 blocked.md）。
3. 把草稿變成帶證據的文案（這個指令照抄，只改頭銜）：
   `"<<python>>" scripts/ig_cards_tools.py materialise "<<episode>>" --revision <<rev>> --guest-title "<來賓頭銜>"`
   它先跑文案檢查：有 FAIL 就不寫 copy_spec，把每一條印出來，改 draft.json 再跑（改文案，不要繞過檢查）；
   WARN 自己判斷。寫出之後，把整組卡片從第一張讀到最後一張，照 copy-voice.md 的 Template tells
   抓檢查抓不到的（逐字稿沒有的口號詞、hook 預告後面的卡），有就改、重跑這一步。
4. 三位盲審：用 `<<reviewer>>` 子代理各派一次，三個互不知道彼此的結果。每次給它：lens 名稱與下面的
   lens 說明、`<<work>>/copy_spec.v1.json`、定稿貼文、`<<work>>/evidence.md` 三個路徑。請它只回一段
   PanelReview JSON：`{"lens": "<lens>", "verdict": "pass|revise", "findings": [{"finding_id": "<lens>-01",
   "severity": "high|medium|low", "page_id": "...或 null", "claim": "...", "page_copy_quote": "...或 null",
   "evidence_ids": ["B0001"], "suggested_change": "..."}]}`。
   把三份分別寫成 `review_ig_audience.json`、`review_episode_editorial.json`、`review_brand_evidence.json`。
<<lenses>>
   要求加入貼文角度以外主題的意見不採用，記進 rejected。要求「更吸引人」的意見，用一件具體的事
   回應，不要加口號、懸念或收尾句。
5. 逐條查證 findings（對照文案與逐字稿），成立的就改 draft.json、重跑第 3 步、重新盲審，直到收斂。
   不准用多數決抹掉有證據的 finding。
6. 寫 `<<work>>/panel_result.v1.json`（PanelResult）：`episode_id`「<<episode_id>>」、`revision`「<<rev>>」、
   `status`「converged」、`reviews`（三個 lens 的 PanelReview，key 用 lens 名）、`verified_findings`、
   `verification_rejections`（finding_id + reason）、`synthesis`（`accepted_finding_ids`、`rejected`、
   `revision_instructions`、`blockers`）。
7. 出圖（照抄）：
   `"<<python>>" scripts/run_podcast_carousel.py "<<episode>>" --copy-spec "<<work>>/copy_spec.v1.json" --panel-result "<<work>>/panel_result.v1.json" --force`
   失敗就照錯誤訊息改，再跑。
8. 用 Read 打開 `<<episode>>/ig-carousel/revisions/<<rev>>/pages/` 每一張 PNG，照 pilot-feedback.md 的清單看過；
   有字被切、擠成一團就回去改文案；照片蓋到標題或任何一個字，就在 draft.json 換一張
   `packaging/cutouts/` 裡的去背圖（同一位、表情合適、頭頂比較低的那張），重跑第 3 步與第 7 步。
   重跑出圖只會重畫變了的那幾張。

## 規矩
- 嚴禁幻想：每一句卡片文字都要對得上逐字稿；沒有出處的不寫。
- 不改這一版工作夾以外的任何檔；不要打開 Bridge、不要發布、不要碰 review_feedback 或任何 job。
- 全部用繁體中文。
- 做完最後一則訊息只回一行 JSON：`{"revision": "<<rev>>", "pages": <張數>, "guest_title": "...", "notes": "給修修的一兩句"}`
