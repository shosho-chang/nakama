# ADR-063: Memo Dual-Audit Release V1 as the production subtitle contract

- Status: Accepted / Active
- Date: 2026-08-21
- Owners: Brook / Podcast production
- Stage: 5 製作
- Supersedes for production: ADR-056 Podcast Subtitle V2
- Retains: ADR-032 exact-copy、ADR-050 D4 provenance、ADR-056 artifacts as legacy forensic evidence
- Amended: 2026-11-13 — Formal Subtitle V2 code removed outright (see「Amendment — 2026-11-13」)

## Context

Formal Subtitle V2 Stage 7 attempted to preserve every correction through checkpoint basis migration,
packet materialization, Canonical Generation, Semantic Units, and Verified Projection. The approach is
auditable, but the real 抹布 episode exposed an operational mismatch: a 16,233-artifact basis migration
did not finish inside a five-minute bounded run, so the system could not reach the correction work packets
that were needed to finish the episode.

The episode was completed with a narrower supervised route: Memo boundary authority, two independent
full-text audits, deterministic agreement and arbitration, and two independent ASR model families for
every major-risk component. It preserved the safety properties needed for production delivery without
requiring the deep checkpoint machinery. On 2026-08-21 the user selected this narrower route as the
production default. Operational complexity is no longer a reason to stop an ordinary episode before the
first editorial review gate.

## Decision

The sole default production subtitle contract is:

```text
podcast-subtitle-memo-dual-audit-release-v1
```

The companion contract identities are:

- request: `podcast-subtitle-memo-dual-audit-release-request-v1`;
- export: `podcast-subtitle-memo-dual-audit-release-export-v1`;
- audio decisions: `podcast-subtitle-memo-dual-audit-audio-decisions-v1`;
- major-audio plan: `podcast-subtitle-memo-dual-audit-major-audio-plan-v1`;
- ASR provider output: `podcast-subtitle-memo-dual-audit-asr-provider-output-v1`;
- major-ASR run: `podcast-subtitle-memo-dual-audit-major-asr-run-v1`;
- status: `podcast-subtitle-memo-dual-audit-release-status-v1`.

Its state flow is:

```text
verified normalized-audio handoff
  -> Memo large-v2 recognition and accepted cue boundaries
  -> deterministic cue, coverage, and timebase QC
  -> two independent whole-transcript text audits
  -> strict deterministic consensus and bounded Arbitration
  -> all major-risk components audited by Faster-Whisper and Qwen3-ASR
  -> conflicts and non-major unresolved components retain exact Memo text
  -> hash-bound release SRT, release ledger, export manifest, and Stage 5 handoff
  -> Resolve project and highlight mining
  -> Highlight shortlist review
```

The canonical episode-local output directory is:

```text
<episode>/subtitle-release/memo-dual-audit-v1/
```

The Stage 5 contract is:

```text
podcast-subtitle-stage5-memo-dual-audit-handoff-v1
```

and its selector mode is:

```text
memo-dual-audit-v1
```

The operator must not label these outputs `degraded`. Existing 抹布 artifacts keep their historical names
and bytes; promotion happens only through a new receipt or handoff that binds existing bytes, never through
an in-place rename.

Formal Subtitle V2 Stage 7 code and checkpoints remain readable only through an explicit
`legacy-forensic` entry point. The Podcast E2E default must not call its checkpoint migration, correction
packet materialization, Canonical Generation, Semantic Unit, or Verified Projection paths.
(Amended 2026-11-13: the owner replaced “remain readable through a `legacy-forensic` entry point”
with outright removal of the Formal Subtitle V2 code — see「Amendment — 2026-11-13」below. Old
checkpoints and evidence files stay immutable on disk.)

The public production runner is `scripts/podcast_subtitle_release.py` with
`init`／`status`／`seal`／`prepare-major-audio`／`run-major-asr`／`build-audio-decisions`／`finalize`.
`init` is the only supported way to create the request; operators must
not handwrite it. `seal` binds the actual bytes of newly available inputs before the next status check, and
`finalize` auto-seals before committing the release. `verify-legacy` is isolated to historical bundles and
does not promote them. Pending status exits 3, ready／complete exits 0, and fatal contract or drift exits 2.
The request `episode_id` must exactly equal the episode-root folder basename. Operators derive it as
`Split-Path "<episode>" -Leaf`; both `init` and later request loads fail fast on mismatch. `status.json` is a
mutable diagnostic snapshot that commands may atomically replace, not immutable release evidence.

