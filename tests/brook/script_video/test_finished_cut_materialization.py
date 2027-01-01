from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

import agents.brook.script_video.finished_cut_production._materialization as materialization_module
from agents.brook.script_video.finished_cut_production._assets import (
    AssetContractError,
    AssetKind,
    AssetRecord,
    CompactAssetReceipt,
    ResolvedAsset,
    WorkerSelectionCatalog,
)
from agents.brook.script_video.finished_cut_production._commands import (
    ApprovedCutCommand,
    TargetedRevisionCommand,
)
from agents.brook.script_video.finished_cut_production._context import (
    CanonicalSection,
    CueAnchor,
    CutSourceRange,
    EditorialCutContext,
)
from agents.brook.script_video.finished_cut_production._materialization import (
    CanonicalTimelineInspection,
    MaterializationCoordinator,
    MaterializationError,
    MaterializationPreparation,
)
from agents.brook.script_video.finished_cut_production._persistence import (
    AtomicResolveTransactionStore,
)
from agents.brook.script_video.finished_cut_production._plan_record import (
    PlanRecordError,
    PlanRecordStore,
    PlanTimeline,
    read_plan_record_at,
    write_plan_record,
)
from agents.brook.script_video.finished_cut_production._records import (
    EventRecord,
    MaterializationPlan,
    _mint_accepted_stage,
    _mint_materialization_plan,
    _mint_projected_component,
    _ProductionRun,
)
from agents.brook.script_video.finished_cut_production._resolve import (
    PreviewRender,
    ResolveTransactionError,
    ResolveTransactionManager,
    TimelineIdentity,
    TimelineSnapshot,
    TimelineWorkspace,
)
from agents.brook.script_video.finished_cut_production._resolve_davinci import (
    ResolveTimelineItem,
    ResolveTimelineState,
    ResolveTimelineTrack,
)
from agents.brook.script_video.finished_cut_production._store import (
    _FilesystemProductionStore,
)

_LIN_EDITORIAL_MASTER_CONTENT_HASH = (
    "8e7c13c2c55bc0df0c05241cfd91a9bf5c6b484b58058dae42d2bfaa7576805b"
)
_LIN_EDITORIAL_MASTER_MEDIA_SHA256 = (
    "39b8db8b82eb114447b9ea4e877899bc505ff1a64788fd62e78b90ee8902ec80"
)


class _MissingRunStore:
    def load_run(self, command_id: str) -> None:
        assert command_id == "approved-cut:" + "a" * 32
        return None


class _RunStore:
    def __init__(self, run: object) -> None:
        self.run = run

    def load_run(self, command_id: str) -> object:
        return self.run


class _UnexpectedDependency:
    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"preflight dependency must not be touched: {name}")


class _CanonicalAuthority:
    def __init__(self, inspections: tuple[CanonicalTimelineInspection, ...]) -> None:
        self.inspections = inspections
        self.calls: list[tuple[str, str, str]] = []

    def inspect(
        self,
        *,
        episode_id: str,
        cut_id: str,
        editorial_master_content_hash: str,
    ) -> tuple[CanonicalTimelineInspection, ...]:
        self.calls.append((episode_id, cut_id, editorial_master_content_hash))
        return self.inspections


class _AssetResolver:
    def __init__(self, assets: dict[str, ResolvedAsset | Exception]) -> None:
        self.assets = assets
        self.calls: list[str] = []

    def resolve_active_asset(self, reference: str) -> ResolvedAsset:
        self.calls.append(reference)
        value = self.assets.get(reference, AssetContractError("missing"))
        if isinstance(value, Exception):
            raise value
        return value


class _FailingTransactions:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def find_prepared(self, plan: object) -> object | None:
        """沒有任何交易可以續跑——這個 fake 就是要讓 `prepare` 走全新那條路。"""
        return None

    def prepare(self, plan: object, **arguments: object) -> object:
        self.calls.append({"plan": plan, **arguments})
        raise ResolveTransactionError("injected stop after subtitle staging")


class _TimelineAdapter:
    def __init__(self, root: Path, *, baseline: TimelineSnapshot) -> None:
        self.root = root
        self.baseline = baseline
        self.preflights = 0
        self.duplicates = 0
        self.applies = 0
        self.renders = 0
        self.rollbacks = 0

    def preflight_plan(self, plan: MaterializationPlan) -> None:
        self.preflights += 1

    def snapshot(self, timeline: TimelineIdentity) -> TimelineSnapshot:
        return self.baseline

    def duplicate(
        self,
        canonical: TimelineIdentity,
        *,
        transaction_id: str,
    ) -> TimelineWorkspace:
        self.duplicates += 1
        return TimelineWorkspace(
            canonical,
            TimelineIdentity(canonical.name, f"work-{transaction_id}"),
            TimelineIdentity(f"backup-{canonical.name}", canonical.uid),
        )

    def apply_plan(self, work: TimelineIdentity, plan: MaterializationPlan) -> None:
        self.applies += 1

    def render_preview(self, work: TimelineIdentity, output: Path) -> PreviewRender:
        self.renders += 1
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"preview")
        return PreviewRender(output, 480.0, "h264", "aac")

    def rollback(self, workspace: TimelineWorkspace) -> None:
        self.rollbacks += 1

    def archive_superseded(self, workspace: TimelineWorkspace) -> None:
        return None


class _BadPreviewAdapter(_TimelineAdapter):
    def __init__(
        self,
        root: Path,
        *,
        baseline: TimelineSnapshot,
        failure: str,
    ) -> None:
        super().__init__(root, baseline=baseline)
        self.failure = failure

    def render_preview(self, work: TimelineIdentity, output: Path) -> PreviewRender:
        self.renders += 1
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"bad preview")
        if self.failure == "offline":
            raise ResolveTransactionError("preview contains offline frames")
        if self.failure == "codec":
            return PreviewRender(output, 480.0, "prores", "aac")
        return PreviewRender(output, 479.0, "h264", "aac")


class _FailingReleaseLifecycle:
    def stage(self, *args: object, **kwargs: object) -> object:
        raise PlanRecordError("injected crash before Candidate persistence")


def _context(**changes: object) -> EditorialCutContext:
    values: dict[str, object] = {
        "episode_id": "episode-1",
        "cut_id": "punch-L04",
        "format": "long",
        "editorial_master_id": "b" * 64,
        "tight_cut_id": "tight-L04",
        "duration_sec": 480.0,
        "source_ranges": (CutSourceRange(100.0, 580.0),),
        "cues": (CueAnchor("cue-1", "第一段", 0.0, 2.0, "section-1"),),
        "sections": (CanonicalSection("section-1", "第一章", 0.0),),
    }
    values.update(changes)
    return EditorialCutContext(**values)  # type: ignore[arg-type]


def _plan(**changes: object) -> MaterializationPlan:
    values: dict[str, object] = {
        "plan_id": "plan-1",
        "run_id": "run-1",
        "command_id": "approved-cut:" + "a" * 32,
        "episode_id": "episode-1",
        "cut_id": "punch-L04",
        "format": "long",
        "director_acceptance_id": "accepted-director",
        "dp_acceptance_id": "accepted-dp",
        "visual_acceptance_id": "accepted-visual",
        "events": (),
        "components": (),
    }
    values.update(changes)
    return _mint_materialization_plan(**values)  # type: ignore[arg-type]


