"""Fail-closed subtitle release handoff for Stage 5 video consumers."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal


@dataclass(frozen=True, slots=True)
class Stage5DegradedReleaseHandoff:
    """Hash-bound degraded dual-ASR release identity for Stage 5 only."""

    srt_path: Path
    handoff_path: Path
    release_ledger_path: Path
    export_manifest_path: Path
    episode_id: str
    provenance_status: str
    srt_sha256: str
    handoff_sha256: str
    release_ledger_sha256: str
    export_manifest_sha256: str


@dataclass(frozen=True, slots=True)
class Stage5MemoDualAuditReleaseHandoff:
    """Hash-bound production Memo Dual-Audit release identity for Stage 5."""

    srt_path: Path
    handoff_path: Path
    release_ledger_path: Path
    export_manifest_path: Path
    episode_id: str
    srt_sha256: str
    handoff_sha256: str
    release_ledger_sha256: str
    export_manifest_sha256: str
    #: ``memo-dual-audit-release-v1`` / ``-v2`` / ``-v3`` (ADR-063 amendment 2026-12-04).
    policy_version: str = "memo-dual-audit-release-v1"
    #: v2/v3: components whose Memo text no source supports, flagged for human
    #: review (each a validated ``review_items`` entry of the ledger).  v3 items also
    #: carry ``shown_text``/``shown_source`` (what is on screen: the closest audit
    #: candidate or Memo) and Reader C's ``reading_proposed``/``reading_confidence``.
    review_items: tuple[dict[str, Any], ...] = ()


#: Modes whose release.srt is hash-bound (immutable, lineage-verified) and therefore
#: must not get the full display-layer finalize pass — only the narrow filler-cleanup
#: scope (`strip_fillers_srt_file`). Single source of truth for that subset so callers
#: outside this module (e.g. `scripts/build_resolve_project.py`) don't hand-copy the
#: list and risk drifting from it when a new mode is added here.
HASH_BOUND_RELEASE_MODES = frozenset({"memo-dual-audit-v1", "degraded-dual-asr-v1"})


class Stage5SubtitleContractError(ValueError):
    """The Stage 5 caller omitted or mixed formal/legacy subtitle identity."""


@dataclass(frozen=True, slots=True)
class Stage5SubtitleSelection:
    """Subtitle source selected explicitly for one Stage 5 operation."""

    mode: Literal[
        "memo-dual-audit-v1",
        "legacy-v1",
        "degraded-dual-asr-v1",
    ]
    srt_path: Path
    handoff: Stage5DegradedReleaseHandoff | Stage5MemoDualAuditReleaseHandoff | None

    def identity(self) -> dict[str, object]:
        """Return serializable lineage without fabricating Verified Projection fields."""

        if self.handoff is None:
            return {"subtitle_mode": self.mode}
        if isinstance(self.handoff, Stage5MemoDualAuditReleaseHandoff):
            release = self.handoff
            return {
                "subtitle_mode": self.mode,
                "episode_id": release.episode_id,
                "subtitle_release_handoff": str(release.handoff_path),
                "subtitle_release_handoff_sha256": release.handoff_sha256,
                "release_ledger": str(release.release_ledger_path),
                "release_ledger_sha256": release.release_ledger_sha256,
                "export_manifest": str(release.export_manifest_path),
                "export_manifest_sha256": release.export_manifest_sha256,
                "subtitle_srt_sha256": release.srt_sha256,
            }
        degraded = self.handoff
        return {
            "subtitle_mode": self.mode,
            "episode_id": degraded.episode_id,
            "provenance_status": degraded.provenance_status,
            "degraded_release_handoff": str(degraded.handoff_path),
            "degraded_release_handoff_sha256": degraded.handoff_sha256,
            "release_ledger": str(degraded.release_ledger_path),
            "release_ledger_sha256": degraded.release_ledger_sha256,
            "export_manifest": str(degraded.export_manifest_path),
            "export_manifest_sha256": degraded.export_manifest_sha256,
            "subtitle_srt_sha256": degraded.srt_sha256,
        }


@dataclass(frozen=True, slots=True)
class Stage5SubtitleRequest:
    """Serializable operator intent for selecting one Stage 5 subtitle source."""

    legacy_v1: bool = False
    subtitle_release_handoff: str | Path | None = None
    degraded_release_handoff: str | Path | None = None

    def open(self, episode_root: str | Path) -> Stage5SubtitleSelection:
        return select_stage5_subtitle(
            episode_root=episode_root,
            legacy_v1=self.legacy_v1,
            subtitle_release_handoff=self.subtitle_release_handoff,
            degraded_release_handoff=self.degraded_release_handoff,
        )


_MEMO_DUAL_AUDIT_DEFAULT_HANDOFF = (
    Path("subtitle-release") / "memo-dual-audit-v1" / "STAGE5-HANDOFF.json"
)
_MEMO_DUAL_AUDIT_HANDOFF_CONTRACT = "podcast-subtitle-stage5-memo-dual-audit-handoff-v1"
_MEMO_DUAL_AUDIT_LEDGER_CONTRACT = "podcast-subtitle-memo-dual-audit-release-v1"
_MEMO_DUAL_AUDIT_EXPORT_CONTRACT = "podcast-subtitle-memo-dual-audit-release-export-v1"
_MEMO_DUAL_AUDIT_INPUT_ROLES = {
    "normalized_audio",
    "normalized_handoff",
    "memo_srt",
    "memo_recognition_evidence",
    "memo_recognition_acceptance",
    "memo_cue_acceptance",
    "text_audit_a",
    "text_audit_b",
    "base_corrected_srt",
    "base_consensus_ledger",
    "base_needs_audio",
    "arbitration",
    "text_corrected_srt",
    "text_arbitration_ledger",
    "unresolved_components",
    "audio_decisions",
}
_MEMO_DUAL_AUDIT_POLICY_V1 = "memo-dual-audit-release-v1"
_MEMO_DUAL_AUDIT_POLICY_V2 = "memo-dual-audit-release-v2"
_MEMO_DUAL_AUDIT_POLICY_V3 = "memo-dual-audit-release-v3"
_MEMO_DUAL_AUDIT_RELEASE_POLICIES = {
    _MEMO_DUAL_AUDIT_POLICY_V1: {
        "primary_text_authority": "accepted Memo large-v2",
        "text_correction": "two independent audits plus strict arbitration",
        "major_risk_audio": "Faster plus Qwen dual-ASR evidence required",
        "major_conflict": "retain Memo text",
        "nonmajor_unresolved": "retain Memo text",
    },
    _MEMO_DUAL_AUDIT_POLICY_V2: {
        "primary_text_authority": "accepted Memo large-v2",
        "text_correction": "two independent audits plus strict arbitration",
        "unresolved_audio": (
            "Faster plus Qwen dual-ASR evidence required for every unresolved component"
        ),
        "audio_acceptance": (
            "replace Memo only when both engines prefer the same audit candidate "
            "(s2tw tolerant match)"
        ),
        "memo_unsupported": (
            "both audits flagged and neither engine supports Memo: keep Memo text, "
            "flag for human review"
        ),
        "otherwise": "retain Memo text",
    },
    _MEMO_DUAL_AUDIT_POLICY_V3: {
        "primary_text_authority": "accepted Memo large-v2",
        "text_correction": "two independent audits plus strict arbitration",
        "unresolved_audio": (
            "Faster plus Qwen dual-ASR evidence required for every unresolved component"
        ),
        "audio_acceptance": (
            "replace Memo only when both engines prefer the same audit candidate "
            "(s2tw tolerant match)"
        ),
        "audio_reading": (
            "Reader C reads every component not accepted by dual-ASR; a high-confidence "
            "single-cue reading replaces the text only when at least one engine's full clip "
            "transcript heard it within tolerance and no farther than Memo (strictly closer, "
            "unless that engine is outside Memo's own tolerance)"
        ),
        "memo_unsupported": (
            "both audits flagged and neither engine supports Memo: show the audit candidate "
            "closest to both engines (single cue; otherwise Memo) and flag for human review"
        ),
        "otherwise": "retain Memo text",
    },
}
_MEMO_DUAL_AUDIT_V1_AUDIO_FIELDS = frozenset(
    {
        "major_component_count",
        "major_audio_reviewed_count",
        "accepted_major_component_count",
        "retained_major_component_count",
        "nonmajor_retained_original_count",
        "changed_cue_count",
        "changed_cue_ids",
        "retained_major",
        "evidence",
    }
)
_MEMO_DUAL_AUDIT_V2_AUDIO_FIELDS = frozenset(
    {
        "component_count",
        "audio_reviewed_count",
        "accepted_component_count",
        "retained_component_count",
        "review_component_count",
        "major_component_count",
        "major_audio_reviewed_count",
        "nonmajor_retained_original_count",
        "changed_cue_count",
        "changed_cue_ids",
        "review_items",
        "evidence",
    }
)
_MEMO_DUAL_AUDIT_V2_REVIEW_FIELDS = frozenset(
    {
        "component_id",
        "cue_numbers",
        "start_ms",
        "end_ms",
        "original",
        "candidates",
        "faster_observation",
        "qwen_observation",
    }
)
_MEMO_DUAL_AUDIT_V2_EVIDENCE_FIELDS = frozenset(
    {"component_id", "cue_numbers", "decision", "clip", "faster", "qwen"}
)
_MEMO_DUAL_AUDIT_V2_DECISIONS = ("accept_replacement", "retain_memo_original", "flag_for_review")
_MEMO_DUAL_AUDIT_V3_AUDIO_FIELDS = _MEMO_DUAL_AUDIT_V2_AUDIO_FIELDS | {
    "reading_accepted_component_count",
    "review_candidate_shown_count",
    "audio_reading",
}
_MEMO_DUAL_AUDIT_V3_REVIEW_FIELDS = _MEMO_DUAL_AUDIT_V2_REVIEW_FIELDS | {
    "shown_text",
    "shown_source",
    "reading_proposed",
    "reading_confidence",
}
_MEMO_DUAL_AUDIT_V3_EVIDENCE_FIELDS = _MEMO_DUAL_AUDIT_V2_EVIDENCE_FIELDS | {"reason_code"}
_MEMO_DUAL_AUDIT_V3_REASONS = {
    "accept_replacement": "dual_asr_consensus",
    "accept_audio_reading": "reader_high_confidence",
    "flag_for_review": "memo_unsupported",
    "retain_memo_original": "dual_asr_conflict",
}
_MEMO_DUAL_AUDIT_V3_READING_FIELDS = frozenset(
    {"component_id", "cue_numbers", "proposed", "confidence", "audio_supported", "applied"}
)
_MEMO_DUAL_AUDIT_READING_CONFIDENCES = frozenset({"high", "medium", "low"})
_DEGRADED_HANDOFF_CONTRACT = "podcast-subtitle-v2-stage5-degraded-dual-asr-handoff-v1"
_DEGRADED_LEDGER_CONTRACT = "podcast-subtitle-v2-degraded-audio-release-v1"
_DEGRADED_EXPORT_CONTRACT = "podcast-subtitle-v2-degraded-audio-release-export-v1"
_DEGRADED_PROVENANCE = "degraded_dual_asr_major_complete_not_full_v2_checkpoint"
_DEGRADED_COUNT_GATES = (
    "major_component_count",
    "major_audio_reviewed_count",
    "nonmajor_retained_original_count",
    "cue_count",
    "non_positive_duration_count",
    "overlap_count",
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SRT_TIME_RE = re.compile(
    r"^(\d{2}):(\d{2}):(\d{2}),(\d{3}) --> "
    r"(\d{2}):(\d{2}):(\d{2}),(\d{3})$"
)


def _canonical_json(payload: dict[str, object]) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _canonical_json_line(payload: dict[str, object]) -> bytes:
    """Match the degraded release exporter's canonical JSONL file contract."""
    return _canonical_json(payload) + b"\n"


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _strict_json_object(raw: bytes, *, label: str) -> dict[str, Any]:
    def strict_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate key {key!r}")
            result[key] = value
        return result

    try:
        payload = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=strict_pairs,
            parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)),
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise Stage5SubtitleContractError(f"{label} is not strict UTF-8 JSON") from exc
    if not isinstance(payload, dict):
        raise Stage5SubtitleContractError(f"{label} must be one JSON object")
    return payload


