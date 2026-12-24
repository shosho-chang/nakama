---
name: ig-cards
description: Produce, correct, approve, or prepare publishing of an evidence-backed Podcast Episode social carousel, including transcript-grounded copy, a one-round evidence check, 1080x1350 (4:5) rendering, visual QA, structured Review Gate edit jobs, and Stage 6 publish jobs. Use for Podcast Carousel, IG 輪播, YouTube community posts, 社群圖卡, revision correction, or an approved carousel publishing hand-off; do not use for book or health-information carousel templates.
---

# Podcast IG Carousel

Anchor production and correction at Content Pipeline Stage 5 (製作). Enter Stage 6 (發布) only through the explicit Publish page after the current manifest is approved. Treat the carousel as an independent episode asset, not packaging metadata or a chronological transcript summary.

## Non-negotiable boundaries

- The FB post 修修 finalized decides the points and their order; the question they answer is in `social_brief.md` 「方向」. The cleaned transcript is the only factual source: it proves every line and supplies the quote. Template text is placeholder only and must never become output copy.
- Run the workflow with the current Claude Code or Codex agent. Do not call external LLM APIs, provider-backed copy generation, or a hidden/implicit provider.
- Never treat Human Approve as Publish. Approve records approval only and returns the explicit Stage 6 page; publishing requires a separate user-created job.
- Keep books, health-information carousels, and other future social templates outside this skill.

## Produce a revision

1. Resolve one episode directory. Require `transcript_prose.md`, `packaging/cutouts/*.png`, and the finalized FB post `repurpose/.final/fb.md`. `transcript_prose.md` is the sole evidence source — every `evidence[]` entry, including `t0`/`t1`, binds to it by SHA-256. (Corrected 2026-09-10: this step used to also require `transcript.srt`, which no carousel code path reads and which current episodes do not produce — the timing authority is the Editorial Master's `editorial-master/v1/master.srt`, and `transcript_prose.md` is derived from it.)

   **Wait for the finalized post** (修修 2026-12-20: 「Carousel 就等我看過貼文再做」). The post is final when he pressed 定稿 on `/bridge/social-post/<episode-folder>` and `repurpose/fb.md` still equals `repurpose/.final/fb.md`, or when he marked it published. `python scripts/episode_fanout_status.py <episode-dir>` lists the carousel only then, and the project overview shows `等貼文定稿` until then. If the page shows `定稿後改過`, he edited after finalizing: wait for him to finalize again; do not build from either version. Never press 定稿 for him. Pressing it starts this skill in the background (修修 2026-12-22: 「定稿鈕直接開工」): the Bridge runs `scripts/run_ig_cards_agent.py`, a subscription Claude session that follows steps 2–6 under a PreToolUse permission hook (reads only the repo, the episode and the template; writes only `ig-carousel/editorial/rNNN/`; runs only `scripts/ig_cards_tools.py materialise` and the finaliser). The EP number comes from the finalized post — he fills it in next to 定稿 while the draft still says `EP??`. Progress and failures go to `ig-carousel/.autostart.json` and show on the workbench row. A session runs this skill itself only when the fan-out status lists the carousel, which it does when that background run failed or never started.
2. Read [`references/writing.md`](references/writing.md), the finalized post, then the complete transcript, and write the copy the way that file says: pick whole sentences from the post, one point per card, each with its reason. Body sentences are copied, not shortened or reworded (修修 2026-12-24: he had already added the missing subjects and objects in the post, and condensing dropped them again); `materialise` compares them with the post and refuses the rest. `writing.md` is the only place that says how the text is written; this file covers structure, evidence, and the tools.

   The points (one card per `▍` subhead, same order) and the guest's title (the cover line under the guest's name) come from the finalized post, so what 修修 edits there reaches the cards (修修 2026-12-23). The question the set answers is `social_brief.md`'s 「方向」: the post never spells it out (修修 2026-12-23: 「這一句你放在文章裡面就很奇怪，它放在圖卡是 OK 的」); without a brief, take it from the post's title line. Do not add a point the post does not have. The opening card's body is cut from the intro script 修修 wrote himself (`final/description-full.txt`; 修修 2026-12-23), not composed; `writing.md` 〈開場〉 has the rule. Facts, evidence, the quote, and the answer the post's last point leaves open come from the transcript. Nothing in `social_brief.md`'s `⛔ 不要碰` table reaches a card, and neither do the post's placeholders (`EP??`, `【連結待補】`).

   Every visible claim binds to contiguous transcript evidence: preserve evidence IDs, timestamps, speakers, and source spans. On the opening card, cite the transcript blocks where the guest says the same thing; the script is the source of the wording.