def _component_plan(
    asset_ref: str | None, *, implementation_kind: str = "hero_title"
) -> MaterializationPlan:
    stock = implementation_kind == "stock_video"
    component = _mint_projected_component(
        component_id="component-1",
        event_id="event-1",
        semantic_kind="b_roll" if stock else "hero_title",
        implementation_kind=implementation_kind,
        lane="b_roll" if stock else "hero_title",
        display="下一個黃金年代",
        t0=4.0,
        t1=8.0,
        asset_ref=asset_ref,
    )
    return _plan(components=(component,))


def _resolved_asset(
    path: Path,
    *,
    kind: AssetKind = AssetKind.TITLE_RENDER,
    width: int = 1920,
    height: int = 1080,
) -> ResolvedAsset:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if kind is AssetKind.STOCK:
        receipt = CompactAssetReceipt(
            origin="neutral_acquisition",
            media_sha256=digest,
            media_bytes=path.stat().st_size,
            source_class="licensed_stock",
            provider="pexels",
            provider_item_id="123",
            source_url="https://www.pexels.com/video/123/",
            license="Pexels license: https://www.pexels.com/license/",
            acquired_at="2026-08-28T00:00:00Z",
            forensic_receipt_ref="forensic-sha256:" + "f" * 64,
        )
        recipe_identity = None
        duration_sec = 10.0
    else:
        receipt = CompactAssetReceipt(
            origin="current_generated",
            media_sha256=digest,
            media_bytes=path.stat().st_size,
        )
        recipe_identity = "recipe-1"
        duration_sec = None
    return ResolvedAsset(
        AssetRecord(
            digest=digest,
            extension=path.suffix,
            kind=kind,
            visual_summary="neutral stock" if kind is AssetKind.STOCK else None,
            width=width,
            height=height,
            duration_sec=duration_sec,
            recipe_identity=recipe_identity,
            compact_receipt=receipt,
        ),
        path,
    )


def _stored(
    *,
    plan: MaterializationPlan | None = None,
    context: EditorialCutContext | None = None,
    command: ApprovedCutCommand | TargetedRevisionCommand | None = None,
    run_id: str = "run-1",
    base_plan_id: str | None = None,
) -> object:
    command = command or ApprovedCutCommand(
        command_id="approved-cut:" + "a" * 32,
        episode_id="episode-1",
        cut_id="punch-L04",
        format="long",
        editorial_master_id="b" * 64,
        winner_id="winner-L04",
        tight_cut_id="tight-L04",
    )
    return SimpleNamespace(
        command=command,
        # 真的 `_StoredRun` 有這一格，revision run 靠它指回被修訂的那份 plan record。
        base_plan_id=base_plan_id,
        view=SimpleNamespace(
            run_id=run_id,
            command_id=command.command_id,
            status="review_ready",
            materialization_plan=plan or _plan(),
            editorial_context=context or _context(),
            # 真的 run view 一定有這兩格（`_ProductionRun`），假的以前沒有——
            # `_round_diff` 用 `getattr(..., ())` 兜底，所以這一整組測試從來沒有
            # 真的走過輪次比對那段。假件要跟真件同形，破綻才會在這裡而不是線上。
            accepted_stages=(),
            accepted_stage_history=(),
        ),
    )


def _canonical() -> CanonicalTimelineInspection:
    start = 86_400
    end = start + 480 * 30
    master = "b" * 64
    video = ResolveTimelineItem(
        item_id="video-1",
        track_type="video",
        track_index=1,
        start_frame=start,
        end_frame=end,
        source_in_frame=100 * 30,
        source_out_frame=580 * 30,
        properties=(),
        media_digest=master,
    )
    audio = replace(video, item_id="audio-1", track_type="audio")
    subtitle = ResolveTimelineItem(
        item_id="subtitle-1",
        track_type="subtitle",
        track_index=1,
        start_frame=start,
        end_frame=start + 2 * 30,
        source_in_frame=0,
        source_out_frame=2 * 30,
        properties=(("Text", "第一段"),),
        media_digest="c" * 64,
    )
    items = (video, audio, subtitle)
    tracks = (
        ResolveTimelineTrack("video", 1, "V1", True, True, ("video-1",)),
        ResolveTimelineTrack("audio", 1, "A1", True, True, ("audio-1",)),
        ResolveTimelineTrack("audio", 2, "A2", True, True, ()),
        ResolveTimelineTrack("subtitle", 1, "S1", True, True, ("subtitle-1",)),
    )
    return CanonicalTimelineInspection(
        episode_id="episode-1",
        cut_id="punch-L04",
        canonical=TimelineIdentity("Long 3", "timeline-L04"),
        editorial_master_content_hash="b" * 64,
        editorial_master_media_sha256="b" * 64,
        timeline_frame_rate=30.0,
        editorial_master_frame_rate=30.0,
        editorial_master_duration_sec=3_600.0,
        state=ResolveTimelineState(start, end, items, tracks),
        baseline=TimelineSnapshot("protected", "full"),
    )


def _split_identity_canonical() -> CanonicalTimelineInspection:
    inspection = _canonical()
    inspection = _replace_item(
        inspection,
        "video-1",
        media_digest=_LIN_EDITORIAL_MASTER_MEDIA_SHA256,
    )
    inspection = _replace_item(
        inspection,
        "audio-1",
        media_digest=_LIN_EDITORIAL_MASTER_MEDIA_SHA256,
    )
    return replace(
        inspection,
        editorial_master_content_hash=_LIN_EDITORIAL_MASTER_CONTENT_HASH,
        editorial_master_media_sha256=_LIN_EDITORIAL_MASTER_MEDIA_SHA256,
    )


def _replace_item(
    inspection: CanonicalTimelineInspection,
    item_id: str,
    **changes: object,
) -> CanonicalTimelineInspection:
    state = inspection.state
    items = tuple(
        replace(item, **changes) if item.item_id == item_id else item for item in state.items
    )
    return replace(inspection, state=replace(state, items=items))


def test_missing_production_run_fails_before_any_materialization_side_effect(
    tmp_path: Path,
) -> None:
    coordinator = MaterializationCoordinator(
        run_store=_MissingRunStore(),
        canonical_authority=_UnexpectedDependency(),
        assets=_UnexpectedDependency(),
        transactions=_UnexpectedDependency(),
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )

    with pytest.raises(MaterializationError, match="ProductionRun is missing") as raised:
        coordinator.prepare("approved-cut:" + "a" * 32)

    assert raised.value.reason_code == "production_run_missing"
    assert list(tmp_path.rglob("*")) == []


@pytest.mark.parametrize(
    ("status", "plan", "reason_code"),
    [
        ("needs_review", object(), "production_run_not_review_ready"),
        ("review_ready", None, "materialization_plan_missing"),
    ],
)
def test_run_requires_review_ready_exact_plan_before_preflight(
    tmp_path: Path,
    status: str,
    plan: object | None,
    reason_code: str,
) -> None:
    command_id = "approved-cut:" + "a" * 32
    stored = SimpleNamespace(
        command=SimpleNamespace(command_id=command_id),
        view=SimpleNamespace(
            command_id=command_id,
            status=status,
            materialization_plan=plan,
        ),
    )
    coordinator = MaterializationCoordinator(
        run_store=_RunStore(stored),
        canonical_authority=_UnexpectedDependency(),
        assets=_UnexpectedDependency(),
        transactions=_UnexpectedDependency(),
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )

    with pytest.raises(MaterializationError) as raised:
        coordinator.prepare(command_id)

    assert raised.value.reason_code == reason_code
    assert list(tmp_path.rglob("*")) == []


