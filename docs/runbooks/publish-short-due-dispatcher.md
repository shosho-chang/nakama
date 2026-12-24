# Short Due Dispatcher Runbook

**2026-12-24 起不用手動跑。** 正式站的 Bridge 啟動時帶 `NAKAMA_DUE_PUBLISH=1`（`scripts/start_thousand_sunny.ps1`），
`thousand_sunny/due_publish.py` 每分鐘看一次 IG Reels 和 IG 圖卡，到時間就發；晚了一小時以上不自動補發，
在工作台和發布頁寫「過了時間沒發」，等修修按。下面的指令只用來診斷，或在隔離的資料庫裡測試。

Stage 6 only. The worker reads the existing Release/Release Target state; it does not create a second schedule. Commands below use the repository virtualenv and never require secrets for dry-run or isolated no-work verification.

## Read-only one-shot (default)

```powershell
Set-Location E:\nakama
E:\nakama\.venv-v2\Scripts\python.exe scripts\publish_due.py --once
```

The JSON must contain `"dry_run": true`. This path does not claim a Target, call YouTube/Meta/R2, or write the heartbeat.

To prove state and heartbeat do not change, inspect them before and after the same dry-run:

```powershell
E:\nakama\.venv-v2\Scripts\python.exe -c "from shared.heartbeat import get_heartbeat; from shared.release_store import list_releases; print(get_heartbeat('usopp-short-due-dispatcher')); print(list_releases())"
E:\nakama\.venv-v2\Scripts\python.exe scripts\publish_due.py --once
E:\nakama\.venv-v2\Scripts\python.exe -c "from shared.heartbeat import get_heartbeat; from shared.release_store import list_releases; print(get_heartbeat('usopp-short-due-dispatcher')); print(list_releases())"
```

## Supervised live one-shot against isolated test state

Use a unique empty SQLite path. With no Releases, `--execute` records a healthy no-work heartbeat and cannot call a platform adapter.

```powershell
Set-Location E:\nakama
$testState = Join-Path $env:TEMP ("nakama-publish-due-" + [guid]::NewGuid().ToString("N") + ".db")
$env:DB_PATH = $testState
E:\nakama\.venv-v2\Scripts\python.exe scripts\publish_due.py --once --execute
E:\nakama\.venv-v2\Scripts\python.exe -c "from shared.heartbeat import get_heartbeat; print(get_heartbeat('usopp-short-due-dispatcher'))"
```

Keep the printed `$testState` path for diagnosis. Do not point this check at production state when testing worker mechanics.

## Foreground watch: start and stop

Start against the isolated state from the prior section:

```powershell
$env:DB_PATH = $testState
E:\nakama\.venv-v2\Scripts\python.exe scripts\publish_due.py --watch --execute --poll-seconds 60
```

Stop with `Ctrl+C`. The process handles `KeyboardInterrupt` and exits cleanly. Never run it against production state while Bridge is running: Bridge already does this.

## Confirm worker readiness

The Bridge process and worker must read the same `DB_PATH`. Start/restart Bridge in the same PowerShell environment and sign in.

The Publish Calendar page (`/bridge/publish/calendar`) was removed on 2026-12-21; that URL now redirects to the month view of the publish schedule at `/bridge/publish`, where times are also set. The worker heartbeat readout moved to `/bridge/franky` (job `usopp-short-due-dispatcher`).

1. Before the first live cycle, `/bridge/franky` has no row for `usopp-short-due-dispatcher` (or a stale one).
2. Run the isolated live one-shot or one foreground watch cycle.
3. Refresh `/bridge/franky`. The row must show a fresh last run, last success, and failure count.
4. If a future Short has Instagram `approved` and the worker is not online, `/bridge/publish` shows a 「需處理」 line. The warning never edits the Campaign Anchor or Target.

## Diagnose failed or stale uploading Targets

Print only operational fields (no captions, tokens, signed URLs, or media):

```powershell
E:\nakama\.venv-v2\Scripts\python.exe -c "from shared.release_store import get_release; r=get_release('EPISODE','CUT'); print([(t['platform'],t['status'],t['updated_at'],bool(t['checkpoint_json']),t['error']) for t in r['targets']])"
```

- `failed`: the worker reports it but will not auto-retry. Open `/bridge/publish/EPISODE/CUT` and press **再發一次**. That control resets only the selected failed Target to `approved` and starts its single-platform dispatcher; successful siblings stay closed.
- fresh `uploading`: leave it alone; checkpoint writes refresh the lease.
- stale `uploading`: the next live due cycle may atomically reclaim it and resume from its existing checkpoint. First confirm no supervised dispatcher is still actively uploading.
- repeated failure: inspect the per-Release progress log under `data/upload_progress/` and the Calendar failure streak. Never paste tokens or signed URLs into tickets/log summaries.

## Later supervised real probe (separate operation)

Do not reuse published media. Prepare a newly unpublished Short, confirm all Stage 5 assets/copy, and first run:

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\publish_due.py --once --episode <EPISODE> --cut <CUT_ID>
```

Review the JSON identity, shared Campaign Anchor, and selected Instagram Target. In Bridge, approve the future Short and verify YouTube/Facebook become native-armed while Instagram remains `approved`. Only with the operator present, correct credentials loaded, rollback expectations agreed, and the new Short still unpublished should a separate supervised session run:

```powershell
E:\nakama\.venv-v2\Scripts\python.exe scripts\publish_due.py --once --execute --episode <EPISODE> --cut <CUT_ID>
```

`--episode` 與 `--cut` 必須成對且完全符合既有 Short Release；缺一、空值或 identity
不存在都會 fail closed。這個 exact scope 只供 supervised due-run；不帶 filter 的
`--watch --execute` 保留為正常 daemon 行為。

Verify the Instagram receipt independently. An `uploaded` YouTube/Facebook Target or accepted native schedule is not proof of public publication.
