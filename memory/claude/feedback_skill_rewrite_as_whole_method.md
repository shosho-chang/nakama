---
name: 改 skill 要改成完整的方法，不要到處補破洞
description: 一輪教訓要寫回 skill 時，先 review 整份、重新組織成一套方法；不要在舊手冊上逐條追加帶日期的例外
type: feedback
created: 2026-12-12
---

**規則**：把一輪工作歸納出來的準則寫回 skill 時，**先 review 現有的整份 skill，把它重寫成
一套完整的方法**。不要在舊內容上一條一條追加「某月某日踩到 X，所以要 Y」。

**Why**：2026-12-12，20261128 毛巾那集的 FB 貼文改了四版之後，修修的原話：

> 這幾輪有歸納出什麼可以改進的準則，就把它 update 到 skill 裡面。你去 review 現在的
> skill，我不希望它是一個到處補破洞的 skill，而是一個完整的方法

當時的 `social-post` 手冊正是補出來的：7/29 的事故一段一段疊上去，而它最上層的前提
（第三人稱「社群經理」）已經被他推翻，底下的補丁全部跟著失效。

**How to apply**（以下是我對這句話的理解，不是他的原話）：

- 先找出這份 skill 的少數幾個性質或原則，其他規則要能從它們推出來。推不出來的單點規則，
  要嘛找出它背後的通則，要嘛拿掉。
- 每條規則只寫在一個地方。相鄰的 skill（例如 `/social-brief` 與 `/social-post`）寫明分工、
  互相引用，不各寫一次判準。
- 事故的來龍去脈放 `references/` 的範例檔，主手冊只留方法。
- 手冊描述的腳本行為（FAIL／WARN 等級、門檻、輸出）要跟程式一致，改完實際跑過。
- 改完派一個沒看過舊版的讀者審三件事：哪一步走不下去、哪裡互相矛盾、哪條規則像是為了
  單一事故補的。審完又改了，就再審一次。
- 落地例子：[shosho-chang/nakama#1493](https://github.com/shosho-chang/nakama/pull/1493)。

相關：[feedback_skill_design_principle](feedback_skill_design_principle.md)、
[feedback_surface_the_frame_not_just_the_draft](feedback_surface_the_frame_not_just_the_draft.md)