@pytest.mark.parametrize(
    "stored",
    [
        _stored(plan=_plan(command_id="approved-cut:" + "c" * 32)),
        _stored(plan=_plan(run_id="run-other")),
        _stored(plan=_plan(episode_id="episode-other")),
        _stored(plan=_plan(cut_id="value-L01")),
        _stored(context=_context(episode_id="episode-other")),
        _stored(context=_context(cut_id="value-L01")),
        _stored(context=_context(editorial_master_id="c" * 64)),
        _stored(context=_context(tight_cut_id="tight-other")),
    ],
)
def test_plan_context_and_command_must_be_one_exact_authority_chain(
    tmp_path: Path,
    stored: object,
) -> None:
    command_id = "approved-cut:" + "a" * 32
    coordinator = MaterializationCoordinator(
        run_store=_RunStore(stored),
        canonical_authority=_UnexpectedDependency(),
        assets=_UnexpectedDependency(),
        transactions=_UnexpectedDependency(),
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )

    with pytest.raises(MaterializationError) as raised:
        coordinator.prepare(command_id)

    assert raised.value.reason_code == "authority_chain_mismatch"
    assert list(tmp_path.rglob("*")) == []


@pytest.mark.parametrize(
    ("inspections", "reason_code"),
    [
        ((), "resolve_binding_mismatch"),
        (
            (_canonical(), replace(_canonical(), canonical=TimelineIdentity("Other", "uid-2"))),
            "resolve_binding_mismatch",
        ),
    ],
)
def test_exact_uid_binding_rejects_unknown_or_ambiguous_canonical_before_assets(
    tmp_path: Path,
    inspections: tuple[CanonicalTimelineInspection, ...],
    reason_code: str,
) -> None:
    authority = _CanonicalAuthority(inspections)
    coordinator = MaterializationCoordinator(
        run_store=_RunStore(_stored()),
        canonical_authority=authority,
        assets=_UnexpectedDependency(),
        transactions=_UnexpectedDependency(),
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )

    with pytest.raises(MaterializationError) as raised:
        coordinator.prepare("approved-cut:" + "a" * 32)

    assert raised.value.reason_code == reason_code
    assert authority.calls == [("episode-1", "punch-L04", "b" * 64)]
    assert list(tmp_path.rglob("*")) == []


def test_receipt_content_identity_and_master_media_digest_are_distinct_authorities(
    tmp_path: Path,
) -> None:
    context = _context(editorial_master_id=_LIN_EDITORIAL_MASTER_CONTENT_HASH)
    command = ApprovedCutCommand(
        command_id="approved-cut:" + "a" * 32,
        episode_id="episode-1",
        cut_id="punch-L04",
        format="long",
        editorial_master_id=_LIN_EDITORIAL_MASTER_CONTENT_HASH,
        winner_id="winner-L04",
        tight_cut_id="tight-L04",
    )
    inspection = _split_identity_canonical()
    coordinator = MaterializationCoordinator(
        run_store=_RunStore(_stored(context=context, command=command)),
        canonical_authority=_CanonicalAuthority((inspection,)),
        assets=_UnexpectedDependency(),
        transactions=_FailingTransactions(),
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )

    with pytest.raises(MaterializationError) as raised:
        coordinator.prepare("approved-cut:" + "a" * 32)

    assert raised.value.reason_code == "resolve_prepare_failed"


@pytest.mark.parametrize(
    ("inspection", "reason_code"),
    [
        (
            replace(
                _split_identity_canonical(),
                editorial_master_content_hash=_LIN_EDITORIAL_MASTER_MEDIA_SHA256,
            ),
            "editorial_master_mismatch",
        ),
        (
            replace(
                _split_identity_canonical(),
                editorial_master_media_sha256=_LIN_EDITORIAL_MASTER_CONTENT_HASH,
            ),
            "editorial_master_mismatch",
        ),
        (
            _replace_item(
                _split_identity_canonical(),
                "video-1",
                media_digest=_LIN_EDITORIAL_MASTER_CONTENT_HASH,
            ),
            "editorial_master_mismatch",
        ),
    ],
)
def test_content_hash_and_media_sha_cannot_be_swapped_or_forged(
    tmp_path: Path,
    inspection: CanonicalTimelineInspection,
    reason_code: str,
) -> None:
    context = _context(editorial_master_id=_LIN_EDITORIAL_MASTER_CONTENT_HASH)
    command = ApprovedCutCommand(
        command_id="approved-cut:" + "a" * 32,
        episode_id="episode-1",
        cut_id="punch-L04",
        format="long",
        editorial_master_id=_LIN_EDITORIAL_MASTER_CONTENT_HASH,
        winner_id="winner-L04",
        tight_cut_id="tight-L04",
    )
    coordinator = MaterializationCoordinator(
        run_store=_RunStore(_stored(context=context, command=command)),
        canonical_authority=_CanonicalAuthority((inspection,)),
        assets=_UnexpectedDependency(),
        transactions=_UnexpectedDependency(),
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )

    with pytest.raises(MaterializationError) as raised:
        coordinator.prepare("approved-cut:" + "a" * 32)

    assert raised.value.reason_code == reason_code


def test_source_ranges_must_fit_inside_the_verified_master_duration(tmp_path: Path) -> None:
    inspection = replace(_canonical(), editorial_master_duration_sec=579.0)
    coordinator = MaterializationCoordinator(
        run_store=_RunStore(_stored()),
        canonical_authority=_CanonicalAuthority((inspection,)),
        assets=_UnexpectedDependency(),
        transactions=_UnexpectedDependency(),
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )

    with pytest.raises(MaterializationError) as raised:
        coordinator.prepare("approved-cut:" + "a" * 32)

    assert raised.value.reason_code == "source_range_outside_editorial_master"


@pytest.mark.parametrize(
    ("inspection", "reason_code"),
    [
        (replace(_canonical(), episode_id="episode-other"), "resolve_binding_mismatch"),
        (replace(_canonical(), cut_id="value-L01"), "resolve_binding_mismatch"),
        (replace(_canonical(), timeline_frame_rate=29.97), "protected_track_drift"),
        (
            replace(
                _canonical(),
                state=replace(_canonical().state, end_frame=_canonical().state.end_frame + 2),
            ),
            "resolve_binding_mismatch",
        ),
        (
            _replace_item(_canonical(), "video-1", media_digest="d" * 64),
            "editorial_master_mismatch",
        ),
        (
            _replace_item(_canonical(), "audio-1", media_digest="d" * 64),
            "editorial_master_mismatch",
        ),
        # 差一格是 Resolve 回報 source 格的捨入誤差（`_reported_source_matches`），兩格才算漂移。
        (_replace_item(_canonical(), "video-1", source_in_frame=3_002), "protected_track_drift"),
        (_replace_item(_canonical(), "audio-1", end_frame=100_799), "protected_track_drift"),
        (
            replace(
                _canonical(),
                state=replace(
                    _canonical().state,
                    items=tuple(
                        item for item in _canonical().state.items if item.track_type != "audio"
                    ),
                ),
            ),
            "protected_track_drift",
        ),
        # 差三格才算漂移：一格是 Python 與 Resolve 對 .5 邊界各自捨入的必然結果，
        # 由 `_validate_context_contract` 的容忍度吸收（見 _materialization 的註解）。
        (_replace_item(_canonical(), "subtitle-1", end_frame=86_463), "protected_track_drift"),
        (
            _replace_item(_canonical(), "subtitle-1", properties=(("Text", "錯字"),)),
            "protected_track_drift",
        ),
        (
            replace(
                _canonical(),
                state=replace(
                    _canonical().state,
                    tracks=tuple(
                        replace(track, enabled=False) if track.track_type == "subtitle" else track
                        for track in _canonical().state.tracks
                    ),
                ),
            ),
            "protected_track_drift",
        ),
    ],
)
def test_editorial_master_base_drift_fails_before_asset_or_timeline_mutation(
    tmp_path: Path,
    inspection: CanonicalTimelineInspection,
    reason_code: str,
) -> None:
    coordinator = MaterializationCoordinator(
        run_store=_RunStore(_stored()),
        canonical_authority=_CanonicalAuthority((inspection,)),
        assets=_UnexpectedDependency(),
        transactions=_UnexpectedDependency(),
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )

    with pytest.raises(MaterializationError) as raised:
        coordinator.prepare("approved-cut:" + "a" * 32)

    assert raised.value.reason_code == reason_code
    assert list(tmp_path.rglob("*")) == []


