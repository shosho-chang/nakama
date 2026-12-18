---
name: 從 session 重啟本機 Bridge 要走工作排程，不要直接跑重啟腳本
description: 在 Claude session 的 Bash 裡跑 restart_thousand_sunny.ps1 會卡住——新起的 Bridge 繼承 pipe、被關進 session 的 job object；正確做法是 -StopOnly 再 Start-ScheduledTask
type: feedback
created: 2026-12-05
---

在 Claude session 的 Bash 裡直接跑 `scripts\restart_thousand_sunny.ps1`（不帶參數）會**卡住不回來**。

**Why**：2026-12-05 合併 #1472 後重啟 8000 的 Bridge 實測——腳本用 `Start-Process` 起的
uvicorn／watcher 繼承了 Bash 的 stdout pipe，指令就一直等 pipe 關掉；而且新行程都在 session
的 job object 裡（`IsProcessInJob=True`，對照 explorer 是 False），session 結束時可能被一起收掉，
等於「正式的本機 Bridge」掛在一個暫時的對話底下。

**How to apply**：

1. 先停：`powershell -NoProfile -File E:\nakama\scripts\restart_thousand_sunny.ps1 -StopOnly`
2. 再由工作排程起：`powershell -NoProfile -Command "Start-ScheduledTask -TaskName 'Nakama-ThousandSunny'"`
   ——行程由 Task Scheduler 服務帶起，不在 session 的 job 裡，也不佔 pipe。（等價的
   `schtasks /Run /TN Nakama-ThousandSunny` 在 Git Bash 裡要加 `MSYS_NO_PATHCONV=1`，否則 `/Run`
   會被當成路徑改寫。）
3. 驗：`curl http://127.0.0.1:8000/healthz`、`logs\thousand-sunny.pids.json` 的 PID 都活著。
4. 重啟前先確認沒有 render 正在跑（watcher 會一起被停）。

同一招適用任何「要長駐」的桌機行程，例如 `Nakama-DeskTunnel`（`Start-ScheduledTask`）。
在 Git Bash 裡查排程要用 PowerShell `Get-ScheduledTask`，`schtasks /query` 會被 MSYS 路徑轉換吃掉。

相關：[[reference_bridge_dev_server_port]]、[[feedback_never_kill_another_worktrees_server]]