3. Build one Episode Highlight Arc with this exact sequence:

   `cover → one hook → ordered points → quote → CTA`

   Do not add a Re-hook. At most six points, so the set stays at ten pages or fewer: past ten it can only be posted by hand.

   Materialise the draft into an evidence-bound `PodcastCarouselCopySpecV1` with `python scripts/ig_cards_tools.py materialise <episode-dir> --revision rNNN --guest-title "<title>"`. It runs `agents/brook/podcast_carousel_lint.py` first and writes no Copy Spec while a FAIL remains. Rewrite the sentence; do not dodge the check.
4. Send the set **once** to one independent Evidence subagent (receipt and panel key `brand_evidence`) with the Copy Spec, the transcript, and the intro script (source of the opening card's body). Sentences copied from the finalized post are 修修's and are not reviewed. It writes `editorial/rNNN/review_brand_evidence.json` and checks fidelity only: every visible claim matches the transcript, each claim and quote is attributed to the person who actually said it, quotes are contiguous source spans, the rewrite keeps the original meaning, and no causality is invented. It does not review brand safety (修修 2026-10-07: the full interview is published as-is, so a brand review adds nothing).

   Do not add reviewers who play a reader or an editor. On `20261218 傑克飛`, patching sentences one finding at a time made every card stranger; 修修 judges the copy at the Review Gate. Revisions made before that carry two or three reviews and stay valid.

   Verify every finding against the transcript, then decide all of them in one pass in `editorial/rNNN/decisions.json` (`accepted` with the fix, `rejected` with the reason, `blockers`). High and medium findings each need a decision; low ones are recorded and left alone.

   Edit only the affected sentences in the draft and materialise again. It names the cards whose copy changed since the Evidence reviewer last saw them and writes `recheck_N.input.json` with those cards plus the surrounding transcript. Send **only that file** to one Evidence subagent, which writes `recheck_N.json`; repeat only while a high or medium finding is open. Swapping a cutout or the emphasis is not a copy change.

   Then run `python scripts/ig_cards_tools.py panel <episode-dir> --revision rNNN`. The program, not the agent, assembles `panel_result.v1.json` (`agents/brook/podcast_carousel_review.py`) and lists everything still missing. The set renders when no high or medium evidence finding is open.
5. Run the deterministic finaliser; it renders reviewed artifacts but does not draft copy or invoke reviewers:

   ```powershell
   python scripts/run_podcast_carousel.py <episode-dir> `
     --copy-spec <copy_spec.v1.json> `
     --panel-result <panel_result.v1.json> `
     --template-dir <design-system-template-dir>
   ```

6. Verify every PNG is exactly 1080×1350 (4:5 portrait, the tallest ratio Instagram's publishing API accepts). Inspect every page at full size; do not approve from a montage alone. When composing, rendering, correcting, or visually reviewing pages, read [`references/pilot-feedback.md`](references/pilot-feedback.md) and apply its page checklist.
7. Open `/bridge/ig-cards/<episode-folder>` in the authenticated Thousand Sunny app. Treat the Review Gate as the only human approval surface.

## Copy contract

The rules below govern structure, evidence, and prohibitions. How the text is written — when
drafting and when correcting — is in [`references/writing.md`](references/writing.md).

- Use social editorial voice for cover, Hook, points, and CTA. Do not turn editorial synthesis into unattributed guest speech. Never introduce a person the transcript does not name — no `他`, no `有人`, no composite reader-character.
- Use one emphasis substring per page. Point emphasis must be an exact substring of the headline; keep point body plain. Emphasis must be affirmative: the schema rejects a phrase opening with a negation, because the single orange highlight is not where you tell the reader they are wrong.
- Use quote A on odd episodes and quote B on even episodes. Variant B pairs a host question with the directly connected guest answer. Fall back to A only with a recorded evidence reason.
- Lightly shorten questions and quotes only when meaning is unchanged. Never stitch non-contiguous guest answers into one quote.
- Make every point a comprehensible answer to the Hook. Distinguish similar-looking claims with different subjects—for example, `內容交給流量` and `收入交給流量` are not interchangeable.
- The CTA headline is the episode title 修修 set (`final/title-full.txt`), verbatim. Choose only the emphasis; if the file is missing, stop instead of writing a substitute.
- Keep CTA platform icons fixed to Apple Podcasts, Spotify, and YouTube. Do not add an engagement or comment line.
- Use the frozen typography hierarchy for cover, Hook, point headline, and body. Let the renderer fit each text region independently, but never collapse body copy far below its role or make the cover title smaller than a content-page title. Never clip, ellipsize, or rewrite copy during render; mark below-floor text `needs_review`.

## Review Gate semantics

- Each page has one feedback field. Non-empty text means that page requires a modification; blank means no modification for that page.
- Submitting any non-empty feedback creates one revision-bound correction job containing only the non-empty page items. It does not approve the carousel.
- Approve is valid only when every page feedback field is blank. Approve creates no correction job, modifies nothing, and publishes nothing.
- The correction job is agent-neutral. The current end-to-end agent (`codex` or `claude_code`) claims it; the Evidence reviewer remains an independent subagent inside that run.
- A claim owns a time-bounded lease. Another Codex or Claude Code executor must not take a job while its lease is valid; it may reclaim only after expiry. Every accepted progress update renews the current lease.
- If no compatible executor is online, leave the job `queued`. Never invent a claim, progress, or completion state.
- Creating or polling a job does not dispatch or wake Codex/Claude Code. Show the job ID and explicitly hand it back to the Codex/Claude Code task currently executing that episode; that executor must run the claim CLI itself.
- The card editor may patch only the existing display-copy allowlist for that role. It must never change `page_id`, `role`, transcript evidence, cutout identity, page order, or page count.
- The canvas is 1080x1350 since 修修's decision on 2026-12-24 (ADR-064). The shared Design System template is still 1080x1080; `podcast_carousel_render.py` adds the 4:5 size and composition (`_CANVAS_STYLE`), so change the layout there, not in the template. Revisions rendered before that date stay square.
- Keep the legacy cover cutout controls. In addition, allow only the closed text-region registry: `cover.headline`, `hook.question|bridge`, `point.headline|body`, `quote.text` plus variant-B `quote.host_question`, and `cta.episode_topic`. Each override is page-bound and stores `x_px`, `y_px`, `width_px`, `font_start_px`, and optional `lines`; it never stores arbitrary height, rotation, colour, font family, or a new DOM selector.
- Snap x/y/width to the 4px grid and font size to 2px. Enforce the server-owned safe rectangle for that region. Height remains content-driven. A user `font_start_px` is final: do not auto-shrink it; block Apply when canonical diagnostics report overflow or a protected-region collision.
- Manual breaks live only in layout `lines`. Joining the lines must exactly reproduce Display Copy; reject CR, blank lines, and a break that splits the emphasis substring. Explicit lines override the cover/CTA automatic break heuristics.
- Treat the iframe as a live view of the real render DOM, never as a draggable flattened PNG. The receipt-bound render input owns page structure, `applyEditorPatch(layout)`, and canonical refit. The preview bridge may use only its closed, role-aware Display Copy adapter plus interaction wiring; it must never construct alternate page structure or maintain a second layout renderer.
- A trusted editor preview requires both the manifest's matching `render_input` receipt and the canonical `window.applyEditorPatch`/refit contract inside that immutable HTML. A receipt from a pre-contract renderer is not enough. Legacy manifests remain reviewable, but their editor stays disabled until the current renderer creates a new revision; never edit an immutable legacy manifest in place.
- Run the preview in an opaque-origin `sandbox="allow-scripts"` iframe. Parent/editor state crosses only the scoped `postMessage` bridge; do not add `allow-same-origin` or direct DOM access. The bridge must not access storage or APIs.
- Validate emphasis as an exact substring of the role's primary display field before Apply. Do not silently normalise across a manual newline. After every copy or layout change and `document.fonts.ready`, rerun the renderer-exposed canonical refit function and surface fit/collision diagnostics; a visual text swap without refit is not an accurate preview.
- Provide equivalent number inputs and keyboard movement (Arrow = 4px, Shift+Arrow = 16px), visible focus, 44px resize handles, and an Esc path that returns focus to the invoking card. Reset affects only the current page and requires confirmation; draft storage is manifest-scoped and versioned.
- Applying editor changes creates a revision-bound job with `copy_edits`, legacy cover `layout_overrides`, and/or `text_layout_overrides`. It does not mutate the current Copy Spec or PNG. Carry the structured values into the next Copy Spec and deterministic render.
- Treat all registry Display Copy as single-line data. Reject CR/LF even when no text-layout override exists; manual breaks live only in `text_layout_overrides[].values.lines`.
- Completion must verify the template snapshot tree, reconstruct the trusted render input from the exact result spec/template/cutouts, and deterministically rerender every affected feedback/edit page. Require exact PNG SHA equality; a changed receipt or self-reported content hash alone is not completion evidence.

## Correction-job CLI contract

The state tool is `scripts/podcast_carousel_correction_job.py`. If it is absent in a checkout, keep jobs queued and report the missing integration; do not edit job JSON by hand. Its public contract is:

```powershell
# Atomically claim one queued job; read claim.claim_token from stdout JSON.
python scripts/podcast_carousel_correction_job.py claim `
  <path-to-correction-job.json> `
  --executor <codex|claude_code> --executor-id <current-agent-id>

# Append monotonic, one-based progress owned by that claim.
python scripts/podcast_carousel_correction_job.py progress `
  <path-to-correction-job.json> --claim-token <token> `
  --step <step-name> --percent <0-100> --message <short-message>

# Complete only with a current result manifest, the Evidence reviewer's receipt,
# and the matching converged panel artifact.
python scripts/podcast_carousel_correction_job.py complete `
  <path-to-correction-job.json> --claim-token <token> `
  --result-manifest <review_manifest.v1.json> `
  --panel-result <panel_result.v1.json> `
  --reviewer-receipt brand_evidence=<subagent-id>=<review.json>
```

Claim only jobs whose source revision is still current and whose manifest, Copy Spec, requested page artifacts, and every PNG still match their receipts. Respect the active lease; reclaim only an expired claim. Report progress often enough to renew the lease while performing evidence review, copy correction, the evidence recheck, render, and page-by-page visual QA. Any rewritten prose in a correction must follow [`references/writing.md`](references/writing.md) as well as the Copy contract. Progress step names are informational and never count as review evidence. Persist each independent subagent's `PanelReview` JSON with a distinct reviewer identity, then build one `PanelResult` containing those exact reviews (`ig_cards_tools.py panel`). Completion derives the newer revision from the current result manifest and verifies its Copy Spec and every PNG receipt, the reviewer receipts, and `assert_panel_renderable` against the matching converged panel. Structured copy/layout jobs additionally require an exact source-to-result diff: every requested value must be present and evidence, cutouts, identity, page order, and all unrequested fields must remain unchanged. Every affected page must have canonical `fit` diagnostics and new content-hash/PNG receipts, and structured work must use a new receipt-bound render input; reusing the source render or image fails completion. Feedback-only jobs rely on the converged panel because free-form intent cannot be mechanically diffed.

## Stage 6 Publish contract

1. Require the current `revision + manifest_sha256` to have a latest approved `CarouselFeedbackRevision`. Check active correction jobs before treating Approve as idempotent; a historical approval never overrides a newer draft or active correction. If approval is absent or the manifest drifted, stop; never carry approval forward to another revision.
2. Open `/bridge/ig-cards/<episode-folder>/publish` from the Approve response's same-origin `publish_url`.
3. Review the asset set again, enter the already reviewed caption, and select at least one platform. Read the per-platform character and shared-caption warnings before handoff. If Instagram is selected, block captions over 2,200 characters at both client and server boundaries; do not rewrite them in the executor. Treat caption + platform set as release input, not as Stage 5 copy generation.
4. Read the displayed strategy honestly:
   - Instagram / Facebook Page use `meta_api` only when the manifest is `api_compatible` and credentials plus media transport are explicitly configured. A `manual_only` manifest always uses `agent_browser`.
   - YouTube Community always uses `agent_browser_manual` and accepts at most 10 images. Its feed crops cards to a square until the reader opens them. Disable and reject it for larger carousels. YouTube Data API has no Community-post insert endpoint; never claim otherwise.
5. Submit once to create an episode-local, revision-bound publish job. Identical revision, manifest, caption, and platform-set submissions return the latest non-failed matching job. If that job failed, resubmit the same input to create a queued retry linked by `retry_of_job_id`. Reject a different request that overlaps any queued / claimed / in-progress platform. After a successful publish, require the explicit republish checkbox before creating a different request for an already-published platform.
6. Treat the Web page as a handoff surface, not an agent dispatcher. It does not call Anthropic API or wake a desktop agent. For a queued job, use the displayed job ID and local Codex or Claude Code claim command in the already-running agent workflow.
7. Claim only when the current Codex or Claude Code executor actually has every capability required by unfinished targets. Claim revalidates approval, `current.json`, request fingerprint, and every receipt in the immutable per-job release bundle. External publishing must use only bundle asset paths, never mutable episode revision paths.
8. Before each external platform action, run `start-target` and retain both its stable `idempotency_key` and new `attempt_id`. Immediately checkpoint with those exact bindings plus receipt/permalink or error. After an expired lease, reconcile an in-progress target with the same binding; do not restart or job-fail an uncertain target. Skip every target already marked `published`, even if a later retry proposes another strategy.
9. Perform platform actions outside the state CLI. Do not store secrets in the job. Call `complete` only after every selected platform has a checkpoint. Any failed target makes the job retryable `failed`, while published checkpoints remain carried through the whole retry lineage. Jobs without an immutable bundle are non-executable; use `retire-legacy` only after the lease expires, then create a safe replacement.

The state tool is `scripts/podcast_carousel_publish_job.py`. It never publishes by itself:

```powershell
# Discover episode-local Stage 6 work.
python scripts/podcast_carousel_publish_job.py list <episode-dir>/ig-carousel

# Claim with real executor capabilities; read claim.claim_token from stdout.
python scripts/podcast_carousel_publish_job.py claim <publish-job.json> `
  --executor <codex|claude_code> --executor-id <current-agent-id> `
  --capability <browser_session|meta_api>

# Append monotonic progress; each accepted update renews the lease.
python scripts/podcast_carousel_publish_job.py progress <publish-job.json> `
  --claim-token <token> --step <name> --percent <0-100> --message <message>

# Fence one platform attempt, then checkpoint it immediately after the side effect.
python scripts/podcast_carousel_publish_job.py start-target <publish-job.json> `
  --claim-token <token> --platform <platform>
python scripts/podcast_carousel_publish_job.py checkpoint <publish-job.json> `
  --claim-token <token> --result-json <single-platform-result.json>

# Save one per-platform receipt/permalink or error after execution.
python scripts/podcast_carousel_publish_job.py complete <publish-job.json> `
  --claim-token <token> --results-json <results.json>
```

Never call `complete` before every selected platform has a result. Use `fail` for a job-level executor failure. Respect the lease and fencing token exactly as with correction jobs.

For `meta_api` targets, `scripts/publish_dispatch.py` already performs the whole
platform action and every state transition above — claim, `start-target`, R2
staging, the Graph API call, `checkpoint`, R2 cleanup, `complete`. Do not
re-implement those Graph calls. Dry-run is the default; `--execute` is the only
thing that writes externally, and it runs every unfinished platform in one pass
without pausing between them.

```powershell
# Dry-run first: prints the job id and which platforms are still unfinished.
python scripts/publish_dispatch.py --carousel-job <publish-job.json>

# Real publish. Reads Meta + R2 settings from the repo-root .env.
python scripts/publish_dispatch.py --carousel-job <publish-job.json> --execute
```

Both commands load that dotenv themselves, including from a worktree. If Meta
settings still come back missing, run `--preflight` — it names the absent
variables without printing any secret.

## Artifact contract

Write to `<episode>/ig-carousel/`, next to `packaging/`:

- `editorial/rNNN/copy_spec.v1.json`, `reviewed_spec.v1.json` (what the reviewer saw), `review_brand_evidence.json`, `decisions.json`, `recheck_N.input.json` / `recheck_N.json`, and `panel_result.v1.json`
- `revisions/rNNN/pages/NN.png`, render state, Copy Spec, and review manifest
- content-addressed `templates/<sha256>/` snapshot
- `current.json`, `review_feedback.v1.json`, correction jobs, publish jobs, and `run_summary.json`

Keep template authoring in the Design System. A revision consumes an immutable template snapshot.