@pytest.mark.parametrize(
    "inspection",
    [
        # 字幕早一格／晚一格：Python 的銀行家捨入與 Resolve 讓相鄰字幕首尾相接，
        # 在 .5 邊界上各自合理但差一格（punch-L02 有五處）。這一格必須放行。
        _replace_item(_canonical(), "subtitle-1", end_frame=86_461),
        _replace_item(_canonical(), "subtitle-1", end_frame=86_459),
        _replace_item(_canonical(), "subtitle-1", start_frame=86_401),
        # （影音差一格沒收到 timeline 結束影格的那條容忍度，這裡蓋不到：把 end_frame
        #   往後推一格會先被「時長差超過一格」擋下，那是另一道檢查。它由 punch-L02
        #   的實跑覆蓋——字幕收在 16541、影音收在 16540。）
    ],
)
def test_one_frame_quantisation_gaps_are_not_drift(
    tmp_path: Path,
    inspection: CanonicalTimelineInspection,
) -> None:
    """差一格不算漂移——秒與影格之間的換算本來就沒有唯一答案。"""
    coordinator = MaterializationCoordinator(
        run_store=_RunStore(_stored()),
        canonical_authority=_CanonicalAuthority((inspection,)),
        assets=_AssetResolver({}),
        transactions=_UnexpectedDependency(),
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )

    # 一路走到 Resolve 交易那一步（被 preflight stub 擋下），代表三道量化檢查都放行了。
    # 交易層第一個被碰到的是 `find_prepared`（先問「這個 plan 已經有做完的交易嗎」），
    # 它跟舊的 `prepare` 一樣只會在通過全部 preflight 之後才發生。
    with pytest.raises(AssertionError, match="must not be touched: find_prepared"):
        coordinator.prepare("approved-cut:" + "a" * 32)


def test_every_component_requires_an_exact_active_store_final_asset(tmp_path: Path) -> None:
    missing_ref = "asset-sha256:" + "e" * 64
    resolver = _AssetResolver({})
    coordinator = MaterializationCoordinator(
        run_store=_RunStore(_stored(plan=_component_plan(missing_ref))),
        canonical_authority=_CanonicalAuthority((_canonical(),)),
        assets=resolver,
        transactions=_UnexpectedDependency(),
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )

    with pytest.raises(MaterializationError) as raised:
        coordinator.prepare("approved-cut:" + "a" * 32)

    assert raised.value.reason_code == "final_asset_unavailable"
    assert resolver.calls == [missing_ref]


def test_active_store_reference_and_object_digest_cannot_be_forged(tmp_path: Path) -> None:
    asset = tmp_path / "title.mov"
    asset.write_bytes(b"actual title bytes")
    resolved = _resolved_asset(asset)
    forged_ref = "asset-sha256:" + "e" * 64
    resolver = _AssetResolver({forged_ref: resolved})
    coordinator = MaterializationCoordinator(
        run_store=_RunStore(_stored(plan=_component_plan(forged_ref))),
        canonical_authority=_CanonicalAuthority((_canonical(),)),
        assets=resolver,
        transactions=_UnexpectedDependency(),
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )

    with pytest.raises(MaterializationError) as raised:
        coordinator.prepare("approved-cut:" + "a" * 32)

    assert raised.value.reason_code == "final_asset_identity_mismatch"


def test_assetless_component_and_changed_active_object_fail_closed(tmp_path: Path) -> None:
    assetless = MaterializationCoordinator(
        run_store=_RunStore(_stored(plan=_component_plan(None))),
        canonical_authority=_CanonicalAuthority((_canonical(),)),
        assets=_AssetResolver({}),
        transactions=_UnexpectedDependency(),
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )
    with pytest.raises(MaterializationError) as absent:
        assetless.prepare("approved-cut:" + "a" * 32)
    assert absent.value.reason_code == "final_asset_unavailable"

    asset = tmp_path / "changed.mov"
    asset.write_bytes(b"original")
    resolved = _resolved_asset(asset)
    asset.write_bytes(b"changed")
    changed = MaterializationCoordinator(
        run_store=_RunStore(_stored(plan=_component_plan(resolved.record.reference))),
        canonical_authority=_CanonicalAuthority((_canonical(),)),
        assets=_AssetResolver({resolved.record.reference: resolved}),
        transactions=_UnexpectedDependency(),
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )
    with pytest.raises(MaterializationError) as forged:
        changed.prepare("approved-cut:" + "a" * 32)
    # ADR-069 階段 7：同名的檔案 bytes 被換過有自己的名字。收據那邊的 URL profile
    # 砍掉之後，這一條是唯一還在保護素材來歷的鎖，不該跟「reference 綁錯」共用一個
    # code——出事的時候那兩件事要做的處置完全不同。
    assert forged.value.reason_code == "asset_digest_mismatch"


def test_vertical_stock_is_rejected_before_timeline_mutation(tmp_path: Path) -> None:
    asset = tmp_path / "stock.mp4"
    asset.write_bytes(b"vertical stock")
    resolved = _resolved_asset(asset, kind=AssetKind.STOCK, width=1080, height=1920)
    resolver = _AssetResolver({resolved.record.reference: resolved})
    coordinator = MaterializationCoordinator(
        run_store=_RunStore(
            _stored(
                plan=_component_plan(
                    resolved.record.reference,
                    implementation_kind="stock_video",
                )
            )
        ),
        canonical_authority=_CanonicalAuthority((_canonical(),)),
        assets=resolver,
        transactions=_UnexpectedDependency(),
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )

    with pytest.raises(MaterializationError) as raised:
        coordinator.prepare("approved-cut:" + "a" * 32)

    assert raised.value.reason_code == "stock_not_landscape_16_9"


def test_current_cues_create_deterministic_utf8_srt_before_resolve_prepare(
    tmp_path: Path,
) -> None:
    asset = tmp_path / "title.mov"
    asset.write_bytes(b"title")
    resolved = _resolved_asset(asset)
    transactions = _FailingTransactions()
    coordinator = MaterializationCoordinator(
        run_store=_RunStore(_stored(plan=_component_plan(resolved.record.reference))),
        canonical_authority=_CanonicalAuthority((_canonical(),)),
        assets=_AssetResolver({resolved.record.reference: resolved}),
        transactions=transactions,
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )

    with pytest.raises(MaterializationError) as raised:
        coordinator.prepare("approved-cut:" + "a" * 32)

    assert raised.value.reason_code == "resolve_prepare_failed"
    assert len(transactions.calls) == 1
    subtitle_path = transactions.calls[0]["subtitle_path"]
    assert isinstance(subtitle_path, Path)
    expected = "1\n00:00:00,000 --> 00:00:02,000\n第一段\n".encode()
    assert subtitle_path.read_bytes() == expected
    assert not subtitle_path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert transactions.calls[0]["expected_baseline"] == _canonical().baseline


