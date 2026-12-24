# 重啟本機 Bridge（127.0.0.1:8000）與它的兩支 watcher，讓它們載入磁碟上的新程式碼。
#
#   powershell -ExecutionPolicy Bypass -File E:\nakama\scripts\restart_thousand_sunny.ps1
#   powershell -ExecutionPolicy Bypass -File E:\nakama\scripts\restart_thousand_sunny.ps1 -StopOnly
#
# 為什麼要有這支（2026-12-04）：Bridge header 的「⚠ 需重啟」叫人重啟，但本機原本沒有能用的
# 重啟方式——
#   - 排程 Nakama-ThousandSunny 只是跑 start_thousand_sunny.ps1；那支用 Start-Process 把三支
#     行程開起來就結束了，停掉或重跑排程都碰不到已經在跑的 Bridge。
#   - 只砍 uvicorn 再跑一次啟動腳本，會再開兩支 watcher，舊的還在跑——兩支 render watcher
#     搶同一份工作。
#
# 這支依序：找出三支行程 → 全部停掉（含子行程）→ 確認 port 已釋放 →
# 跑 start_thousand_sunny.ps1 → 等 /healthz 回應。
#
# 怎麼找行程（不猜）：
#   1. start_thousand_sunny.ps1 把三支的 PID 記在 logs\thousand-sunny.pids.json。PID 會被
#      Windows 重用，所以停之前核對那個 PID 的命令列仍然是當初那支。
#   2. 紀錄對不上（這版之前啟動的、或有人手動重起過 watcher）：Bridge 認 port 的監聽者；
#      watcher 用命令列找。找到不只一支就停下來把它們列出來——可能是別的 worktree 的，
#      不替你決定要停哪一支。
#
# ⚠ 正在 render 的工作會被中斷。
#
# -Port / -PidFile 只在測試或非標準安裝時才需要；start_thousand_sunny.ps1 固定起在 8000。

param(
    [switch]$StopOnly,
    [int]$Port = 8000,
    [string]$PidFile = ''
)

$ErrorActionPreference = 'Stop'

$repo = 'E:\nakama'
if (-not $PidFile) { $PidFile = Join-Path $repo 'logs\thousand-sunny.pids.json' }
$startScript = Join-Path $repo 'scripts\start_thousand_sunny.ps1'

if (-not $StopOnly -and $Port -ne 8000) {
    throw "start_thousand_sunny.ps1 固定起在 8000；-Port $Port 只能搭配 -StopOnly。"
}

# role → 命令列裡一定出現的字串（就是 start_thousand_sunny.ps1 的啟動參數）
$roles = [ordered]@{
    'bridge'                  = 'thousand_sunny.app:app'
    'render-watcher'          = 'render_watcher.py'
    'finished-review-watcher' = 'finished_review_watcher.py'
}

function Get-ProcessInfo([int]$Id) {
    return Get-CimInstance Win32_Process -Filter "ProcessId = $Id" -ErrorAction SilentlyContinue
}

function Test-IsRole($Proc, [string]$Marker) {
    return [bool]($Proc -and $Proc.Name -like 'python*.exe' -and $Proc.CommandLine -and
        $Proc.CommandLine.Contains($Marker))
}

function Read-RecordedPids {
    $map = @{}
    if (-not (Test-Path -LiteralPath $PidFile -PathType Leaf)) { return $map }
    try {
        $data = Get-Content -LiteralPath $PidFile -Raw | ConvertFrom-Json
        foreach ($entry in $data.processes) { $map[[string]$entry.role] = [int]$entry.pid }
    } catch {
        Write-Warning "讀不懂 $PidFile，改用命令列尋找：$($_.Exception.Message)"
    }
    return $map
}