def _bound_relative_path(root: Path, value: object, *, label: str) -> Path:
    if not isinstance(value, str) or not value or Path(value).is_absolute():
        raise Stage5SubtitleContractError(f"{label} must be a relative episode-local path")
    resolved = (root / value).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise Stage5SubtitleContractError(f"{label} escapes the episode root") from exc
    return resolved


def _read_declared_artifact(root: Path, declaration: object, *, label: str) -> tuple[Path, bytes]:
    if not isinstance(declaration, dict) or set(declaration) != {
        "path",
        "sha256",
        "size_bytes",
    }:
        raise Stage5SubtitleContractError(f"{label} declaration schema drift")
    path = _bound_relative_path(root, declaration["path"], label=f"{label}.path")
    expected_hash = declaration["sha256"]
    expected_size = declaration["size_bytes"]
    if not isinstance(expected_hash, str) or _SHA256_RE.fullmatch(expected_hash) is None:
        raise Stage5SubtitleContractError(f"{label} SHA-256 is invalid")
    if type(expected_size) is not int or expected_size < 0:
        raise Stage5SubtitleContractError(f"{label} size is invalid")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise Stage5SubtitleContractError(f"{label} is missing or unreadable") from exc
    if len(raw) != expected_size or _sha256(raw) != expected_hash:
        raise Stage5SubtitleContractError(f"{label} hash or size mismatch")
    return path, raw