def test_conflicting_staged_srt_is_not_overwritten_or_sent_to_resolve(tmp_path: Path) -> None:
    asset = tmp_path / "title.mov"
    asset.write_bytes(b"title")
    resolved = _resolved_asset(asset)
    transactions = _FailingTransactions()
    first = MaterializationCoordinator(
        run_store=_RunStore(_stored(plan=_component_plan(resolved.record.reference))),
        canonical_authority=_CanonicalAuthority((_canonical(),)),
        assets=_AssetResolver({resolved.record.reference: resolved}),
        transactions=transactions,
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )
    with pytest.raises(MaterializationError):
        first.prepare("approved-cut:" + "a" * 32)
    subtitle_path = transactions.calls[0]["subtitle_path"]
    assert isinstance(subtitle_path, Path)
    subtitle_path.write_bytes(b"1\n00:00:00,000 --> 00:00:03,000\nwrong\n")
    transactions.calls.clear()

    with pytest.raises(MaterializationError) as raised:
        first.prepare("approved-cut:" + "a" * 32)

    assert raised.value.reason_code == "subtitle_staging_conflict"
    assert transactions.calls == []
    assert subtitle_path.read_bytes().endswith(b"wrong\n")


def test_success_stages_one_preview_ready_candidate_and_reopens_idempotently(
    tmp_path: Path,
) -> None:
    asset = tmp_path / "title.mov"
    asset.write_bytes(b"title")
    resolved = _resolved_asset(asset)
    plan = _component_plan(resolved.record.reference)
    stored = _stored(plan=plan)
    authority = _CanonicalAuthority((_canonical(),))
    assets = _AssetResolver({resolved.record.reference: resolved})
    adapter = _TimelineAdapter(tmp_path, baseline=_canonical().baseline)
    transaction_root = tmp_path / "transactions"

    def open_coordinator() -> MaterializationCoordinator:
        manager = ResolveTransactionManager(
            adapter,
            store=AtomicResolveTransactionStore(transaction_root),
        )
        lifecycle = PlanRecordStore(
            tmp_path,
            transactions=manager,
            preview_probe=lambda path: {
                "duration_sec": 480.0,
                "video_codec": "h264",
                "audio_codec": "aac",
                "decode_ok": True,
                "offline_frame_count": 0,
            },
        )
        return MaterializationCoordinator(
            run_store=_RunStore(stored),
            canonical_authority=authority,
            assets=assets,
            transactions=manager,
            records=lifecycle,
            episode_root=tmp_path,
        )

    first = open_coordinator().prepare("approved-cut:" + "a" * 32)
    journal_path = next((tmp_path / "highlights" / "staging").rglob("materialization.json"))
    journal_bytes = journal_path.read_bytes()
    second = open_coordinator().prepare("approved-cut:" + "a" * 32)

    assert isinstance(first, MaterializationPreparation)
    assert first == second
    assert first.status == "preview_ready"
    assert first.record.transaction_id == first.transaction_id
    assert (adapter.duplicates, adapter.applies, adapter.renders) == (1, 1, 1)
    assert journal_path.read_bytes() == journal_bytes
    assert not (
        tmp_path / "highlights" / "review" / "finished_review_manifest_current.json"
    ).exists()
    # ADR-069：`prepare` 留下的就是那一份 plan record，沒有第二個「上架」動作。
    # 以前這裡斷言 current index 還是空的（封存要等 cutover 才發生）；pointer、
    # manifest、封存鏈退役之後，能斷言的是「紀錄恰好一份，而且就是剛剛那一份」。
    inspection = PlanRecordStore(tmp_path).inspect("episode-1")
    assert inspection.state == "ready"
    assert [cut.plan_id for cut in inspection.cuts] == [first.record.plan_id]
    assert not list((tmp_path / "highlights" / "releases").rglob("*"))


def test_reopen_uses_exact_preview_ready_journal_before_live_canonical_lookup(
    tmp_path: Path,
) -> None:
    asset = tmp_path / "title.mov"
    asset.write_bytes(b"title")
    resolved = _resolved_asset(asset)
    plan = _component_plan(resolved.record.reference)
    stored = _stored(plan=plan)
    adapter = _TimelineAdapter(tmp_path, baseline=_canonical().baseline)
    transaction_root = tmp_path / "transactions"

    first_manager = ResolveTransactionManager(
        adapter,
        store=AtomicResolveTransactionStore(transaction_root),
    )
    first = MaterializationCoordinator(
        run_store=_RunStore(stored),
        canonical_authority=_CanonicalAuthority((_canonical(),)),
        assets=_AssetResolver({resolved.record.reference: resolved}),
        transactions=first_manager,
        records=PlanRecordStore(
            tmp_path,
            transactions=first_manager,
            preview_probe=lambda _: {"duration_sec": 480.0},
        ),
        episode_root=tmp_path,
    ).prepare("approved-cut:" + "a" * 32)

    reopened_manager = ResolveTransactionManager(
        adapter,
        store=AtomicResolveTransactionStore(transaction_root),
    )
    reopened = MaterializationCoordinator(
        run_store=_RunStore(stored),
        canonical_authority=_UnexpectedDependency(),  # type: ignore[arg-type]
        assets=_AssetResolver({resolved.record.reference: resolved}),
        transactions=reopened_manager,
        records=PlanRecordStore(
            tmp_path,
            transactions=reopened_manager,
            preview_probe=lambda _: {"duration_sec": 480.0},
        ),
        episode_root=tmp_path,
    ).prepare("approved-cut:" + "a" * 32)

    assert reopened == first
    assert (adapter.duplicates, adapter.applies, adapter.renders) == (1, 1, 1)


def test_multi_range_editorial_base_reaches_transaction_preparation(tmp_path: Path) -> None:
    context = _context(source_ranges=(CutSourceRange(100.0, 340.0), CutSourceRange(500.0, 740.0)))
    base = _canonical()
    start = base.state.start_frame
    first_end = start + 240 * 30
    master = context.editorial_master_id
    rows: list[ResolveTimelineItem] = []
    for track_type in ("video", "audio"):
        track_prefix = "v" if track_type == "video" else "a"
        rows.extend(
            (
                ResolveTimelineItem(
                    f"{track_prefix}-1",
                    track_type,  # type: ignore[arg-type]
                    1,
                    start,
                    first_end,
                    100 * 30,
                    340 * 30,
                    (),
                    master,
                ),
                ResolveTimelineItem(
                    f"{track_prefix}-2",
                    track_type,  # type: ignore[arg-type]
                    1,
                    first_end,
                    base.state.end_frame,
                    500 * 30,
                    740 * 30,
                    (),
                    master,
                ),
            )
        )
    subtitle = next(item for item in base.state.items if item.track_type == "subtitle")
    state = replace(
        base.state,
        items=(*rows, subtitle),
        tracks=(
            ResolveTimelineTrack("video", 1, "V1", True, True, ("v-1", "v-2")),
            ResolveTimelineTrack("audio", 1, "A1", True, True, ("a-1", "a-2")),
            ResolveTimelineTrack("subtitle", 1, "S1", True, True, ("subtitle-1",)),
        ),
    )
    inspection = replace(base, state=state)
    asset = tmp_path / "title.mov"
    asset.write_bytes(b"title")
    resolved = _resolved_asset(asset)
    transactions = _FailingTransactions()
    coordinator = MaterializationCoordinator(
        run_store=_RunStore(
            _stored(plan=_component_plan(resolved.record.reference), context=context)
        ),
        canonical_authority=_CanonicalAuthority((inspection,)),
        assets=_AssetResolver({resolved.record.reference: resolved}),
        transactions=transactions,
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )

    with pytest.raises(MaterializationError) as raised:
        coordinator.prepare("approved-cut:" + "a" * 32)

    assert raised.value.reason_code == "resolve_prepare_failed"
    assert len(transactions.calls) == 1


