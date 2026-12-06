---
name: Cloudflare Tunnel 部署架構
description: 兩條 cloudflared tunnel 都走 outbound、不開 inbound port——nakama.shosho.tw → VPS、nakama-desk.shosho.tw → 桌機 Bridge；都掛 Access app nakama-bridge
type: reference
tags: [vps, deployment, https, cloudflare]
created: 2026-04-17
updated: 2026-12-05
confidence: high
ttl: permanent
---

**兩條 tunnel、兩個網址（2026-12-05 起）：**

| 網址 | tunnel | 指到 | 誰在跑 |
|---|---|---|---|
| `https://nakama.shosho.tw` | `nakama`（`7369fe09-…`） | VPS `localhost:8000` | VPS systemd `cloudflared` |
| `https://nakama-desk.shosho.tw` | `nakama-desk`（`159dec9f-…`） | 桌機 `127.0.0.1:8000`（本機 Bridge） | 桌機工作排程 `Nakama-DeskTunnel` |

- 兩個網址都掛 Cloudflare Access app **`nakama-bridge`**（ID `ab24d15b-…`，policy `Allow Shosho`），
  再來才是 Bridge 的 `WEB_PASSWORD`（桌機、VPS 同一組）。另有 Access app `nakama-healthz`
  對 `nakama.shosho.tw/healthz` bypass。
- 為什麼要第二個網址：產出矩陣要讀 `G:\Footages` 和桌機 state.db，只有桌機算得出來；一個網址
  只能指一台機器，而 Franky 通知連結、Robin 每日回顧、`shared/llm_lane.py` 的
  `DEFAULT_VPS_API_BASE` 都靠 `nakama.shosho.tw` 指 24h 開著的 VPS，不能搬。
- 桌機 tunnel 的設定、重建、撤銷：`docs/runbooks/desk-bridge-tunnel.md`。
- ⚠ **在 VPS 上對別的 tunnel 下 `cloudflared tunnel route dns` / `info`，一定要帶
  `--config <空檔>`**——不帶會被 `/etc/cloudflared/config.yml` 的 `tunnel:` 劫持到 `nakama`
  那條（2026-12-05 兩個指令都踩過）。VPS 的 `/root/.cloudflared/cert.pem` 可以建新 tunnel，
  桌機不用登入 Cloudflare。
- 改 Access／DNS 等帳號設定：Cloudflare 外掛（`cloudflare@cloudflare`，MCP OAuth，已授權
  `Access: Apps Write`）。`.env` 的 `CLOUDFLARE_API_TOKEN` 是唯讀、限 VPS IP，連 DNS 都讀不到。

---

以下是 VPS（`nakama`）那條的細節。

**外部入口：** `https://nakama.shosho.tw` （Cloudflare proxy → tunnel → VPS）

**VPS 端設定：**
- systemd service：`cloudflared`（官方 deb 安裝）
- 設定檔：`/etc/cloudflared/config.yml`
- Tunnel 名：`nakama`，credentials file 在 `/etc/cloudflared/<UUID>.json`
- Ingress rule：`nakama.shosho.tw` → `http://localhost:8000`
- CF dashboard DNS：`nakama` 是 CNAME 指向 tunnel（不是 A record）
- CF SSL mode 不用設（tunnel 自動處理 edge TLS）

**關鍵決策（為什麼不用 nginx/Caddy）：**
- VPS 的 80 port 被 LiteSpeed 佔著，那是修修個人網站（shosho.tw）的 web server，不能停
- Tunnel 走 outbound，不需要搶 80 port，也不用申請 LE cert
- VPS IP 被 CF 隱藏，攻擊面縮小；ufw 把 8000 對外關了

**VPS 防火牆（ufw）：**
- 對外只開 22 (SSH)、80 (LiteSpeed)、443、22000 (Syncthing)
- 8000 (Thousand Sunny) 只 listen 127.0.0.1，ufw 對外也關

**要改什麼時看哪裡：**
- Tunnel routing / ingress：`/etc/cloudflared/config.yml`
- Uvicorn bind host/port：`/etc/systemd/system/thousand-sunny.service`（目前 `--host 127.0.0.1`，只對 tunnel 可見）
- CF-level security（Bot Fight Mode、WAF）：CF dashboard → Security

**驗證 tunnel 有通：**
`sudo systemctl status cloudflared` → 應看到 `Registered tunnel connection`。
外部打 `curl -sI -H "User-Agent: Mozilla/5.0..." https://nakama.shosho.tw/`（不加 UA 會被 Bot Fight Mode 擋成 403）。