def _timestamp_ms(parts: tuple[str, ...]) -> int:
    hours, minutes, seconds, milliseconds = (int(value) for value in parts)
    if minutes >= 60 or seconds >= 60:
        raise Stage5SubtitleContractError("degraded release SRT timestamp is invalid")
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + milliseconds


def _degraded_srt_metrics(raw: bytes) -> tuple[int, int, int]:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise Stage5SubtitleContractError("degraded release SRT is not UTF-8") from exc
    blocks = re.split(r"\n{2,}", text.replace("\r\n", "\n").strip())
    previous_end = -1
    non_positive = 0
    overlaps = 0
    for expected, block in enumerate(blocks, start=1):
        lines = block.splitlines()
        if len(lines) < 3 or lines[0] != str(expected):
            raise Stage5SubtitleContractError("degraded release SRT cue identity is invalid")
        match = _SRT_TIME_RE.fullmatch(lines[1])
        if match is None:
            raise Stage5SubtitleContractError("degraded release SRT timing is invalid")
        values = match.groups()
        start = _timestamp_ms(values[:4])
        end = _timestamp_ms(values[4:])
        non_positive += int(end <= start)
        overlaps += int(start < previous_end)
        previous_end = end
    return len(blocks), non_positive, overlaps


def _validate_degraded_gates(value: object) -> dict[str, Any]:
    expected_fields = {*_DEGRADED_COUNT_GATES, "byte_identical_rerun"}
    if not isinstance(value, dict) or set(value) != expected_fields:
        raise Stage5SubtitleContractError("degraded handoff gate schema drift")
    for key in _DEGRADED_COUNT_GATES:
        if type(value[key]) is not int:
            raise Stage5SubtitleContractError(f"degraded handoff gate {key} is not an integer")
        if value[key] < 0:
            raise Stage5SubtitleContractError(f"degraded handoff gate {key} is negative")
    if value["cue_count"] == 0:
        raise Stage5SubtitleContractError("degraded handoff cue_count must be positive")
    if value["major_audio_reviewed_count"] != value["major_component_count"]:
        raise Stage5SubtitleContractError("degraded handoff major audio coverage is incomplete")
    if value["non_positive_duration_count"] != 0 or value["overlap_count"] != 0:
        raise Stage5SubtitleContractError("degraded handoff timing gates failed")
    if value["byte_identical_rerun"] is not True:
        raise Stage5SubtitleContractError("degraded handoff rerun is not byte-identical")
    return value


def _validate_v1_audio_audit(audio_audit: object) -> None:
    if not isinstance(audio_audit, dict) or set(audio_audit) != _MEMO_DUAL_AUDIT_V1_AUDIO_FIELDS:
        raise Stage5SubtitleContractError("release ledger audio audit schema drift")
    accepted_major = audio_audit.get("accepted_major_component_count")
    retained_major_count = audio_audit.get("retained_major_component_count")
    changed_cue_count = audio_audit.get("changed_cue_count")
    changed_cue_ids = audio_audit.get("changed_cue_ids")
    retained_major = audio_audit.get("retained_major")
    evidence = audio_audit.get("evidence")
    major_count = audio_audit.get("major_component_count")
    if (
        type(accepted_major) is not int
        or type(retained_major_count) is not int
        or type(changed_cue_count) is not int
        or min(accepted_major, retained_major_count, changed_cue_count) < 0
        or type(major_count) is not int
        or accepted_major + retained_major_count != major_count
        or not isinstance(changed_cue_ids, list)
        or changed_cue_count != len(changed_cue_ids)
        or any(type(cue_id) is not int or cue_id < 1 for cue_id in changed_cue_ids)
        or changed_cue_ids != sorted(set(changed_cue_ids))
        or not isinstance(retained_major, list)
        or len(retained_major) != retained_major_count
        or not isinstance(evidence, list)
        or len(evidence) != major_count
    ):
        raise Stage5SubtitleContractError("release ledger audio audit gate failed")


def _valid_component(cue_numbers: object, component_id: object, *, cue_count: int) -> bool:
    return (
        isinstance(cue_numbers, list)
        and bool(cue_numbers)
        and all(type(cue) is int for cue in cue_numbers)
        and cue_numbers == list(range(cue_numbers[0], cue_numbers[0] + len(cue_numbers)))
        and 1 <= cue_numbers[0]
        and cue_numbers[-1] <= cue_count
        and component_id == "cue-" + "-".join(str(cue) for cue in cue_numbers)
    )


