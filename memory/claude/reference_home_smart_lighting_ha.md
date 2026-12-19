---
name: reference_home_smart_lighting_ha
description: 修修家的智慧燈走「小米中樞網關 → NAS 上的 Home Assistant」，本機通道 2026-12-19 已驗證；含位置、重新登入的坑、牆上開關斷電造成離線
metadata:
  type: reference
---

**修修家的智慧燈可以從本機控制，不必經米家 App。** 2026-12-19 架好並驗證。

- **網關**：小米中樞網關 `xiaomi-gateway-hub1`，`192.168.0.113`（DHCP 發的，可能會變；用 mDNS
  `_miot-central._tcp.local` 找）。
- **Home Assistant**：跑在 NAS（DS918+）的 Container Manager，`http://192.168.0.123:8123`，host network。
  設定在 `/volume1/homes/Shosho/homeassistant/config`，啟動指令在上一層的 `start.sh`（要 sudo，只能修修跑）。
  管理員帳號是修修自己建的，我沒有密碼——要操作就請他在瀏覽器分頁登入後我再接手。
- **整合**：小米官方 `XiaoMi/ha_xiaomi_home` v0.5.0，手動放進 `custom_components/`（不是 HACS）。
  帳號地區選「中國大陸」——原始碼寫死只有這個地區會啟用中樞網關的本機通道。
- **裝置**：26 台＝20 盞 `lemesh.light.wy0d02`（BLE Mesh 色溫燈，2700–6500K）、4 個 `lumi.remote.mcn001`
  （藍牙無線開關：單擊／雙擊／長按）、1 個 `lemesh.remote.ts10`（帶旋鈕）、網關本身。
  每盞燈有 51 個實體，自製介面只需要 `light.*` 那一個。

**驗證過的事實**（開整合的 debug log 讀到的）：控制指令走 `gateway set prop`、狀態推送全部標 `local`。
無線開關按下到 Home Assistant 收到約一秒內，燈的新狀態再 0.1–1.7 秒到齊。

**坑**

- **重新登入小米**：登入完瀏覽器會被導到寫死的 `http://homeassistant.local:8123/api/webhook/...`，這台電腦
  解析不到。把主機名換成 `192.168.0.123`、其餘原封不動就接得上。失敗頁的網址我的瀏覽器工具讀不到，
  只能請修修自己改；要治本就在 hosts 檔加一行。
- **牆上開關直接斷電**：燈泡裝在原本的嵌燈上，關掉＝燈從網路消失，顯示「離線」不是「關」。
  2026-12-19 實測通電超過 13 分鐘後網關仍回報離線，原因未查明（訊號到不了，還是認回來很慢，沒分出來）。
- **米家 App 的自動化規則讀不到**：整合對小米雲端沒有這個呼叫。要知道按鍵做什麼只能「他按、我讀結果」。
  2026-12-19 讀到創作室：單擊＝護眼模式（100%、5000K），雙擊＝夜燈模式（1%、2700K），長按沒綁動作。
- **授權**：`ha_xiaomi_home` 只授權搭配 Home Assistant 使用，不可拆出來做自己的 App／Web 服務。
  自製介面要接 Home Assistant 的 WebSocket API，不能直接用小米的程式碼。

**Why**：修修嫌米家 App 難用、開關狀態掌握不到，想自己做一個本機瀏覽器介面。這不屬於 nakama 的內容流程，
介面程式不放 nakama repo。截至 2026-12-19 只完成環境與驗證，介面還沒開始做。

**How to apply**：他提到「小米／燈／Home Assistant／智慧家庭」時從這裡接，不要重新掃區網、不要重新評估方案。