def test_baseline_change_after_read_only_inspection_has_zero_timeline_mutations(
    tmp_path: Path,
) -> None:
    asset = tmp_path / "title.mov"
    asset.write_bytes(b"title")
    resolved = _resolved_asset(asset)
    adapter = _TimelineAdapter(
        tmp_path,
        baseline=TimelineSnapshot("changed", "changed"),
    )
    manager = ResolveTransactionManager(adapter)
    lifecycle = PlanRecordStore(
        tmp_path,
        transactions=manager,
        preview_probe=lambda _: {"duration_sec": 480.0},
    )
    coordinator = MaterializationCoordinator(
        run_store=_RunStore(_stored(plan=_component_plan(resolved.record.reference))),
        canonical_authority=_CanonicalAuthority((_canonical(),)),
        assets=_AssetResolver({resolved.record.reference: resolved}),
        transactions=manager,
        records=lifecycle,
        episode_root=tmp_path,
    )

    with pytest.raises(MaterializationError) as raised:
        coordinator.prepare("approved-cut:" + "a" * 32)

    assert raised.value.reason_code == "resolve_prepare_failed"
    assert (adapter.duplicates, adapter.applies, adapter.renders) == (0, 0, 0)


@pytest.mark.parametrize(
    ("failure", "reason_code"),
    [
        ("codec", "resolve_prepare_failed"),
        ("offline", "resolve_prepare_failed"),
        ("duration", "preview_probe_failed"),
    ],
)
def test_preview_codec_duration_and_offline_fail_without_candidate(
    tmp_path: Path,
    failure: str,
    reason_code: str,
) -> None:
    asset = tmp_path / "title.mov"
    asset.write_bytes(b"title")
    resolved = _resolved_asset(asset)
    adapter = _BadPreviewAdapter(
        tmp_path,
        baseline=_canonical().baseline,
        failure=failure,
    )
    manager = ResolveTransactionManager(adapter)
    lifecycle = PlanRecordStore(
        tmp_path,
        transactions=manager,
        preview_probe=lambda _: {"duration_sec": 480.0},
    )
    coordinator = MaterializationCoordinator(
        run_store=_RunStore(_stored(plan=_component_plan(resolved.record.reference))),
        canonical_authority=_CanonicalAuthority((_canonical(),)),
        assets=_AssetResolver({resolved.record.reference: resolved}),
        transactions=manager,
        records=lifecycle,
        episode_root=tmp_path,
    )

    with pytest.raises(MaterializationError) as raised:
        coordinator.prepare("approved-cut:" + "a" * 32)

    assert raised.value.reason_code == reason_code
    assert not list((tmp_path / "highlights" / "staging").rglob("materialization.json"))


def test_restart_after_preview_ready_before_candidate_does_not_render_twice(
    tmp_path: Path,
) -> None:
    asset = tmp_path / "title.mov"
    asset.write_bytes(b"title")
    resolved = _resolved_asset(asset)
    plan = _component_plan(resolved.record.reference)
    stored = _stored(plan=plan)
    adapter = _TimelineAdapter(tmp_path, baseline=_canonical().baseline)
    transaction_root = tmp_path / "transactions"

    first_manager = ResolveTransactionManager(
        adapter,
        store=AtomicResolveTransactionStore(transaction_root),
    )
    first = MaterializationCoordinator(
        run_store=_RunStore(stored),
        canonical_authority=_CanonicalAuthority((_canonical(),)),
        assets=_AssetResolver({resolved.record.reference: resolved}),
        transactions=first_manager,
        records=_FailingReleaseLifecycle(),  # type: ignore[arg-type]
        episode_root=tmp_path,
    )
    with pytest.raises(MaterializationError) as crashed:
        first.prepare("approved-cut:" + "a" * 32)
    assert crashed.value.reason_code == "plan_record_staging_failed"

    second_manager = ResolveTransactionManager(
        adapter,
        store=AtomicResolveTransactionStore(transaction_root),
    )
    recovered = MaterializationCoordinator(
        run_store=_RunStore(stored),
        canonical_authority=_CanonicalAuthority((_canonical(),)),
        assets=_AssetResolver({resolved.record.reference: resolved}),
        transactions=second_manager,
        records=PlanRecordStore(
            tmp_path,
            transactions=second_manager,
            preview_probe=lambda _: {"duration_sec": 480.0},
        ),
        episode_root=tmp_path,
    ).prepare("approved-cut:" + "a" * 32)

    assert recovered.status == "preview_ready"
    assert (adapter.duplicates, adapter.renders) == (1, 1)


def test_restart_after_journal_write_failure_reuses_preview_ready_transaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asset = tmp_path / "title.mov"
    asset.write_bytes(b"title")
    resolved = _resolved_asset(asset)
    stored = _stored(plan=_component_plan(resolved.record.reference))
    adapter = _TimelineAdapter(tmp_path, baseline=_canonical().baseline)
    transaction_root = tmp_path / "transactions"
    original_writer = materialization_module.write_plan_record

    def fail_once(path: Path, payload: dict[str, object]) -> None:
        raise MaterializationError("injected journal failure", reason_code="journal_crash")

    monkeypatch.setattr(materialization_module, "write_plan_record", fail_once)
    manager = ResolveTransactionManager(
        adapter,
        store=AtomicResolveTransactionStore(transaction_root),
    )
    lifecycle = PlanRecordStore(
        tmp_path,
        transactions=manager,
        preview_probe=lambda _: {"duration_sec": 480.0},
    )
    first = MaterializationCoordinator(
        run_store=_RunStore(stored),
        canonical_authority=_CanonicalAuthority((_canonical(),)),
        assets=_AssetResolver({resolved.record.reference: resolved}),
        transactions=manager,
        records=lifecycle,
        episode_root=tmp_path,
    )
    with pytest.raises(MaterializationError, match="injected journal failure"):
        first.prepare("approved-cut:" + "a" * 32)

    monkeypatch.setattr(
        materialization_module,
        "write_plan_record",
        original_writer,
    )
    reopened_manager = ResolveTransactionManager(
        adapter,
        store=AtomicResolveTransactionStore(transaction_root),
    )
    recovered = MaterializationCoordinator(
        run_store=_RunStore(stored),
        canonical_authority=_CanonicalAuthority((_canonical(),)),
        assets=_AssetResolver({resolved.record.reference: resolved}),
        transactions=reopened_manager,
        records=PlanRecordStore(
            tmp_path,
            transactions=reopened_manager,
            preview_probe=lambda _: {"duration_sec": 480.0},
        ),
        episode_root=tmp_path,
    ).prepare("approved-cut:" + "a" * 32)

    assert recovered.status == "preview_ready"
    assert (adapter.duplicates, adapter.renders) == (1, 1)