def _validate_v2_audio_audit(audio_audit: object, *, cue_count: int) -> tuple[dict[str, Any], ...]:
    """Strict v2 schema: every unresolved component audio-reviewed, review list exact."""

    if not isinstance(audio_audit, dict) or set(audio_audit) != _MEMO_DUAL_AUDIT_V2_AUDIO_FIELDS:
        raise Stage5SubtitleContractError("release ledger audio audit schema drift")
    count_fields = (
        "component_count",
        "audio_reviewed_count",
        "accepted_component_count",
        "retained_component_count",
        "review_component_count",
        "major_component_count",
        "major_audio_reviewed_count",
        "nonmajor_retained_original_count",
        "changed_cue_count",
    )
    if any(type(audio_audit[field]) is not int or audio_audit[field] < 0 for field in count_fields):
        raise Stage5SubtitleContractError("release ledger audio audit gate failed")
    total = audio_audit["component_count"]
    counts = {
        "accept_replacement": audio_audit["accepted_component_count"],
        "retain_memo_original": audio_audit["retained_component_count"],
        "flag_for_review": audio_audit["review_component_count"],
    }
    changed_cue_ids = audio_audit["changed_cue_ids"]
    review_items = audio_audit["review_items"]
    evidence = audio_audit["evidence"]
    if (
        audio_audit["audio_reviewed_count"] != total
        or sum(counts.values()) != total
        or audio_audit["major_audio_reviewed_count"] != audio_audit["major_component_count"]
        or audio_audit["major_component_count"] > total
        or audio_audit["nonmajor_retained_original_count"]
        > total - audio_audit["major_component_count"]
        or not isinstance(changed_cue_ids, list)
        or any(
            type(cue_id) is not int or not 1 <= cue_id <= cue_count for cue_id in changed_cue_ids
        )
        or changed_cue_ids != sorted(set(changed_cue_ids))
        or audio_audit["changed_cue_count"] != len(changed_cue_ids)
        # v2 accepts single-cue components only, so each acceptance changes one cue.
        or audio_audit["changed_cue_count"] != counts["accept_replacement"]
        or not isinstance(review_items, list)
        or len(review_items) != counts["flag_for_review"]
        or not isinstance(evidence, list)
        or len(evidence) != total
    ):
        raise Stage5SubtitleContractError("release ledger audio audit gate failed")
    evidence_decisions: dict[str, str] = {}
    for entry in evidence:
        if (
            not isinstance(entry, dict)
            or set(entry) != _MEMO_DUAL_AUDIT_V2_EVIDENCE_FIELDS
            or entry["decision"] not in _MEMO_DUAL_AUDIT_V2_DECISIONS
            or not _valid_component(
                entry["cue_numbers"], entry["component_id"], cue_count=cue_count
            )
            or entry["component_id"] in evidence_decisions
            or any(not isinstance(entry[field], dict) for field in ("clip", "faster", "qwen"))
        ):
            raise Stage5SubtitleContractError("release ledger audio evidence drift")
        evidence_decisions[entry["component_id"]] = entry["decision"]
    if any(
        sum(1 for value in evidence_decisions.values() if value == name) != count
        for name, count in counts.items()
    ):
        raise Stage5SubtitleContractError("release ledger audio evidence/count drift")
    flagged = {key for key, value in evidence_decisions.items() if value == "flag_for_review"}
    seen: set[str] = set()
    for item in review_items:
        if (
            not isinstance(item, dict)
            or set(item) != _MEMO_DUAL_AUDIT_V2_REVIEW_FIELDS
            or not _valid_component(item["cue_numbers"], item["component_id"], cue_count=cue_count)
            or item["component_id"] in seen
            or item["component_id"] not in flagged
            or type(item["start_ms"]) is not int
            or type(item["end_ms"]) is not int
            or not 0 <= item["start_ms"] < item["end_ms"]
            or not isinstance(item["original"], str)
            or not item["original"]
            or not isinstance(item["candidates"], list)
            or any(not isinstance(candidate, str) for candidate in item["candidates"])
            or not isinstance(item["faster_observation"], str)
            or not isinstance(item["qwen_observation"], str)
        ):
            raise Stage5SubtitleContractError("release ledger review item drift")
        seen.add(item["component_id"])
    return tuple(dict(item) for item in review_items)