The immutable production model revisions are Faster-Whisper
`edaa852ec7e145841d8ffdb056a99866b5f0a478`, Qwen3-ASR
`7278e1e70fe206f11671096ffdd38061171dd6e5`, and Qwen3 ForcedAligner
`c7cbfc2048c462b0d63a45797104fc9db3ad62b7`. At `awaiting_major_dual_asr`, the operator creates the exact
clip plan, runs Faster once, runs Qwen once, and builds audio decisions from both manifests. Each family
loads once per command and reuses exact verified completed provider outputs on resume. The decision builder
accepts only an audit-derived candidate whose normalized target observation agrees across both families;
otherwise it records a Memo-retention decision. This sequence has no ordinary human gate.

## Production invariants

1. The exact normalized audio and its verified handoff are the clock and content trust root.
   The request `episode_id` exactly equals the episode-root folder basename; no alternate slug normalization
   is allowed.
2. Memo large-v2 is the primary text and cue-boundary authority. Faster-Whisper and Qwen3-ASR are
   independent major-risk audit evidence, not global boundary authorities.
3. Both whole-transcript text audits must cover the same complete ordered cue set and bind raw exact cue
   text and timestamps. Missing, duplicated, reordered, or drifted cues fail closed.
4. Automatic text changes use a closed safe-category allowlist and deterministic agreement. Arbitration
   cannot introduce a replacement that was absent from the exact source-bound audit proposals.
5. Every `major_risk=true` component must have replay-verified Faster-Whisper and Qwen3-ASR evidence over
   immutable clips bound to the normalized-audio hash. A conflict retains Memo text and is recorded; it is
   not guessed from semantics.
6. Every non-major unresolved component explicitly retains Memo text and is recorded in the ledger.
7. The release SRT must have sequential, non-empty cues, positive duration, zero overlap, and complete
   coverage of the accepted Memo cue set. A fresh run over identical inputs must be byte-identical.
8. Release SRT, ledger, manifest, and handoff bind one another by exact relative path, size, and SHA-256.
   Partial output or destination collision fails before the commit marker is written.
9. Agent quorum owns recognition acceptance, cue acceptance, text audit, and major-risk audio audit when
   deterministic validation passes. Ordinary model disagreement retains Memo text and does not create a
   human gate.
10. Before Highlight shortlist review, the E2E may stop only for a wrong episode/audio binding or a
    catastrophic hash, coverage, or timebase failure. Provider/data-destination changes still require the
    authorization applicable to that external action.
11. Starting or continuing an identifiable episode authorizes that episode's configured Auphonic upload,
    Memo runner, and already-configured subscription workers under the standing Podcast E2E policy. It
    does not authorize YouTube upload.
12. The first ordinary human editorial gate is Highlight shortlist review. The system lists validated
    candidates and must not select winners for the user.
13. Highlight miners write `podcast-highlight-miner-output-v1` files bound to the official Stage 5 lineage.
    `run_highlight_cut.py --merge-miners` is the only mechanical merge: it validates all three roles, writes
    `podcast-highlight-candidates-v1`, and validates candidate boundaries before persona review.
14. The shortlist command fails closed unless the three scoring reviews and Renee lens bind the
    exact final candidates SHA-256 and completely cover the long-candidate ID set. Renee remains required by
    the runtime strict gate even though it does not affect numeric rank. (Amended 2026-10-07: the brand
    lens reviewer was retired — no `lens_brand*` file is dispatched or read; see `highlight-cut` skill.)

## Human gates

Before the shortlist, human intervention is exceptional and limited to:

- resolving an ambiguous episode or canonical audio path;
- a wrong-episode/audio finding;
- catastrophic hash, coverage, or timebase failure;
- a changed external provider or data destination that is outside existing authorization.

The regular first gate is Highlight shortlist review. Later gates remain finished-cut review, packaging
review, and explicit YouTube upload approval.

## Consequences

### Benefits

