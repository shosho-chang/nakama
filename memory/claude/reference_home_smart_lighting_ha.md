---
name: reference_home_smart_lighting_ha
description: 修修家的智慧燈走「小米中樞網關 → NAS 上的 Home Assistant」，本機通道 2026-12-19 已驗證；含位置、重新登入的坑、燈長期離線的修法（牆上開關重置＋重新加入）、壞掉的無線開關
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
  正常的燈通電後很快會回來（主臥 13 秒；宸宸房間重配後關 10 秒再開，指令照樣經網關成功）。
- **燈通電了卻一直離線＝跟網關的連結壞了，重新加入就好**（2026-12-19 宸宸房間 5 盞，12/12–12/14 陸續掉線）。
  先確認：燈有亮、米家 App「添加設備」掃不到（＝沒被重置）、米家 App 也顯示離線。
  修法：牆上開關「開 2 秒、關 5 秒」連續 8 次，第 9 次上電燈會呼吸閃爍＝重置
  （出處：home.miot-spec.com/p/lemesh.light.wy0d02 的常見問題）→ 米家 App 加回、房間選回原房間。
  **同一個牆上開關的燈會一起重置**，沒辦法只重置一盞。did 會沿用，HA 實體不變，但米家裡的名稱會變回預設。
  加回後在 HA 重新載入整合，才會更新在線狀態。
- **無線開關（XMWXKG01LM／lumi.remote.mcn001）會壞**：2026-12-19 客廳與宸宸房間各一個，長按燈會亮、
  但藍牙完全不發射（電腦被動監聽＋網關都收不到；同位置創作室那個聽得到）→ 只能換新，重新配對沒用。
  正常的開關約每 50 分鐘會自己發一則訊息（主臥 18:57、19:47、20:37）。電腦被動監聽的做法：bleak 聽
  service data `0xFE95`、產品代號 9095；燈是 19733。
- **米家 App 的自動化規則讀不到**：整合對小米雲端沒有這個呼叫。要知道按鍵做什麼只能「他按、我讀結果」。
  2026-12-19 讀到創作室（開偵錯看網關原始訊息）：單擊＝護眼模式（100%、5000K），雙擊＝夜燈模式（1%、2700K），
  長按＝離開模式、亮度 +10%（色溫不動）。修修的用法：先雙擊到最暗，再一次次長按調亮。
- **宸宸房間的新開關規則放在 HA，不在米家**（2026-12-19 換新開關時建的）：自動化 id `chenchen_room_wireless_switch`
  （NAS `config/automations.yaml`），單擊 effect Eye／雙擊 effect Night／長按 effect None 後 `brightness_step_pct: 10`。
  NAS 或 HA 停了它就不動；若修修之後在米家也建同樣規則，要把這條關掉，免得同一個按鍵觸發兩次。其他房間的規則仍在米家。
- **客廳旋鈕（情景旋鈕遙控器 Alpha，lemesh.remote.ts10）規則也在 HA**：自動化 id `living_room_knob`。
  按鍵號碼（Click 事件的 `Button Type`）：電源 1＝開關、星星 2＝Eye、回轉 3＝Cinema（實測 1%／4600K）、愛心 4＝Night。
  旋轉：一開始轉就送 Click 5（右）／6（左），停下來才送 Rotate（累計幅度，最晚 14 秒、常漏）→ 以 Click 5／6 為主
  每次固定 ±10%（修修選的），Rotate 只在 20 秒內沒有同方向 Click 時補算。它在「快速單擊模式」，沒有雙擊／長按事件。
  **距離**：從客廳原本的位置網關收不到，靠近網關才收得到；修修選擇把旋鈕放近一點（不搬網關、不加網關）。
- **HA 自動化觸發事件實體的寫法**：state trigger 要加條件 from ≠ unavailable、to 不是 unavailable/unknown、from ≠ to；
  否則整合重新載入時「時間戳 → unavailable → 同一個時間戳」會誤觸發。
- **HA 不會自動加入米家新加的裝置**：要走整合的「設定」→ 勾「更新設備列表」→ 選家庭 → 確認
  （REST：`config/config_entries/options/flow`）。換掉的舊裝置會在同一步移除。重新加入但 did 沒變的燈不需要這步。
- **授權**：`ha_xiaomi_home` 只授權搭配 Home Assistant 使用，不可拆出來做自己的 App／Web 服務。
  自製介面要接 Home Assistant 的 WebSocket API，不能直接用小米的程式碼。

