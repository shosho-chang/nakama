# 本機 Bridge 的外網入口：cloudflared tunnel「nakama-desk」→ http://127.0.0.1:8000
# 外網網址 https://nakama-desk.shosho.tw ——前面是 Cloudflare Access，再來才是 Bridge 自己的
# WEB_PASSWORD，跟 nakama.shosho.tw（VPS）同樣兩層。
#
# 為什麼有這支（修修 2026-12-05）：專案總覽的產出矩陣要讀 G:\Footages 和桌機的 state.db，
# 只有本機 Bridge 算得出來；外網要看，就把本機 Bridge 直接接出去，不搬資料。
# 設定、緣由、重建與撤銷步驟：docs/runbooks/desk-bridge-tunnel.md
#
# 由工作排程「Nakama-DeskTunnel」在登入時執行（scripts\install_desk_tunnel_task.ps1）。
# 這支會一直掛著直到 cloudflared 結束，排程的「失敗就重跑」才接得到。
#
# 手動跑：powershell -ExecutionPolicy Bypass -File E:\nakama\scripts\start_desk_tunnel.ps1

$ErrorActionPreference = 'Stop'

# repo 跟著這支腳本所在的 checkout 走：排程指的是 E:\nakama\scripts\，合併前也能在 worktree 試跑。
$repo = Split-Path -Parent $PSScriptRoot
$exe = if ($env:NAKAMA_CLOUDFLARED) { $env:NAKAMA_CLOUDFLARED } else { Join-Path $env:LOCALAPPDATA 'Programs\cloudflared\cloudflared.exe' }
$config = Join-Path $repo 'config\cloudflared-desk.yml'
$logDir = Join-Path $repo 'logs'
$logFile = Join-Path $logDir 'desk-tunnel.log'

foreach ($p in @($exe, $config)) {
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { throw "找不到：$p（見 docs/runbooks/desk-bridge-tunnel.md）" }
}

# tunnel ID 只寫在設定檔一處，憑證檔名跟著它走。
$match = Select-String -LiteralPath $config -Pattern '^tunnel:\s*(\S+)' | Select-Object -First 1
if (-not $match) { throw "設定檔裡沒有 tunnel: 那一行：$config" }
$tunnelId = $match.Matches[0].Groups[1].Value
$creds = Join-Path $env:USERPROFILE ".cloudflared\$tunnelId.json"
if (-not (Test-Path -LiteralPath $creds -PathType Leaf)) { throw "找不到 tunnel 憑證：$creds（見 docs/runbooks/desk-bridge-tunnel.md）" }

if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }

# 已經有一支在跑就不要再起（登入自動啟動和手動執行都會走到這裡）。
$running = Get-CimInstance Win32_Process -Filter "Name = 'cloudflared.exe'" |
    Where-Object { $_.CommandLine -like '*cloudflared-desk.yml*' }
if ($running) {
    Write-Output "nakama-desk tunnel 已在執行（PID $(@($running)[0].ProcessId)）"
    exit 0
}

# cloudflared 把日誌寫到 stderr；PowerShell 5.1 在 Stop 模式下可能把它當錯誤中斷。
$ErrorActionPreference = 'Continue'
& $exe tunnel --no-autoupdate --logfile $logFile --config $config run --credentials-file $creds
exit $LASTEXITCODE
