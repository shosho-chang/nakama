---
name: feedback_launch_resolve_myself
description: 需要 DaVinci Resolve 而它沒在跑時自己啟動（Start-Process Resolve.exe），不要叫修修開、不要停下來等；修修 2026-12-06 糾正
metadata:
  type: feedback
---

修修 2026-12-06 原話：「為什麼 Resolve 要我打開？你之前都可以自己打開的啊！」

**Why:** 建 20261128 毛巾 的 conform map 需要連開著的 Resolve。我照 `resolve-project/SKILL.md` 前提第 1 條
（「沒開請修修開」）停下來等他，一整個回合卡在那裡。但 2026-08-21 的 E2E 紀錄
（`.claude/skills/podcast-pipeline/references/e2e-resume-2026-08-20-moboo.md`）就寫著我自己啟動過
Resolve Studio。

**How to apply:**
- 需要 Resolve 而它沒在跑：自己開，不要問、不要等。
  `powershell -NoProfile -Command "Start-Process -FilePath 'C:\Program Files\Blackmagic Design\DaVinci Resolve\Resolve.exe'"`
- 開完用 `E:\nakama\.venv-v2\Scripts\python.exe` 輪詢 `DaVinciResolveScript.scriptapp("Resolve")`，連得上再跑
  腳本。2026-12-06 實測約 22 秒就緒（Studio 21.1.0.14）；啟動後停在 Untitled Project，
  `build_conform_map.py` 這類腳本會自己 `LoadProject`。
- `resolve-project/SKILL.md` 的「沒開請修修開」已過時，看到不要照做。
- 以下是我的解讀，不是他的原話：他糾正的是「啟動 Resolve」這件事。Resolve 已經開著、他正在裡面剪的
  時候，腳本切換專案或動時間軸仍然要先看狀況。

相關：[[feedback_resolve_before_asking_shosho]]、[[feedback_dont_ask_permission_at_every_step]]