def test_reopened_filesystem_run_store_supplies_exact_plan_and_context(tmp_path: Path) -> None:
    asset = tmp_path / "title.mov"
    asset.write_bytes(b"title")
    resolved = _resolved_asset(asset)
    plan = _component_plan(resolved.record.reference)
    context = _context()
    command = ApprovedCutCommand(
        command_id="approved-cut:" + "a" * 32,
        episode_id="episode-1",
        cut_id="punch-L04",
        format="long",
        editorial_master_id=context.editorial_master_id,
        winner_id="winner-L04",
        tight_cut_id=context.tight_cut_id,
    )
    store_root = tmp_path / "production-runs"
    _FilesystemProductionStore(store_root).create_run(
        command,
        _ProductionRun(
            run_id="run-1",
            command_id=command.command_id,
            editorial_context=context,
            status="review_ready",
            outstanding_request=None,
            materialization_plan=plan,
        ),
        WorkerSelectionCatalog(()),
    )
    transactions = _FailingTransactions()
    reopened = MaterializationCoordinator(
        run_store=_FilesystemProductionStore(store_root),
        canonical_authority=_CanonicalAuthority((_canonical(),)),
        assets=_AssetResolver({resolved.record.reference: resolved}),
        transactions=transactions,
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )

    with pytest.raises(MaterializationError) as raised:
        reopened.prepare(command.command_id)

    assert raised.value.reason_code == "resolve_prepare_failed"
    assert len(transactions.calls) == 1


def test_incomplete_candidate_journal_fails_before_transaction_reentry(tmp_path: Path) -> None:
    asset = tmp_path / "title.mov"
    asset.write_bytes(b"title")
    resolved = _resolved_asset(asset)
    transactions = _FailingTransactions()
    coordinator = MaterializationCoordinator(
        run_store=_RunStore(_stored(plan=_component_plan(resolved.record.reference))),
        canonical_authority=_CanonicalAuthority((_canonical(),)),
        assets=_AssetResolver({resolved.record.reference: resolved}),
        transactions=transactions,
        records=_UnexpectedDependency(),
        episode_root=tmp_path,
    )
    with pytest.raises(MaterializationError):
        coordinator.prepare("approved-cut:" + "a" * 32)
    subtitle_path = transactions.calls[0]["subtitle_path"]
    assert isinstance(subtitle_path, Path)
    (subtitle_path.parent / ".materialization.json.staging").write_bytes(b"partial")
    transactions.calls.clear()

    with pytest.raises(MaterializationError) as raised:
        coordinator.prepare("approved-cut:" + "a" * 32)

    assert raised.value.reason_code == "materialization_journal_incomplete"
    assert transactions.calls == []


def test_a_pre_adr069_record_can_still_be_reopened(tmp_path: Path) -> None:
    """ADR-069 之前的紀錄沒有 timeline、也沒有 diff——那不是衝突，是還沒補的旁註。

    重進入這條路正是為了那些舊紀錄存在的（20260721 punch-L03 卡在 preview 探測之
    後就再也結不了帳）。拿整個 dataclass 去比，會把磁碟上那六份 v1 紀錄每一份都
    判成 `materialization_journal_conflict`——第一輪的 diff 一定非空（每個 event
    都是 `added`），而 v1 紀錄的那一格永遠是空的。
    """
    asset = tmp_path / "title.mov"
    asset.write_bytes(b"title")
    resolved = _resolved_asset(asset)
    event = EventRecord(
        event_id="event-1",
        master_cue_ids=("cue-1",),
        text_hash="1" * 64,
        intent="金句卡",
        visual_status="approved",
        t0=4.0,
        t1=8.0,
        section_id="section-1",
        display="下一個黃金年代",
        semantic_kind="hero_title",
        implementation_kind="hero_title",
        lane="hero_title",
    )
    plan = _component_plan(resolved.record.reference)
    stage = _mint_accepted_stage(
        acceptance_id="acceptance-visual-1",
        run_id="run-1",
        request_id="request-" + "1" * 32,
        stage="visual_review",
        attempt=1,
        scope="full_stage",
        event_id=None,
        parent_acceptance_id=None,
        events=(event,),
    )
    stored = _stored(plan=plan)
    stored.view.accepted_stages = (stage,)
    stored.view.accepted_stage_history = (stage,)
    authority = _CanonicalAuthority((_canonical(),))
    assets = _AssetResolver({resolved.record.reference: resolved})
    adapter = _TimelineAdapter(tmp_path, baseline=_canonical().baseline)
    transaction_root = tmp_path / "transactions"

    def open_coordinator() -> MaterializationCoordinator:
        manager = ResolveTransactionManager(
            adapter,
            store=AtomicResolveTransactionStore(transaction_root),
        )
        return MaterializationCoordinator(
            run_store=_RunStore(stored),
            canonical_authority=authority,
            assets=assets,
            transactions=manager,
            records=PlanRecordStore(
                tmp_path,
                transactions=manager,
                preview_probe=lambda path: {
                    "duration_sec": 480.0,
                    "video_codec": "h264",
                    "audio_codec": "aac",
                    "decode_ok": True,
                    "offline_frame_count": 0,
                },
            ),
            episode_root=tmp_path,
        )

    first = open_coordinator().prepare("approved-cut:" + "a" * 32)
    assert first.record.event_diff  # 第一輪：每個 event 都是 added

    # 把磁碟上那一份降級成「ADR-069 之前的樣子」：沒有 timeline、沒有 diff。
    record_path = next((tmp_path / "highlights" / "staging").rglob("materialization.json"))
    write_plan_record(
        record_path,
        replace(
            first.record,
            timeline=PlanTimeline(name="", uid=""),
            event_diff=(),
            event_diff_previous_acceptance_id=None,
            uniform_shift_sec=None,
        ),
    )

    second = open_coordinator().prepare("approved-cut:" + "a" * 32)

    assert second.record.timeline.name == first.record.timeline.name
    assert second.record.event_diff == first.record.event_diff
    # 補完之後磁碟上那一份也升級了，不是每次重進入都要重算。
    assert read_plan_record_at(record_path) == second.record


_REVISION_ID = "targeted-revision:" + "c" * 32


def _revision_command(*, current_plan_id: str, **changes: object) -> TargetedRevisionCommand:
    values: dict[str, object] = {
        "command_id": _REVISION_ID,
        "current_plan_id": current_plan_id,
        "episode_id": "episode-1",
        "cut_id": "punch-L04",
        "format": "long",
        "event_id": "event-1",
        "feedback": "這張 Hero 只是把字幕放大，重寫。",
    }
    values.update(changes)
    return TargetedRevisionCommand(**values)  # type: ignore[arg-type]