- Normal episodes no longer wait for deep checkpoint migration or full-audit packet materialization.
- High-risk lexical changes still receive two independent audio-model observations.
- Disagreement is safe and cheap: retain Memo text, record the conflict, and continue.
- The Stage 5 consumer receives one portable, hash-bound release contract rather than choosing among loose
  SRT files.
- The same production path can be driven by Codex or Claude Code because the operational truth lives in
  repository skills and contracts rather than platform memory.

### Trade-offs

- Production no longer emits Canonical Generation, Semantic Units, or Verified Projection.
- Non-major unresolved text is intentionally conservative and may preserve a Memo error.
- The old deep lineage remains useful for forensic research, but it is not evidence that the default E2E
  completed.

## Migration

1. Add the new production runner and schemas for the release and Stage 5 handoff contracts named above.
2. Route Resolve and highlight consumers to `memo-dual-audit-v1` by default; production commands must not
   require `--degraded-release-handoff`.
3. Move deep Full V2 entry points behind an explicit `legacy-forensic` mode and prove default routing does
   not import or invoke them. (Amended 2026-11-13: superseded — the deep Full V2 entry points were
   deleted instead, so there is nothing left to import or invoke.)
4. Update Podcast and transcription skills to describe only this ADR as the default production path.
5. Keep all old checkpoints and evidence immutable. Do not rename or rewrite 抹布 artifacts.
6. The clean-episode operational smoke completed on `20260805 林之晨`: Auphonic, Memo, dual audit,
   major-risk dual ASR, hash-bound release, actual Resolve project/timeline, three blind miners, five blind
   reviews, and strict long Highlight shortlist all completed without an ordinary human gate before the
   shortlist. 抹布 remains a backward-compatibility fixture because its Program Feed contains a source
   bitstream fault and its subtitle bundle predates this contract.
7. Code, schema, consumer, routing, and focused regression gates passed on 2026-08-21; this ADR is therefore
   `Accepted / Active`. Record the release contract hashes in the next clean episode handoff.

## Verification record — 2026-08-21

Independent QA issued **CODE CUTOVER GO** with no open P0 or P1 findings:

Targeted execution-lineage and fail-closed verification: **38 passed**.

```powershell
E:\nakama\.venv-v2\Scripts\python.exe -m pytest -q tests/scripts/test_podcast_subtitle_v2_evidence.py::test_prepare_recognition_rejects_valid_srt_from_another_execution tests/scripts/test_podcast_subtitle_v2_evidence.py::test_prepare_recognition_requires_execution_receipt_cli tests/scripts/test_podcast_subtitle_v2_evidence.py::test_prepare_recognition_rejects_tampered_execution_artifact tests/scripts/test_podcast_subtitle_v2_evidence.py::test_prepare_recognition_rejects_wrong_runtime_path tests/scripts/test_podcast_subtitle_v2_evidence.py::test_prepare_recognition_rejects_execution_receipt_path_escape tests/scripts/test_podcast_subtitle_v2_evidence.py::test_accept_recognition_fresh_rejects_execution_tamper_after_review tests/scripts/test_podcast_subtitle_v2_evidence.py::test_memo_srt_is_a_complete_recognition_import_without_handwritten_tokens tests/scripts/test_podcast_subtitle_v2_evidence.py::test_repair_memo_srt_merges_zero_duration_cue_forward_with_exact_lineage tests/scripts/test_podcast_subtitle_release.py::test_release_fresh_replay_rejects_tampered_memo_execution_artifact tests/scripts/test_podcast_subtitle_release.py::test_release_rejects_missing_memo_execution_receipt tests/scripts/test_podcast_subtitle_release.py::test_official_release_rejects_legacy_recognition_without_execution_lineage tests/scripts/test_podcast_subtitle_release.py::test_release_rejects_execution_reference_path_escape tests/scripts/test_podcast_subtitle_release.py::test_release_rejects_cross_episode_worker_audit_with_fresh_hash tests/scripts/test_podcast_subtitle_release.py::test_non_2630_episode_and_conflict_retain_memo tests/agents/brook/podcast_subtitles/test_memo_bundled_runner.py tests/agents/brook/podcast_subtitles/test_memo_vad_gap_repair.py::test_gap_repair_cli_flows_through_recognition_and_cue_evidence
```

Focused core, Stage 5, routing, and regression verification: **249 passed**.

