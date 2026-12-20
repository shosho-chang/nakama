---
name: project_podcast_camera_rig
description: Podcast 錄影機位：現在三機 CAM1 修修／CAM2 來賓／CAM3 全景，CAMERA 4–6 空；第四機 2026-12-05 修修裁決改成「3/4 近景拍來賓」（原計畫過肩），共四機
metadata:
  type: project
---

**現在（2026-12-05）**：三機。CAM1 修修、CAM2 來賓、CAM3 兩人全景（`scripts/run_short_director.py`
的 `DEFAULT_CFG`）。錄影資料夾裡的 `CAMERA 4–6` 是空的（修修原話）。2026-08-03 程式註解的「CAM4-6 不用」
應該就是因為沒畫面（推論，修修沒直接這樣說）。

**之後**：加第四機，**3/4 近景拍來賓**，跟 CAM2 錯開明顯方向、構圖比 CAM2 緊，總共四機。
來賓有兩個角度，修修仍是一個角度。2026-12-05 修修在範本 v2 §9.0 的 A／B／C 選項裡選 A
（原話「第四機選 A，3/4 近景」）。原計畫是仿 DOAC 的過肩拍來賓（選項 B），已放棄。
跟 CAM2 要錯開幾度還沒定：DOAC 的資料量不出來，到位後在修修的棚裡試拍再定。

**Why:** DOAC 四集深挖發現它的過肩不是獨立的機：過肩看主持人 4/4 集是主持人正面機拍的，
過肩看來賓 3/4 集來自來賓正面方向；正面和過肩看來賓幾乎不互切（切進過肩 124 次只有 2 次從正面）。
來賓長講時輪替的第二角度是 3/4 近景（12–26%）和側面（4–15%），過肩只有 1–5%。
節奏核心「換講者自己的角度」（範本 C2）需要每人至少兩個角度；現在每人一機，multicam-director
只能靠插聽者反應換畫面。

**How to apply:**
- 規劃角度輪替導播（範本 §9.3 F）時，以「CAM2 正面為家、CAM4 3/4 近景出走 5–8 秒再回來」為前提；
  第四機到位前的集數仍是三機。
- CAM4 對應 DOAC 的 G_34_CU（佔棚內 9–21%）。不要再把它當過肩規劃。
- 出處：`docs/research/editing-grammar/2026-12-05-podcast-auto-edit-template-v2.md` §2.1、§9.0；
  `data/podcast_edit_template.v2.yaml` 的 `cameras.shosho_rig.planned_cam4`（PR #1474）。
