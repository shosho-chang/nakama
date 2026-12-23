# Runbook：本機 Bridge 的外網入口（nakama-desk.shosho.tw）

## 為什麼

專案總覽的產出矩陣（`thousand_sunny/episode_deliverables.py`）要讀兩樣只有桌機有的東西：

- 集數資料夾 `G:\Footages`（`PODCAST_EPISODES_ROOT`）——一集約 137 GB，大多是影片，不會同步到 VPS；
  Syncthing 只同步 vault。
- 發布紀錄（`state.db` 的 releases／release_targets）——桌機一份、VPS 一份，不同步。

只同步小檔也不行：矩陣有幾格要看影片檔在不在（完整版 mp3、精華有沒有匯出 mp4），VPS 上會算錯。
所以 VPS 的 Bridge 在這一區只顯示「讀不到集數資料夾」。修修 2026-12-05 決定：外網要看完整畫面，
就把**本機 Bridge 直接接出去**，不搬資料、不做快照（ADR-068 讀的時候即時算）。

長期的正解是 ADR-055 D1 的 HTTP claim/report 契約（VPS 當控制面、桌機回報），還沒做；這條入口不取代它。

## 架構

```
瀏覽器 → Cloudflare Access（email 驗證）→ tunnel nakama-desk → 桌機 127.0.0.1:8000（Bridge，WEB_PASSWORD）
```

| 項目 | 值 |
|---|---|
| 外網網址 | `https://nakama-desk.shosho.tw` |
| Tunnel | `nakama-desk`，ID `159dec9f-4876-45d1-ad27-905ed9216b43` |
| DNS | `nakama-desk` CNAME → `159dec9f-….cfargotunnel.com`（proxied） |
| 設定檔（repo） | `config/cloudflared-desk.yml` |
| 憑證（不進 repo） | `%USERPROFILE%\.cloudflared\159dec9f-4876-45d1-ad27-905ed9216b43.json` |
| cloudflared | `%LOCALAPPDATA%\Programs\cloudflared\cloudflared.exe`（官方 GitHub release，`NAKAMA_CLOUDFLARED` 可覆寫） |
| 啟動 | 工作排程 `Nakama-DeskTunnel`，登入後 2 分鐘 → `scripts/start_desk_tunnel.ps1` |
| 日誌 | `E:\nakama\logs\desk-tunnel.log` |

VPS 的 `nakama.shosho.tw` 不受影響：那是另一條 tunnel（`nakama`，`/etc/cloudflared/config.yml`）。

## 重建步驟

1. **cloudflared.exe**：從 <https://github.com/cloudflare/cloudflared/releases> 下載
   `cloudflared-windows-amd64.exe`，對過 release 上的 sha256，放到
   `%LOCALAPPDATA%\Programs\cloudflared\cloudflared.exe`。
2. **Tunnel 與 DNS**（在 VPS 上做，那裡有 zone 的 `cert.pem`，桌機不用登入 Cloudflare）：

   ```bash
   cloudflared tunnel create nakama-desk
   # ⚠ 一定要帶 --config 指一個沒有 tunnel: 的設定檔。VPS 的 /etc/cloudflared/config.yml
   #   有 tunnel: <nakama 的 ID>，route dns 會無視參數、把 CNAME 指到 nakama 那條
   #   （2026-12-05 實際踩過，靠 --overwrite-dns 改回來）。
   touch /tmp/cf-empty.yml
   cloudflared tunnel --config /tmp/cf-empty.yml route dns --overwrite-dns <ID> nakama-desk.shosho.tw
   ```

   憑證寫在 VPS 的 `/root/.cloudflared/<ID>.json`，複製到桌機 `%USERPROFILE%\.cloudflared\`。
   ID 變了要改 `config/cloudflared-desk.yml` 的 `tunnel:`。
3. **Cloudflare Access**：Access 應用程式 `nakama-bridge`（ID `ab24d15b-0efc-4a43-92e4-6a2c8d3f9793`，
   policy `Allow Shosho`）的 destinations 加一筆 public `nakama-desk.shosho.tw`。兩條路都行：
   Zero Trust dashboard（one.dash.cloudflare.com → Access → Applications → nakama-bridge），或
   Cloudflare MCP（`claude plugin install cloudflare@cloudflare`，OAuth 授權至少要給
   `Access: Apps Write`）——2026-12-05 是用 MCP 的 `PUT /accounts/{id}/access/apps/{app_id}` 加的。
   PUT 會整筆覆蓋，要先 GET 再把原有欄位、destinations、policies（`{id, precedence}`）原樣帶回。
   **先做這步再啟動 tunnel**——沒有 connector 時網址只會回 530，Access 設好後未登入會被導到
   `*.cloudflareaccess.com`，確認了才開。
4. **排程**：`powershell -ExecutionPolicy Bypass -File E:\nakama\scripts\install_desk_tunnel_task.ps1`，
   然後 `Start-ScheduledTask -TaskName 'Nakama-DeskTunnel'`。

## 驗證

- 未登入：`curl -s -o NUL -w "%{http_code} %{redirect_url}" -A "Mozilla/5.0" https://nakama-desk.shosho.tw/bridge/projects`
  → `302`，導向 `*.cloudflareaccess.com`。不是 302 到 Access 就**立刻停掉 tunnel**。
- 登入後：先過 Access，再過 Bridge 的 WEB_PASSWORD，專案總覽看得到產出矩陣。
- tunnel 狀態：在 VPS 跑 `cloudflared tunnel --config /tmp/cf-empty.yml info nakama-desk`，
  會列出 `windows_amd64` 的 connector。**一樣要帶空設定檔**——不帶的話 `info` 也會被
  `/etc/cloudflared/config.yml` 劫持，印出的是 `nakama`（VPS）那條。
- 桌機端：`E:\nakama\logs\desk-tunnel.log` 要有四行 `Registered tunnel connection`。

## 停用／撤銷

- 暫停：`Stop-ScheduledTask -TaskName 'Nakama-DeskTunnel'`，再結束 `cloudflared.exe`
  （只結束命令列含 `cloudflared-desk.yml` 的那支）。
- 永久撤銷：在 VPS 跑 `cloudflared tunnel delete nakama-desk`（憑證就作廢），dashboard 刪掉
  `nakama-desk` 的 DNS 記錄與 Access hostname，`Unregister-ScheduledTask -TaskName 'Nakama-DeskTunnel'`。