class _RevisionFixture:
    """一份已經物化過的 approved cut，外加對它發的一次 targeted revision。

    兩次 `prepare` 共用同一個 episode root 與同一套 Resolve 假件，因為真實情況就是
    這樣：revision 鋪的是同一個專案裡的同一支 cut。
    """

    def __init__(self, tmp_path: Path) -> None:
        asset = tmp_path / "title.mov"
        asset.write_bytes(b"title")
        self.resolved = _resolved_asset(asset)
        self.assets = _AssetResolver({self.resolved.record.reference: self.resolved})
        self.authority = _CanonicalAuthority((_canonical(),))
        self.adapter = _TimelineAdapter(tmp_path, baseline=_canonical().baseline)
        self.transaction_root = tmp_path / "transactions"
        self.tmp_path = tmp_path
        self.base_plan = _component_plan(self.resolved.record.reference)

    def coordinator(self, stored: object) -> MaterializationCoordinator:
        manager = ResolveTransactionManager(
            self.adapter,
            store=AtomicResolveTransactionStore(self.transaction_root),
        )
        lifecycle = PlanRecordStore(
            self.tmp_path,
            transactions=manager,
            preview_probe=lambda path: {
                "duration_sec": 480.0,
                "video_codec": "h264",
                "audio_codec": "aac",
                "decode_ok": True,
                "offline_frame_count": 0,
            },
        )
        return MaterializationCoordinator(
            run_store=_RunStore(stored),
            canonical_authority=self.authority,
            assets=self.assets,
            transactions=manager,
            records=lifecycle,
            episode_root=self.tmp_path,
        )

    def materialize_base(self) -> MaterializationPreparation:
        return self.coordinator(_stored(plan=self.base_plan)).prepare("approved-cut:" + "a" * 32)

    def revision_plan(self) -> MaterializationPlan:
        return _plan(
            components=self.base_plan.components,
            plan_id="plan-2",
            command_id=_REVISION_ID,
            run_id="run-2",
        )


def test_a_targeted_revision_materializes_from_its_base_plan_record(tmp_path: Path) -> None:
    """改一張字卡再鋪回 Resolve——ADR-066 說要支援的動作，這是它的第一份覆蓋。

    `prepare` 的 authority chain 原本寫死 `isinstance(command, ApprovedCutCommand)`，
    於是 **每一次** targeted revision 都會被 `authority_chain_mismatch` 擋下來。
    2026-09-13～15 的 20260901 蘇予昕 punch-L02／L03 六次物化全靠一個沒有進 main 的
    `--force` 撞過去；沒有測試讓 revision 走到這一步，所以那個洞活了下來。
    """

    fixture = _RevisionFixture(tmp_path)
    base = fixture.materialize_base()

    stored = _stored(
        plan=fixture.revision_plan(),
        command=_revision_command(current_plan_id=base.record.plan_id),
        run_id="run-2",
        base_plan_id=base.record.plan_id,
    )
    revision = fixture.coordinator(stored).prepare(_REVISION_ID)

    assert revision.status == "preview_ready"
    assert revision.command_id == _REVISION_ID
    assert revision.plan_id == "plan-2"
    # revision 命令身上沒有這三個欄位，它們必須逐欄沿用被修訂的那份紀錄。
    assert (
        revision.record.editorial_master_id,
        revision.record.winner_id,
        revision.record.tight_cut_id,
    ) == (base.record.editorial_master_id, base.record.winner_id, base.record.tight_cut_id)
    # 兩份紀錄並存：舊的那一輪沒有被蓋掉。
    inspection = PlanRecordStore(tmp_path).inspect("episode-1")
    assert sorted(cut.plan_id for cut in inspection.cuts) == ["plan-1", "plan-2"]


@pytest.mark.parametrize(
    ("label", "changes", "base_plan_id"),
    [
        # 指名的 base 不是 run 存著的那一份——身分斷鏈，不是「寬鬆一點」就好。
        ("base named by the command is not the run's base", {}, "plan-does-not-exist"),
        # 同一份紀錄，但命令講的是別集／別支 cut。
        ("command names another episode", {"episode_id": "episode-2"}, None),
        ("command names another cut", {"cut_id": "punch-L02"}, None),
        # opaque ID 必須是命令自己的。
        (
            "command_id is not the command's own",
            {"command_id": "targeted-revision:" + "d" * 32},
            None,
        ),
    ],
)
def test_a_revision_without_an_intact_base_chain_is_refused(
    tmp_path: Path,
    label: str,
    changes: dict[str, object],
    base_plan_id: str | None,
) -> None:
    """接上 base plan record 讓檢查更緊，不是更鬆。"""

    fixture = _RevisionFixture(tmp_path)
    base = fixture.materialize_base()
    command_plan_id = (
        base.record.plan_id if base_plan_id is None else base_plan_id  # type: ignore[assignment]
    )
    stored = _stored(
        plan=fixture.revision_plan(),
        command=_revision_command(current_plan_id=command_plan_id, **changes),
        run_id="run-2",
        base_plan_id=command_plan_id,
    )

    with pytest.raises(MaterializationError) as error:
        fixture.coordinator(stored).prepare(_REVISION_ID)

    assert error.value.reason_code == "authority_chain_mismatch", label


def _end_state(*, end_frame: int, items: tuple[tuple[str, int], ...]):
    from types import SimpleNamespace

    return SimpleNamespace(
        start_frame=0,
        end_frame=end_frame,
        items=tuple(SimpleNamespace(track_type=kind, end_frame=end) for kind, end in items),
    )


@pytest.mark.parametrize(
    ("end_frame", "items", "segments", "covered"),
    [
        # 20260722 李海碩 punch-L02：19 段截斷少 1.66 格，字幕收在 14626、影音 14624。
        (14_626, (("video", 14_624), ("audio", 14_624), ("subtitle", 14_626)), 19, True),
        # 原本就放行的一格字幕尾巴，照舊放行。
        (16_541, (("video", 16_540), ("audio", 16_540), ("subtitle", 16_541)), 1, True),
        # 字幕尾巴超過段數能解釋的量化誤差：擋。
        (14_630, (("video", 14_624), ("audio", 14_624), ("subtitle", 14_630)), 3, False),
        # 影音本身超出剪點兩格（不是字幕）：擋。
        (14_626, (("video", 14_626), ("audio", 14_624), ("subtitle", 14_626)), 19, False),
        # 影音覆蓋不足（timeline 比剪點短）：擋。
        (14_620, (("video", 14_620), ("audio", 14_620), ("subtitle", 14_620)), 19, False),
    ],
)
def test_end_frame_tolerates_only_a_subtitle_quantisation_tail(end_frame, items, segments, covered):
    from agents.brook.script_video.finished_cut_production._materialization import (
        _end_frame_covers_cut,
    )

    state = _end_state(end_frame=end_frame, items=items)
    assert (
        _end_frame_covers_cut(
            state, record_cursor=14_624 if end_frame != 16_541 else 16_540, segment_count=segments
        )
        is covered
    )


@pytest.mark.parametrize(
    ("reported", "expected", "matches"),
    [
        # 20260722 李海碩 punch-L01：GetSourceEndFrame 回報少一格，放在 timeline 上的是對的。
        ((61_577, 62_045), (61_577, 62_046), True),
        ((62_064, 62_601), (62_064, 62_602), True),
        ((61_999, 62_045), (62_000, 62_046), True),
        ((100, 200), (100, 200), True),
        # 差兩格以上就不是回報捨入了：照擋。
        ((61_577, 62_044), (61_577, 62_046), False),
        ((61_575, 62_046), (61_577, 62_046), False),
    ],
)
def test_reported_source_frames_tolerate_only_resolve_rounding(reported, expected, matches):
    from agents.brook.script_video.finished_cut_production._materialization import (
        _reported_source_matches,
    )

    assert _reported_source_matches(*reported, *expected) is matches