```powershell
E:\nakama\.venv-v2\Scripts\python.exe -m pytest -q tests/scripts/test_podcast_subtitle_v2_evidence.py tests/scripts/test_podcast_subtitle_release.py tests/agents/brook/podcast_subtitles/test_memo_bundled_runner.py tests/agents/brook/podcast_subtitles/test_memo_vad_gap_repair.py tests/skills/test_podcast_pipeline_v2_skill.py tests/agents/brook/podcast_subtitles/test_faster_whisper_recognition_adapter.py tests/brook/script_video/test_verified_projection_handoff.py tests/test_highlight_cut.py tests/test_cut_shortlist.py
```

- Ruff: **PASS**;
- production CLI `--help` smoke: **PASS**;
- `git diff --check`: exit **0**;
- final severity count: **P0 = 0, P1 = 0**.

These results activated the repository production contract and default routing. The separate clean-episode
operational smoke completed later the same day on `20260805 林之晨`:

- release SRT SHA-256: `74121675c36d5201ac700625402da914f7ead0790620d1eb423d547859db2f98`;
- Stage 5 handoff SHA-256: `da5ad24e962868db561bf617e9987f90679ea0623da3c5406d8384c342e08efb`;
- long shortlist SHA-256: `4c8badcf05388f0a592b078563a639b8b87c65b9e843fa7174c28d05149aeede`;
- first approved worktree write to shortlist gate: `5,720.397 s` (`95.340 min`);
- final focused regression: `104 passed`, Ruff passed, `git diff --check` exit 0;
- no `winners.json` and no YouTube upload.

The smoke encountered and closed production-shaped PCM24, null-proposal, miner-lineage, and review-envelope
case/citation gaps before reaching the gate. 抹布 remains legacy/backward-compatibility evidence only.

## Amendment — 2026-11-13: Formal Subtitle V2 code removed

The Decision section above said Formal Subtitle V2 code would “remain readable only through an explicit
`legacy-forensic` entry point”, and Migration step 3 asked to move the deep entry points behind such a
mode. That mode was never built: a 2026-11-13 read-only audit found no `legacy-forensic` flag anywhere
in non-test code, found that the production line executed only about 2,400 lines of definitions in
11 files of `agents/brook/podcast_subtitles/` while the remaining 51 files (about 58,000 lines, plus
about 840 tests) served only the old V2 machinery, and found that the package `__init__` still imported
all of it on every production run.

On 2026-11-13 the owner changed the decision from “keep readable” to **remove outright**. Owner 原話：

> 「這個舊字幕程式直接砍掉吧，現在既然都已經用新的字幕程式在跑，那舊的字幕留著幹嘛？」

What this amendment changes:

- The Formal Subtitle V2 implementation is deleted: the Generation store, checkpoints, Canonical
  Generation, Semantic Units, Verified Projection, native resolution, full-audit attestation, the
  correction／audit execution modules, the old recognition／reference／semantic／speaker adapters, the
  `python -m agents.brook.podcast_subtitles` CLI, `handoff.open_verified_projection`, and the old-only
  helper scripts and schemas, together with the tests that only exercised them.
- The Stage 5 selector no longer has a `verified-v2` mode or Verified Projection identity flags.
  `memo-dual-audit-v1` stays the default; `degraded-dual-asr-v1` and `legacy-v1` stay explicit opt-ins.
- `verify-legacy` is unchanged. It never depended on the removed modules and still checks the 抹布
  degraded bundle by hash.

What it does not change:

- Migration step 5 still holds: old checkpoints and evidence files are immutable and must not be
  renamed, rewritten, or deleted. This repository can simply no longer re-verify a V2 Generation or
  Verified Projection; doing so would require checking out a commit from before this amendment.
- The Memo evidence helpers that the production line executes keep their behaviour.
  `adapters/memo_recognition.py` — the only remaining file that hashes its own bytes into an adapter
  identity (`adapter_code_hash`) — is byte-for-byte unchanged, as are `hashing.py`, `ports.py`,
  `memo_boundary.py`, the Memo bundled runner, and the Memo SRT repair modules. `memo_projection.py`
  lost only its unused CLI tail, which depended on the removed `accurate_correction` module.
