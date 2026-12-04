---
name: 長片標題是最高槓桿環節 — 深度放在「這集的一句話」，不跑 persona panel；短片標題 LLM 直出
description: 修修 2026-07-26 裁決長片標題最重要、不得簡化；2026-12-04 修訂——persona panel 與淘汰賽拿掉，深度改放在找整集核心主張；短片標題 LLM 直出
type: feedback
created: 2026-07-26
updated: 2026-12-04
---

**長片標題仍是 packaging 槓桿最高的環節，但「深度」的意思改了：2026-12-04 起不跑 persona 貨架測試與兩兩淘汰賽，
深度放在 Step 3「這集的一句話」——來賓反覆講的核心主張＋修修片頭定調。短片標題照舊 LLM 直出。**

## Why

2026-07-26 修修裁決「title brainstorm 功能要最完整，因為它影響影片成效的程度最大」，當時把深度定義成
panel 2–3 輪迭代＋真訊號＋淘汰賽（ADR-054 D13）。同日限縮：短片標題「直接用 LLM 決定就好」
（YouTube Test & Compare 不支援 Shorts）。

2026-12-04（20261128 毛巾）他否決整組 Top 5、自訂「要對齊自己的靈魂，才能在 AI 時代開心賺大錢」，
問「為什麼標題一直沒吸引力」。四集對帳：

- 毛巾：Top 5 全否決；楊智鈞：整條重寫；李惠貞：凱道主軸被 persona 淘汰、他自己拉回；何翩翩：Top 1 採用
- 舊 Step 3 只收單一畫面＋「換名字測試」，把「對齊靈魂」（master.srt 出現 9 次）當通則篩掉
- panel 一集跑 39 條、3 輪、15 組淘汰賽，是 packaging 最慢的一段

我提 A（留一輪 panel）／B（拿掉）兩案，他選 B：「照你的建議做吧」。實作在 PR #1466。

## How to apply

- 長片：先抓主軸（反覆概念與次數、修修片頭定調、2–3 個主軸句），具體素材只當第二個承諾；
  風格範本看頻道高觀看標題（`scripts/youtube_recent_titles.py --stats`），不看上一集候選
- 不要為了「深度」把 panel 加回來；要補深度就補在主軸那一步
- 完整節目形狀由 `shared/title_shape.py` 擋（ft. 前 ≤40 字、「」最多一組）——依頻道實際上架標題訂，不是 28
- 短片：LLM 直出，不跑任何評審

相關記憶：[[feedback_title_cite_is_not_literal]] / [[feedback_subscription_first_no_api_spend]] /
[[project_content_pipeline_arch]]