def _validate_v3_audio_audit(audio_audit: object, *, cue_count: int) -> tuple[dict[str, Any], ...]:
    """Strict v3 schema: v2 coverage plus candidate defaults and Reader C readings."""

    if not isinstance(audio_audit, dict) or set(audio_audit) != _MEMO_DUAL_AUDIT_V3_AUDIO_FIELDS:
        raise Stage5SubtitleContractError("release ledger audio audit schema drift")
    count_fields = (
        "component_count",
        "audio_reviewed_count",
        "accepted_component_count",
        "reading_accepted_component_count",
        "retained_component_count",
        "review_component_count",
        "review_candidate_shown_count",
        "major_component_count",
        "major_audio_reviewed_count",
        "nonmajor_retained_original_count",
        "changed_cue_count",
    )
    if any(type(audio_audit[field]) is not int or audio_audit[field] < 0 for field in count_fields):
        raise Stage5SubtitleContractError("release ledger audio audit gate failed")
    total = audio_audit["component_count"]
    counts = {
        "accept_replacement": audio_audit["accepted_component_count"],
        "accept_audio_reading": audio_audit["reading_accepted_component_count"],
        "retain_memo_original": audio_audit["retained_component_count"],
        "flag_for_review": audio_audit["review_component_count"],
    }
    changed_cue_ids = audio_audit["changed_cue_ids"]
    review_items = audio_audit["review_items"]
    evidence = audio_audit["evidence"]
    if (
        audio_audit["audio_reviewed_count"] != total
        or sum(counts.values()) != total
        or audio_audit["major_audio_reviewed_count"] != audio_audit["major_component_count"]
        or audio_audit["major_component_count"] > total
        or audio_audit["nonmajor_retained_original_count"]
        > total - audio_audit["major_component_count"]
        or audio_audit["review_candidate_shown_count"] > counts["flag_for_review"]
        or not isinstance(changed_cue_ids, list)
        or any(
            type(cue_id) is not int or not 1 <= cue_id <= cue_count for cue_id in changed_cue_ids
        )
        or changed_cue_ids != sorted(set(changed_cue_ids))
        or audio_audit["changed_cue_count"] != len(changed_cue_ids)
        # Every text change is single-cue: a dual-ASR acceptance, an applied
        # reading, or a flagged item showing its audit candidate.
        or audio_audit["changed_cue_count"]
        != counts["accept_replacement"]
        + counts["accept_audio_reading"]
        + audio_audit["review_candidate_shown_count"]
        or not isinstance(review_items, list)
        or len(review_items) != counts["flag_for_review"]
        or not isinstance(evidence, list)
        or len(evidence) != total
    ):
        raise Stage5SubtitleContractError("release ledger audio audit gate failed")
    evidence_decisions: dict[str, str] = {}
    for entry in evidence:
        if (
            not isinstance(entry, dict)
            or set(entry) != _MEMO_DUAL_AUDIT_V3_EVIDENCE_FIELDS
            or entry["decision"] not in _MEMO_DUAL_AUDIT_V3_REASONS
            or entry["reason_code"] != _MEMO_DUAL_AUDIT_V3_REASONS[entry["decision"]]
            or not _valid_component(
                entry["cue_numbers"], entry["component_id"], cue_count=cue_count
            )
            or (entry["decision"] == "accept_audio_reading" and len(entry["cue_numbers"]) != 1)
            or entry["component_id"] in evidence_decisions
            or any(not isinstance(entry[field], dict) for field in ("clip", "faster", "qwen"))
        ):
            raise Stage5SubtitleContractError("release ledger audio evidence drift")
        evidence_decisions[entry["component_id"]] = entry["decision"]
    if any(
        sum(1 for value in evidence_decisions.values() if value == name) != count
        for name, count in counts.items()
    ):
        raise Stage5SubtitleContractError("release ledger audio evidence/count drift")
    reading = audio_audit["audio_reading"]
    unaccepted = {key for key, value in evidence_decisions.items() if value != "accept_replacement"}
    if (
        not isinstance(reading, dict)
        or set(reading)
        != {"input_packet_sha256", "reading_sha256", "reader", "reading_count", "readings"}
        or any(
            not isinstance(reading[field], str) or _SHA256_RE.fullmatch(reading[field]) is None
            for field in ("input_packet_sha256", "reading_sha256")
        )
        or not isinstance(reading["reader"], str)
        or not reading["reader"].strip()
        or not isinstance(reading["readings"], list)
        or reading["reading_count"] != len(reading["readings"])
        or reading["reading_count"] != len(unaccepted)
    ):
        raise Stage5SubtitleContractError("release ledger audio reading drift")
    readings: dict[str, dict[str, Any]] = {}
    for record in reading["readings"]:
        if (
            not isinstance(record, dict)
            or set(record) != _MEMO_DUAL_AUDIT_V3_READING_FIELDS
            or record["component_id"] not in unaccepted
            or record["component_id"] in readings
            or not _valid_component(
                record["cue_numbers"], record["component_id"], cue_count=cue_count
            )
            or record["confidence"] not in _MEMO_DUAL_AUDIT_READING_CONFIDENCES
            or not (record["proposed"] is None or isinstance(record["proposed"], str))
            or type(record["audio_supported"]) is not bool
            or type(record["applied"]) is not bool
            or (record["proposed"] is None and record["audio_supported"])
            # Reader C may only change text it is sure of *and* an engine heard.
            or record["applied"]
            != (evidence_decisions[record["component_id"]] == "accept_audio_reading")
            or (
                record["applied"]
                and (
                    record["confidence"] != "high"
                    or not record["audio_supported"]
                    or len(record["cue_numbers"]) != 1
                )
            )
        ):
            raise Stage5SubtitleContractError("release ledger audio reading drift")
        readings[record["component_id"]] = record
    flagged = {key for key, value in evidence_decisions.items() if value == "flag_for_review"}
    seen: set[str] = set()
    candidate_shown = 0
    for item in review_items:
        if (
            not isinstance(item, dict)
            or set(item) != _MEMO_DUAL_AUDIT_V3_REVIEW_FIELDS
            or not _valid_component(item["cue_numbers"], item["component_id"], cue_count=cue_count)
            or item["component_id"] in seen
            or item["component_id"] not in flagged
            or type(item["start_ms"]) is not int
            or type(item["end_ms"]) is not int
            or not 0 <= item["start_ms"] < item["end_ms"]
            or not isinstance(item["original"], str)
            or not item["original"]
            or not isinstance(item["candidates"], list)
            or any(not isinstance(candidate, str) for candidate in item["candidates"])
            or not isinstance(item["faster_observation"], str)
            or not isinstance(item["qwen_observation"], str)
            or item["shown_source"] not in {"audit_candidate", "memo"}
            or not isinstance(item["shown_text"], str)
            or not item["shown_text"]
            or (item["shown_source"] == "memo" and item["shown_text"] != item["original"])
            or (
                item["shown_source"] == "audit_candidate"
                and (
                    len(item["cue_numbers"]) != 1
                    or item["shown_text"] not in item["candidates"]
                    or item["shown_text"] == item["original"]
                )
            )
            or item["reading_proposed"] != readings[item["component_id"]]["proposed"]
            or item["reading_confidence"] != readings[item["component_id"]]["confidence"]
        ):
            raise Stage5SubtitleContractError("release ledger review item drift")
        seen.add(item["component_id"])
        candidate_shown += item["shown_source"] == "audit_candidate"
    if candidate_shown != audio_audit["review_candidate_shown_count"]:
        raise Stage5SubtitleContractError("release ledger review item drift")
    return tuple(dict(item) for item in review_items)