- The standalone script-video line (ADR-062) is not retired. Owner 原話：「影片這條線之後會用到，而且會經過很大的修改，現在先不要動」。
  Its `plan`／`run`／`emit` consumed a Verified Projection, so they now stop with a clear
  “字幕來源待重做” message until the owner decides the new subtitle source during that redesign.

## Amendment — 2026-12-04: Release v2 — audio for every unresolved component, tolerant matching, unsupported Memo flagged

**Problem.** Episode `20261128 毛巾` shipped Memo text that no source supported (cue 1750 Memo
「我沒有醫生」, both audits「我們有醫生」, both engines heard「我们有医生」). Two causes:

1. A latent matching bug. Faster-Whisper and Qwen3-ASR answer in Simplified Chinese; Memo and audit
   candidates are Traditional. v1 compared them by NFKC + casefold equality only, and the target
   observation concatenates every overlapping segment, so Faster's coarse segments add neighbouring words.
   Across all eight production episodes, 88 major components were audited and **zero** were ever accepted.
2. The rule itself. Non-major unresolved components never got audio, and every conflict silently retained
   Memo — including Memo text that both audits flagged and neither engine heard.

**Decision (owner, 2026-12-04).** New episodes use release policy `memo-dual-audit-release-v2`:

- *Audio population.* `prepare-major-audio` (v2 plan, `schema_version: 2`, `component_count` = all jobs)
  clips **every** unresolved component, major and non-major, with the unchanged padding/clip math.
  `build-audio-decisions` checks the ASR manifests against the plan's jobs.
- *Tolerant matching* (pure functions in `scripts/podcast_subtitle_release.py`).
  `norm(s)` = OpenCC `s2tw` (character conversion, not `s2twp`) → NFKC → casefold → drop whitespace,
  Unicode P*/S*, and the fillers `嗯呃啊哦喔欸誒齁`. `dist(R, X)` = semi-global Levenshtein between
  `norm(R)` and any substring of `norm(X)`. `tol(R) = max(1, len(norm(R)) // 4)`. An observation whose
  norm is empty has no opinion. Engine X *prefers* candidate C iff `dist(C,X) ≤ tol(C)`,
  `dist(C,X) < dist(Memo,X)`, and `dist(C,X) < dist(C',X)` for every other candidate; X *supports Memo*
  iff X is non-empty, `dist(Memo,X) ≤ tol(Memo)` and `dist(Memo,X) < dist(C,X)` for every candidate.
  A tie is not support: an engine equally far from Memo and a candidate did not discriminate between
  them (毛巾 cue 178: Taiwanese 看板 heard as 那邊行榜, distance 3 from both 那天航班 and 那個看板).
- *Decision per component.* (1) `accept_replacement` / `dual_asr_consensus` — single-cue component and
  both engines prefer the same audit candidate; release text = that exact candidate. (2) else
  `flag_for_review` / `memo_unsupported` — audit A flagged it, audit B flagged it (proposal or risk), and
  neither engine supports Memo; release text stays Memo but the component is listed for human review.
  (3) else `retain_memo_original` / `dual_asr_conflict`. Multi-cue components never auto-accept.
- *Artifacts.* Audio decisions `schema_version: 2` (`components[]`, each with `major_risk`). Release
  ledger keeps its contract and `schema_version: 1` but carries `policy_version:
  memo-dual-audit-release-v2`, the v2 `release_policy`, and a v2 `audio_audit` (`component_count`,
  `audio_reviewed_count` = total, accepted / retained / review counts, major counts, changed cue ids,
  `review_items` with Traditional-converted observations, per-component evidence). The Stage 5 handoff
  keeps the same gate keys; in v2 `nonmajor_retained_original_count` means non-major components whose
  release text is still Memo (retained or flagged).
- *Human review is not a pipeline stop.* `scripts/build_resolve_project.py` adds a red clip marker
  `字幕待確認 cue <n>` on the **main-video media-pool clip** (not the timeline, which the owner edits) for
  every `review_items` entry, during the normal build or later with `--review-markers`. The owner resolves
  them during the existing Resolve proofreading pass.

**Compatibility.** `_apply_audio_decisions` dispatches on the audio-decisions `schema_version`: 1 runs the
unchanged v1 logic, so finished v1 episodes finalize and replay byte-identically; 2 runs the v2 rules.
`build-audio-decisions` follows the plan version; `prepare-major-audio --schema-version 1` still produces
a legacy plan. `subtitle_handoff.py` accepts v1 ledgers exactly as before and v2 ledgers under their own
strict schema. Production invariants 5, 6 and 9 above describe v1; for v2 read them as amended here.

