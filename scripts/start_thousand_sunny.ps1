# Start Thousand Sunny FastAPI server (covers Reader, KB UI, Bridge UI)
# 以及 packaging 封面 render watcher（修修 2026-08-14：gate 存配方後自動出圖）。
# Used by Windows Task Scheduler "Nakama-ThousandSunny" on logon.
# 建立排程（一次就好）：scripts\install_thousand_sunny_task.ps1
# Logs to E:\nakama\logs\thousand-sunny.log (append).
#
# Manual run: powershell -ExecutionPolicy Bypass -File E:\nakama\scripts\start_thousand_sunny.ps1
# 重啟／停止：scripts\restart_thousand_sunny.ps1（加 -StopOnly 只停不起）。
#   Stop-ScheduledTask 碰不到已經在跑的行程（這支 Start-Process 完就結束了），
#   `taskkill /IM python.exe` 會連別的 worktree、別的工具一起殺掉——兩個都不要用。
# 三支行程的 PID 記在 logs\thousand-sunny.pids.json，重啟腳本靠它找人。

$ErrorActionPreference = 'Stop'

$repo = 'E:\nakama'
# app 直譯器：**不要指 .venv-v2**。2026-08-31 實查它沒有 pyvenv.cfg（壞掉的 venv），
# 而上一次真的跑起來的 .venv 是 Python 3.10——程式現在用 datetime.UTC，要 3.11+。
# 兩個都起不來；舊版腳本的 Start-Process 失敗又不會讓工作變成失敗狀態，
# 於是「開機自動啟動」看起來有做、實際上 8000 一直是空的。
$appPy = if ($env:NAKAMA_APP_PYTHON) { $env:NAKAMA_APP_PYTHON } else { 'C:\Python314\python.exe' }
# finished-review watcher 綁 Resolve 的 fusionscript ABI，直譯器不能隨便換。
# DaVinci Resolve 21.0.3 的 fusionscript.dll 是 cp312：Python 3.10 與 3.14 都會在
# `import DaVinciResolveScript` 當下 ACCESS_VIOLATION（0xC0000005）崩潰，實測 2026-09-03。
# .venv-v2 是 3.12.10 且帶齊 repo 依賴，13 支碰 Resolve 的腳本都在它底下驗過。
$resolvePy = if ($env:NAKAMA_RESOLVE_PYTHON) { $env:NAKAMA_RESOLVE_PYTHON } else { 'E:\nakama\.venv-v2\Scripts\python.exe' }
$logDir = Join-Path $repo 'logs'
$logFile = Join-Path $logDir 'thousand-sunny.log'
$pidFile = Join-Path $logDir 'thousand-sunny.pids.json'
$started = New-Object System.Collections.ArrayList

if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }

# 每起一支就重寫一次紀錄檔：中途失敗時，已經起來的那幾支也找得到。
# restart_thousand_sunny.ps1 讀這個檔；role 名稱兩邊要一致。
function Save-StartedPid([string]$Role, $Process) {
    [void]$started.Add([ordered]@{ role = $Role; pid = $Process.Id })
    $record = [ordered]@{
        started_at = (Get-Date).ToString('o')
        processes  = @($started)
    }
    $json = ConvertTo-Json -InputObject $record -Depth 4
    [System.IO.File]::WriteAllText($pidFile, $json, (New-Object System.Text.UTF8Encoding($false)))
}

Set-Location $repo

# 起之前先證明這個直譯器真的載得動 app——壞掉的 venv 要在這裡大聲失敗，
# 不要等到使用者發現 8000 沒東西。
& $appPy -c "import sys; sys.path.insert(0, r'$repo'); import thousand_sunny.app" 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "app 直譯器載不動 thousand_sunny.app: $appPy（設 NAKAMA_APP_PYTHON 可覆寫）"
}

# 已經有人在 8000 就不要再起一份（開機自動啟動＋手動執行都會走到這裡）。
$listening = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
if ($listening) {
    Write-Output "Thousand Sunny 已在 127.0.0.1:8000 執行（PID $($listening[0].OwningProcess)）"
    exit 0
}

# 時間到了由這台自己發 IG 圖卡與 Reels（thousand_sunny/due_publish.py）。
# 只在這裡設：同一則不能有兩台在發，VPS 與開發用的 Bridge 都不設。
$env:NAKAMA_DUE_PUBLISH = '1'

# Use Start-Process so uvicorn stderr is written to file directly, not interpreted as
# PowerShell error (which would abort the wrapper). RedirectStandardOutput + RedirectStandardError
# require separate paths, so use stdout for both via cmd-style merge.
$args = @(
    '-m', 'uvicorn',
    'thousand_sunny.app:app',
    '--host', '127.0.0.1',
    '--port', '8000'
)
$bridgeProc = Start-Process -FilePath $appPy `
    -ArgumentList $args `
    -WorkingDirectory $repo `
    -RedirectStandardOutput $logFile `
    -RedirectStandardError (Join-Path $logDir 'thousand-sunny.err.log') `
    -WindowStyle Hidden `
    -NoNewWindow:$false `
    -PassThru
Save-StartedPid 'bridge' $bridgeProc

# --- packaging desktop worker ------------------------------------------------
# 兩種不依賴 Resolve ABI 的工作共用 render watcher：
# 1) gate「存配方」→ render_request → render 一次。
# 2) gate Reject + feedback → revision_job → bounded Codex agent 重做 → 回到 re-review。
# 3) Highlight shortlist approve → queued Long Packaging → title + thumbnail → READY。
# Finished-cut revision 由下方 Python 3.12（.venv-v2，見上方 $resolvePy 註解）supervisor
# 獨佔，避免 fusionscript ABI 錯誤與雙重消費。
$watcherArgs = @('scripts/render_watcher.py', '--interval', '5')
$renderProc = Start-Process -FilePath $appPy `
    -ArgumentList $watcherArgs `
    -WorkingDirectory $repo `
    -RedirectStandardOutput (Join-Path $logDir 'render-watcher.out.log') `
    -RedirectStandardError (Join-Path $logDir 'render-watcher.err.log') `
    -WindowStyle Hidden `
    -NoNewWindow:$false `
    -PassThru
Save-StartedPid 'render-watcher' $renderProc

# --- finished-cut revision worker (Resolve/Fusion cp312 ABI) -----------------
# 只查檔案存在不夠——2026-08-31 就出過 .venv-v2 檔案都在、但 pyvenv.cfg 壞掉
# 的案例，Test-Path 照樣過，直到 watcher 真的跑起來才炸。跟 $appPy 同規格，
# 先証明這個直譯器真的跑得動再 Start-Process。
if (-not (Test-Path -LiteralPath $resolvePy -PathType Leaf)) {
    throw "Resolve-compatible Python (cp312, .venv-v2) not found: $resolvePy（設 NAKAMA_RESOLVE_PYTHON 可覆寫）"
}
& $resolvePy -c "import sys" 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Resolve 直譯器起不來（venv 可能壞了，跑 scripts\repair_venv_v2.ps1）: $resolvePy"
}
$finishedWatcherArgs = @('scripts/finished_review_watcher.py', '--interval', '5')
$finishedProc = Start-Process -FilePath $resolvePy `
    -ArgumentList $finishedWatcherArgs `
    -WorkingDirectory $repo `
    -RedirectStandardOutput (Join-Path $logDir 'finished-review-watcher.out.log') `
    -RedirectStandardError (Join-Path $logDir 'finished-review-watcher.err.log') `
    -WindowStyle Hidden `
    -NoNewWindow:$false `
    -PassThru
Save-StartedPid 'finished-review-watcher' $finishedProc