def _open_memo_dual_audit_release_handoff(
    root: Path, handoff_value: str | Path
) -> Stage5MemoDualAuditReleaseHandoff:
    """Open one official production handoff without consulting Formal V2 state."""

    handoff_path = _bound_relative_path(
        root,
        str(handoff_value),
        label="subtitle release handoff",
    )
    try:
        handoff_raw = handoff_path.read_bytes()
    except OSError as exc:
        raise Stage5SubtitleContractError(
            "official Memo Dual-Audit handoff is missing or unreadable"
        ) from exc
    payload = _strict_json_object(handoff_raw, label="Memo Dual-Audit handoff")
    required = {
        "schema_version",
        "contract",
        "episode_id",
        "release_srt",
        "release_ledger",
        "export_manifest",
        "gates",
    }
    if set(payload) != required or payload.get("schema_version") != 1:
        raise Stage5SubtitleContractError("Memo Dual-Audit handoff schema drift")
    if payload.get("contract") != _MEMO_DUAL_AUDIT_HANDOFF_CONTRACT:
        raise Stage5SubtitleContractError("Memo Dual-Audit handoff contract drift")
    episode_id = payload.get("episode_id")
    if not isinstance(episode_id, str) or not episode_id:
        raise Stage5SubtitleContractError("Memo Dual-Audit handoff episode_id is invalid")
    if episode_id != root.name:
        raise Stage5SubtitleContractError(
            "Memo Dual-Audit handoff episode_id differs from the episode directory"
        )
    srt_path, srt_raw = _read_declared_artifact(
        handoff_path.parent,
        payload["release_srt"],
        label="release_srt",
    )
    ledger_path, ledger_raw = _read_declared_artifact(
        handoff_path.parent,
        payload["release_ledger"],
        label="release_ledger",
    )
    manifest_path, manifest_raw = _read_declared_artifact(
        handoff_path.parent,
        payload["export_manifest"],
        label="export_manifest",
    )
    ledger = _strict_json_object(ledger_raw, label="release ledger")
    manifest = _strict_json_object(manifest_raw, label="export manifest")
    if _canonical_json_line(ledger) != ledger_raw or _canonical_json_line(manifest) != manifest_raw:
        raise Stage5SubtitleContractError("release ledger/export manifest is not canonical")
    gates = _validate_degraded_gates(payload["gates"])
    ledger_fields = {
        "schema_version",
        "contract",
        "policy_version",
        "episode_id",
        "status",
        "inputs",
        "normalized_audio_sha256",
        "memo_srt_sha256",
        "text_audit",
        "audio_audit",
        "release_policy",
        "cue_count",
        "non_positive_duration_count",
        "overlap_count",
        "byte_identical_rerun",
        "release_srt",
    }
    if set(ledger) != ledger_fields:
        raise Stage5SubtitleContractError("release ledger schema drift")
    if (
        ledger.get("schema_version") != 1
        or ledger.get("contract") != _MEMO_DUAL_AUDIT_LEDGER_CONTRACT
        or ledger.get("policy_version") not in _MEMO_DUAL_AUDIT_RELEASE_POLICIES
        or ledger.get("episode_id") != episode_id
        or ledger.get("status") != "complete"
        or ledger.get("byte_identical_rerun") is not True
    ):
        raise Stage5SubtitleContractError("release ledger contract/status/episode gate failed")
    for digest_field in ("normalized_audio_sha256", "memo_srt_sha256"):
        digest = ledger.get(digest_field)
        if not isinstance(digest, str) or _SHA256_RE.fullmatch(digest) is None:
            raise Stage5SubtitleContractError(f"release ledger {digest_field} is invalid")
    inputs = ledger.get("inputs")
    expected_roles = (
        _MEMO_DUAL_AUDIT_INPUT_ROLES | {"audio_reading"}
        if ledger["policy_version"] == _MEMO_DUAL_AUDIT_POLICY_V3
        else _MEMO_DUAL_AUDIT_INPUT_ROLES
    )
    if not isinstance(inputs, dict) or set(inputs) != expected_roles:
        raise Stage5SubtitleContractError("release ledger input schema drift")
    for role, declaration in inputs.items():
        if not isinstance(declaration, dict) or set(declaration) != {
            "path",
            "sha256",
            "size_bytes",
        }:
            raise Stage5SubtitleContractError(f"release ledger input declaration drift for {role}")
        input_path = _bound_relative_path(
            root,
            declaration.get("path"),
            label=f"inputs.{role}.path",
        )
        digest = declaration.get("sha256")
        size = declaration.get("size_bytes")
        if not isinstance(digest, str) or _SHA256_RE.fullmatch(digest) is None:
            raise Stage5SubtitleContractError(f"release ledger input SHA-256 is invalid for {role}")
        if type(size) is not int or size < 0:
            raise Stage5SubtitleContractError(f"release ledger input size is invalid for {role}")
        try:
            input_raw = input_path.read_bytes()
        except OSError as exc:
            raise Stage5SubtitleContractError(
                f"release ledger input is missing or unreadable for {role}"
            ) from exc
        if len(input_raw) != size or _sha256(input_raw) != digest:
            raise Stage5SubtitleContractError(
                f"release ledger input hash or size mismatch for {role}"
            )
    text_audit = ledger.get("text_audit")
    if not isinstance(text_audit, dict) or set(text_audit) != {
        "independent_agent_count",
        "agents",
        "cue_coverage_count",
        "complete_coverage",
        "fresh_arbitration_replay",
        "text_ledger_sha256",
        "unresolved_components_sha256",
    }:
        raise Stage5SubtitleContractError("release ledger text audit schema drift")
    agents = text_audit.get("agents")
    if (
        text_audit.get("independent_agent_count") != 2
        or not isinstance(agents, list)
        or len(agents) != 2
        or len(set(agents)) != 2
        or any(not isinstance(agent, str) or not agent for agent in agents)
        or text_audit.get("cue_coverage_count") != gates["cue_count"]
        or text_audit.get("complete_coverage") is not True
        or text_audit.get("fresh_arbitration_replay") is not True
    ):
        raise Stage5SubtitleContractError("release ledger text audit gate failed")
    for digest_field in ("text_ledger_sha256", "unresolved_components_sha256"):
        digest = text_audit.get(digest_field)
        if not isinstance(digest, str) or _SHA256_RE.fullmatch(digest) is None:
            raise Stage5SubtitleContractError(
                f"release ledger text audit {digest_field} is invalid"
            )
    policy_version = ledger["policy_version"]
    audio_audit = ledger.get("audio_audit")
    review_items: tuple[dict[str, Any], ...] = ()
    if policy_version == _MEMO_DUAL_AUDIT_POLICY_V1:
        _validate_v1_audio_audit(audio_audit)
    elif policy_version == _MEMO_DUAL_AUDIT_POLICY_V2:
        review_items = _validate_v2_audio_audit(audio_audit, cue_count=gates["cue_count"])
    else:
        review_items = _validate_v3_audio_audit(audio_audit, cue_count=gates["cue_count"])
    if ledger.get("release_policy") != _MEMO_DUAL_AUDIT_RELEASE_POLICIES[policy_version]:
        raise Stage5SubtitleContractError("release ledger policy drift")
    ledger_gates = {
        "major_component_count": audio_audit.get("major_component_count"),
        "major_audio_reviewed_count": audio_audit.get("major_audio_reviewed_count"),
        "nonmajor_retained_original_count": audio_audit.get("nonmajor_retained_original_count"),
        "cue_count": ledger.get("cue_count"),
        "non_positive_duration_count": ledger.get("non_positive_duration_count"),
        "overlap_count": ledger.get("overlap_count"),
    }
    for key in _DEGRADED_COUNT_GATES:
        if type(ledger_gates[key]) is not int or ledger_gates[key] != gates[key]:
            raise Stage5SubtitleContractError(f"release ledger/gates drift for {key}")
    release_srt_declaration = ledger.get("release_srt")
    if not isinstance(release_srt_declaration, dict) or set(release_srt_declaration) != {
        "path",
        "sha256",
        "size_bytes",
    }:
        raise Stage5SubtitleContractError("release ledger SRT declaration schema drift")
    if (
        release_srt_declaration.get("path") != srt_path.relative_to(ledger_path.parent).as_posix()
        or release_srt_declaration.get("sha256") != _sha256(srt_raw)
        or release_srt_declaration.get("size_bytes") != len(srt_raw)
    ):
        raise Stage5SubtitleContractError("release ledger SRT declaration drift")
    actual_metrics = _degraded_srt_metrics(srt_raw)
    expected_metrics = (
        gates["cue_count"],
        gates["non_positive_duration_count"],
        gates["overlap_count"],
    )
    if actual_metrics != expected_metrics:
        raise Stage5SubtitleContractError("Memo Dual-Audit release actual SRT metrics drift")
    try:
        canonical_srt = srt_path.relative_to(manifest_path.parent).as_posix()
        canonical_ledger = ledger_path.relative_to(manifest_path.parent).as_posix()
    except ValueError as exc:
        raise Stage5SubtitleContractError("release artifacts escape export bundle") from exc
    if set(manifest) != {
        "schema_version",
        "contract",
        "episode_id",
        "canonical_release_srt",
        "canonical_release_srt_sha256",
        "release_ledger",
        "release_ledger_sha256",
        "file_count",
        "files",
    }:
        raise Stage5SubtitleContractError("export manifest schema drift")
    if (
        manifest.get("schema_version") != 1
        or manifest.get("contract") != _MEMO_DUAL_AUDIT_EXPORT_CONTRACT
        or manifest.get("episode_id") != episode_id
        or manifest.get("release_ledger") != canonical_ledger
        or manifest.get("release_ledger_sha256") != _sha256(ledger_raw)
    ):
        raise Stage5SubtitleContractError("export manifest contract/episode drift")
    if manifest.get("canonical_release_srt") != canonical_srt or manifest.get(
        "canonical_release_srt_sha256"
    ) != _sha256(srt_raw):
        raise Stage5SubtitleContractError("export manifest canonical release SRT drift")
    files = manifest.get("files")
    if not isinstance(files, list) or manifest.get("file_count") != len(files):
        raise Stage5SubtitleContractError("export manifest files are invalid")
    entries: dict[str, dict[str, object]] = {}
    for item in files:
        if not isinstance(item, dict) or set(item) != {
            "path",
            "sha256",
            "size_bytes",
        }:
            raise Stage5SubtitleContractError("export manifest file entry schema drift")
        path_value = item.get("path")
        if not isinstance(path_value, str) or path_value in entries:
            raise Stage5SubtitleContractError("export manifest file paths are invalid")
        entries[path_value] = item
    expected_entries = {
        canonical_srt: (_sha256(srt_raw), len(srt_raw)),
        canonical_ledger: (_sha256(ledger_raw), len(ledger_raw)),
    }
    if manifest.get("file_count") != 2 or set(entries) != set(expected_entries):
        raise Stage5SubtitleContractError("export manifest file population drift")
    for path_value, (expected_hash, expected_size) in expected_entries.items():
        entry = entries.get(path_value)
        if entry is None or (
            entry.get("sha256"),
            entry.get("size_bytes"),
        ) != (expected_hash, expected_size):
            raise Stage5SubtitleContractError("export manifest release entry drift")
    return Stage5MemoDualAuditReleaseHandoff(
        srt_path=srt_path,
        handoff_path=handoff_path,
        release_ledger_path=ledger_path,
        export_manifest_path=manifest_path,
        episode_id=episode_id,
        srt_sha256=_sha256(srt_raw),
        handoff_sha256=_sha256(handoff_raw),
        release_ledger_sha256=_sha256(ledger_raw),
        export_manifest_sha256=_sha256(manifest_raw),
        policy_version=policy_version,
        review_items=review_items,
    )