### Extension (same day): Release v3 — flagged items show the candidate, Reader C audio reading

**Problem.** The owner wants manual subtitle fixing minimised: "anything we're highly confident about,
just change it in the subtitles." v2 `flag_for_review` still shows the Memo text both audits rejected and
neither engine heard, and components with no audit candidate never get a proposal at all.

**Decision.** New requests (`init` default) declare an extra input role `audio_reading`
(`subtitle-work/memo-dual-audit-v1/audio-reading.json`), which makes the release
`memo-dual-audit-release-v3`. The audio-decisions file is unchanged (schema 2, ASR-only); v3 is applied at
`build_release`/finalize time on top of it:

- *Candidate default.* A `flag_for_review` single-cue component with ≥ 1 audit candidate shows the
  candidate minimising `dist(C, Faster) + dist(C, Qwen)` over the target observations (an empty observation
  costs `len(norm(C))`; ties keep `_audit_candidates` order, A before B). Multi-cue keeps Memo. It stays a
  review item (red marker) with `shown_text` / `shown_source` (`audit_candidate` | `memo`).
- *Reader C.* After `build-audio-decisions`, `prepare-audio-reading` writes a deterministic packet
  (`podcast-subtitle-memo-dual-audit-audio-reading-input-v1`,
  `subtitle-work/memo-dual-audit-v1/audio-reading-input.json`) for every component that is not
  `accept_replacement`: Memo, ±3 neighbouring cues of the pre-reading release, candidates and the
  arbitration's audit fields, both engines' full clip transcripts and target observations (s2tw), and the
  evidence file refs; it binds the audio decisions by SHA-256. One subscription worker follows
  `.claude/skills/podcast-pipeline/references/audio-reading-brief.md` and writes
  `podcast-subtitle-memo-dual-audit-audio-reading-v1` (`schema_version: 1`, `input_packet_sha256`, `reader`,
  `readings[]` of `{component_id, cue_numbers, proposed|null, confidence: high|medium|low, evidence,
  reason}`). No LLM is called from code.
- *Guard.* A reading is applied (`accept_audio_reading` / `reader_high_confidence`, no marker) only when
  `confidence == "high"`, the component is one cue, and **at least one engine's full clip transcript T**
  satisfies `dist(P,T) ≤ tol(P)` and (`dist(P,T) < dist(Memo,T)` or (`dist(P,T) == dist(Memo,T)` and
  `dist(Memo,T) > tol(Memo)`)). The tie clause is needed for 毛巾 cue 2646: Faster heard 就很像念能力者一樣,
  distance 3 from both the reading 就很像獵人的念能力者一樣 (tol 3) and Memo 就很像獵人的力者一樣 (tol 2) —
  the engine heard the reading and did not hear Memo. Reader C cannot invent text no engine heard
  (cue 302 什麼影視颶風: distance 4 from both transcripts, rejected). Everything else keeps the v2
  outcome; a reader proposal on a flagged item is copied into the review item (`reading_proposed`,
  `reading_confidence`) so the marker shows it.
- *Validation.* Finalize re-derives the packet; the reading must match its SHA-256 and cover exactly its
  components (no unknown/missing/duplicate ids, matching cue numbers, confidence enum, no multi-line
  proposal for a single cue). Release status gains phase `awaiting_audio_reading` between
  `awaiting_major_dual_asr` and `ready_to_finalize` for requests that declare the role.
- *Artifacts.* Release ledger `policy_version: memo-dual-audit-release-v3`, `release_policy` with an
  `audio_reading` clause, `inputs` include `audio_reading`; `audio_audit` = v2 fields plus
  `reading_accepted_component_count`, `review_candidate_shown_count`, `audio_reading` (packet/reading
  SHA-256, reader, per-component `{proposed, confidence, audio_supported, applied}`), evidence entries
  with `reason_code`, and v3 review items. `changed_cue_count` = dual-ASR accepts + applied readings +
  candidate-shown review items. `nonmajor_retained_original_count` = non-major components whose release
  text is still Memo. Stage 5 gate keys are unchanged.

