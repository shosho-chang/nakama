# 建立／更新 Windows 工作排程「Nakama-DeskTunnel」——登入時自動把本機 Bridge 接到
# https://nakama-desk.shosho.tw（cloudflared tunnel，前面掛 Cloudflare Access）。
#
#   powershell -ExecutionPolicy Bypass -File E:\nakama\scripts\install_desk_tunnel_task.ps1
#
# 跟 Nakama-ThousandSunny 同一套做法：註冊在目前使用者底下、登入後才跑，不需要系統管理員。
# Bridge 本身也是登入後才起，tunnel 比它晚一分鐘起，起來時 8000 已經有人接。
# 前置（憑證、cloudflared.exe、Access）見 docs/runbooks/desk-bridge-tunnel.md。
#
# 移除：Unregister-ScheduledTask -TaskName 'Nakama-DeskTunnel' -Confirm:$false

$ErrorActionPreference = 'Stop'

$taskName = 'Nakama-DeskTunnel'
$repo = 'E:\nakama'
$launcher = Join-Path $repo 'scripts\start_desk_tunnel.ps1'

if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) {
    throw "找不到啟動腳本: $launcher"
}

$action = New-ScheduledTaskAction `
    -Execute 'powershell.exe' `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$launcher`"" `
    -WorkingDirectory $repo

$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$trigger.Delay = 'PT2M'

# cloudflared 斷線會自己重連；真的結束（例如開機時網路還沒好、重試用完）才輪到排程重跑。
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 10 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)

Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description '本機 Bridge 的外網入口：cloudflared tunnel nakama-desk → 127.0.0.1:8000（https://nakama-desk.shosho.tw）' `
    -Force | Out-Null

Enable-ScheduledTask -TaskName $taskName | Out-Null
$state = (Get-ScheduledTask -TaskName $taskName).State
if ($state -eq 'Disabled') {
    throw "工作註冊完仍是 Disabled：$taskName（手動啟用：Enable-ScheduledTask -TaskName '$taskName')"
}

Write-Output "已註冊工作：$taskName（State: $state）"
Write-Output "  動作：powershell -File $launcher"
Write-Output "  觸發：登入後 2 分鐘"
Write-Output ""
Write-Output "現在就跑一次：Start-ScheduledTask -TaskName '$taskName'"
Write-Output "查狀態：      Get-ScheduledTaskInfo -TaskName '$taskName'"
Write-Output "看日誌：      Get-Content E:\nakama\logs\desk-tunnel.log -Tail 30"
