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

讀完這些就動手寫。欄位、去背圖檔名、每一條規則都在 brief.md 與 copy-voice.md；`agents/`、`scripts/`、`shared/`
的程式碼不用讀，寫錯了指令會把原因印出來。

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
4. 盲審，只有這一輪：用 `<<reviewer>>` 子代理同時派兩位（同一則訊息裡發兩個），互不知道彼此的結果。
   每位交代四件事：lens 名稱與下面的說明；讀 `<<work>>/copy_spec.v1.json`、定稿貼文、
   `<<work>>/evidence.md`；把意見寫到 `<<work>>/review_<lens>.json`；格式照抄這一段：
   `{"lens": "<lens>", "verdict": "pass|revise", "findings": [{"finding_id": "<lens>-01",
   "severity": "high|medium|low", "page_id": "...或 null", "claim": "...", "page_copy_quote": "卡片上的原字串，
   一字不差，或 null", "evidence_ids": ["B0001"], "suggested_change": "..."}]}`。
<<lenses>>
5. 讀那兩份檔，逐條對照文案與逐字稿查證，一次決定完，寫 `<<work>>/decisions.json`：
   `{"accepted": [{"finding_id": "...", "fix": "改了什麼，一句話"}], "rejected": [{"finding_id": "...",
   "reason": "..."}], "blockers": []}`。
   - 高、中的意見每一條都要決定；低的可以不列，程式會記成不改。
   - 高嚴重度的出處問題一定要改；有證據的意見不能因為只有一位提就不採用。
   - 要求加入貼文角度以外主題的不採用。要求更吸引人的，用一件具體的事回應，不加口號、懸念或收尾句。
   然後用 Edit 只改 `draft.json` 裡要改的那幾張（不要整份重寫），重跑第 3 步。
6. 第 3 步會列出「改過、還沒覆核出處的卡」和覆核包的路徑。派**一位** `<<reviewer>>`（lens `brand_evidence`），
   只給它覆核包與 `recheck_N.json` 這兩個路徑：覆核包裡有改過的卡和它們引用的前後文，不用讀別的；
   格式同上，finding_id 用 `recheckN-01`，每條都要有 page_id。
   有高、中的問題就改那幾張、重跑第 3 步、再派一次；低的不用改。同一張卡改了兩次還是不對，
   就改用來賓的原話或拿掉那一句。
   沒有任何一張卡改過，就跳過這一步。
7. 組審稿總結檔（照抄）：`"<<python>>" scripts/ig_cards_tools.py panel "<<episode>>" --revision <<rev>>`
   它會把還差的事一次列完，補齊再跑。
8. 出圖（照抄）：
   `"<<python>>" scripts/run_podcast_carousel.py "<<episode>>" --copy-spec "<<work>>/copy_spec.v1.json" --panel-result "<<work>>/panel_result.v1.json" --force`
   失敗就照錯誤訊息改，再跑。
9. 用 Read 一次打開 `<<episode>>/ig-carousel/revisions/<<rev>>/pages/` 全部的 PNG，照 pilot-feedback.md 的清單
   看完每一張，把要改的先全部記下來，再一次改完、重出一次：
   - 照片蓋到標題或任何一個字：在 draft.json 換一張 `packaging/cutouts/` 裡的去背圖（同一位、表情合適、
     頭頂比較低的那張），跑第 3 步與第 8 步。
   - 字被切、擠成一團、壓到對話框的邊：改文案，跑第 3 步、第 6 步（只覆核改過的那幾張）、第 7 步、第 8 步。
   - 標題換行由程式排平均，不要為了換行好看去改字。
   重跑出圖只會重畫變了的那幾張。

## 規矩
- 嚴禁幻想：每一句卡片文字都要對得上逐字稿；沒有出處的不寫。
- 不改這一版工作夾以外的任何檔；不要打開 Bridge、不要發布、不要碰 review_feedback 或任何 job。
- 全部用繁體中文。
- 做完最後一則訊息只回一行 JSON：`{"revision": "<<rev>>", "pages": <張數>, "guest_title": "...", "notes": "給修修的一兩句"}`
