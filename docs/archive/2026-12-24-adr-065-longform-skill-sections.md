# ADR-065 舊路線：從 longform-cut skill 移出的原文（2026-12-24）

ADR-066 Phase 7 在 2026-12-24 把 ADR-065 的可執行程式從 repo 刪除（Legacy Creative DAG：
`highlight_visual_pipeline.py`、`highlight_candidate_renderer.py`、`long_highlight_orchestrator.py`、
`long_highlight_materializer.py` 與它們的指令 script）。長片的唯一路線是
`scripts/run_finished_cut_production.py`，實跑手冊在 `.claude/skills/longform-cut/SKILL.md` 的
「ADR-066 實跑手冊」。

以下是刪除當下還留在 `longform-cut` skill 裡的原文，一字未改地搬到這裡，**只供讀舊 receipt／舊 state
時對照，不是操作指示**——裡面的指令在這個 repo 多數已經不存在或會直接報錯。更早一批（2026-11-14）移出的原文在
[`2026-11-14-adr-065-skill-sections.md`](2026-11-14-adr-065-skill-sections.md)。

---

## 出處：longform-cut／「⛔ 已停用：Stage 5 Long Highlight orchestrator（ADR-065）」

新 long Highlight 不再要求操作人依序手跑下面所有 scripts。由
`scripts/run_long_highlight_orchestrator.py` 維護單一可修正 state：

```powershell
python scripts/run_long_highlight_orchestrator.py start <state.json> `
  --episode-id <episode-id> --srt <master.srt> --media <master.mp4> --dry-run
python scripts/run_long_highlight_orchestrator.py resume <state.json>
python scripts/run_long_highlight_orchestrator.py status <state.json>
```

`DirectoryStageRunner` 是 host exchange adapter：只把 stage/event request JSON 寫進 exchange directory，
讀取 host workers 放回的 response JSON；它不自行啟動 LLM process 或 network call。
它送給 Director／DP 的新版 payload 以
`long_highlight_contract.route="long_highlight_orchestrator_v2"`、
`long_highlight_contract.validation_profile="semantic_visual_minimal"` 明確分流；兩個 skill 收到 marker 後不得回落 ADR-065
immutable revision／receipt route。

它協調 source → story/punch/value parallel mining → tolerant merge → 阿哲/凱文/淑芬/Renee
parallel review → 修修 winner gate → tighten → Director → DP → targeted visual review/fix →
Resolve/Preview 與 Packaging readiness。沒有額外品牌 lens。LLM JSON 只要求核心欄位；extra 忽略、
optional missing 正規化、單一 malformed row quarantine。reviewer 漏評只警告，保留其餘有價值判斷。

human approve 前 candidate/state 可直接修正。外層不建立 immutable attempt/revision chain，也不要求
workers 回報檔案指紋或完整 provenance。停止條件以 `highlight-cut` 新 orchestrator 的 canonical 清單
為準：source 不可讀；winner／tighten 實際保留長度 <480 秒；winner sections 真正為空；source ranges
非法、越界或 multi-range tighten 改邊界卻沒回新 ranges；asset 不可播放；Resolve operation 具破壞性；
preview 缺失、實際 <480 秒或時長未知；以及後續 chapter 沒有可靠 cut-local／source／cue 時間。
human winner gate 與 all-candidates-quarantined human-attention 是有意停點。除此之外的 schema 小漂移只
warning／局部修正；visual event 失敗只用 `retry-event --stage visual_fix --event-id <id>` 修該 event，
不能整輪重跑。

Director 已指定 fixed stock authority 時，DP 可以只交該一個可信 candidate，不必補無意義的
A/B/C。下方 scripts 與視覺語彙仍是實作知識，不再構成另一套外層 gates。

---

## 出處：longform-cut／Step 8′「### 執行」

```
# titles.json 只放 tier1 Hero；broll.json 放轉場卡/名牌/論文卡/badge/stock/person inset
python scripts/run_short_titles.py <episode> --id punch-L5
python scripts/run_short_broll.py  <episode> --id punch-L5 --validate-only
python scripts/run_short_broll.py  <episode> --id punch-L5 [--stills <dir>]
python scripts/run_short_sfx.py    <episode> --id punch-L5     # 不跑 bgm
python scripts/run_short_review.py <episode> --id punch-L5
python scripts/build_finished_review_manifest.py <episode> --verify
```

`--validate-only` 是不連 Resolve 的 deterministic gate：0／1／2 個 Stock Video、缺檔、同檔重用、
path escape、glob slug 或 hash drift 都 fail closed。只有通過後才能真正上軌；`run_short_review`
會 fresh verify materialization receipt，finished manifest 再次要求至少 3 個並顯示真實 count。
`build_finished_review_manifest.py --verify` 是 finished review／revision worker／Bridge Approve 共用的
唯一 authoritative verifier：從 current plan、materialization receipt、實檔 hash 與 events fresh rebuild，
再和 manifest exact compare；不得只相信 manifest 自報的 `asset_category` 或 count。