**自製介面（2026-12-20 上線）**：HA 的「燈光」**儀表板**（網址 `/home-lights`，panel 檢視、卡片 `custom:home-lights-card`），
**已設成 HA 預設首頁**（App、瀏覽器一打開就是它；總覽因此不在側邊欄）。原本的 `panel_custom`（`/lights`）已拿掉——
自訂面板不能設成預設首頁，所以改包成卡片。原始碼在 **`E:\home-lights`**＝私人 repo **`shosho-chang/home-lights`**
（main；單檔 `home-lights-panel.js`、本機模擬 `dev/`、README 有部署與還原步驟）。改介面走這個 repo，不放 nakama。
部署：檔案放 NAS `config/www/home-lights/`，由 Lovelace 資源 `/local/home-lights/home-lights-panel.js?v=N` 載入；**改版要把 `?v=` 加一**，不用重啟。
同日整理：小米整合 1010 個用不到的實體設成隱藏（只留燈、遙控器事件、遙控器電量 53 個）、刪掉空的「廚房」「臥室」區域。
HA 2026 也有內建的「燈光」頁（總覽摘要卡點進去的），跟這個同名不同物，修修搞混過。
HA 內建「總覽 › 區域」是一盞一盞的格子：只調 4 盞中的 1 盞，修修看不出變化，以為壞了；整間一起調才看得出來。
設計稿（Design canvas）：https://claude.ai/artifact/Js9JNixx7VecQS3ZnsFBAK。修修選手機優先、參考 Google Home／Hue 的房間方塊，
這個介面刻意偏離 shosho-design 的「不用卡片」規則（他看過、同意這個方向）。
- **修修 12/20 實際用過後的要求**：首頁房間方塊**不要能直接拖動調亮度**（很容易誤觸）——點方塊進房間頁才調；
  方塊上只留電源鈕。首頁**不要放「開關與遙控器」清單**（他看不懂、覺得沒意義）。之後改介面別把這兩個加回來。
  亮度條、每一盞的按鈕、亮著的方塊都用色溫條同一組顏色（他嫌統一深灰奇怪）。
- **日出（12/20 加入，修修選「做在面板裡」而不是燈泡內建的節律照明）**：房間頁最下面設定開始／全亮時間與星期，
  每個房間一條 HA 自動化 `home_lights_sunrise_<區域 id>`（面板用設定 API 建／改／刪，開關＝啟用／停用）。
  這款燈在 HA 不支援 transition，所以每分鐘一步 1%→100%、2700K→5000K；沒通電或房間已經 >30% 就不跑，中途關燈或手動調就停。
  「試看看」＝execute_script 跑 2 分鐘版。我建過一組測試再刪掉，**目前沒有任何房間設定日出**（12/20 下午）。
  修修 12/20 在創作室按試看看（每 10 秒一步、每步約 8%）說「很順」——每分鐘一步的做法可行，不用改成更密。
- **手機小工具（12/21）**：Claude 的手機小工具不能用（只能連 https、不能帶登入權杖；HA 是 http 區網要登入），
  走 HA Companion App 官方的小工具／快速設定方塊／Android 裝置控制。為此建了四個房間各自的燈光群組（HA 內建群組小幫手）：
  `light.ke_ting_deng`、`light.chuang_zuo_shi_deng`、`light.zhu_wo_shi_deng`、`light.chen_chen_fang_jian_deng`，
  **沒設區域**（設了燈光面板會多算一盞）、成員沒隱藏。修修太太的手機只放客廳、宸宸房間、主臥三個；
  HA 官方文件沒寫「限制使用者只能控制某些房間」的權限，只分管理員／一般使用者。
- **部署權限**：nakama 的 `.claude/settings.json` deny 了 scp／rsync。2026-12-20 修修同意我用 ssh 直接寫 NAS 上
  `/volume1/homes/Shosho/homeassistant` 這個資料夾（放面板檔、改設定檔），**只限這個資料夾**；其他地方仍不能用 ssh 繞過傳檔限制。

**Why**：修修嫌米家 App 難用、開關狀態掌握不到，想自己做一個本機瀏覽器介面。這不屬於 nakama 的內容流程，
介面程式不放 nakama repo。

**How to apply**：他提到「小米／燈／Home Assistant／智慧家庭」時從這裡接，不要重新掃區網、不要重新評估方案。