def _open_degraded_release_handoff(
    root: Path, handoff_value: str | Path
) -> Stage5DegradedReleaseHandoff:
    handoff_path = _bound_relative_path(root, str(handoff_value), label="degraded handoff")
    try:
        handoff_raw = handoff_path.read_bytes()
    except OSError as exc:
        raise Stage5SubtitleContractError("degraded handoff is missing or unreadable") from exc
    payload = _strict_json_object(handoff_raw, label="degraded handoff")
    required = {
        "schema_version",
        "contract",
        "episode_id",
        "provenance_status",
        "release_srt",
        "release_ledger",
        "export_manifest",
        "gates",
    }
    if set(payload) != required or payload.get("schema_version") != 1:
        raise Stage5SubtitleContractError("degraded handoff schema drift")
    if payload.get("contract") != _DEGRADED_HANDOFF_CONTRACT:
        raise Stage5SubtitleContractError("degraded handoff contract drift")
    if payload.get("provenance_status") != _DEGRADED_PROVENANCE:
        raise Stage5SubtitleContractError("degraded handoff provenance drift")
    episode_id = payload.get("episode_id")
    if not isinstance(episode_id, str) or not episode_id:
        raise Stage5SubtitleContractError("degraded handoff episode_id is invalid")
    srt_path, srt_raw = _read_declared_artifact(root, payload["release_srt"], label="release_srt")
    ledger_path, ledger_raw = _read_declared_artifact(
        root, payload["release_ledger"], label="release_ledger"
    )
    manifest_path, manifest_raw = _read_declared_artifact(
        root, payload["export_manifest"], label="export_manifest"
    )
    ledger = _strict_json_object(ledger_raw, label="release ledger")
    manifest = _strict_json_object(manifest_raw, label="export manifest")
    if _canonical_json_line(ledger) != ledger_raw or _canonical_json_line(manifest) != manifest_raw:
        raise Stage5SubtitleContractError("release ledger/export manifest is not canonical")
    gates = _validate_degraded_gates(payload["gates"])
    expected_ledger = {
        "schema_version": 1,
        "contract": _DEGRADED_LEDGER_CONTRACT,
        "episode_id": episode_id,
        "provenance_status": _DEGRADED_PROVENANCE,
        "output_srt_sha256": _sha256(srt_raw),
    }
    for key, value in expected_ledger.items():
        if ledger.get(key) != value:
            raise Stage5SubtitleContractError(f"release ledger {key} gate failed")
    for key in _DEGRADED_COUNT_GATES:
        if type(ledger.get(key)) is not int or ledger[key] != gates[key]:
            raise Stage5SubtitleContractError(f"release ledger/gates drift for {key}")
    actual_metrics = _degraded_srt_metrics(srt_raw)
    expected_metrics = (
        gates["cue_count"],
        gates["non_positive_duration_count"],
        gates["overlap_count"],
    )
    if actual_metrics != expected_metrics:
        raise Stage5SubtitleContractError("degraded release actual SRT metrics drift")
    if (
        manifest.get("schema_version") != 1
        or manifest.get("contract") != _DEGRADED_EXPORT_CONTRACT
        or manifest.get("episode_id") != episode_id
        or manifest.get("provenance_status") != _DEGRADED_PROVENANCE
    ):
        raise Stage5SubtitleContractError("export manifest contract/status drift")
    try:
        canonical_srt = srt_path.relative_to(manifest_path.parent).as_posix()
        canonical_ledger = ledger_path.relative_to(manifest_path.parent).as_posix()
    except ValueError as exc:
        raise Stage5SubtitleContractError("release artifacts escape export bundle") from exc
    if manifest.get("canonical_release_srt") != canonical_srt or manifest.get(
        "canonical_release_srt_sha256"
    ) != _sha256(srt_raw):
        raise Stage5SubtitleContractError("export manifest canonical release SRT drift")
    files = manifest.get("files")
    if not isinstance(files, list) or manifest.get("file_count") != len(files):
        raise Stage5SubtitleContractError("export manifest files are invalid")
    entries: dict[str, dict[str, object]] = {}
    for item in files:
        if not isinstance(item, dict) or set(item) != {"path", "sha256", "size_bytes"}:
            raise Stage5SubtitleContractError("export manifest file entry schema drift")
        path_value = item.get("path")
        if not isinstance(path_value, str) or path_value in entries:
            raise Stage5SubtitleContractError("export manifest file paths are invalid")
        entries[path_value] = item
    expected_entries = {
        canonical_srt: (_sha256(srt_raw), len(srt_raw)),
        canonical_ledger: (_sha256(ledger_raw), len(ledger_raw)),
    }
    for path_value, (expected_hash, expected_size) in expected_entries.items():
        entry = entries.get(path_value)
        if entry is None or (entry.get("sha256"), entry.get("size_bytes")) != (
            expected_hash,
            expected_size,
        ):
            raise Stage5SubtitleContractError("export manifest release entry drift")
    return Stage5DegradedReleaseHandoff(
        srt_path=srt_path,
        handoff_path=handoff_path,
        release_ledger_path=ledger_path,
        export_manifest_path=manifest_path,
        episode_id=episode_id,
        provenance_status=_DEGRADED_PROVENANCE,
        srt_sha256=_sha256(srt_raw),
        handoff_sha256=_sha256(handoff_raw),
        release_ledger_sha256=_sha256(ledger_raw),
        export_manifest_sha256=_sha256(manifest_raw),
    )


