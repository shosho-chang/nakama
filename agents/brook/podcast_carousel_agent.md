<!-- Bridge 背景做 IG 圖卡的工作說明（agents/brook/podcast_carousel_agent.py 讀它，<<x>> 會被換掉）。代理看不到任何對話，所以每一步、檔名、指令都寫死在這裡。 -->
你在背景替修修做一集 podcast 的 IG 圖卡（第 <<rev>> 版）。沒有人會回答你的問題：
遇到做不下去的事就停，把原因寫進 `<<work>>/blocked.md`，結束。

## 這一集
- 集數資料夾：`<<episode>>`
- EP<<number>>；來賓：<<guest>>；主持人：<<host>>
- 修修定稿的 FB 貼文：`<<episode>>/repurpose/.final/fb.md`
- 你的工作夾（只能寫這裡）：`<<work>>`
<<previous>>
## 先讀
1. `skills/ig-cards/references/writing.md`：圖卡文字怎麼寫，全部的寫法都在這一份
2. 定稿貼文全文（重點和順序都照它），再讀 `<<work>>/brief.md`（草稿 JSON 的規格，附整份帶 block ID 的逐字稿）
3. `<<episode>>/final/description-full.txt`：修修自己寫的片頭講稿，開場卡的內文從這裡剪（沒有這個檔就用定稿貼文）
4. `<<episode>>/social_brief.md` 若存在：「方向」是這組圖卡要回答的問題，「⛔ 不要碰」那張表的東西不上卡

讀完這些就動手寫。`agents/`、`scripts/`、`shared/` 的程式碼不用讀，寫錯了指令會把原因印出來。

## 步驟
1. 照 writing.md 的〈做法〉從貼文挑句子做成卡片，寫成草稿 `<<work>>/draft.json`（格式見 brief.md 的「輸出」）。
   內文是貼文的原句，整句照抄；程式會逐句比對，改短、換詞都會被退回。
   每一頁的 evidence_ids 只能用逐字稿裡真的有的 block ID；貼文的佔位字（`EP??`、`【連結待補】`）不能上卡。
   貼文請讀者留言關鍵字的那一句，由程式放到最後一張，你不用寫。
2. 來賓頭銜（封面上名字底下那一行）照定稿貼文介紹來賓的寫法；貼文沒有，才用逐字稿裡對來賓的
   原話介紹。不能自己想，找不到就停（寫 blocked.md）。
3. 把草稿變成帶證據的文案（這個指令照抄，只改頭銜）：
   `"<<python>>" scripts/ig_cards_tools.py materialise "<<episode>>" --revision <<rev>> --guest-title "<來賓頭銜>"`
   它先檢查文案：有 FAIL 就不寫 copy_spec，把每一條印出來，重寫那一句再跑；WARN 自己判斷。
4. 查出處，只有這一輪：派**一位** `<<reviewer>>` 子代理。交代四件事：lens 名稱與下面的說明；
   讀 `<<work>>/copy_spec.v1.json`、`<<work>>/evidence.md`、定稿貼文與片頭講稿；把意見寫到 `<<work>>/review_<lens>.json`；格式照抄這一段：
   `{"lens": "<lens>", "verdict": "pass|revise", "findings": [{"finding_id": "<lens>-01",
   "severity": "high|medium|low", "page_id": "...或 null", "claim": "...", "page_copy_quote": "卡片上的原字串，
   一字不差，或 null", "evidence_ids": ["B0001"], "suggested_change": "..."}]}`。
<<lenses>>
5. 讀那份檔，逐條對照逐字稿查證，一次決定完，寫 `<<work>>/decisions.json`：
   `{"accepted": [{"finding_id": "...", "fix": "改了什麼，一句話"}], "rejected": [{"finding_id": "...",
   "reason": "..."}], "blockers": []}`。
   - 高、中的意見每一條都要決定；低的可以不列，程式會記成不改。高的一定要改。
   然後用 Edit 只改 `draft.json` 裡要改的那幾句（不要整份重寫），重跑第 3 步。改完把那一張整張唸一次，
   原因還在、讀得順才算改好。意見針對貼文原句的，駁回，理由寫「修修定稿的句子」，並寫進回報的 notes。
6. 第 3 步會列出「改過、還沒覆核出處的卡」和覆核包的路徑。再派一位 `<<reviewer>>`（lens `brand_evidence`），
   只給它覆核包與 `recheck_N.json` 這兩個路徑（改到開場卡才加片頭講稿）：覆核包裡有改過的卡和它們引用的前後文，不用讀別的；
   格式同上，finding_id 用 `recheckN-01`，每條都要有 page_id。
   有高、中的問題就改那幾張、重跑第 3 步、再派一次；低的不用改。同一張卡改了兩次還是不對，
   就改用來賓的原話或拿掉那一句。
   沒有任何一張卡改過，就跳過這一步。
7. 組審稿總結檔（照抄）：`"<<python>>" scripts/ig_cards_tools.py panel "<<episode>>" --revision <<rev>>`
   它會把還差的事一次列完，補齊再跑。
8. 出圖（照抄）：
   `"<<python>>" scripts/run_podcast_carousel.py "<<episode>>" --copy-spec "<<work>>/copy_spec.v1.json" --panel-result "<<work>>/panel_result.v1.json" --force`
   失敗就照錯誤訊息改，再跑。印出來的 `layout_problems` 是字太小或碰到別的東西：把那一張的內文拿掉一整句
   （跑第 3 步、第 6 步、第 7 步），重出到清單是空的。改兩次還在，就寫進回報的 notes。
9. 讀 `skills/ig-cards/references/pilot-feedback.md`，用 Read 一次打開 `<<episode>>/ig-carousel/revisions/<<rev>>/pages/`
   全部的 PNG，照它的清單看完每一張，把要改的先全部記下來，再一次改完、重出一次：
   - 照片蓋到標題或任何一個字：在 draft.json 換一張 `packaging/cutouts/` 裡的去背圖（同一位、表情合適、
     頭頂比較低的那張），跑第 3 步與第 8 步。
   - 字被切、擠成一團、壓到對話框的邊：拿掉一整句，跑第 3 步、第 6 步（只覆核改過的那幾張）、第 7 步、第 8 步。
   - 標題換行由程式排平均，不要為了換行好看去改字。
   重跑出圖只會重畫變了的那幾張。
10. 寫發 IG 時的文案：讀 `skills/ig-cards/references/caption.md`，照它寫 `<<work>>/caption.txt`，再放上去（照抄）：
   `"<<python>>" scripts/ig_cards_tools.py caption "<<episode>>" --revision <<rev>>`
   有不能放的，它會列出來，改了再跑。它也會列出講稿和貼文裡找不到的句子，照 caption.md 說的對一次，
   該換回原句的換回去，再跑一次。<<caption>>

## 規矩
- 嚴禁幻想：重點卡的內文是定稿貼文的原句，開場卡的內文剪自片頭講稿，其他的字都要對得上逐字稿；沒有出處的不寫。
- 不改這一版工作夾以外的任何檔；不要打開 Bridge、不要發布、不要碰 review_feedback 或任何 job。
- 全部用繁體中文。
- 做完最後一則訊息只回一行 JSON：`{"revision": "<<rev>>", "pages": <張數>, "guest_title": "...", "notes": "給修修的一兩句"}`