**Compatibility.** Requests without the `audio_reading` role (`init --without-audio-reading`, and every
request written before this extension) replay exactly as v1/v2; the finished v2 release of `20261128 毛巾`
re-runs byte-identically and its handoff still validates. `subtitle_handoff.py` validates v3 ledgers under
their own strict schema; `build_resolve_project.py` adds `畫面字幕：…` and `判讀：… (confidence)` to v3
marker notes.

## Amendment — 2026-12-24: unreferenced V2 contracts removed from `ports.py` and the schema module

The 2026-11-13 amendment deleted the Formal Subtitle V2 implementation but left
`agents/brook/podcast_subtitles/ports.py` byte-for-byte unchanged and did not touch
`shared/schemas/podcast_subtitles_v2.py`. A 2026-12-24 repository review measured what those two files
still served by name reachability from every other Python file in the repository, tests included:
`ports.py` kept 9 of 52 top-level definitions in use and the schema module kept 39 of 150. The other
154 definitions had no reference left outside their own file. The owner approved removing them on
2026-12-24 as part of that review's recommendation（owner 原話：「依照你的建議去執行吧」）.

What this amendment changes:

- `ports.py` goes from 1,841 to 178 lines. The ten `Protocol` interfaces (`Normalizer`, `Recognizer`,
  `SpeechCoverageAnalyzer`, `SpeakerAttributor`, `SpeakerDiarizer`, `ReferenceRetriever`, `Corrector`,
  `Arbiter`, `AudioAuditor`, `SemanticAnalyzer`) and the request／result types only they used are removed.
  What stays is the adapter error hierarchy, `NormalizeRequest`, `NormalizationResult`,
  `RecognitionRequest`, `RecognitionContextPolicyV1`, `NO_LEXICAL_BIAS_CONTEXT`, and
  `RecognitionModelIdentity`.
- `shared/schemas/podcast_subtitles_v2.py` goes from 3,997 to 816 lines. What stays is the normalization
  receipt, recognition evidence, and the canonical transcript with its tokens, spans, review issues,
  generation warnings, and acceptance policy snapshot.
- `agents/brook/podcast_subtitles/CONTEXT.md` now exists and `CONTEXT-MAP.md` describes Memo Dual-Audit
  Release V1 instead of presenting Podcast Subtitle V2 as the live Module.

What it does not change:

- `adapters/memo_recognition.py` is still byte-for-byte unchanged, so `adapter_code_hash` is unchanged.
  It remains the only file that hashes its own bytes; no code hashes `ports.py` or the schema module.
  Both modules keep their names so that file's import lines stay as they are.
- Every definition that remains is AST-identical to what it was before this amendment, and
  `hashing.hash_object` serialises field values only, so the content identities these types produce
  are unchanged.
- Migration step 5 still holds: old checkpoints and evidence files are immutable on disk.

## Acceptance criteria

- One supported production command runs from accepted Memo evidence to a valid Stage 5 handoff.
- The default route creates or modifies no `.subtitle-v2/create-checkpoints` artifact and invokes no Formal
  Stage 7 factory or basis migration.
- Two full text audits cover every cue and major-risk audio coverage is exactly complete.
- `awaiting_major_dual_asr` runs in order: prepare plan, Faster, Qwen, build decisions, seal, status, finalize;
  no manual transcript/segments are injected into provider output.
- Conflicting major-risk and all unresolved non-major components retain Memo text with ledger reasons.
- Fresh replay is byte-identical; tamper, path escape, partial output, unknown category, cue drift, and ASR
  conflict tests fail closed or retain source text as specified.
- Resolve and highlight consumers accept `podcast-subtitle-stage5-memo-dual-audit-handoff-v1` in
  `memo-dual-audit-v1` mode without the historical degraded flag.
- Clean operational follow-up: `20260805 林之晨` proved the active route advances through actual Resolve,
  three-miner validation, five-review QA, and Highlight shortlist review without an ordinary pre-shortlist
  human gate. This is operational evidence separate from the code-cutover test record above.
- Three lineage-bound miner outputs pass `--merge-miners`; strict review source-hash and complete-coverage
  checks pass before the long shortlist is rendered.
- Production documents call the cutover active only after the 2026-08-21 code and integration verification
  record above; operational episode completion is reported separately.