def select_stage5_subtitle(
    *,
    episode_root: str | Path,
    legacy_v1: bool = False,
    subtitle_release_handoff: str | Path | None = None,
    degraded_release_handoff: str | Path | None = None,
) -> Stage5SubtitleSelection:
    """Select official Memo Dual-Audit by default; legacy modes require opt-in."""

    root = Path(episode_root).resolve()
    if subtitle_release_handoff is not None:
        if legacy_v1 or degraded_release_handoff is not None:
            raise Stage5SubtitleContractError(
                "--subtitle-release-handoff cannot be combined with degraded or legacy identity"
            )
        handoff = _open_memo_dual_audit_release_handoff(
            root,
            subtitle_release_handoff,
        )
        return Stage5SubtitleSelection(
            mode="memo-dual-audit-v1",
            srt_path=handoff.srt_path,
            handoff=handoff,
        )
    if degraded_release_handoff is not None:
        if legacy_v1:
            raise Stage5SubtitleContractError(
                "--degraded-release-handoff cannot be combined with legacy identity"
            )
        handoff = _open_degraded_release_handoff(root, degraded_release_handoff)
        return Stage5SubtitleSelection(
            mode="degraded-dual-asr-v1",
            srt_path=handoff.srt_path,
            handoff=handoff,
        )
    if legacy_v1:
        srt_path = root / "transcript.srt"
        if not srt_path.is_file():
            raise FileNotFoundError(f"legacy transcript does not exist: {srt_path}")
        return Stage5SubtitleSelection(
            mode="legacy-v1",
            srt_path=srt_path,
            handoff=None,
        )

    handoff = _open_memo_dual_audit_release_handoff(
        root,
        _MEMO_DUAL_AUDIT_DEFAULT_HANDOFF,
    )
    return Stage5SubtitleSelection(
        mode="memo-dual-audit-v1",
        srt_path=handoff.srt_path,
        handoff=handoff,
    )


__all__ = [
    "Stage5DegradedReleaseHandoff",
    "Stage5MemoDualAuditReleaseHandoff",
    "Stage5SubtitleContractError",
    "Stage5SubtitleRequest",
    "Stage5SubtitleSelection",
    "select_stage5_subtitle",
]