function Find-RoleProcess([string]$Role, [string]$Marker, $Recorded) {
    # 1. 紀錄檔裡的 PID——命令列仍對得上才算數
    if ($Recorded.ContainsKey($Role)) {
        $proc = Get-ProcessInfo $Recorded[$Role]
        if (Test-IsRole $proc $Marker) { return $proc }
    }

    # 2. Bridge：認 port 的監聽者
    if ($Role -eq 'bridge') {
        $listen = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if (-not $listen) { return $null }
        $proc = Get-ProcessInfo $listen.OwningProcess
        if (-not (Test-IsRole $proc $Marker)) {
            $cmd = if ($proc) { $proc.CommandLine } else { '（讀不到）' }
            throw "127.0.0.1:$Port 的監聽者不是 Bridge（PID $($listen.OwningProcess)：$cmd），不動它。"
        }
        return $proc
    }

    # 3. watcher：用命令列找。venv 的 python.exe 是轉呼叫器，會帶一個同命令列的子行程，
    #    所以只算最上層那支（停的時候連子行程一起停）。
    $all = @(Get-CimInstance Win32_Process | Where-Object { Test-IsRole $_ $Marker })
    $ids = @($all | ForEach-Object { $_.ProcessId })
    $roots = @($all | Where-Object { $ids -notcontains $_.ParentProcessId })
    if ($roots.Count -gt 1) {
        $lines = ($roots | ForEach-Object { "  PID $($_.ProcessId)：$($_.CommandLine)" }) -join "`n"
        throw ("找到 $($roots.Count) 支 $Role，無法判斷哪一支是 $repo 的（可能別的 worktree 也在跑）：`n" +
            "$lines`n請先手動停掉不要的那支，再重跑這支腳本。")
    }
    if ($roots.Count -eq 1) { return $roots[0] }
    return $null
}

# --- 找 ---------------------------------------------------------------------
$recorded = Read-RecordedPids
$targets = @()
foreach ($role in $roles.Keys) {
    $proc = Find-RoleProcess $role $roles[$role] $recorded
    if ($proc) {
        $targets += [pscustomobject]@{ Role = $role; Id = [int]$proc.ProcessId }
    } else {
        Write-Output "（$role 沒有在跑）"
    }
}

# --- 停 ---------------------------------------------------------------------
foreach ($t in $targets) {
    Write-Output "停止 $($t.Role)（PID $($t.Id)）"
    # /T 連子行程一起停（venv 轉呼叫器底下才是真正的直譯器）。行程若已自己結束，
    # taskkill 也會回非 0——以下面「行程還在不在」為準。
    # PowerShell 5.1 在 Stop 模式下會把原生指令的 stderr 變成例外，這一行要暫時放寬。
    $ErrorActionPreference = 'Continue'
    & taskkill.exe /PID $t.Id /T /F *> $null
    $ErrorActionPreference = 'Stop'
}

$deadline = (Get-Date).AddSeconds(20)
foreach ($t in $targets) {
    while (Get-Process -Id $t.Id -ErrorAction SilentlyContinue) {
        if ((Get-Date) -gt $deadline) { throw "$($t.Role)（PID $($t.Id)）20 秒內沒有結束。" }
        Start-Sleep -Milliseconds 300
    }
}
while (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
    if ((Get-Date) -gt $deadline) { throw "127.0.0.1:$Port 20 秒內沒有釋放。" }
    Start-Sleep -Milliseconds 300
}

if ($StopOnly) {
    Write-Output '已停止（-StopOnly，不重新啟動）。'
    return
}

# --- 起 ---------------------------------------------------------------------
# 另開一個 powershell 跑：啟動腳本裡的 throw／exit 不會把這支一起帶走，exit code 也拿得到。
Write-Output "啟動：$startScript"
$ErrorActionPreference = 'Continue'
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $startScript
$ErrorActionPreference = 'Stop'
if ($LASTEXITCODE -ne 0) {
    throw "start_thousand_sunny.ps1 失敗（exit $LASTEXITCODE），看 $repo\logs\thousand-sunny.err.log"
}

$deadline = (Get-Date).AddSeconds(90)
while ($true) {
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/healthz" -TimeoutSec 3
        Write-Output "Bridge 已就緒（uptime $($health.uptime_seconds) 秒）。"
        break
    } catch {
        if ((Get-Date) -gt $deadline) {
            throw "90 秒內 /healthz 沒有回應，看 $repo\logs\thousand-sunny.err.log"
        }
        Start-Sleep -Seconds 2
    }
}

$after = Read-RecordedPids
foreach ($role in $roles.Keys) {
    $proc = if ($after.ContainsKey($role)) { Get-ProcessInfo $after[$role] } else { $null }
    if (Test-IsRole $proc $roles[$role]) {
        Write-Output "  $role：PID $($proc.ProcessId)"
    } else {
        Write-Warning "$role 沒有在跑——看 $repo\logs 底下對應的 .err.log"
    }
}
