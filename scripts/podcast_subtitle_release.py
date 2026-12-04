#!/usr/bin/env python3
"""Materialize the production Memo Dual-Audit subtitle release.

The runner is deliberately independent from the legacy deep-checkpoint module.
It consumes sealed evidence,
freshly replays the two text audits plus arbitration, verifies dual-ASR coverage
for the unresolved components, and commits a release plus Stage 5 handoff.

Two audio adjudication versions coexist (ADR-063 amendment 2026-12-04):

- v1 (``memo-dual-audit-release-v1``): only major-risk components get audio and
  a candidate is accepted on exact text equality.  Already-finished episodes
  keep replaying through this path unchanged.
- v2 (``memo-dual-audit-release-v2``): every unresolved component gets Faster +
  Qwen audio, both engines are compared through a Simplified-to-Traditional
  tolerant match, and Memo text that no source supports is kept but flagged for
  human review instead of shipping silently.  Requests without an
  ``audio_reading`` input (the one finished 2026-12-04 v2 episode) replay here.
- v3 (``memo-dual-audit-release-v3``, default for new episodes): the same v2 audio
  decisions plus (a) a flagged single-cue item shows its dual-ASR-closest audit
  candidate instead of the known-wrong Memo text (still marked for review), and
  (b) Reader C — an agent that reads every non-accepted component with both
  engines' full clip transcripts — may replace the text, but only at ``high``
  confidence and only when at least one engine actually heard the reading.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import importlib.metadata
import io
import json
import os
import sys
import tempfile
import unicodedata
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from agents.brook.podcast_subtitles.adapters.memo_recognition import (  # noqa: E402
    MemoExecutionReceiptRefV1,
)
from agents.brook.podcast_subtitles.hashing import (  # noqa: E402
    measure_regular_file,
)
from agents.brook.podcast_subtitles.memo_bundled_runner import (  # noqa: E402
    MemoBundledRunnerRequest,
    load_memo_bundled_runner_execution_receipt,
    load_verified_memo_bundled_runner_execution,
)
from agents.brook.podcast_subtitles.ports import (  # noqa: E402
    AdapterInputError,
    AdapterIntegrityError,
)
from scripts.podcast_subtitle_v2_simple_step7 import (  # noqa: E402
    SimpleStep7Error,
    _parse_srt,
    _render_srt,
    apply_official_arbitration,
)

RELEASE_CONTRACT = "podcast-subtitle-memo-dual-audit-release-v1"
EXPORT_CONTRACT = "podcast-subtitle-memo-dual-audit-release-export-v1"
REQUEST_CONTRACT = "podcast-subtitle-memo-dual-audit-release-request-v1"
STATUS_CONTRACT = "podcast-subtitle-memo-dual-audit-release-status-v1"
STAGE5_HANDOFF_CONTRACT = "podcast-subtitle-stage5-memo-dual-audit-handoff-v1"
AUDIO_DECISIONS_CONTRACT = "podcast-subtitle-memo-dual-audit-audio-decisions-v1"
ASR_EVIDENCE_CONTRACT = "podcast-subtitle-memo-dual-audit-asr-evidence-v1"
ASR_RAW_RESULT_CONTRACT = "podcast-subtitle-memo-dual-audit-asr-raw-result-v1"
ASR_PROVIDER_OUTPUT_CONTRACT = "podcast-subtitle-memo-dual-audit-asr-provider-output-v1"
MAJOR_AUDIO_PLAN_CONTRACT = "podcast-subtitle-memo-dual-audit-major-audio-plan-v1"
MAJOR_ASR_RUN_CONTRACT = "podcast-subtitle-memo-dual-audit-major-asr-run-v1"
DEFAULT_MAJOR_AUDIO_PLAN = "subtitle-work/memo-dual-audit-v1/major-audio/plan.json"
POLICY_VERSION = "memo-dual-audit-release-v1"
POLICY_VERSION_V2 = "memo-dual-audit-release-v2"
POLICY_VERSION_V3 = "memo-dual-audit-release-v3"
AUDIO_READING_CONTRACT = "podcast-subtitle-memo-dual-audit-audio-reading-v1"
AUDIO_READING_INPUT_CONTRACT = "podcast-subtitle-memo-dual-audit-audio-reading-input-v1"
DEFAULT_AUDIO_READING_INPUT = "subtitle-work/memo-dual-audit-v1/audio-reading-input.json"
AUDIO_READING_NEIGHBOUR_RADIUS = 3

_REQUIRED_INPUT_ROLES = (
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
)
# Optional request roles.  A request that declares ``audio_reading`` is a v3
# release and must wait for Reader C; one that does not replays as v1/v2.
_OPTIONAL_INPUT_ROLES = ("audio_reading",)
_ALL_INPUT_ROLES = (*_REQUIRED_INPUT_ROLES, *_OPTIONAL_INPUT_ROLES)

_PHASE_ROLES = (
    ("awaiting_normalized_audio", _REQUIRED_INPUT_ROLES[:2]),
    ("awaiting_memo_acceptance", _REQUIRED_INPUT_ROLES[2:6]),
    ("awaiting_text_audits", _REQUIRED_INPUT_ROLES[6:8]),
    ("awaiting_arbitration", _REQUIRED_INPUT_ROLES[8:15]),
    ("awaiting_major_dual_asr", _REQUIRED_INPUT_ROLES[15:]),
    ("awaiting_audio_reading", _OPTIONAL_INPUT_ROLES),
)

_AUDIO_DECISIONS = frozenset({"accept_replacement", "retain_memo_original"})
_AUDIO_REASON_CODES = frozenset(
    {
        "dual_asr_consensus",
        "dual_asr_consensus_plus_reference",
        "dual_asr_conflict",
        "dual_asr_unresolved",
    }
)
# v2: one fixed reason per decision, so a decision can never carry a stale reason.
_AUDIO_V2_REASON_BY_DECISION = {
    "accept_replacement": "dual_asr_consensus",
    "flag_for_review": "memo_unsupported",
    "retain_memo_original": "dual_asr_conflict",
}
# v3 adds the Reader C decision; the other three keep their v2 meaning.
_AUDIO_V3_REASON_BY_DECISION = {
    "accept_replacement": "dual_asr_consensus",
    "accept_audio_reading": "reader_high_confidence",
    "flag_for_review": "memo_unsupported",
    "retain_memo_original": "dual_asr_conflict",
}
_READING_CONFIDENCES = ("high", "medium", "low")
# Hesitation characters that ASR engines and Memo transcribe inconsistently; they
# carry no lexical content, so they never count for or against a reading.
_ASR_FILLER_CHARACTERS = frozenset("嗯呃啊哦喔欸誒齁")

RELEASE_POLICY_V1 = {
    "primary_text_authority": "accepted Memo large-v2",
    "text_correction": "two independent audits plus strict arbitration",
    "major_risk_audio": "Faster plus Qwen dual-ASR evidence required",
    "major_conflict": "retain Memo text",
    "nonmajor_unresolved": "retain Memo text",
}
RELEASE_POLICY_V2 = {
    "primary_text_authority": "accepted Memo large-v2",
    "text_correction": "two independent audits plus strict arbitration",
    "unresolved_audio": (
        "Faster plus Qwen dual-ASR evidence required for every unresolved component"
    ),
    "audio_acceptance": (
        "replace Memo only when both engines prefer the same audit candidate (s2tw tolerant match)"
    ),
    "memo_unsupported": (
        "both audits flagged and neither engine supports Memo: keep Memo text, "
        "flag for human review"
    ),
    "otherwise": "retain Memo text",
}
RELEASE_POLICY_V3 = {
    "primary_text_authority": "accepted Memo large-v2",
    "text_correction": "two independent audits plus strict arbitration",
    "unresolved_audio": (
        "Faster plus Qwen dual-ASR evidence required for every unresolved component"
    ),
    "audio_acceptance": (
        "replace Memo only when both engines prefer the same audit candidate (s2tw tolerant match)"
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
}


class SubtitleReleaseError(ValueError):
    """A sealed input or destination violated the release contract."""


@dataclass(frozen=True, slots=True)
class FileRef:
    path: str
    sha256: str | None
    size_bytes: int | None


@dataclass(frozen=True, slots=True)
class ReleaseRequest:
    request_path: Path
    root: Path
    episode_id: str
    output_directory: str
    refs: Mapping[str, FileRef]


@dataclass(frozen=True, slots=True)
class ReleaseBundle:
    release_srt: bytes
    release_ledger: bytes
    export_manifest: bytes
    stage5_handoff: bytes


_DEFAULT_INPUT_PATHS = {
    "normalized_audio": "normalized.wav",
    "normalized_handoff": "normalized-handoff.v1.json",
    "memo_srt": "subtitle-v2/memo-recognition.composite.execution.srt",
    "memo_recognition_evidence": "subtitle-v2/memo-recognition.v1.json",
    "memo_recognition_acceptance": "subtitle-v2/memo-recognition-acceptance.v1.json",
    "memo_cue_acceptance": "subtitle-v2/memo-cue-acceptance.v1.json",
    "text_audit_a": "subtitle-work/memo-dual-audit-v1/audit-a.json",
    "text_audit_b": "subtitle-work/memo-dual-audit-v1/audit-b.json",
    "base_corrected_srt": "subtitle-work/memo-dual-audit-v1/base-corrected.srt",
    "base_consensus_ledger": ("subtitle-work/memo-dual-audit-v1/base-consensus-ledger.json"),
    "base_needs_audio": "subtitle-work/memo-dual-audit-v1/base-needs-audio.json",
    "arbitration": "subtitle-work/memo-dual-audit-v1/arbitration.json",
    "text_corrected_srt": "subtitle-work/memo-dual-audit-v1/text-corrected.srt",
    "text_arbitration_ledger": ("subtitle-work/memo-dual-audit-v1/text-arbitration-ledger.json"),
    "unresolved_components": ("subtitle-work/memo-dual-audit-v1/unresolved-components.json"),
    "audio_decisions": "subtitle-work/memo-dual-audit-v1/audio-decisions.json",
    "audio_reading": "subtitle-work/memo-dual-audit-v1/audio-reading.json",
}


def _canonical_bytes(value: object) -> bytes:
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _is_sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _strict_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise SubtitleReleaseError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _load_json(raw: bytes, *, label: str) -> dict[str, Any]:
    try:
        value = json.loads(
            raw.decode("utf-8-sig"),
            object_pairs_hook=_strict_object,
            parse_constant=lambda token: (_ for _ in ()).throw(
                SubtitleReleaseError(f"{label} contains invalid constant: {token}")
            ),
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SubtitleReleaseError(f"{label} is not valid UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise SubtitleReleaseError(f"{label} must be a JSON object")
    return value


def _require_keys(
    value: Mapping[str, object],
    *,
    label: str,
    required: set[str],
    optional: set[str] = frozenset(),
) -> None:
    missing = required - value.keys()
    unknown = value.keys() - required - optional
    if missing:
        raise SubtitleReleaseError(f"{label} missing keys: {sorted(missing)}")
    if unknown:
        raise SubtitleReleaseError(f"{label} has unknown keys: {sorted(unknown)}")


def _relative_path(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SubtitleReleaseError(f"{label} must be a non-empty relative path")
    candidate = Path(value)
    if candidate.is_absolute() or candidate.drive or ".." in candidate.parts:
        raise SubtitleReleaseError(f"{label} escapes the request root")
    normalized = candidate.as_posix()
    if normalized in {"", "."}:
        raise SubtitleReleaseError(f"{label} must name a file or directory")
    return normalized


def _resolve(root: Path, relative: str, *, label: str) -> Path:
    candidate = (root / Path(relative)).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise SubtitleReleaseError(f"{label} escapes the request root") from exc
    return candidate


def _file_ref(value: object, *, label: str) -> FileRef:
    if not isinstance(value, dict):
        raise SubtitleReleaseError(f"{label} must be an object")
    _require_keys(
        value,
        label=label,
        required={"path", "sha256", "size_bytes"},
    )
    path = _relative_path(value["path"], label=f"{label}.path")
    digest = value["sha256"]
    size = value["size_bytes"]
    if digest is not None:
        if not isinstance(digest, str) or len(digest) != 64:
            raise SubtitleReleaseError(f"{label}.sha256 must be null or SHA-256")
        try:
            int(digest, 16)
        except ValueError as exc:
            raise SubtitleReleaseError(f"{label}.sha256 must be hexadecimal") from exc
        digest = digest.lower()
    if size is not None and (not isinstance(size, int) or isinstance(size, bool) or size < 0):
        raise SubtitleReleaseError(f"{label}.size_bytes must be null or non-negative")
    if (digest is None) != (size is None):
        raise SubtitleReleaseError(f"{label} hash and size must be sealed together")
    return FileRef(path=path, sha256=digest, size_bytes=size)


def load_request(path: Path) -> ReleaseRequest:
    request_path = path.resolve()
    root = request_path.parent.resolve()
    payload = _load_json(request_path.read_bytes(), label="release request")
    _require_keys(
        payload,
        label="release request",
        required={
            "schema_version",
            "contract",
            "episode_id",
            "output_directory",
            "inputs",
        },
    )
    if payload["schema_version"] != 1 or payload["contract"] != REQUEST_CONTRACT:
        raise SubtitleReleaseError("unsupported release request contract")
    episode_id = payload["episode_id"]
    if not isinstance(episode_id, str) or not episode_id.strip():
        raise SubtitleReleaseError("episode_id must be non-empty")
    if episode_id != root.name:
        raise SubtitleReleaseError("episode_id must exactly match the episode directory")
    output_directory = _relative_path(payload["output_directory"], label="output_directory")
    inputs = payload["inputs"]
    if not isinstance(inputs, dict):
        raise SubtitleReleaseError("release request inputs must be an object")
    missing = set(_REQUIRED_INPUT_ROLES) - inputs.keys()
    unknown = inputs.keys() - set(_ALL_INPUT_ROLES)
    if missing:
        raise SubtitleReleaseError(f"release request missing inputs: {sorted(missing)}")
    if unknown:
        raise SubtitleReleaseError(f"release request has unknown inputs: {sorted(unknown)}")
    refs = {
        role: _file_ref(inputs[role], label=f"inputs.{role}")
        for role in _ALL_INPUT_ROLES
        if role in inputs
    }
    _resolve(root, output_directory, label="output_directory")
    return ReleaseRequest(
        request_path=request_path,
        root=root,
        episode_id=episode_id,
        output_directory=output_directory,
        refs=refs,
    )


def _request_roles(request: ReleaseRequest) -> tuple[str, ...]:
    """Roles this request declares, in canonical phase order."""

    return tuple(role for role in _ALL_INPUT_ROLES if role in request.refs)


def _has_audio_reading(request: ReleaseRequest) -> bool:
    return "audio_reading" in request.refs


def _read_ref(request: ReleaseRequest, role: str) -> bytes:
    ref = request.refs[role]
    if ref.sha256 is None or ref.size_bytes is None:
        raise SubtitleReleaseError(f"unsealed input: {role}")
    path = _resolve(request.root, ref.path, label=f"inputs.{role}.path")
    try:
        payload = path.read_bytes()
    except FileNotFoundError as exc:
        raise SubtitleReleaseError(f"missing sealed input: {role}") from exc
    if len(payload) != ref.size_bytes or _sha256(payload) != ref.sha256:
        raise SubtitleReleaseError(f"sealed input drift: {role}")
    return payload


def _missing_inputs(request: ReleaseRequest) -> list[str]:
    missing: list[str] = []
    for role in _request_roles(request):
        path = _resolve(request.root, request.refs[role].path, label=role)
        ref = request.refs[role]
        if not path.is_file() or ref.sha256 is None or ref.size_bytes is None:
            missing.append(role)
    return missing


def _ref_payload(ref: FileRef) -> dict[str, object]:
    return {"path": ref.path, "sha256": ref.sha256, "size_bytes": ref.size_bytes}


def init_request(
    episode_root: Path,
    *,
    episode_id: str,
    request_path: Path | None = None,
    overrides: Sequence[str] = (),
    audio_reading: bool = True,
) -> Path:
    """Write a resumable request.

    ``audio_reading=True`` (default) declares the Reader C input, making the
    episode a v3 release; ``False`` reproduces the pre-v3 role set for replaying
    v1/v2 episodes.
    """

    root = episode_root.resolve()
    if not root.is_dir():
        raise SubtitleReleaseError("episode root does not exist")
    if not episode_id.strip():
        raise SubtitleReleaseError("episode_id must be non-empty")
    if episode_id != root.name:
        raise SubtitleReleaseError("episode_id must exactly match the episode directory")
    paths = dict(_DEFAULT_INPUT_PATHS)
    for override in overrides:
        role, separator, relative = override.partition("=")
        if separator != "=" or role not in paths:
            raise SubtitleReleaseError("--path must use a known ROLE=RELATIVE_PATH")
        paths[role] = _relative_path(relative, label=f"--path {role}")
    roles = _ALL_INPUT_ROLES if audio_reading else _REQUIRED_INPUT_ROLES
    if not audio_reading and any(
        override.partition("=")[0] == "audio_reading" for override in overrides
    ):
        raise SubtitleReleaseError("--path audio_reading needs a request with audio reading")
    inputs: dict[str, object] = {}
    for role in roles:
        relative = paths[role]
        path = _resolve(root, relative, label=role)
        if path.is_file():
            raw = path.read_bytes()
            digest, size = _sha256(raw), len(raw)
        else:
            digest, size = None, None
        inputs[role] = {"path": relative, "sha256": digest, "size_bytes": size}
    payload = _canonical_bytes(
        {
            "schema_version": 1,
            "contract": REQUEST_CONTRACT,
            "episode_id": episode_id,
            "output_directory": "subtitle-release/memo-dual-audit-v1",
            "inputs": inputs,
        }
    )
    destination = (
        request_path.resolve()
        if request_path is not None
        else root / "subtitle-release-request.v1.json"
    )
    if destination.parent != root:
        raise SubtitleReleaseError("request path must be directly inside episode root")
    _write_atomic(destination, payload)
    return destination


def seal_request(path: Path) -> ReleaseRequest:
    request = load_request(path)
    inputs: dict[str, object] = {}
    for role, ref in request.refs.items():
        input_path = _resolve(request.root, ref.path, label=role)
        if input_path.is_file():
            raw = input_path.read_bytes()
            digest, size = _sha256(raw), len(raw)
        else:
            digest, size = None, None
        inputs[role] = {"path": ref.path, "sha256": digest, "size_bytes": size}
    payload = _canonical_bytes(
        {
            "schema_version": 1,
            "contract": REQUEST_CONTRACT,
            "episode_id": request.episode_id,
            "output_directory": request.output_directory,
            "inputs": inputs,
        }
    )
    if path.read_bytes() != payload:
        # The plan/request is mutable only before the terminal bundle exists.
        if any(output.exists() for output in _output_paths(request).values()):
            raise SubtitleReleaseError("cannot reseal request after release output exists")
        _replace_atomic(path, payload)
    return load_request(path)


def _component_cues(value: object, *, label: str, cue_count: int) -> tuple[int, ...]:
    if not isinstance(value, list) or not value:
        raise SubtitleReleaseError(f"{label} must be a non-empty cue list")
    if any(not isinstance(item, int) or isinstance(item, bool) for item in value):
        raise SubtitleReleaseError(f"{label} contains a non-integer cue")
    cues = tuple(value)
    if tuple(sorted(set(cues))) != cues:
        raise SubtitleReleaseError(f"{label} must be sorted and unique")
    if cues[0] < 1 or cues[-1] > cue_count:
        raise SubtitleReleaseError(f"{label} is outside the source SRT")
    if cues != tuple(range(cues[0], cues[-1] + 1)):
        raise SubtitleReleaseError(f"{label} must be contiguous")
    return cues


def _unresolved_population(
    raw: bytes, *, cue_count: int
) -> tuple[dict[tuple[int, ...], Mapping[str, Any]], dict[tuple[int, ...], Mapping[str, Any]]]:
    payload = _load_json(raw, label="unresolved components")
    items = payload.get("items")
    if not isinstance(items, list):
        raise SubtitleReleaseError("unresolved components items must be an array")
    if payload.get("item_count") != len(items):
        raise SubtitleReleaseError("unresolved component count mismatch")
    major: dict[tuple[int, ...], Mapping[str, Any]] = {}
    nonmajor: dict[tuple[int, ...], Mapping[str, Any]] = {}
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise SubtitleReleaseError(f"unresolved item {index} must be an object")
        decision = item.get("arbitration", item)
        if not isinstance(decision, dict):
            raise SubtitleReleaseError(f"unresolved item {index} arbitration must be an object")
        cues = _component_cues(
            decision.get("cue_numbers"),
            label=f"unresolved item {index}",
            cue_count=cue_count,
        )
        target = major if decision.get("major_risk") is True else nonmajor
        if cues in major or cues in nonmajor:
            raise SubtitleReleaseError("duplicate unresolved cue component")
        target[cues] = item
    return major, nonmajor


def _evidence_ref(request: ReleaseRequest, value: object, *, label: str) -> tuple[FileRef, bytes]:
    ref = _file_ref(value, label=label)
    path = _resolve(request.root, ref.path, label=f"{label}.path")
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise SubtitleReleaseError(f"missing major audio evidence: {label}") from exc
    if len(raw) != ref.size_bytes or _sha256(raw) != ref.sha256:
        raise SubtitleReleaseError(f"major audio evidence drift: {label}")
    return ref, raw


def _validate_model_evidence(
    request: ReleaseRequest,
    value: object,
    *,
    label: str,
    expected_family: str,
    component_id: str,
    component: tuple[int, ...],
    target_start_ms: int,
    target_end_ms: int,
    normalized_audio_sha256: str,
    normalized_audio_size_bytes: int,
) -> dict[str, object]:
    if not isinstance(value, dict):
        raise SubtitleReleaseError(f"{label} must be an object")
    _require_keys(value, label=label, required={"file"})
    ref, raw = _evidence_ref(request, value["file"], label=f"{label}.file")
    evidence = _load_json(raw, label=label)
    _require_keys(
        evidence,
        label=label,
        required={
            "schema_version",
            "contract",
            "episode_id",
            "component_id",
            "cue_numbers",
            "normalized_audio",
            "clip",
            "target",
            "engine",
            "raw_result",
            "execution",
            "recognition",
        },
    )
    if evidence["schema_version"] != 1 or evidence["contract"] != ASR_EVIDENCE_CONTRACT:
        raise SubtitleReleaseError(f"{label} has unsupported evidence contract")
    if evidence["episode_id"] != request.episode_id:
        raise SubtitleReleaseError(f"{label} belongs to another episode")
    if evidence["component_id"] != component_id or evidence["cue_numbers"] != list(component):
        raise SubtitleReleaseError(f"{label} belongs to another component")
    normalized = evidence["normalized_audio"]
    if not isinstance(normalized, dict) or normalized != {
        "sha256": normalized_audio_sha256,
        "size_bytes": normalized_audio_size_bytes,
    }:
        raise SubtitleReleaseError(f"{label} normalized audio binding failed")
    target = evidence["target"]
    if not isinstance(target, dict) or target != {
        "start_ms": target_start_ms,
        "end_ms": target_end_ms,
    }:
        raise SubtitleReleaseError(f"{label} target window differs from exact cues")
    clip = evidence["clip"]
    if not isinstance(clip, dict):
        raise SubtitleReleaseError(f"{label}.clip must be an object")
    _require_keys(
        clip,
        label=f"{label}.clip",
        required={"file", "start_ms", "end_ms", "pcm"},
    )
    clip_ref, clip_raw = _evidence_ref(request, clip["file"], label=f"{label}.clip.file")
    clip_start, clip_end = clip["start_ms"], clip["end_ms"]
    if (
        not isinstance(clip_start, int)
        or isinstance(clip_start, bool)
        or not isinstance(clip_end, int)
        or isinstance(clip_end, bool)
        or clip_start < 0
        or clip_end <= clip_start
        or clip_start > target_start_ms
        or clip_end < target_end_ms
    ):
        raise SubtitleReleaseError(f"{label} clip window does not cover target")
    pcm = _validate_source_clip(
        normalized_raw=_read_ref(request, "normalized_audio"),
        clip_raw=clip_raw,
        clip_start_ms=clip_start,
        clip_end_ms=clip_end,
    )
    if (
        pcm["channels"] not in {1, 2}
        or pcm["sample_rate_hz"] < 8_000
        or pcm["sample_width_bytes"] not in {2, 3}
        or pcm["frame_count"] <= 0
        or clip["pcm"] != pcm
    ):
        raise SubtitleReleaseError(f"{label} PCM identity mismatch")
    duration_ms = round(pcm["frame_count"] * 1000 / pcm["sample_rate_hz"])
    if abs(duration_ms - (clip_end - clip_start)) > 2:
        raise SubtitleReleaseError(f"{label} clip duration differs from window")
    engine = evidence["engine"]
    if not isinstance(engine, dict):
        raise SubtitleReleaseError(f"{label}.engine must be an object")
    _require_keys(
        engine,
        label=f"{label}.engine",
        required={"family", "model", "revision", "adapter", "runtime"},
    )
    if engine["family"] != expected_family:
        raise SubtitleReleaseError(f"{label} has wrong ASR family")
    for field in ("model", "revision", "adapter", "runtime"):
        if not isinstance(engine[field], str) or not engine[field].strip():
            raise SubtitleReleaseError(f"{label}.engine.{field} must be non-empty")
    if len(engine["revision"]) != 40 or any(
        character not in "0123456789abcdef" for character in engine["revision"].lower()
    ):
        raise SubtitleReleaseError(f"{label}.engine.revision is not an immutable commit")
    identity = f"{engine['model']} {engine['adapter']}".casefold()
    required_identity = "faster-whisper" if expected_family == "faster" else "qwen3-asr"
    if required_identity not in identity:
        raise SubtitleReleaseError(f"{label} has wrong model family identity")
    raw_ref, raw_result_raw = _evidence_ref(
        request, evidence["raw_result"], label=f"{label}.raw_result"
    )
    raw_result = _load_json(raw_result_raw, label=f"{label}.raw_result")
    _require_keys(
        raw_result,
        label=f"{label}.raw_result",
        required={
            "schema_version",
            "contract",
            "episode_id",
            "component_id",
            "engine_family",
            "completed",
            "exit_code",
            "provider_output",
            "transcript",
            "segments",
        },
    )
    if (
        raw_result["schema_version"] != 1
        or raw_result["contract"] != ASR_RAW_RESULT_CONTRACT
        or raw_result["episode_id"] != request.episode_id
        or raw_result["component_id"] != component_id
        or raw_result["engine_family"] != expected_family
        or raw_result["completed"] is not True
        or raw_result["exit_code"] != 0
    ):
        raise SubtitleReleaseError(f"{label} raw execution did not complete correctly")
    transcript, segments = raw_result["transcript"], raw_result["segments"]
    provider_ref, provider_raw = _evidence_ref(
        request,
        raw_result["provider_output"],
        label=f"{label}.raw_result.provider_output",
    )
    if not isinstance(transcript, str):
        raise SubtitleReleaseError(f"{label} raw transcript is empty")
    if not isinstance(segments, list):
        raise SubtitleReleaseError(f"{label} raw recognition segments are empty")
    # Same rule as the evidence builder: a completed engine that heard silence is a
    # real observation and stays auditable; only an inconsistent pair is malformed.
    if bool(transcript.strip()) != bool(segments):
        raise SubtitleReleaseError(f"{label} raw transcript and segments disagree")
    for index, segment in enumerate(segments):
        if not isinstance(segment, dict) or set(segment) != {
            "start_ms",
            "end_ms",
            "text",
        }:
            raise SubtitleReleaseError(f"{label} raw segment {index} is malformed")
        if (
            not isinstance(segment["start_ms"], int)
            or not isinstance(segment["end_ms"], int)
            or segment["start_ms"] < 0
            or segment["end_ms"] <= segment["start_ms"]
            or segment["end_ms"] > clip_end - clip_start + 2
            or not isinstance(segment["text"], str)
            or not segment["text"].strip()
        ):
            raise SubtitleReleaseError(f"{label} raw segment {index} is invalid")
    provider = _load_json(provider_raw, label=f"{label}.provider_output")
    _require_keys(
        provider,
        label=f"{label}.provider_output",
        required={
            "schema_version",
            "contract",
            "episode_id",
            "component_id",
            "engine",
            "clip",
            "completed",
            "exit_code",
            "transcript",
            "segments",
            "provider_result",
        },
    )
    if (
        provider["schema_version"] != 1
        or provider["contract"] != ASR_PROVIDER_OUTPUT_CONTRACT
        or provider["episode_id"] != request.episode_id
        or provider["component_id"] != component_id
        or provider["engine"] != engine
        or provider["clip"] != _ref_payload(clip_ref)
        or provider["completed"] is not True
        or provider["exit_code"] != 0
        or provider["transcript"] != transcript
        or provider["segments"] != segments
    ):
        raise SubtitleReleaseError(f"{label} provider output differs from recognition")
    execution = evidence["execution"]
    if execution != {"completed": True, "exit_code": 0}:
        raise SubtitleReleaseError(f"{label} execution receipt is incomplete")
    recognition = evidence["recognition"]
    if recognition != {
        "text": transcript,
        "segments": segments,
        "raw_result_sha256": _sha256(raw_result_raw),
    }:
        raise SubtitleReleaseError(f"{label} recognition differs from raw result")
    relative_target_start = target_start_ms - clip_start
    relative_target_end = target_end_ms - clip_start
    target_observation = "".join(
        segment["text"]
        for segment in segments
        if segment["end_ms"] > relative_target_start and segment["start_ms"] < relative_target_end
    )
    # An empty observation is kept, not refused.  It means this engine heard no speech
    # over the target window, which `_dual_asr_supported_candidate` turns into
    # retain-Memo.  Refusing it here deadlocked the whole release instead
    # (2026-09-10, 20260721 呂冠緯: Memo hallucinated four cues over the post-interview
    # room tone, the audits filed them major, and there was nothing to hear).
    return {
        "file": _ref_payload(ref),
        "clip": _ref_payload(clip_ref),
        "raw_result": _ref_payload(raw_ref),
        "provider_output": _ref_payload(provider_ref),
        "engine": engine,
        "target_observation": target_observation,
    }


def _validate_acceptance_worker_audits(
    request: ReleaseRequest,
    receipt: Mapping[str, Any],
    *,
    kind: str,
    expected: Mapping[str, object],
) -> None:
    contract = (
        "memo-recognition-worker-audit-v1" if kind == "recognition" else "memo-cue-worker-audit-v1"
    )
    if receipt.get("episode_id") != request.episode_id:
        raise SubtitleReleaseError(f"Memo {kind} acceptance belongs to another episode")
    refs = receipt.get("agent_audits")
    if not isinstance(refs, list) or len(refs) != 2:
        raise SubtitleReleaseError(f"Memo {kind} acceptance requires two worker audits")
    workers: set[str] = set()
    common = {
        "schema_version",
        "contract",
        "episode_id",
        "worker_id",
        "normalized_audio_sha256",
        "normalized_audio_size_bytes",
        "source_export_sha256",
        "source_export_size_bytes",
        "review_manifest_sha256",
        "reviewed_item_count",
        "qc_passed",
        "accepted",
        "unresolved_findings",
    }
    required = common | (
        {"token_export_sha256", "memo_execution_receipt_sha256"}
        if kind == "recognition"
        else {"recognition_manifest_sha256"}
    )
    for index, value in enumerate(refs):
        label = f"Memo {kind} worker audit {index}"
        if not isinstance(value, dict):
            raise SubtitleReleaseError(f"{label} reference must be an object")
        _require_keys(
            value,
            label=f"{label} reference",
            required={"contract", "worker_id", "path", "sha256", "size_bytes"},
        )
        if value["contract"] != contract:
            raise SubtitleReleaseError(f"{label} has wrong contract")
        ref, raw = _evidence_ref(
            request,
            {key: value[key] for key in ("path", "sha256", "size_bytes")},
            label=label,
        )
        audit = _load_json(raw, label=label)
        _require_keys(audit, label=label, required=required)
        worker_id = audit["worker_id"]
        mismatched = [
            key for key, expected_value in expected.items() if audit[key] != expected_value
        ]
        if (
            audit["schema_version"] != 1
            or audit["contract"] != contract
            or audit["episode_id"] != request.episode_id
            or value["worker_id"] != worker_id
            or ref.sha256 != value["sha256"]
            or not isinstance(worker_id, str)
            or not worker_id.strip()
            or audit["accepted"] is not True
            or audit["qc_passed"] is not True
            or audit["unresolved_findings"] != []
            or mismatched
        ):
            raise SubtitleReleaseError(f"{label} source/review binding failed: {mismatched}")
        workers.add(worker_id)
    if len(workers) != 2:
        raise SubtitleReleaseError(f"Memo {kind} audits are not independent")


def _resolve_execution_path(root: Path, value: str, *, label: str) -> Path:
    path = Path(value)
    if path.is_absolute() or path.drive or ".." in path.parts:
        raise SubtitleReleaseError(f"{label} must be an episode-relative path")
    resolved = (root / path).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise SubtitleReleaseError(f"{label} escapes the episode root") from exc
    return resolved


def _fresh_verify_memo_execution(
    request: ReleaseRequest, raw_ref: object
) -> MemoExecutionReceiptRefV1:
    try:
        ref = MemoExecutionReceiptRefV1.model_validate(raw_ref, strict=True)
        receipt_path = _resolve_execution_path(
            request.root, ref.path, label="Memo execution receipt"
        )
        input_wav = _resolve_execution_path(
            request.root, ref.input_wav_path, label="Memo execution input"
        )
        output_srt = _resolve_execution_path(
            request.root, ref.output_srt_path, label="Memo execution output"
        )
        stdout = _resolve_execution_path(
            request.root, ref.stdout_path, label="Memo execution stdout"
        )
        stderr = _resolve_execution_path(
            request.root, ref.stderr_path, label="Memo execution stderr"
        )
        if measure_regular_file(receipt_path) != (ref.sha256, ref.size_bytes):
            raise SubtitleReleaseError("Memo execution receipt bytes drifted")
        declaration = load_memo_bundled_runner_execution_receipt(receipt_path)
        verified = load_verified_memo_bundled_runner_execution(
            request=MemoBundledRunnerRequest(
                runner=Path(ref.runner_path),
                model=Path(ref.model_path),
                input_wav=input_wav,
                output_srt=output_srt,
                stdout_output=stdout,
                stderr_output=stderr,
                receipt_output=receipt_path,
                gpu=declaration.gpu,
                language=declaration.language,
                prompt=declaration.prompt,
                max_context=declaration.max_context,
                max_len=declaration.max_len,
            )
        )
    except SubtitleReleaseError:
        raise
    except (
        AdapterInputError,
        AdapterIntegrityError,
        OSError,
        TypeError,
        ValueError,
    ) as exc:
        raise SubtitleReleaseError(f"invalid Memo execution lineage: {exc}") from exc
    actual = {
        "contract": verified.contract,
        "path": ref.path,
        "runner_path": str(Path(ref.runner_path).resolve()),
        "model_path": str(Path(ref.model_path).resolve()),
        "input_wav_path": ref.input_wav_path,
        "output_srt_path": ref.output_srt_path,
        "stdout_path": ref.stdout_path,
        "stderr_path": ref.stderr_path,
        "sha256": ref.sha256,
        "size_bytes": ref.size_bytes,
        "runner_sha256": verified.runner_sha256,
        "model_sha256": verified.model_sha256,
        "input_wav_sha256": verified.input_wav_sha256,
        "output_srt_sha256": verified.output_srt_sha256,
        "stdout_sha256": verified.stdout_sha256,
        "stderr_sha256": verified.stderr_sha256,
        "exit_code": verified.exit_code,
    }
    actual_ref = MemoExecutionReceiptRefV1.model_validate(actual, strict=True)
    if actual_ref != ref:
        raise SubtitleReleaseError("Memo execution reference differs from fresh replay")
    return ref


def _validate_episode_bindings(
    request: ReleaseRequest, inputs: Mapping[str, bytes], memo_cue_count: int
) -> tuple[str, str]:
    handoff = _load_json(inputs["normalized_handoff"], label="normalized handoff")
    audio_digest = _sha256(inputs["normalized_audio"])
    if handoff.get("contract") != "normalized-audio-handoff-v1":
        raise SubtitleReleaseError("unsupported normalized handoff contract")
    if handoff.get("normalized_audio_sha256") != audio_digest or handoff.get(
        "normalized_audio_size_bytes"
    ) != len(inputs["normalized_audio"]):
        raise SubtitleReleaseError("normalized audio differs from handoff")
    memo_digest = _sha256(inputs["memo_srt"])
    recognition = _load_json(inputs["memo_recognition_evidence"], label="Memo recognition evidence")
    if recognition.get("contract") != "memo-recognition-evidence-v1":
        raise SubtitleReleaseError("unsupported Memo recognition evidence contract")
    if (
        recognition.get("normalized_audio_sha256") != audio_digest
        or recognition.get("normalized_audio_size_bytes") != len(inputs["normalized_audio"])
        or recognition.get("source_export_sha256") != memo_digest
        or recognition.get("source_export_size_bytes") != len(inputs["memo_srt"])
        or recognition.get("model") != "ggml-large-v2.bin"
        or recognition.get("memo_version") != "1.7.5"
        or recognition.get("unresolved_findings") != []
    ):
        raise SubtitleReleaseError("Memo recognition evidence binding failed")
    execution_ref = _fresh_verify_memo_execution(request, recognition.get("memo_execution_receipt"))
    if execution_ref.input_wav_sha256 != audio_digest:
        raise SubtitleReleaseError("Memo execution used another normalized audio file")
    if recognition.get("raw_source_export_sha256") is None:
        if execution_ref.output_srt_sha256 != memo_digest:
            raise SubtitleReleaseError("Memo SRT is not the sealed execution output")
    elif execution_ref.output_srt_sha256 != recognition.get("raw_source_export_sha256"):
        raise SubtitleReleaseError("Memo repaired source is not based on the execution output")
    if (
        not isinstance(recognition.get("tokens"), list)
        or len(recognition["tokens"]) != memo_cue_count
    ):
        raise SubtitleReleaseError("Memo recognition coverage differs from cue count")
    recognition_acceptance = _load_json(
        inputs["memo_recognition_acceptance"], label="Memo recognition acceptance"
    )
    cue_acceptance = _load_json(inputs["memo_cue_acceptance"], label="Memo cue acceptance")
    if (
        recognition_acceptance.get("contract") != "accepted-memo-recognition-v1"
        or recognition_acceptance.get("accepted") is not True
        or recognition_acceptance.get("normalized_handoff_manifest_sha256")
        != _sha256(inputs["normalized_handoff"])
        or recognition_acceptance.get("normalized_audio_sha256") != audio_digest
        or recognition_acceptance.get("source_export_sha256") != memo_digest
        or recognition_acceptance.get("source_export_size_bytes") != len(inputs["memo_srt"])
        or not _is_sha256(recognition_acceptance.get("review_manifest_sha256"))
        or not _is_sha256(recognition_acceptance.get("token_export_sha256"))
        or recognition_acceptance.get("reviewer") != "agent-quorum"
        or recognition_acceptance.get("unresolved_findings") != []
        or recognition_acceptance.get("memo_execution_receipt")
        != recognition.get("memo_execution_receipt")
    ):
        raise SubtitleReleaseError("Memo recognition acceptance binding failed")
    _validate_acceptance_worker_audits(
        request,
        recognition_acceptance,
        kind="recognition",
        expected={
            "normalized_audio_sha256": audio_digest,
            "normalized_audio_size_bytes": len(inputs["normalized_audio"]),
            "source_export_sha256": memo_digest,
            "source_export_size_bytes": len(inputs["memo_srt"]),
            "review_manifest_sha256": recognition_acceptance.get("review_manifest_sha256"),
            "token_export_sha256": recognition_acceptance.get("token_export_sha256"),
            "memo_execution_receipt_sha256": execution_ref.sha256,
            "reviewed_item_count": memo_cue_count,
        },
    )
    if (
        cue_acceptance.get("contract") != "accepted-memo-gui-srt-v1"
        or cue_acceptance.get("accepted") is not True
        or cue_acceptance.get("source_export_sha256") != memo_digest
        or cue_acceptance.get("source_export_size_bytes") != len(inputs["memo_srt"])
        or cue_acceptance.get("recognition_manifest_sha256")
        != _sha256(inputs["memo_recognition_evidence"])
        or not _is_sha256(cue_acceptance.get("review_manifest_sha256"))
        or cue_acceptance.get("reviewer") != "agent-quorum"
        or cue_acceptance.get("unresolved_findings") != []
    ):
        raise SubtitleReleaseError("Memo cue acceptance binding failed")
    _validate_acceptance_worker_audits(
        request,
        cue_acceptance,
        kind="cue",
        expected={
            "normalized_audio_sha256": audio_digest,
            "normalized_audio_size_bytes": len(inputs["normalized_audio"]),
            "source_export_sha256": memo_digest,
            "source_export_size_bytes": len(inputs["memo_srt"]),
            "review_manifest_sha256": cue_acceptance.get("review_manifest_sha256"),
            "recognition_manifest_sha256": _sha256(inputs["memo_recognition_evidence"]),
            "reviewed_item_count": memo_cue_count,
        },
    )
    return audio_digest, memo_digest


def _fresh_text_replay(
    inputs: Mapping[str, bytes], *, cue_count: int, episode_id: str
) -> tuple[bytes, bytes, bytes, tuple[str, str]]:
    audit_agents: list[str] = []
    for role in ("text_audit_a", "text_audit_b"):
        audit = _load_json(inputs[role], label=role)
        if audit.get("cues_reviewed") != cue_count:
            raise SubtitleReleaseError(f"{role} does not cover every Memo cue")
        agent = audit.get("agent")
        if not isinstance(agent, str) or not agent.strip():
            raise SubtitleReleaseError(f"{role} has no agent identity")
        audit_agents.append(agent)
    if audit_agents[0] == audit_agents[1]:
        raise SubtitleReleaseError("text audits must come from independent agents")
    try:
        replay = apply_official_arbitration(
            episode_id=episode_id,
            srt_bytes=inputs["memo_srt"],
            audit_a_bytes=inputs["text_audit_a"],
            audit_b_bytes=inputs["text_audit_b"],
            base_corrected_bytes=inputs["base_corrected_srt"],
            base_ledger_bytes=inputs["base_consensus_ledger"],
            base_needs_audio_bytes=inputs["base_needs_audio"],
            arbitration_bytes=inputs["arbitration"],
        )
    except SimpleStep7Error as exc:
        raise SubtitleReleaseError(f"fresh text audit replay failed: {exc}") from exc
    expected = (
        inputs["text_corrected_srt"],
        inputs["text_arbitration_ledger"],
        inputs["unresolved_components"],
    )
    if replay != expected:
        raise SubtitleReleaseError("sealed text audit outputs differ from fresh replay")
    return (*replay, (audit_agents[0], audit_agents[1]))


def _mapping_text(
    value: object, *, label: str, cues: tuple[int, ...], current: Mapping[int, str]
) -> dict[int, str]:
    if not isinstance(value, dict):
        raise SubtitleReleaseError(f"{label} must be an object")
    result: dict[int, str] = {}
    for key, text in value.items():
        try:
            cue = int(key)
        except (TypeError, ValueError) as exc:
            raise SubtitleReleaseError(f"{label} contains an invalid cue key") from exc
        if str(cue) != str(key) or cue not in cues:
            raise SubtitleReleaseError(f"{label} contains an out-of-component cue")
        if not isinstance(text, str) or not text or "\r" in text or "\n\n" in text:
            raise SubtitleReleaseError(f"{label} contains invalid SRT text")
        result[cue] = text
    if label.endswith("original") and result != {cue: current[cue] for cue in cues}:
        raise SubtitleReleaseError(f"{label} differs from text-audited SRT")
    return result


def _normalize_recognition_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return "".join(
        character
        for character in normalized
        if not character.isspace() and unicodedata.category(character)[0] not in {"P", "S"}
    )


def _audit_candidates(unresolved_item: Mapping[str, Any]) -> tuple[str, ...]:
    decision = unresolved_item.get("arbitration", unresolved_item)
    if not isinstance(decision, dict):
        raise SubtitleReleaseError("unresolved arbitration is malformed")
    candidates: list[str] = []
    for field in ("a_proposals", "b_proposals"):
        proposals = decision.get(field)
        if not isinstance(proposals, list) or any(
            value is not None and (not isinstance(value, str) or not value.strip())
            for value in proposals
        ):
            raise SubtitleReleaseError("unresolved audit proposals are malformed")
        candidates.extend(value for value in proposals if value is not None)
    return tuple(dict.fromkeys(candidates))


def _dual_asr_supported_candidate(
    unresolved_item: Mapping[str, Any],
    *,
    faster_observation: str,
    qwen_observation: str,
) -> str | None:
    faster = _normalize_recognition_text(faster_observation)
    qwen = _normalize_recognition_text(qwen_observation)
    # A provider that ran to completion and heard nothing over the target window is a
    # valid *negative* observation, not a failure: Memo can hallucinate text over
    # silence (trailing room tone is routine), and the text audits correctly file that
    # as major risk.  Silence can never support a replacement, so fail it to
    # retain-Memo explicitly rather than relying on an empty candidate never matching.
    if not faster or not qwen:
        return None
    supported = [
        candidate
        for candidate in _audit_candidates(unresolved_item)
        if _normalize_recognition_text(candidate) == faster == qwen
    ]
    unique = tuple(dict.fromkeys(supported))
    return unique[0] if len(unique) == 1 else None


# --- v2 tolerant dual-ASR adjudication (ADR-063 amendment 2026-12-04) -------------
#
# Both ASR engines answer in Simplified Chinese while Memo and the audit candidates
# are Traditional, and Faster's coarse segments drag neighbouring words into the
# target window.  v1's exact equality therefore never accepted anything (88 major
# components across eight episodes, zero accepted).  v2 compares in one shared
# Traditional space and lets the reading float anywhere inside the observation.


@functools.lru_cache(maxsize=1)
def _s2tw_converter() -> Any:
    import opencc

    # Character conversion only (s2tw), never phrase conversion (s2twp): phrase
    # rewriting would change words, not just glyphs.
    return opencc.OpenCC("s2tw")


def _to_traditional(value: str) -> str:
    return _s2tw_converter().convert(value)


def _tolerant_normalize(value: str) -> str:
    """s2tw → NFKC → casefold → drop whitespace, punctuation, symbols and fillers."""

    converted = unicodedata.normalize("NFKC", _to_traditional(value)).casefold()
    return "".join(
        character
        for character in converted
        if not character.isspace()
        and unicodedata.category(character)[0] not in {"P", "S"}
        and character not in _ASR_FILLER_CHARACTERS
    )


def _semiglobal_edit_distance(pattern: str, text: str) -> int:
    """Minimal Levenshtein distance between ``pattern`` and any substring of ``text``."""

    previous = [0] * (len(text) + 1)  # free start anywhere in text
    for row, pattern_character in enumerate(pattern, start=1):
        current = [row] + [0] * len(text)
        for column, text_character in enumerate(text, start=1):
            current[column] = min(
                previous[column] + 1,
                current[column - 1] + 1,
                previous[column - 1] + (pattern_character != text_character),
            )
        previous = current
    return min(previous)  # free end anywhere in text


def _asr_distance(reference: str, observation: str) -> int:
    return _semiglobal_edit_distance(
        _tolerant_normalize(reference), _tolerant_normalize(observation)
    )


def _match_tolerance(reference: str) -> int:
    return max(1, len(_tolerant_normalize(reference)) // 4)


def _engine_prefers_candidate(
    candidate: str,
    *,
    memo: str,
    candidates: Sequence[str],
    observation: str,
) -> bool:
    """One engine prefers ``candidate`` over Memo and over every other candidate."""

    # An engine that heard nothing has no opinion; a candidate that is nothing but
    # fillers/punctuation would match any observation and is never evidence.
    if not _tolerant_normalize(observation) or not _tolerant_normalize(candidate):
        return False
    distance = _asr_distance(candidate, observation)
    return (
        distance <= _match_tolerance(candidate)
        and distance < _asr_distance(memo, observation)
        and all(
            distance < _asr_distance(other, observation)
            for other in candidates
            if other != candidate
        )
    )


def _engine_supports_memo(*, memo: str, candidates: Sequence[str], observation: str) -> bool:
    """One engine heard Memo strictly better than every candidate, within tolerance.

    A tie is not support: when the engine is equally far from Memo and a candidate
    it did not discriminate between them (2026-12-04 毛巾 cue 178: Taiwanese 看板
    heard as 那邊行榜 is distance 3 from Memo 那天航班 *and* from 那個看板), so it
    must not rescue a Memo reading both audits rejected.
    """

    if not _tolerant_normalize(observation):
        return False
    distance = _asr_distance(memo, observation)
    return distance <= _match_tolerance(memo) and all(
        distance < _asr_distance(candidate, observation) for candidate in candidates
    )


def _audit_flags(unresolved_item: Mapping[str, Any]) -> tuple[bool, bool]:
    """(audit A flagged, audit B flagged) for one unresolved component."""

    decision = unresolved_item.get("arbitration", unresolved_item)
    if not isinstance(decision, dict):
        raise SubtitleReleaseError("unresolved arbitration is malformed")
    values = {field: decision.get(field) for field in ("a_proposals", "b_proposals", "b_risks")}
    if any(not isinstance(value, list) for value in values.values()):
        raise SubtitleReleaseError("unresolved audit flags are malformed")
    return bool(values["a_proposals"]), bool(values["b_proposals"]) or bool(values["b_risks"])


def _v2_component_decision(
    unresolved_item: Mapping[str, Any],
    *,
    memo_text: str,
    single_cue: bool,
    faster_observation: str,
    qwen_observation: str,
) -> tuple[str, str, str | None]:
    """Return ``(decision, reason_code, accepted_candidate)`` for one component."""

    candidates = _audit_candidates(unresolved_item)
    if single_cue:
        for candidate in candidates:
            if all(
                _engine_prefers_candidate(
                    candidate, memo=memo_text, candidates=candidates, observation=observation
                )
                for observation in (faster_observation, qwen_observation)
            ):
                return "accept_replacement", "dual_asr_consensus", candidate
    a_flagged, b_flagged = _audit_flags(unresolved_item)
    if (
        a_flagged
        and b_flagged
        and not any(
            _engine_supports_memo(memo=memo_text, candidates=candidates, observation=observation)
            for observation in (faster_observation, qwen_observation)
        )
    ):
        return "flag_for_review", "memo_unsupported", None
    return "retain_memo_original", "dual_asr_conflict", None


def _component_id(component: tuple[int, ...]) -> str:
    return "cue-" + "-".join(str(number) for number in component)


def _validated_dual_asr(
    request: ReleaseRequest,
    *,
    evidence: Mapping[str, Any],
    label: str,
    component_id: str,
    component: tuple[int, ...],
    target_start_ms: int,
    target_end_ms: int,
    normalized_audio_sha256: str,
    normalized_audio_size_bytes: int,
) -> tuple[FileRef, dict[str, object], dict[str, object]]:
    """Validate one component's shared clip plus Faster and Qwen evidence."""

    _require_keys(evidence, label=label, required={"clip", "faster", "qwen"})
    clip_ref, _ = _evidence_ref(request, evidence["clip"], label=f"{label}.clip")
    results: dict[str, dict[str, object]] = {}
    for family in ("faster", "qwen"):
        results[family] = _validate_model_evidence(
            request,
            evidence[family],
            label=f"{label}.{family}",
            expected_family=family,
            component_id=component_id,
            component=component,
            target_start_ms=target_start_ms,
            target_end_ms=target_end_ms,
            normalized_audio_sha256=normalized_audio_sha256,
            normalized_audio_size_bytes=normalized_audio_size_bytes,
        )
    if any(result["clip"] != _ref_payload(clip_ref) for result in results.values()):
        raise SubtitleReleaseError("dual-ASR evidence does not share exact clip")
    return clip_ref, results["faster"], results["qwen"]


@dataclass(frozen=True, slots=True)
class _V2Component:
    """One audio-decisions component after fresh dual-ASR replay."""

    component: tuple[int, ...]
    component_id: str
    major_risk: bool
    decision: str
    accepted: str | None
    memo_text: str
    start_ms: int
    end_ms: int
    clip: dict[str, object]
    faster: dict[str, object]
    qwen: dict[str, object]
    unresolved: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class _V2Replay:
    cues: list[Any]
    cue_text: dict[int, str]
    major: dict[tuple[int, ...], Mapping[str, Any]]
    nonmajor: dict[tuple[int, ...], Mapping[str, Any]]
    components: tuple[_V2Component, ...]


def _replay_audio_decisions_v2(
    request: ReleaseRequest,
    *,
    ledger: Mapping[str, Any],
    text_srt: bytes,
    unresolved_raw: bytes,
    normalized_audio_sha256: str,
    normalized_audio_size_bytes: int,
) -> _V2Replay:
    """Validate v2 audio decisions and re-derive every decision from evidence."""

    cues = _parse_srt(text_srt)
    cue_text = {cue.number: cue.text for cue in cues}
    major, nonmajor = _unresolved_population(unresolved_raw, cue_count=len(cues))
    population = {**major, **nonmajor}
    _require_keys(
        ledger,
        label="audio decisions",
        required={
            "schema_version",
            "contract",
            "policy_version",
            "episode_id",
            "source_srt_sha256",
            "source_unresolved_sha256",
            "components",
        },
    )
    if (
        ledger["schema_version"] != 2
        or ledger["contract"] != AUDIO_DECISIONS_CONTRACT
        or ledger["policy_version"] != POLICY_VERSION_V2
    ):
        raise SubtitleReleaseError("unsupported audio decisions contract")
    if ledger["episode_id"] != request.episode_id:
        raise SubtitleReleaseError("audio decisions belong to another episode")
    if ledger["source_srt_sha256"] != _sha256(text_srt) or ledger[
        "source_unresolved_sha256"
    ] != _sha256(unresolved_raw):
        raise SubtitleReleaseError("audio decisions source binding failed")
    items = ledger["components"]
    if not isinstance(items, list):
        raise SubtitleReleaseError("audio decision components must be an array")
    reviewed: set[tuple[int, ...]] = set()
    components: list[_V2Component] = []
    for index, item in enumerate(items):
        label = f"audio component {index}"
        if not isinstance(item, dict):
            raise SubtitleReleaseError(f"{label} must be an object")
        _require_keys(
            item,
            label=label,
            required={
                "component_id",
                "cue_numbers",
                "major_risk",
                "decision",
                "reason_code",
                "original",
                "replacements",
                "evidence",
            },
        )
        component = _component_cues(item["cue_numbers"], label=label, cue_count=len(cues))
        if component not in population or component in reviewed:
            raise SubtitleReleaseError("audio population differs from unresolved components")
        component_id = _component_id(component)
        if item["component_id"] != component_id:
            raise SubtitleReleaseError("audio component_id differs from cue identity")
        if item["major_risk"] is not (component in major):
            raise SubtitleReleaseError("audio component major_risk differs from unresolved risk")
        reviewed.add(component)
        decision, reason_code = item["decision"], item["reason_code"]
        if decision not in _AUDIO_V2_REASON_BY_DECISION:
            raise SubtitleReleaseError(f"unknown audio decision: {decision}")
        if reason_code != _AUDIO_V2_REASON_BY_DECISION[decision]:
            raise SubtitleReleaseError(f"unknown audio reason category: {reason_code}")
        _mapping_text(item["original"], label=f"{label}.original", cues=component, current=cue_text)
        replacement = _mapping_text(
            item["replacements"],
            label=f"{label}.replacements",
            cues=component,
            current=cue_text,
        )
        evidence = item["evidence"]
        if not isinstance(evidence, dict):
            raise SubtitleReleaseError(f"{label} evidence must be an object")
        target_start = cues[component[0] - 1].start_ms
        target_end = cues[component[-1] - 1].end_ms
        clip_ref, faster, qwen = _validated_dual_asr(
            request,
            evidence=evidence,
            label=f"{label}.evidence",
            component_id=component_id,
            component=component,
            target_start_ms=target_start,
            target_end_ms=target_end,
            normalized_audio_sha256=normalized_audio_sha256,
            normalized_audio_size_bytes=normalized_audio_size_bytes,
        )
        memo_text = "\n".join(cue_text[number] for number in component)
        expected_decision, expected_reason, accepted = _v2_component_decision(
            population[component],
            memo_text=memo_text,
            single_cue=len(component) == 1,
            faster_observation=str(faster["target_observation"]),
            qwen_observation=str(qwen["target_observation"]),
        )
        expected_replacement = {component[0]: accepted} if accepted is not None else {}
        if (
            decision != expected_decision
            or reason_code != expected_reason
            or replacement != expected_replacement
        ):
            raise SubtitleReleaseError("audio decision differs from fresh audit/dual-ASR replay")
        components.append(
            _V2Component(
                component=component,
                component_id=component_id,
                major_risk=component in major,
                decision=decision,
                accepted=accepted,
                memo_text=memo_text,
                start_ms=target_start,
                end_ms=target_end,
                clip=_ref_payload(clip_ref),
                faster=faster,
                qwen=qwen,
                unresolved=population[component],
            )
        )
    if reviewed != set(population):
        raise SubtitleReleaseError("not every unresolved component has dual-ASR evidence")
    return _V2Replay(
        cues=cues,
        cue_text=cue_text,
        major=major,
        nonmajor=nonmajor,
        components=tuple(components),
    )


def _add_replacement(replacements: dict[int, str], cue: int, text: str) -> None:
    if cue in replacements:
        raise SubtitleReleaseError("overlapping accepted audio corrections")
    replacements[cue] = text


def _render_keeping_timing(cues: Sequence[Any], replacements: Mapping[int, str]) -> bytes:
    release_srt = _render_srt(cues, replacements)
    release_cues = _parse_srt(release_srt)
    if [(cue.start_ms, cue.end_ms) for cue in release_cues] != [
        (cue.start_ms, cue.end_ms) for cue in cues
    ]:
        raise SubtitleReleaseError("audio correction changed accepted Memo timing")
    return release_srt


def _v2_review_item(entry: _V2Component) -> dict[str, object]:
    return {
        "component_id": entry.component_id,
        "cue_numbers": list(entry.component),
        "start_ms": entry.start_ms,
        "end_ms": entry.end_ms,
        "original": entry.memo_text,
        "candidates": list(_audit_candidates(entry.unresolved)),
        "faster_observation": _to_traditional(str(entry.faster["target_observation"])),
        "qwen_observation": _to_traditional(str(entry.qwen["target_observation"])),
    }


def _apply_audio_decisions_v2(
    request: ReleaseRequest,
    *,
    ledger: Mapping[str, Any],
    text_srt: bytes,
    unresolved_raw: bytes,
    normalized_audio_sha256: str,
    normalized_audio_size_bytes: int,
) -> tuple[bytes, dict[str, object]]:
    replay = _replay_audio_decisions_v2(
        request,
        ledger=ledger,
        text_srt=text_srt,
        unresolved_raw=unresolved_raw,
        normalized_audio_sha256=normalized_audio_sha256,
        normalized_audio_size_bytes=normalized_audio_size_bytes,
    )
    replacements: dict[int, str] = {}
    decisions: dict[tuple[int, ...], str] = {}
    review_items: list[dict[str, object]] = []
    evidence_summary: list[dict[str, object]] = []
    for entry in replay.components:
        decisions[entry.component] = entry.decision
        if entry.accepted is not None:
            _add_replacement(replacements, entry.component[0], entry.accepted)
        if entry.decision == "flag_for_review":
            review_items.append(_v2_review_item(entry))
        evidence_summary.append(
            {
                "component_id": entry.component_id,
                "cue_numbers": list(entry.component),
                "decision": entry.decision,
                "clip": entry.clip,
                "faster": entry.faster,
                "qwen": entry.qwen,
            }
        )
    release_srt = _render_keeping_timing(replay.cues, replacements)
    counts = {
        name: sum(1 for value in decisions.values() if value == name)
        for name in _AUDIO_V2_REASON_BY_DECISION
    }
    summary: dict[str, object] = {
        "component_count": len(decisions),
        "audio_reviewed_count": len(decisions),
        "accepted_component_count": counts["accept_replacement"],
        "retained_component_count": counts["retain_memo_original"],
        "review_component_count": counts["flag_for_review"],
        "major_component_count": len(replay.major),
        "major_audio_reviewed_count": len(set(decisions) & set(replay.major)),
        # v2 meaning: non-major components whose release text is still Memo
        # (retained or flagged for review); accepted ones are excluded.
        "nonmajor_retained_original_count": sum(
            1 for component in replay.nonmajor if decisions[component] != "accept_replacement"
        ),
        "changed_cue_count": len(replacements),
        "changed_cue_ids": sorted(replacements),
        "review_items": review_items,
        "evidence": evidence_summary,
    }
    return release_srt, summary


# --- v3: candidate default + Reader C (ADR-063 amendment 2026-12-04) -------------


def _default_review_candidate(
    unresolved_item: Mapping[str, Any],
    *,
    memo_text: str,
    faster_observation: str,
    qwen_observation: str,
) -> str | None:
    """The audit candidate a flagged single-cue item shows instead of Memo.

    Minimal ``dist(C, Faster) + dist(C, Qwen)`` over the target observations (an
    engine that heard nothing costs ``len(norm(C))``); ties keep
    ``_audit_candidates`` order, i.e. audit A before audit B.
    """

    candidates = [
        candidate
        for candidate in _audit_candidates(unresolved_item)
        if candidate != memo_text and _tolerant_normalize(candidate)
    ]
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda candidate: (
            _asr_distance(candidate, faster_observation)
            + _asr_distance(candidate, qwen_observation)
        ),
    )


def _engine_heard_reading(proposed: str, *, memo: str, transcript: str) -> bool:
    """One engine's full clip transcript supports Reader C's ``proposed`` text.

    The reading must sit within its own tolerance of the transcript and be no
    farther than Memo.  A tie with Memo only counts when Memo itself is outside
    its tolerance, i.e. this engine heard the reading and did not hear Memo
    (2026-12-04 毛巾 cue 2646: Faster's 就很像念能力者一樣 is distance 3 from both
    the reading 就很像獵人的念能力者一樣 and Memo 就很像獵人的力者一樣, but 3 is
    inside the 12-character reading's tolerance and outside the 10-character Memo's).
    """

    if not _tolerant_normalize(transcript) or not _tolerant_normalize(proposed):
        return False
    distance = _asr_distance(proposed, transcript)
    if distance > _match_tolerance(proposed):
        return False
    memo_distance = _asr_distance(memo, transcript)
    return distance < memo_distance or (
        distance == memo_distance and memo_distance > _match_tolerance(memo)
    )


def _reading_audio_supported(proposed: str, *, memo: str, transcripts: Sequence[str]) -> bool:
    """Reader C may not invent text: at least one engine must have heard it."""

    return any(
        _engine_heard_reading(proposed, memo=memo, transcript=transcript)
        for transcript in transcripts
    )


def _evidence_transcript(request: ReleaseRequest, evidence: Mapping[str, object]) -> str:
    """Full clip transcript of one already-validated engine evidence file."""

    _, raw = _evidence_ref(request, evidence["file"], label="audio reading evidence")
    recognition = _load_json(raw, label="audio reading evidence").get("recognition")
    if not isinstance(recognition, dict) or not isinstance(recognition.get("text"), str):
        raise SubtitleReleaseError("audio reading evidence has no recognition text")
    return recognition["text"]


def _v3_baseline(
    replay: _V2Replay,
) -> tuple[dict[tuple[int, ...], str | None], dict[int, str]]:
    """Pre-reading state: dual-ASR acceptances plus flagged-item candidate defaults."""

    defaults: dict[tuple[int, ...], str | None] = {}
    texts = dict(replay.cue_text)
    for entry in replay.components:
        if entry.accepted is not None:
            texts[entry.component[0]] = entry.accepted
        if entry.decision == "flag_for_review":
            default = (
                _default_review_candidate(
                    entry.unresolved,
                    memo_text=entry.memo_text,
                    faster_observation=str(entry.faster["target_observation"]),
                    qwen_observation=str(entry.qwen["target_observation"]),
                )
                if len(entry.component) == 1
                else None
            )
            defaults[entry.component] = default
            if default is not None:
                texts[entry.component[0]] = default
    return defaults, texts


def _audio_reading_packet(
    request: ReleaseRequest,
    *,
    replay: _V2Replay,
    audio_decisions_raw: bytes,
    text_srt: bytes,
    unresolved_raw: bytes,
) -> bytes:
    """Deterministic Reader C input: every component dual-ASR did not accept."""

    defaults, baseline = _v3_baseline(replay)
    cue_count = len(replay.cues)
    components: list[dict[str, object]] = []
    for entry in sorted(replay.components, key=lambda value: value.component):
        if entry.decision == "accept_replacement":
            continue
        first, last = entry.component[0], entry.component[-1]
        neighbours = [
            {"cue_number": number, "text": baseline[number]}
            for number in (
                *range(max(1, first - AUDIO_READING_NEIGHBOUR_RADIUS), first),
                *range(last + 1, min(cue_count, last + AUDIO_READING_NEIGHBOUR_RADIUS) + 1),
            )
        ]
        decision = entry.unresolved.get("arbitration", entry.unresolved)
        engines: dict[str, object] = {}
        for family, evidence in (("faster", entry.faster), ("qwen", entry.qwen)):
            engines[family] = {
                "evidence": evidence["file"],
                "full_transcript": _to_traditional(_evidence_transcript(request, evidence)),
                "target_observation": _to_traditional(str(evidence["target_observation"])),
            }
        default = defaults.get(entry.component)
        components.append(
            {
                "component_id": entry.component_id,
                "cue_numbers": list(entry.component),
                "major_risk": entry.major_risk,
                "asr_decision": entry.decision,
                "start_ms": entry.start_ms,
                "end_ms": entry.end_ms,
                "memo": {str(number): replay.cue_text[number] for number in entry.component},
                "shown_before_reading": {
                    str(number): baseline[number] for number in entry.component
                },
                "shown_source_before_reading": (
                    "audit_candidate" if default is not None else "memo"
                ),
                "candidates": list(_audit_candidates(entry.unresolved)),
                "audit": {
                    field: decision.get(field)
                    for field in (
                        "a_proposals",
                        "b_proposals",
                        "b_risks",
                        "confidence",
                        "reason",
                        "evidence",
                    )
                },
                "neighbours": neighbours,
                **engines,
            }
        )
    return _canonical_bytes(
        {
            "schema_version": 1,
            "contract": AUDIO_READING_INPUT_CONTRACT,
            "policy_version": POLICY_VERSION_V3,
            "episode_id": request.episode_id,
            "audio_decisions": {
                "path": request.refs["audio_decisions"].path,
                "sha256": _sha256(audio_decisions_raw),
                "size_bytes": len(audio_decisions_raw),
            },
            "source_srt_sha256": _sha256(text_srt),
            "source_unresolved_sha256": _sha256(unresolved_raw),
            "neighbour_radius": AUDIO_READING_NEIGHBOUR_RADIUS,
            "component_count": len(components),
            "components": components,
        }
    )


@dataclass(frozen=True, slots=True)
class _Reading:
    proposed: str | None
    confidence: str


def _validated_audio_readings(
    raw: bytes, *, packet_raw: bytes, episode_id: str
) -> tuple[str, dict[str, _Reading]]:
    """Reader C output whose population matches the fresh packet exactly."""

    payload = _load_json(raw, label="audio reading")
    _require_keys(
        payload,
        label="audio reading",
        required={
            "schema_version",
            "contract",
            "episode_id",
            "input_packet_sha256",
            "reader",
            "readings",
        },
    )
    if payload["schema_version"] != 1 or payload["contract"] != AUDIO_READING_CONTRACT:
        raise SubtitleReleaseError("unsupported audio reading contract")
    if payload["episode_id"] != episode_id:
        raise SubtitleReleaseError("audio reading belongs to another episode")
    if payload["input_packet_sha256"] != _sha256(packet_raw):
        raise SubtitleReleaseError("audio reading is bound to a different input packet")
    reader = payload["reader"]
    if not isinstance(reader, str) or not reader.strip():
        raise SubtitleReleaseError("audio reading has no reader identity")
    packet = _load_json(packet_raw, label="audio reading input")
    expected = {
        component["component_id"]: component["cue_numbers"] for component in packet["components"]
    }
    readings = payload["readings"]
    if not isinstance(readings, list):
        raise SubtitleReleaseError("audio readings must be an array")
    result: dict[str, _Reading] = {}
    for index, reading in enumerate(readings):
        label = f"audio reading {index}"
        if not isinstance(reading, dict):
            raise SubtitleReleaseError(f"{label} must be an object")
        _require_keys(
            reading,
            label=label,
            required={
                "component_id",
                "cue_numbers",
                "proposed",
                "confidence",
                "evidence",
                "reason",
            },
        )
        component_id = reading["component_id"]
        if not isinstance(component_id, str) or component_id not in expected:
            raise SubtitleReleaseError(f"{label} names a component outside the input packet")
        if component_id in result:
            raise SubtitleReleaseError(f"{label} duplicates {component_id}")
        if reading["cue_numbers"] != expected[component_id]:
            raise SubtitleReleaseError(f"{label} cue_numbers differ from the input packet")
        confidence = reading["confidence"]
        if confidence not in _READING_CONFIDENCES:
            raise SubtitleReleaseError(f"{label} has unknown confidence: {confidence!r}")
        proposed = reading["proposed"]
        if proposed is not None:
            if (
                not isinstance(proposed, str)
                or not proposed.strip()
                or "\r" in proposed
                or "\n\n" in proposed
            ):
                raise SubtitleReleaseError(f"{label} proposed text is invalid")
            if len(expected[component_id]) == 1 and "\n" in proposed:
                raise SubtitleReleaseError(f"{label} proposes multiple lines for one cue")
        for field in ("evidence", "reason"):
            value = reading[field]
            if not isinstance(value, str) or (proposed is not None and not value.strip()):
                raise SubtitleReleaseError(f"{label}.{field} must explain the proposal")
        result[component_id] = _Reading(proposed=proposed, confidence=confidence)
    if set(result) != set(expected):
        raise SubtitleReleaseError("audio reading population differs from the input packet")
    return reader, result


def _apply_audio_decisions_v3(
    request: ReleaseRequest,
    *,
    text_srt: bytes,
    unresolved_raw: bytes,
    audio_decisions_raw: bytes,
    audio_reading_raw: bytes,
    normalized_audio_sha256: str,
    normalized_audio_size_bytes: int,
) -> tuple[bytes, dict[str, object]]:
    replay = _replay_audio_decisions_v2(
        request,
        ledger=_load_json(audio_decisions_raw, label="audio decisions"),
        text_srt=text_srt,
        unresolved_raw=unresolved_raw,
        normalized_audio_sha256=normalized_audio_sha256,
        normalized_audio_size_bytes=normalized_audio_size_bytes,
    )
    packet_raw = _audio_reading_packet(
        request,
        replay=replay,
        audio_decisions_raw=audio_decisions_raw,
        text_srt=text_srt,
        unresolved_raw=unresolved_raw,
    )
    reader, readings = _validated_audio_readings(
        audio_reading_raw, packet_raw=packet_raw, episode_id=request.episode_id
    )
    defaults, _ = _v3_baseline(replay)
    replacements: dict[int, str] = {}
    decisions: dict[tuple[int, ...], str] = {}
    memo_shown: set[tuple[int, ...]] = set()
    review_items: list[dict[str, object]] = []
    reading_records: list[dict[str, object]] = []
    evidence_summary: list[dict[str, object]] = []
    for entry in sorted(replay.components, key=lambda value: value.component):
        decision = entry.decision
        if entry.accepted is not None:
            _add_replacement(replacements, entry.component[0], entry.accepted)
        else:
            reading = readings[entry.component_id]
            supported = reading.proposed is not None and _reading_audio_supported(
                reading.proposed,
                memo=entry.memo_text,
                transcripts=[
                    _evidence_transcript(request, entry.faster),
                    _evidence_transcript(request, entry.qwen),
                ],
            )
            applied = reading.confidence == "high" and supported and len(entry.component) == 1
            reading_records.append(
                {
                    "component_id": entry.component_id,
                    "cue_numbers": list(entry.component),
                    "proposed": reading.proposed,
                    "confidence": reading.confidence,
                    "audio_supported": supported,
                    "applied": applied,
                }
            )
            if applied:
                decision = "accept_audio_reading"
                _add_replacement(replacements, entry.component[0], str(reading.proposed))
            elif decision == "flag_for_review":
                shown = defaults[entry.component]
                if shown is not None:
                    _add_replacement(replacements, entry.component[0], shown)
                else:
                    memo_shown.add(entry.component)
                review_items.append(
                    {
                        **_v2_review_item(entry),
                        "shown_text": shown if shown is not None else entry.memo_text,
                        "shown_source": "audit_candidate" if shown is not None else "memo",
                        "reading_proposed": reading.proposed,
                        "reading_confidence": reading.confidence,
                    }
                )
            else:
                memo_shown.add(entry.component)
        decisions[entry.component] = decision
        evidence_summary.append(
            {
                "component_id": entry.component_id,
                "cue_numbers": list(entry.component),
                "decision": decision,
                "reason_code": _AUDIO_V3_REASON_BY_DECISION[decision],
                "clip": entry.clip,
                "faster": entry.faster,
                "qwen": entry.qwen,
            }
        )
    release_srt = _render_keeping_timing(replay.cues, replacements)
    counts = {
        name: sum(1 for value in decisions.values() if value == name)
        for name in _AUDIO_V3_REASON_BY_DECISION
    }
    summary: dict[str, object] = {
        "component_count": len(decisions),
        "audio_reviewed_count": len(decisions),
        "accepted_component_count": counts["accept_replacement"],
        "reading_accepted_component_count": counts["accept_audio_reading"],
        "retained_component_count": counts["retain_memo_original"],
        "review_component_count": counts["flag_for_review"],
        "review_candidate_shown_count": sum(
            1 for item in review_items if item["shown_source"] == "audit_candidate"
        ),
        "major_component_count": len(replay.major),
        "major_audio_reviewed_count": len(set(decisions) & set(replay.major)),
        # v3 meaning: non-major components whose release text is still Memo
        # (retained, or flagged with no single-cue candidate to show).
        "nonmajor_retained_original_count": sum(
            1 for component in replay.nonmajor if component in memo_shown
        ),
        "changed_cue_count": len(replacements),
        "changed_cue_ids": sorted(replacements),
        "review_items": review_items,
        "audio_reading": {
            "input_packet_sha256": _sha256(packet_raw),
            "reading_sha256": _sha256(audio_reading_raw),
            "reader": reader,
            "reading_count": len(reading_records),
            "readings": reading_records,
        },
        "evidence": evidence_summary,
    }
    return release_srt, summary


def _audio_decisions_schema_version(raw: bytes) -> int:
    version = _load_json(raw, label="audio decisions").get("schema_version")
    if version not in {1, 2} or isinstance(version, bool):
        raise SubtitleReleaseError("unsupported audio decisions contract")
    return version


def _apply_audio_decisions(
    request: ReleaseRequest,
    *,
    text_srt: bytes,
    unresolved_raw: bytes,
    audio_decisions_raw: bytes,
    normalized_audio_sha256: str,
    normalized_audio_size_bytes: int,
) -> tuple[bytes, dict[str, object]]:
    """Dispatch on audio-decisions ``schema_version``: 1 → legacy, 2 → tolerant."""

    if _audio_decisions_schema_version(audio_decisions_raw) == 2:
        return _apply_audio_decisions_v2(
            request,
            ledger=_load_json(audio_decisions_raw, label="audio decisions"),
            text_srt=text_srt,
            unresolved_raw=unresolved_raw,
            normalized_audio_sha256=normalized_audio_sha256,
            normalized_audio_size_bytes=normalized_audio_size_bytes,
        )
    return _apply_audio_decisions_v1(
        request,
        text_srt=text_srt,
        unresolved_raw=unresolved_raw,
        audio_decisions_raw=audio_decisions_raw,
        normalized_audio_sha256=normalized_audio_sha256,
        normalized_audio_size_bytes=normalized_audio_size_bytes,
    )


def _apply_audio_decisions_v1(
    request: ReleaseRequest,
    *,
    text_srt: bytes,
    unresolved_raw: bytes,
    audio_decisions_raw: bytes,
    normalized_audio_sha256: str,
    normalized_audio_size_bytes: int,
) -> tuple[bytes, dict[str, object]]:
    cues = _parse_srt(text_srt)
    cue_text = {cue.number: cue.text for cue in cues}
    major, nonmajor = _unresolved_population(unresolved_raw, cue_count=len(cues))
    ledger = _load_json(audio_decisions_raw, label="audio decisions")
    _require_keys(
        ledger,
        label="audio decisions",
        required={
            "schema_version",
            "contract",
            "episode_id",
            "source_srt_sha256",
            "source_unresolved_sha256",
            "major_components",
            "nonmajor_retained_original_components",
        },
    )
    if ledger["schema_version"] != 1 or ledger["contract"] != AUDIO_DECISIONS_CONTRACT:
        raise SubtitleReleaseError("unsupported audio decisions contract")
    if ledger["episode_id"] != request.episode_id:
        raise SubtitleReleaseError("audio decisions belong to another episode")
    if ledger["source_srt_sha256"] != _sha256(text_srt) or ledger[
        "source_unresolved_sha256"
    ] != _sha256(unresolved_raw):
        raise SubtitleReleaseError("audio decisions source binding failed")
    major_items = ledger["major_components"]
    nonmajor_items = ledger["nonmajor_retained_original_components"]
    if not isinstance(major_items, list) or not isinstance(nonmajor_items, list):
        raise SubtitleReleaseError("audio decision populations must be arrays")
    replacements: dict[int, str] = {}
    reviewed: set[tuple[int, ...]] = set()
    retained_major: list[dict[str, object]] = []
    evidence_summary: list[dict[str, object]] = []
    for index, item in enumerate(major_items):
        if not isinstance(item, dict):
            raise SubtitleReleaseError(f"major component {index} must be an object")
        _require_keys(
            item,
            label=f"major component {index}",
            required={
                "component_id",
                "cue_numbers",
                "decision",
                "reason_code",
                "original",
                "replacements",
                "evidence",
            },
        )
        component_id = item["component_id"]
        if not isinstance(component_id, str) or not component_id.strip():
            raise SubtitleReleaseError("major component_id must be non-empty")
        component = _component_cues(
            item["cue_numbers"], label=f"major component {index}", cue_count=len(cues)
        )
        if component not in major or component in reviewed:
            raise SubtitleReleaseError("major audio population differs from unresolved risks")
        expected_component_id = "cue-" + "-".join(str(number) for number in component)
        if component_id != expected_component_id:
            raise SubtitleReleaseError("major component_id differs from cue identity")
        reviewed.add(component)
        decision, reason_code = item["decision"], item["reason_code"]
        if decision not in _AUDIO_DECISIONS:
            raise SubtitleReleaseError(f"unknown audio decision: {decision}")
        if reason_code not in _AUDIO_REASON_CODES:
            raise SubtitleReleaseError(f"unknown audio reason category: {reason_code}")
        _mapping_text(
            item["original"],
            label=f"major component {index}.original",
            cues=component,
            current=cue_text,
        )
        replacement = _mapping_text(
            item["replacements"],
            label=f"major component {index}.replacements",
            cues=component,
            current=cue_text,
        )
        evidence = item["evidence"]
        if not isinstance(evidence, dict):
            raise SubtitleReleaseError("major component evidence must be an object")
        _require_keys(
            evidence,
            label=f"major component {index}.evidence",
            required={"clip", "faster", "qwen"},
        )
        clip_ref, _ = _evidence_ref(
            request, evidence["clip"], label=f"major component {index}.evidence.clip"
        )
        faster = _validate_model_evidence(
            request,
            evidence["faster"],
            label=f"major component {index}.evidence.faster",
            expected_family="faster",
            component_id=component_id,
            component=component,
            target_start_ms=cues[component[0] - 1].start_ms,
            target_end_ms=cues[component[-1] - 1].end_ms,
            normalized_audio_sha256=normalized_audio_sha256,
            normalized_audio_size_bytes=normalized_audio_size_bytes,
        )
        qwen = _validate_model_evidence(
            request,
            evidence["qwen"],
            label=f"major component {index}.evidence.qwen",
            expected_family="qwen",
            component_id=component_id,
            component=component,
            target_start_ms=cues[component[0] - 1].start_ms,
            target_end_ms=cues[component[-1] - 1].end_ms,
            normalized_audio_sha256=normalized_audio_sha256,
            normalized_audio_size_bytes=normalized_audio_size_bytes,
        )
        if faster["clip"] != _ref_payload(clip_ref) or qwen["clip"] != _ref_payload(clip_ref):
            raise SubtitleReleaseError("dual-ASR evidence does not share exact clip")
        supported = (
            _dual_asr_supported_candidate(
                major[component],
                faster_observation=str(faster["target_observation"]),
                qwen_observation=str(qwen["target_observation"]),
            )
            if len(component) == 1
            else None
        )
        expected_decision = (
            "accept_replacement" if supported is not None else "retain_memo_original"
        )
        expected_reason = "dual_asr_consensus" if supported is not None else "dual_asr_conflict"
        expected_replacement = {component[0]: supported} if supported is not None else {}
        if (
            decision != expected_decision
            or reason_code != expected_reason
            or replacement != expected_replacement
        ):
            raise SubtitleReleaseError("audio decision differs from fresh audit/dual-ASR replay")
        if decision == "accept_replacement":
            if reason_code != "dual_asr_consensus" or not replacement:
                raise SubtitleReleaseError("accepted audio correction lacks safe quorum")
            for cue, text in replacement.items():
                if cue in replacements:
                    raise SubtitleReleaseError("overlapping accepted audio corrections")
                replacements[cue] = text
        else:
            if reason_code not in {"dual_asr_conflict", "dual_asr_unresolved"} or replacement:
                raise SubtitleReleaseError("retained Memo decision is not fail-closed")
            retained_major.append(
                {
                    "component_id": component_id,
                    "cue_numbers": list(component),
                    "reason_code": reason_code,
                }
            )
        evidence_summary.append(
            {
                "component_id": component_id,
                "cue_numbers": list(component),
                "clip": _ref_payload(clip_ref),
                "faster": faster,
                "qwen": qwen,
            }
        )
    if reviewed != set(major):
        raise SubtitleReleaseError("not every major-risk component has dual-ASR evidence")
    retained_nonmajor: set[tuple[int, ...]] = set()
    for index, item in enumerate(nonmajor_items):
        if not isinstance(item, dict):
            raise SubtitleReleaseError(f"nonmajor component {index} must be an object")
        _require_keys(
            item,
            label=f"nonmajor component {index}",
            required={"component_id", "cue_numbers", "original"},
        )
        component = _component_cues(
            item["cue_numbers"],
            label=f"nonmajor component {index}",
            cue_count=len(cues),
        )
        if component not in nonmajor or component in retained_nonmajor:
            raise SubtitleReleaseError("nonmajor retained population differs from unresolved risks")
        retained_nonmajor.add(component)
        _mapping_text(
            item["original"],
            label=f"nonmajor component {index}.original",
            cues=component,
            current=cue_text,
        )
    if retained_nonmajor != set(nonmajor):
        raise SubtitleReleaseError("not every nonmajor unresolved component retained Memo text")
    release_srt = _render_srt(cues, replacements)
    release_cues = _parse_srt(release_srt)
    if [(cue.start_ms, cue.end_ms) for cue in release_cues] != [
        (cue.start_ms, cue.end_ms) for cue in cues
    ]:
        raise SubtitleReleaseError("audio correction changed accepted Memo timing")
    summary: dict[str, object] = {
        "major_component_count": len(major),
        "major_audio_reviewed_count": len(reviewed),
        "accepted_major_component_count": sum(
            1 for item in major_items if item["decision"] == "accept_replacement"
        ),
        "retained_major_component_count": len(retained_major),
        "nonmajor_retained_original_count": len(retained_nonmajor),
        "changed_cue_count": len(replacements),
        "changed_cue_ids": sorted(replacements),
        "retained_major": retained_major,
        "evidence": evidence_summary,
    }
    return release_srt, summary


def build_release(request: ReleaseRequest) -> ReleaseBundle:
    inputs = {role: _read_ref(request, role) for role in _request_roles(request)}
    memo_cues = _parse_srt(inputs["memo_srt"])
    audio_digest, memo_digest = _validate_episode_bindings(request, inputs, len(memo_cues))
    text_srt, text_ledger, unresolved, audit_agents = _fresh_text_replay(
        inputs, cue_count=len(memo_cues), episode_id=request.episode_id
    )
    text_cues = _parse_srt(text_srt)
    if [(cue.start_ms, cue.end_ms) for cue in text_cues] != [
        (cue.start_ms, cue.end_ms) for cue in memo_cues
    ]:
        raise SubtitleReleaseError("text correction changed accepted Memo timing")
    audio_v2 = _audio_decisions_schema_version(inputs["audio_decisions"]) == 2
    if _has_audio_reading(request):
        if not audio_v2:
            raise SubtitleReleaseError("audio reading requires v2 audio decisions")
        policy_version, release_policy = POLICY_VERSION_V3, RELEASE_POLICY_V3
        release_srt, audio_summary = _apply_audio_decisions_v3(
            request,
            text_srt=text_srt,
            unresolved_raw=unresolved,
            audio_decisions_raw=inputs["audio_decisions"],
            audio_reading_raw=inputs["audio_reading"],
            normalized_audio_sha256=audio_digest,
            normalized_audio_size_bytes=len(inputs["normalized_audio"]),
        )
    else:
        policy_version, release_policy = (
            (POLICY_VERSION_V2, RELEASE_POLICY_V2)
            if audio_v2
            else (POLICY_VERSION, RELEASE_POLICY_V1)
        )
        release_srt, audio_summary = _apply_audio_decisions(
            request,
            text_srt=text_srt,
            unresolved_raw=unresolved,
            audio_decisions_raw=inputs["audio_decisions"],
            normalized_audio_sha256=audio_digest,
            normalized_audio_size_bytes=len(inputs["normalized_audio"]),
        )
    release_cues = _parse_srt(release_srt)
    input_files = {role: _ref_payload(request.refs[role]) for role in _request_roles(request)}
    ledger_payload = {
        "schema_version": 1,
        "contract": RELEASE_CONTRACT,
        "policy_version": policy_version,
        "episode_id": request.episode_id,
        "status": "complete",
        "inputs": input_files,
        "normalized_audio_sha256": audio_digest,
        "memo_srt_sha256": memo_digest,
        "text_audit": {
            "independent_agent_count": 2,
            "agents": list(audit_agents),
            "cue_coverage_count": len(memo_cues),
            "complete_coverage": True,
            "fresh_arbitration_replay": True,
            "text_ledger_sha256": _sha256(text_ledger),
            "unresolved_components_sha256": _sha256(unresolved),
        },
        "audio_audit": audio_summary,
        "release_policy": dict(release_policy),
        "cue_count": len(release_cues),
        "non_positive_duration_count": 0,
        "overlap_count": 0,
        "byte_identical_rerun": True,
        "release_srt": {
            "path": "release.srt",
            "sha256": _sha256(release_srt),
            "size_bytes": len(release_srt),
        },
    }
    ledger = _canonical_bytes(ledger_payload)
    manifest_payload = {
        "schema_version": 1,
        "contract": EXPORT_CONTRACT,
        "episode_id": request.episode_id,
        "canonical_release_srt": "release.srt",
        "canonical_release_srt_sha256": _sha256(release_srt),
        "release_ledger": "release-ledger.json",
        "release_ledger_sha256": _sha256(ledger),
        "file_count": 2,
        "files": [
            {
                "path": "release.srt",
                "sha256": _sha256(release_srt),
                "size_bytes": len(release_srt),
            },
            {
                "path": "release-ledger.json",
                "sha256": _sha256(ledger),
                "size_bytes": len(ledger),
            },
        ],
    }
    manifest = _canonical_bytes(manifest_payload)
    handoff_payload = {
        "schema_version": 1,
        "contract": STAGE5_HANDOFF_CONTRACT,
        "episode_id": request.episode_id,
        "release_srt": {
            "path": "release.srt",
            "sha256": _sha256(release_srt),
            "size_bytes": len(release_srt),
        },
        "release_ledger": {
            "path": "release-ledger.json",
            "sha256": _sha256(ledger),
            "size_bytes": len(ledger),
        },
        "export_manifest": {
            "path": "export-manifest.json",
            "sha256": _sha256(manifest),
            "size_bytes": len(manifest),
        },
        # Same gate keys for v1 and v2.  v2 meanings: major counts are unchanged;
        # nonmajor_retained_original_count = non-major components whose release text
        # is still Memo (retained or flagged for review).
        "gates": {
            "major_component_count": audio_summary["major_component_count"],
            "major_audio_reviewed_count": audio_summary["major_audio_reviewed_count"],
            "nonmajor_retained_original_count": audio_summary["nonmajor_retained_original_count"],
            "cue_count": len(release_cues),
            "non_positive_duration_count": 0,
            "overlap_count": 0,
            "byte_identical_rerun": True,
        },
    }
    return ReleaseBundle(
        release_srt=release_srt,
        release_ledger=ledger,
        export_manifest=manifest,
        stage5_handoff=_canonical_bytes(handoff_payload),
    )


def _output_paths(request: ReleaseRequest) -> dict[str, Path]:
    root = _resolve(request.root, request.output_directory, label="output_directory")
    return {
        "release_srt": root / "release.srt",
        "release_ledger": root / "release-ledger.json",
        "export_manifest": root / "export-manifest.json",
        "stage5_handoff": root / "STAGE5-HANDOFF.json",
    }


def _bundle_payloads(bundle: ReleaseBundle) -> dict[str, bytes]:
    return {
        "release_srt": bundle.release_srt,
        "release_ledger": bundle.release_ledger,
        "export_manifest": bundle.export_manifest,
        "stage5_handoff": bundle.stage5_handoff,
    }


def _preflight_outputs(paths: Mapping[str, Path], payloads: Mapping[str, bytes]) -> None:
    for role, path in paths.items():
        if path.exists() and (not path.is_file() or path.read_bytes() != payloads[role]):
            raise SubtitleReleaseError(f"release overwrite refused: {path}")


def _write_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != payload:
            raise SubtitleReleaseError(f"release overwrite refused: {path}")
        return
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        try:
            Path(temp_name).unlink()
        except FileNotFoundError:
            pass


def _replace_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        try:
            Path(temp_name).unlink()
        except FileNotFoundError:
            pass


def finalize(request: ReleaseRequest) -> ReleaseBundle:
    bundle = build_release(request)
    paths = _output_paths(request)
    payloads = _bundle_payloads(bundle)
    _preflight_outputs(paths, payloads)
    # Content commits first; the ledger, manifest, and Stage 5 handoff commit last.
    _write_atomic(paths["release_srt"], payloads["release_srt"])
    _write_atomic(paths["release_ledger"], payloads["release_ledger"])
    _write_atomic(paths["export_manifest"], payloads["export_manifest"])
    _write_atomic(paths["stage5_handoff"], payloads["stage5_handoff"])
    return bundle


def status(request: ReleaseRequest) -> tuple[int, bytes]:
    for role, ref in request.refs.items():
        path = _resolve(request.root, ref.path, label=role)
        if path.is_file() and ref.sha256 is not None and ref.size_bytes is not None:
            _read_ref(request, role)
    missing = _missing_inputs(request)
    paths = _output_paths(request)
    if missing:
        phase = next(
            phase for phase, roles in _PHASE_ROLES if any(role in missing for role in roles)
        )
        payload = {
            "schema_version": 1,
            "contract": STATUS_CONTRACT,
            "episode_id": request.episode_id,
            "phase": phase,
            "ready": False,
            "complete": False,
            "missing_inputs": missing,
            "expected_inputs": {role: request.refs[role].path for role in missing},
            "expected_outputs": {
                role: path.relative_to(request.root).as_posix() for role, path in paths.items()
            },
        }
        return 3, _canonical_bytes(payload)
    bundle = build_release(request)
    payloads = _bundle_payloads(bundle)
    conflicts = [
        role
        for role, path in paths.items()
        if path.exists() and (not path.is_file() or path.read_bytes() != payloads[role])
    ]
    if conflicts:
        raise SubtitleReleaseError(f"release output drift: {sorted(conflicts)}")
    complete = all(path.is_file() for path in paths.values())
    payload = {
        "schema_version": 1,
        "contract": STATUS_CONTRACT,
        "episode_id": request.episode_id,
        "phase": "complete" if complete else "ready_to_finalize",
        "ready": True,
        "complete": complete,
        "missing_inputs": [],
        "expected_inputs": {},
        "expected_outputs": {
            role: path.relative_to(request.root).as_posix() for role, path in paths.items()
        },
        "release_srt_sha256": _sha256(bundle.release_srt),
    }
    return 0, _canonical_bytes(payload)


def verify_legacy_bundle(root: Path, *, expected_sha256: str | None = None) -> bytes:
    legacy_root = root.resolve()
    release = legacy_root / "release" / "release-v1-corrected.srt"
    ledger_path = legacy_root / "release" / "release-v1-ledger.json"
    manifest_path = legacy_root / "EXPORT-MANIFEST.json"
    release_raw, ledger_raw, manifest_raw = (
        release.read_bytes(),
        ledger_path.read_bytes(),
        manifest_path.read_bytes(),
    )
    digest = _sha256(release_raw)
    ledger = _load_json(ledger_raw, label="legacy release ledger")
    manifest = _load_json(manifest_raw, label="legacy export manifest")
    if ledger.get("output_srt_sha256") != digest:
        raise SubtitleReleaseError("legacy ledger does not bind release SRT")
    if manifest.get("canonical_release_srt_sha256") != digest:
        raise SubtitleReleaseError("legacy manifest does not bind release SRT")
    if expected_sha256 is not None and digest != expected_sha256:
        raise SubtitleReleaseError("legacy release SRT digest differs from expected")
    cues = _parse_srt(release_raw)
    payload = {
        "schema_version": 1,
        "contract": "podcast-subtitle-memo-dual-audit-legacy-read-compatibility-v1",
        "compatible": True,
        "cue_count": len(cues),
        "release_srt_sha256": digest,
        "release_srt_size_bytes": len(release_raw),
        "legacy_ledger_sha256": _sha256(ledger_raw),
        "legacy_manifest_sha256": _sha256(manifest_raw),
    }
    return _canonical_bytes(payload)


def _existing_path_ref(root: Path, path: Path, *, label: str) -> dict[str, object]:
    resolved = path.resolve()
    try:
        relative = resolved.relative_to(root).as_posix()
    except ValueError as exc:
        raise SubtitleReleaseError(f"{label} must stay inside episode root") from exc
    if not resolved.is_file():
        raise SubtitleReleaseError(f"{label} does not exist")
    raw = resolved.read_bytes()
    return {"path": relative, "sha256": _sha256(raw), "size_bytes": len(raw)}


def _read_pcm_wav(raw: bytes, *, label: str) -> tuple[dict[str, int], bytes]:
    try:
        with wave.open(io.BytesIO(raw), "rb") as handle:
            if handle.getcomptype() != "NONE":
                raise SubtitleReleaseError(f"{label} is not PCM WAV")
            pcm = {
                "channels": handle.getnchannels(),
                "sample_rate_hz": handle.getframerate(),
                "sample_width_bytes": handle.getsampwidth(),
                "frame_count": handle.getnframes(),
            }
            frames = handle.readframes(handle.getnframes())
    except (EOFError, wave.Error) as exc:
        raise SubtitleReleaseError(f"{label} is not a valid PCM WAV") from exc
    if (
        pcm["channels"] not in {1, 2}
        or pcm["sample_rate_hz"] < 8_000
        or pcm["sample_width_bytes"] not in {2, 3}
        or pcm["frame_count"] <= 0
    ):
        raise SubtitleReleaseError(f"{label} PCM format is unsupported")
    return pcm, frames


def _extract_pcm_window(
    normalized_raw: bytes, *, start_ms: int, end_ms: int
) -> tuple[bytes, dict[str, int], int, int]:
    pcm, frames = _read_pcm_wav(normalized_raw, label="normalized audio")
    rate = pcm["sample_rate_hz"]
    duration_ms = round(pcm["frame_count"] * 1000 / rate)
    if start_ms < 0 or end_ms <= start_ms or end_ms > duration_ms:
        raise SubtitleReleaseError("clip window is outside normalized audio")
    start_frame = start_ms * rate // 1000
    end_frame = (end_ms * rate + 999) // 1000
    frame_width = pcm["channels"] * pcm["sample_width_bytes"]
    selected = frames[start_frame * frame_width : end_frame * frame_width]
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(pcm["channels"])
        handle.setsampwidth(pcm["sample_width_bytes"])
        handle.setframerate(rate)
        handle.writeframes(selected)
    actual_start_ms = round(start_frame * 1000 / rate)
    actual_end_ms = round(end_frame * 1000 / rate)
    return buffer.getvalue(), pcm, actual_start_ms, actual_end_ms


def _validate_source_clip(
    *, normalized_raw: bytes, clip_raw: bytes, clip_start_ms: int, clip_end_ms: int
) -> dict[str, int]:
    pcm, _ = _read_pcm_wav(clip_raw, label="clip")
    expected, _, actual_start, actual_end = _extract_pcm_window(
        normalized_raw, start_ms=clip_start_ms, end_ms=clip_end_ms
    )
    if actual_start != clip_start_ms or actual_end != clip_end_ms:
        raise SubtitleReleaseError("clip window is not exactly representable by audio clock")
    if clip_raw != expected:
        raise SubtitleReleaseError("clip bytes are not the declared normalized-audio window")
    return pcm


def prepare_major_audio(
    request: ReleaseRequest,
    *,
    padding_ms: int = 5000,
    plan_output: Path | None = None,
    schema_version: int = 2,
) -> bytes:
    """Deterministically cut audio clips for dual-ASR review.

    ``schema_version=2`` (default) clips every unresolved component;
    ``schema_version=1`` reproduces the legacy major-risk-only plan byte for byte.
    """

    if not isinstance(padding_ms, int) or isinstance(padding_ms, bool) or padding_ms < 0:
        raise SubtitleReleaseError("padding_ms must be a non-negative integer")
    if schema_version not in {1, 2} or isinstance(schema_version, bool):
        raise SubtitleReleaseError("major audio plan schema_version must be 1 or 2")
    normalized_raw = _read_ref(request, "normalized_audio")
    text_raw = _read_ref(request, "text_corrected_srt")
    unresolved_raw = _read_ref(request, "unresolved_components")
    cues = _parse_srt(text_raw)
    cue_by_number = {cue.number: cue for cue in cues}
    major, nonmajor = _unresolved_population(unresolved_raw, cue_count=len(cues))
    population = major if schema_version == 1 else {**major, **nonmajor}
    audio_pcm, _ = _read_pcm_wav(normalized_raw, label="normalized audio")
    audio_duration_ms = round(audio_pcm["frame_count"] * 1000 / audio_pcm["sample_rate_hz"])
    jobs: list[dict[str, object]] = []
    clip_payloads: list[tuple[Path, bytes]] = []
    for component in sorted(population):
        component_id = "cue-" + "-".join(str(number) for number in component)
        target_start = cue_by_number[component[0]].start_ms
        target_end = cue_by_number[component[-1]].end_ms
        requested_start = max(0, target_start - padding_ms)
        requested_end = min(audio_duration_ms, target_end + padding_ms)
        clip_raw, _, clip_start, clip_end = _extract_pcm_window(
            normalized_raw, start_ms=requested_start, end_ms=requested_end
        )
        if clip_start > target_start or clip_end < target_end:
            raise SubtitleReleaseError("prepared clip does not cover the major component")
        relative = f"subtitle-work/memo-dual-audit-v1/major-audio/clips/{component_id}.wav"
        clip_path = _resolve(request.root, relative, label="major clip")
        clip_payloads.append((clip_path, clip_raw))
        job: dict[str, object] = {
            "component_id": component_id,
            "cue_numbers": list(component),
            "target": {"start_ms": target_start, "end_ms": target_end},
            "clip": {
                "path": relative,
                "sha256": _sha256(clip_raw),
                "size_bytes": len(clip_raw),
                "start_ms": clip_start,
                "end_ms": clip_end,
            },
        }
        if schema_version == 2:
            job["major_risk"] = component in major
        jobs.append(job)
    plan_payload: dict[str, object] = {
        "schema_version": 1,
        "contract": MAJOR_AUDIO_PLAN_CONTRACT,
        "policy_version": POLICY_VERSION,
        "episode_id": request.episode_id,
        "normalized_audio": _ref_payload(request.refs["normalized_audio"]),
        "source_text_srt": _ref_payload(request.refs["text_corrected_srt"]),
        "source_unresolved": _ref_payload(request.refs["unresolved_components"]),
        "padding_ms": padding_ms,
        "major_component_count": len(jobs),
        "jobs": jobs,
    }
    if schema_version == 2:
        plan_payload.update(
            schema_version=2,
            policy_version=POLICY_VERSION_V2,
            component_count=len(jobs),
            major_component_count=len(major),
        )
    payload = _canonical_bytes(plan_payload)
    destination = (
        plan_output.resolve()
        if plan_output is not None
        else _resolve(request.root, DEFAULT_MAJOR_AUDIO_PLAN, label="major audio plan")
    )
    try:
        destination.relative_to(request.root)
    except ValueError as exc:
        raise SubtitleReleaseError("major audio plan must stay inside episode root") from exc
    for path, raw in [*clip_payloads, (destination, payload)]:
        if path.exists() and (not path.is_file() or path.read_bytes() != raw):
            raise SubtitleReleaseError(f"major audio overwrite refused: {path}")
    for path, raw in clip_payloads:
        _write_atomic(path, raw)
    _write_atomic(destination, payload)
    return payload


def _package_version(distribution: str) -> str:
    try:
        return importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _local_snapshot(model: str, revision: str) -> Path:
    candidate = Path(model)
    if candidate.is_dir():
        return candidate.resolve()
    try:
        from huggingface_hub import snapshot_download
    except ImportError as exc:  # pragma: no cover - production dependency
        raise SubtitleReleaseError("huggingface-hub is required for ASR execution") from exc
    try:
        return Path(
            snapshot_download(repo_id=model, revision=revision, local_files_only=True)
        ).resolve()
    except Exception as exc:  # pragma: no cover - depends on configured cache
        raise SubtitleReleaseError(
            f"pinned local model snapshot is unavailable: {model}@{revision}"
        ) from exc


def _clip_duration_ms(clip: Path) -> int:
    """Exact PCM duration of one major-audio clip, from its own header."""

    with wave.open(str(clip), "rb") as handle:
        frame_rate, frame_count = handle.getframerate(), handle.getnframes()
    if frame_rate <= 0 or frame_count <= 0:
        raise SubtitleReleaseError(f"major-audio clip has an invalid WAV clock: {clip}")
    return round(frame_count * 1000 / frame_rate)


# 對齊器以固定幀長量化，clip 長度卻是由 cue 邊界＋padding 算出來的，兩者不整除時
# 最後一格必然進位到 clip 尾巴之外。片段不可能結束在音檔結束之後，所以夾回來——
# 這是量化假影，不是觀測。
# 20260722 李海碩 cue-1953：clip 12120ms、Qwen 對齊器 80ms 幀，末段回報 12160ms，
# 被 `_validate_model_evidence` 的 2ms 容差擋下整條線。
# 只夾「不到一幀」等級的溢出；超過這個量級代表單位或位移真的算錯了，要讓它炸，
# 不能靜默把整段壓到結尾。
_ALIGNER_QUANTISATION_SLACK_MS = 250


def _clamped_segment_end_ms(end_ms: int, clip_duration_ms: int) -> int:
    if clip_duration_ms < end_ms <= clip_duration_ms + _ALIGNER_QUANTISATION_SLACK_MS:
        return clip_duration_ms
    return end_ms


def _create_major_provider_runner(
    *,
    family: str,
    model: str,
    revision: str,
    device: str,
    compute_type: str,
    forced_aligner: str | None,
    forced_aligner_revision: str | None,
) -> Callable[..., Mapping[str, object]]:
    """Load one local ASR model and return a reusable per-clip runner."""

    snapshot = _local_snapshot(model, revision)
    if family == "faster":
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:  # pragma: no cover - production dependency
            raise SubtitleReleaseError("faster-whisper runtime is unavailable") from exc
        recognizer = WhisperModel(
            str(snapshot),
            device=device,
            compute_type=compute_type,
            local_files_only=True,
        )

        def run_faster(**kwargs: object) -> Mapping[str, object]:
            clip = kwargs["clip"]
            generated, info = recognizer.transcribe(str(clip), language="zh", word_timestamps=True)
            segments = [
                {
                    "start_ms": round(segment.start * 1000),
                    "end_ms": round(segment.end * 1000),
                    "text": segment.text.strip(),
                }
                for segment in generated
                if segment.text.strip() and segment.end > segment.start
            ]
            transcript = "".join(item["text"] for item in segments)
            return {
                "transcript": transcript,
                "segments": segments,
                "provider_result": {
                    "detected_language": getattr(info, "language", None),
                    "language_probability": getattr(info, "language_probability", None),
                },
                "runtime": f"faster-whisper/{_package_version('faster-whisper')}",
            }

        return run_faster
    if forced_aligner is None or forced_aligner_revision is None:
        raise SubtitleReleaseError(
            "Qwen execution requires forced_aligner and forced_aligner_revision"
        )
    try:
        import torch
        from qwen_asr import Qwen3ASRModel
    except ImportError as exc:  # pragma: no cover - production dependency
        raise SubtitleReleaseError("qwen-asr GPU runtime is unavailable") from exc
    aligner_snapshot = _local_snapshot(forced_aligner, forced_aligner_revision)
    dtype = getattr(torch, compute_type, None)
    if dtype is None:
        raise SubtitleReleaseError(f"unsupported Qwen dtype: {compute_type}")
    recognizer = Qwen3ASRModel.from_pretrained(
        str(snapshot),
        revision=revision,
        dtype=dtype,
        device_map=device,
        forced_aligner=str(aligner_snapshot),
        forced_aligner_kwargs={
            "revision": forced_aligner_revision,
            "dtype": dtype,
            "device_map": device,
            "local_files_only": True,
        },
        max_inference_batch_size=8,
        max_new_tokens=4096,
        local_files_only=True,
    )

    def run_qwen(**kwargs: object) -> Mapping[str, object]:
        clip = Path(str(kwargs["clip"]))
        result = recognizer.transcribe(audio=str(clip), language=None, return_time_stamps=True)[0]
        clip_duration_ms = _clip_duration_ms(clip)
        segments = [
            {
                "start_ms": round(segment.start_time * 1000),
                "end_ms": _clamped_segment_end_ms(round(segment.end_time * 1000), clip_duration_ms),
                "text": segment.text.strip(),
            }
            for segment in (getattr(result, "time_stamps", None) or [])
            if segment.text.strip() and segment.end_time > segment.start_time
        ]
        transcript = "".join(item["text"] for item in segments)
        return {
            "transcript": transcript,
            "segments": segments,
            "provider_result": {"detected_language": getattr(result, "language", None)},
            "runtime": f"qwen-asr/{_package_version('qwen-asr')}",
        }

    return run_qwen


def _validate_major_audio_plan_header(plan: Mapping[str, Any]) -> int:
    """Validate the plan envelope and return its schema version (1 or 2)."""

    version = plan.get("schema_version")
    required = {
        "schema_version",
        "contract",
        "policy_version",
        "episode_id",
        "normalized_audio",
        "source_text_srt",
        "source_unresolved",
        "padding_ms",
        "major_component_count",
        "jobs",
    }
    if version == 2 and not isinstance(version, bool):
        required = required | {"component_count"}
    _require_keys(plan, label="major audio plan", required=required)
    expected_policy = {1: POLICY_VERSION, 2: POLICY_VERSION_V2}
    if (
        isinstance(version, bool)
        or version not in expected_policy
        or plan["contract"] != MAJOR_AUDIO_PLAN_CONTRACT
        or plan["policy_version"] != expected_policy[version]
    ):
        raise SubtitleReleaseError("unsupported major audio plan")
    return version


def _validate_major_audio_plan_jobs(plan: Mapping[str, Any], version: int) -> None:
    jobs = plan["jobs"]
    count_field = "component_count" if version == 2 else "major_component_count"
    if not isinstance(jobs, list) or plan[count_field] != len(jobs):
        raise SubtitleReleaseError("major audio plan job count mismatch")
    required = {"component_id", "cue_numbers", "target", "clip"}
    if version == 2:
        required = required | {"major_risk"}
    for index, job in enumerate(jobs):
        if not isinstance(job, dict):
            raise SubtitleReleaseError(f"major audio job {index} is malformed")
        _require_keys(job, label=f"major audio job {index}", required=required)
        if version == 2 and not isinstance(job["major_risk"], bool):
            raise SubtitleReleaseError(f"major audio job {index} major_risk must be boolean")
    if version == 2 and plan["major_component_count"] != sum(
        1 for job in jobs if job["major_risk"]
    ):
        raise SubtitleReleaseError("major audio plan major count mismatch")


def run_major_asr(
    *,
    episode_root: Path,
    plan_path: Path,
    family: str,
    model: str,
    revision: str,
    device: str,
    compute_type: str,
    forced_aligner: str | None = None,
    forced_aligner_revision: str | None = None,
    provider_runner: Callable[..., Mapping[str, object]] | None = None,
) -> bytes:
    """Execute one ASR family for every job and emit typed evidence."""

    root = episode_root.resolve()
    if family not in {"faster", "qwen"}:
        raise SubtitleReleaseError("ASR family must be faster or qwen")
    if len(revision) != 40 or any(
        character not in "0123456789abcdef" for character in revision.lower()
    ):
        raise SubtitleReleaseError("model revision must be an immutable 40-hex commit")
    if family == "qwen" and (
        forced_aligner_revision is None
        or len(forced_aligner_revision) != 40
        or any(character not in "0123456789abcdef" for character in forced_aligner_revision.lower())
    ):
        raise SubtitleReleaseError(
            "Qwen forced-aligner revision must be an immutable 40-hex commit"
        )
    plan_resolved = plan_path.resolve()
    try:
        plan_resolved.relative_to(root)
    except ValueError as exc:
        raise SubtitleReleaseError("major audio plan must stay inside episode root") from exc
    plan_raw = plan_resolved.read_bytes()
    plan = _load_json(plan_raw, label="major audio plan")
    plan_version = _validate_major_audio_plan_header(plan)
    for label, value in (
        ("normalized_audio", plan["normalized_audio"]),
        ("source_text_srt", plan["source_text_srt"]),
        ("source_unresolved", plan["source_unresolved"]),
    ):
        ref = _file_ref(value, label=f"plan.{label}")
        path = _resolve(root, ref.path, label=f"plan.{label}")
        raw = path.read_bytes()
        if len(raw) != ref.size_bytes or _sha256(raw) != ref.sha256:
            raise SubtitleReleaseError(f"major audio plan source drift: {label}")
    jobs = plan["jobs"]
    _validate_major_audio_plan_jobs(plan, plan_version)
    adapter = (
        "faster-whisper-word-timestamps-v1"
        if family == "faster"
        else "qwen3-asr-forced-alignment-v1"
    )
    emitted: list[dict[str, object]] = []
    active_runner = provider_runner
    for index, job in enumerate(jobs):
        if not isinstance(job, dict):
            raise SubtitleReleaseError(f"major audio job {index} is malformed")
        component_id = job["component_id"]
        if not isinstance(component_id, str) or component_id != (
            "cue-" + "-".join(str(number) for number in job["cue_numbers"])
        ):
            raise SubtitleReleaseError("major audio component identity is invalid")
        clip_value = job["clip"]
        target = job["target"]
        if not isinstance(clip_value, dict) or not isinstance(target, dict):
            raise SubtitleReleaseError("major audio job window is malformed")
        _require_keys(
            clip_value,
            label=f"major audio job {index}.clip",
            required={"path", "sha256", "size_bytes", "start_ms", "end_ms"},
        )
        clip_ref = _file_ref(
            {key: clip_value[key] for key in ("path", "sha256", "size_bytes")},
            label=f"major audio job {index}.clip",
        )
        clip_path = _resolve(root, clip_ref.path, label="major audio clip")
        clip_raw = clip_path.read_bytes()
        if len(clip_raw) != clip_ref.size_bytes or _sha256(clip_raw) != clip_ref.sha256:
            raise SubtitleReleaseError("major audio clip drift")
        output_root = _resolve(
            root,
            f"subtitle-work/memo-dual-audit-v1/major-audio/asr/{family}/{component_id}",
            label="ASR output root",
        )
        provider_path = output_root / "provider-output.json"
        segments_path = output_root / "segments.json"
        raw_result_path = output_root / "raw-result.json"
        evidence_path = output_root / "evidence.json"
        existing_provider = (
            _load_json(provider_path.read_bytes(), label="existing provider output")
            if provider_path.is_file()
            else None
        )
        if existing_provider is not None:
            _require_keys(
                existing_provider,
                label="existing provider output",
                required={
                    "schema_version",
                    "contract",
                    "episode_id",
                    "component_id",
                    "engine",
                    "clip",
                    "completed",
                    "exit_code",
                    "transcript",
                    "segments",
                    "provider_result",
                },
            )
            existing_engine = existing_provider["engine"]
            if not isinstance(existing_engine, dict):
                raise SubtitleReleaseError("existing provider engine is malformed")
            runtime = existing_engine.get("runtime")
            if (
                existing_provider["schema_version"] != 1
                or existing_provider["contract"] != ASR_PROVIDER_OUTPUT_CONTRACT
                or existing_provider["episode_id"] != plan["episode_id"]
                or existing_provider["component_id"] != component_id
                or existing_provider["clip"] != _ref_payload(clip_ref)
                or existing_provider["completed"] is not True
                or existing_provider["exit_code"] != 0
                or not isinstance(runtime, str)
                or not runtime.strip()
                or existing_engine
                != {
                    "family": family,
                    "model": model,
                    "revision": revision.lower(),
                    "adapter": adapter,
                    "runtime": runtime,
                }
            ):
                raise SubtitleReleaseError("existing provider output binding failed")
            result: Mapping[str, object] = {
                "transcript": existing_provider["transcript"],
                "segments": existing_provider["segments"],
                "provider_result": existing_provider["provider_result"],
                "runtime": runtime,
            }
        else:
            if active_runner is None:
                active_runner = _create_major_provider_runner(
                    family=family,
                    model=model,
                    revision=revision,
                    device=device,
                    compute_type=compute_type,
                    forced_aligner=forced_aligner,
                    forced_aligner_revision=forced_aligner_revision,
                )
            result = active_runner(
                family=family,
                clip=clip_path,
                model=model,
                revision=revision,
                device=device,
                compute_type=compute_type,
                forced_aligner=forced_aligner,
                forced_aligner_revision=forced_aligner_revision,
            )
        if not isinstance(result, Mapping) or set(result) != {
            "transcript",
            "segments",
            "provider_result",
            "runtime",
        }:
            raise SubtitleReleaseError("ASR runner returned an invalid result")
        runtime = result["runtime"]
        transcript = result["transcript"]
        segments = result["segments"]
        if not isinstance(runtime, str) or not runtime.strip():
            raise SubtitleReleaseError("ASR runtime identity is empty")
        engine = {
            "family": family,
            "model": model,
            "revision": revision.lower(),
            "adapter": adapter,
            "runtime": runtime,
        }
        provider_payload = _canonical_bytes(
            {
                "schema_version": 1,
                "contract": ASR_PROVIDER_OUTPUT_CONTRACT,
                "episode_id": plan["episode_id"],
                "component_id": component_id,
                "engine": engine,
                "clip": _ref_payload(clip_ref),
                "completed": True,
                "exit_code": 0,
                "transcript": transcript,
                "segments": segments,
                "provider_result": result["provider_result"],
            }
        )
        segments_payload = _canonical_bytes({"segments": segments})
        _write_atomic(provider_path, provider_payload)
        _write_atomic(segments_path, segments_payload)
        _, evidence_raw = build_asr_evidence(
            episode_root=root,
            episode_id=str(plan["episode_id"]),
            component_id=component_id,
            cue_numbers=tuple(job["cue_numbers"]),
            normalized_audio=_resolve(
                root, str(plan["normalized_audio"]["path"]), label="normalized audio"
            ),
            clip=clip_path,
            clip_start_ms=clip_value["start_ms"],
            clip_end_ms=clip_value["end_ms"],
            target_start_ms=target["start_ms"],
            target_end_ms=target["end_ms"],
            family=family,
            model=model,
            revision=revision.lower(),
            adapter=adapter,
            runtime=runtime,
            provider_output=provider_path,
            transcript=str(transcript),
            segments_json=segments_path,
            raw_result_output=raw_result_path,
            evidence_output=evidence_path,
        )
        emitted.append(
            {
                "component_id": component_id,
                "file": _existing_path_ref(root, evidence_path, label="ASR evidence"),
            }
        )
    manifest = _canonical_bytes(
        {
            "schema_version": 1,
            "contract": MAJOR_ASR_RUN_CONTRACT,
            "episode_id": plan["episode_id"],
            "family": family,
            "model": model,
            "revision": revision.lower(),
            "plan": _existing_path_ref(root, plan_resolved, label="major audio plan"),
            "evidence_count": len(emitted),
            "evidence": emitted,
        }
    )
    manifest_path = _resolve(
        root,
        f"subtitle-work/memo-dual-audit-v1/major-audio/asr/{family}/manifest.json",
        label="ASR manifest",
    )
    _write_atomic(manifest_path, manifest)
    return manifest


def _manifest_evidence(
    request: ReleaseRequest, path: Path, *, family: str
) -> tuple[dict[str, FileRef], dict[str, object]]:
    manifest_ref = _existing_path_ref(request.root, path, label=f"{family} manifest")
    manifest = _load_json(path.resolve().read_bytes(), label=f"{family} manifest")
    _require_keys(
        manifest,
        label=f"{family} manifest",
        required={
            "schema_version",
            "contract",
            "episode_id",
            "family",
            "model",
            "revision",
            "plan",
            "evidence_count",
            "evidence",
        },
    )
    if (
        manifest["schema_version"] != 1
        or manifest["contract"] != MAJOR_ASR_RUN_CONTRACT
        or manifest["episode_id"] != request.episode_id
        or manifest["family"] != family
    ):
        raise SubtitleReleaseError(f"{family} manifest binding failed")
    plan_ref = _file_ref(manifest["plan"], label=f"{family} manifest.plan")
    plan_path = _resolve(request.root, plan_ref.path, label=f"{family} manifest.plan")
    plan_raw = plan_path.read_bytes()
    if len(plan_raw) != plan_ref.size_bytes or _sha256(plan_raw) != plan_ref.sha256:
        raise SubtitleReleaseError(f"{family} major audio plan drift")
    entries = manifest["evidence"]
    if not isinstance(entries, list) or manifest["evidence_count"] != len(entries):
        raise SubtitleReleaseError(f"{family} manifest evidence count mismatch")
    mapped: dict[str, FileRef] = {}
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise SubtitleReleaseError(f"{family} evidence entry {index} is malformed")
        _require_keys(
            entry,
            label=f"{family} evidence entry {index}",
            required={"component_id", "file"},
        )
        component_id = entry["component_id"]
        if not isinstance(component_id, str) or component_id in mapped:
            raise SubtitleReleaseError(f"{family} manifest component identity is invalid")
        mapped[component_id] = _file_ref(
            entry["file"], label=f"{family} evidence entry {index}.file"
        )
    return mapped, {
        "file": manifest_ref,
        "plan": _ref_payload(plan_ref),
        "model": manifest["model"],
        "revision": manifest["revision"],
    }


def build_audio_decisions(
    request: ReleaseRequest,
    *,
    faster_manifest: Path,
    qwen_manifest: Path,
    output: Path | None = None,
) -> bytes:
    """Deterministically adjudicate all unresolved items from exact dual-ASR evidence.

    The output version follows the audio plan both manifests were run from: a v1
    plan reproduces the legacy major-only decisions byte for byte, a v2 plan
    (the ``prepare-major-audio`` default) yields tolerant v2 decisions.
    """

    text_srt = _read_ref(request, "text_corrected_srt")
    unresolved_raw = _read_ref(request, "unresolved_components")
    normalized_raw = _read_ref(request, "normalized_audio")
    cues = _parse_srt(text_srt)
    cue_text = {cue.number: cue.text for cue in cues}
    major, nonmajor = _unresolved_population(unresolved_raw, cue_count=len(cues))
    faster_refs, faster_source = _manifest_evidence(request, faster_manifest, family="faster")
    qwen_refs, qwen_source = _manifest_evidence(request, qwen_manifest, family="qwen")
    if faster_source["plan"] != qwen_source["plan"]:
        raise SubtitleReleaseError("dual-ASR manifests use different major audio plans")
    plan_ref = _file_ref(faster_source["plan"], label="major audio plan")
    plan = _load_json(
        _resolve(request.root, plan_ref.path, label="major audio plan").read_bytes(),
        label="major audio plan",
    )
    if _validate_major_audio_plan_header(plan) == 2:
        return _build_audio_decisions_v2(
            request,
            plan=plan,
            text_srt=text_srt,
            unresolved_raw=unresolved_raw,
            normalized_raw=normalized_raw,
            major=major,
            nonmajor=nonmajor,
            faster_refs=faster_refs,
            faster_source=faster_source,
            qwen_refs=qwen_refs,
            qwen_source=qwen_source,
            output=output,
        )
    expected_ids = {"cue-" + "-".join(str(number) for number in component) for component in major}
    if set(faster_refs) != expected_ids or set(qwen_refs) != expected_ids:
        raise SubtitleReleaseError("dual-ASR manifest population differs from major risks")
    major_decisions: list[dict[str, object]] = []
    for component in sorted(major):
        component_id = "cue-" + "-".join(str(number) for number in component)
        target_start = cues[component[0] - 1].start_ms
        target_end = cues[component[-1] - 1].end_ms
        family_results: dict[str, dict[str, object]] = {}
        for family, ref in (
            ("faster", faster_refs[component_id]),
            ("qwen", qwen_refs[component_id]),
        ):
            family_results[family] = _validate_model_evidence(
                request,
                {"file": _ref_payload(ref)},
                label=f"{component_id}.{family}",
                expected_family=family,
                component_id=component_id,
                component=component,
                target_start_ms=target_start,
                target_end_ms=target_end,
                normalized_audio_sha256=_sha256(normalized_raw),
                normalized_audio_size_bytes=len(normalized_raw),
            )
        faster = family_results["faster"]
        qwen = family_results["qwen"]
        if (
            faster["engine"]["model"] != faster_source["model"]
            or faster["engine"]["revision"] != faster_source["revision"]
            or qwen["engine"]["model"] != qwen_source["model"]
            or qwen["engine"]["revision"] != qwen_source["revision"]
        ):
            raise SubtitleReleaseError("ASR manifest model identity differs from evidence")
        if faster["clip"] != qwen["clip"]:
            raise SubtitleReleaseError("dual-ASR evidence does not share exact clip")
        supported = (
            _dual_asr_supported_candidate(
                major[component],
                faster_observation=str(faster["target_observation"]),
                qwen_observation=str(qwen["target_observation"]),
            )
            if len(component) == 1
            else None
        )
        accepted = supported is not None
        major_decisions.append(
            {
                "component_id": component_id,
                "cue_numbers": list(component),
                "decision": ("accept_replacement" if accepted else "retain_memo_original"),
                "reason_code": ("dual_asr_consensus" if accepted else "dual_asr_conflict"),
                "original": {str(number): cue_text[number] for number in component},
                "replacements": ({str(component[0]): supported} if accepted else {}),
                "evidence": {
                    "clip": faster["clip"],
                    "faster": {"file": _ref_payload(faster_refs[component_id])},
                    "qwen": {"file": _ref_payload(qwen_refs[component_id])},
                },
            }
        )
    nonmajor_decisions = [
        {
            "component_id": "cue-" + "-".join(str(number) for number in component),
            "cue_numbers": list(component),
            "original": {str(number): cue_text[number] for number in component},
        }
        for component in sorted(nonmajor)
    ]
    payload = _canonical_bytes(
        {
            "schema_version": 1,
            "contract": AUDIO_DECISIONS_CONTRACT,
            "episode_id": request.episode_id,
            "source_srt_sha256": _sha256(text_srt),
            "source_unresolved_sha256": _sha256(unresolved_raw),
            "major_components": major_decisions,
            "nonmajor_retained_original_components": nonmajor_decisions,
        }
    )
    destination = (
        output.resolve()
        if output is not None
        else _resolve(request.root, request.refs["audio_decisions"].path, label="audio decisions")
    )
    try:
        destination.relative_to(request.root)
    except ValueError as exc:
        raise SubtitleReleaseError("audio decisions output must stay inside episode root") from exc
    _write_atomic(destination, payload)
    return payload


def _write_audio_decisions(request: ReleaseRequest, payload: bytes, output: Path | None) -> None:
    destination = (
        output.resolve()
        if output is not None
        else _resolve(request.root, request.refs["audio_decisions"].path, label="audio decisions")
    )
    try:
        destination.relative_to(request.root)
    except ValueError as exc:
        raise SubtitleReleaseError("audio decisions output must stay inside episode root") from exc
    _write_atomic(destination, payload)


def _build_audio_decisions_v2(
    request: ReleaseRequest,
    *,
    plan: Mapping[str, Any],
    text_srt: bytes,
    unresolved_raw: bytes,
    normalized_raw: bytes,
    major: Mapping[tuple[int, ...], Mapping[str, Any]],
    nonmajor: Mapping[tuple[int, ...], Mapping[str, Any]],
    faster_refs: Mapping[str, FileRef],
    faster_source: Mapping[str, object],
    qwen_refs: Mapping[str, FileRef],
    qwen_source: Mapping[str, object],
    output: Path | None,
) -> bytes:
    """v2: every unresolved component is adjudicated from tolerant dual-ASR evidence."""

    _validate_major_audio_plan_jobs(plan, 2)
    if (
        plan["episode_id"] != request.episode_id
        or plan["normalized_audio"] != _ref_payload(request.refs["normalized_audio"])
        or plan["source_text_srt"] != _ref_payload(request.refs["text_corrected_srt"])
        or plan["source_unresolved"] != _ref_payload(request.refs["unresolved_components"])
    ):
        raise SubtitleReleaseError("audio plan is bound to different sealed sources")
    cues = _parse_srt(text_srt)
    cue_text = {cue.number: cue.text for cue in cues}
    population = {**major, **nonmajor}
    expected_ids = {_component_id(component) for component in population}
    plan_ids = [job["component_id"] for job in plan["jobs"]]
    if len(plan_ids) != len(set(plan_ids)) or set(plan_ids) != expected_ids:
        raise SubtitleReleaseError("audio plan population differs from unresolved components")
    if set(faster_refs) != expected_ids or set(qwen_refs) != expected_ids:
        raise SubtitleReleaseError("dual-ASR manifest population differs from audio plan")
    components: list[dict[str, object]] = []
    for component in sorted(population):
        component_id = _component_id(component)
        target_start = cues[component[0] - 1].start_ms
        target_end = cues[component[-1] - 1].end_ms
        family_results: dict[str, dict[str, object]] = {}
        for family, ref in (
            ("faster", faster_refs[component_id]),
            ("qwen", qwen_refs[component_id]),
        ):
            family_results[family] = _validate_model_evidence(
                request,
                {"file": _ref_payload(ref)},
                label=f"{component_id}.{family}",
                expected_family=family,
                component_id=component_id,
                component=component,
                target_start_ms=target_start,
                target_end_ms=target_end,
                normalized_audio_sha256=_sha256(normalized_raw),
                normalized_audio_size_bytes=len(normalized_raw),
            )
        faster = family_results["faster"]
        qwen = family_results["qwen"]
        if (
            faster["engine"]["model"] != faster_source["model"]
            or faster["engine"]["revision"] != faster_source["revision"]
            or qwen["engine"]["model"] != qwen_source["model"]
            or qwen["engine"]["revision"] != qwen_source["revision"]
        ):
            raise SubtitleReleaseError("ASR manifest model identity differs from evidence")
        if faster["clip"] != qwen["clip"]:
            raise SubtitleReleaseError("dual-ASR evidence does not share exact clip")
        decision, reason_code, accepted = _v2_component_decision(
            population[component],
            memo_text="\n".join(cue_text[number] for number in component),
            single_cue=len(component) == 1,
            faster_observation=str(faster["target_observation"]),
            qwen_observation=str(qwen["target_observation"]),
        )
        components.append(
            {
                "component_id": component_id,
                "cue_numbers": list(component),
                "major_risk": component in major,
                "decision": decision,
                "reason_code": reason_code,
                "original": {str(number): cue_text[number] for number in component},
                "replacements": ({str(component[0]): accepted} if accepted is not None else {}),
                "evidence": {
                    "clip": faster["clip"],
                    "faster": {"file": _ref_payload(faster_refs[component_id])},
                    "qwen": {"file": _ref_payload(qwen_refs[component_id])},
                },
            }
        )
    payload = _canonical_bytes(
        {
            "schema_version": 2,
            "contract": AUDIO_DECISIONS_CONTRACT,
            "policy_version": POLICY_VERSION_V2,
            "episode_id": request.episode_id,
            "source_srt_sha256": _sha256(text_srt),
            "source_unresolved_sha256": _sha256(unresolved_raw),
            "components": components,
        }
    )
    _write_audio_decisions(request, payload, output)
    return payload


def prepare_audio_reading(request: ReleaseRequest, *, output: Path | None = None) -> bytes:
    """Write Reader C's deterministic input packet (v3 requests only).

    Ordering: dual-ASR → ``build-audio-decisions`` → seal → this command → the
    agent writes ``audio_reading`` bound to this packet's SHA-256 → seal → finalize.
    ``build_release`` re-derives the same packet, so a stale or edited packet can
    never be what the reading is applied against.
    """

    if not _has_audio_reading(request):
        raise SubtitleReleaseError(
            "request declares no audio_reading input; re-init it for a v3 release"
        )
    text_srt = _read_ref(request, "text_corrected_srt")
    unresolved_raw = _read_ref(request, "unresolved_components")
    normalized_raw = _read_ref(request, "normalized_audio")
    decisions_raw = _read_ref(request, "audio_decisions")
    if _audio_decisions_schema_version(decisions_raw) != 2:
        raise SubtitleReleaseError("audio reading requires v2 audio decisions")
    replay = _replay_audio_decisions_v2(
        request,
        ledger=_load_json(decisions_raw, label="audio decisions"),
        text_srt=text_srt,
        unresolved_raw=unresolved_raw,
        normalized_audio_sha256=_sha256(normalized_raw),
        normalized_audio_size_bytes=len(normalized_raw),
    )
    packet = _audio_reading_packet(
        request,
        replay=replay,
        audio_decisions_raw=decisions_raw,
        text_srt=text_srt,
        unresolved_raw=unresolved_raw,
    )
    destination = (
        output.resolve()
        if output is not None
        else _resolve(request.root, DEFAULT_AUDIO_READING_INPUT, label="audio reading input")
    )
    try:
        destination.relative_to(request.root)
    except ValueError as exc:
        raise SubtitleReleaseError("audio reading input must stay inside episode root") from exc
    _write_atomic(destination, packet)
    return packet


def build_asr_evidence(
    *,
    episode_root: Path,
    episode_id: str,
    component_id: str,
    cue_numbers: Sequence[int],
    normalized_audio: Path,
    clip: Path,
    clip_start_ms: int,
    clip_end_ms: int,
    target_start_ms: int,
    target_end_ms: int,
    family: str,
    model: str,
    revision: str,
    adapter: str,
    runtime: str,
    provider_output: Path,
    transcript: str | None,
    segments_json: Path | None,
    raw_result_output: Path,
    evidence_output: Path,
) -> tuple[bytes, bytes]:
    """Wrap one completed provider run in typed, source-bound evidence."""

    root = episode_root.resolve()
    if family not in {"faster", "qwen"}:
        raise SubtitleReleaseError("ASR family must be faster or qwen")
    for label, value in {
        "episode_id": episode_id,
        "component_id": component_id,
        "model": model,
        "revision": revision,
        "adapter": adapter,
        "runtime": runtime,
    }.items():
        if not value.strip():
            raise SubtitleReleaseError(f"{label} must be non-empty")
    if len(revision) != 40 or any(
        character not in "0123456789abcdef" for character in revision.lower()
    ):
        raise SubtitleReleaseError("revision must be an immutable 40-hex commit")
    if not cue_numbers or tuple(sorted(set(cue_numbers))) != tuple(cue_numbers):
        raise SubtitleReleaseError("cue_numbers must be sorted and unique")
    audio_ref = _existing_path_ref(root, normalized_audio, label="normalized audio")
    clip_ref = _existing_path_ref(root, clip, label="clip")
    provider_ref = _existing_path_ref(root, provider_output, label="provider output")
    normalized_raw = normalized_audio.resolve().read_bytes()
    clip_raw = clip.resolve().read_bytes()
    if (
        clip_start_ms < 0
        or clip_end_ms <= clip_start_ms
        or clip_start_ms > target_start_ms
        or clip_end_ms < target_end_ms
    ):
        raise SubtitleReleaseError("clip window does not cover target")
    pcm = _validate_source_clip(
        normalized_raw=normalized_raw,
        clip_raw=clip_raw,
        clip_start_ms=clip_start_ms,
        clip_end_ms=clip_end_ms,
    )
    duration_ms = round(pcm["frame_count"] * 1000 / pcm["sample_rate_hz"])
    if abs(duration_ms - (clip_end_ms - clip_start_ms)) > 2:
        raise SubtitleReleaseError("clip duration differs from declared window")
    provider = _load_json(provider_output.resolve().read_bytes(), label="provider output")
    _require_keys(
        provider,
        label="provider output",
        required={
            "schema_version",
            "contract",
            "episode_id",
            "component_id",
            "engine",
            "clip",
            "completed",
            "exit_code",
            "transcript",
            "segments",
            "provider_result",
        },
    )
    expected_engine = {
        "family": family,
        "model": model,
        "revision": revision,
        "adapter": adapter,
        "runtime": runtime,
    }
    if (
        provider["schema_version"] != 1
        or provider["contract"] != ASR_PROVIDER_OUTPUT_CONTRACT
        or provider["episode_id"] != episode_id
        or provider["component_id"] != component_id
        or provider["engine"] != expected_engine
        or provider["clip"] != clip_ref
        or provider["completed"] is not True
        or provider["exit_code"] != 0
    ):
        raise SubtitleReleaseError("provider output binding or execution failed")
    provider_transcript = provider["transcript"]
    segments = provider["segments"]
    if not isinstance(provider_transcript, str):
        raise SubtitleReleaseError("provider output transcript is empty")
    if not isinstance(segments, list):
        raise SubtitleReleaseError("provider output must contain non-empty segments")
    # `completed` + `exit_code == 0` above already separate "the engine ran" from "the
    # engine crashed".  A successful run that returns no speech is a real observation of
    # silence and must stay auditable; only an *inconsistent* pair (text without
    # segments, or segments without text) is malformed.
    if bool(provider_transcript.strip()) != bool(segments):
        raise SubtitleReleaseError("provider output transcript and segments disagree")
    if transcript is not None and transcript != provider_transcript:
        raise SubtitleReleaseError("transcript differs from provider output")
    if segments_json is not None:
        supplied_segments = _load_json(
            segments_json.resolve().read_bytes(), label="segments JSON"
        ).get("segments")
        if supplied_segments != segments:
            raise SubtitleReleaseError("segments differ from provider output")
    transcript = provider_transcript
    raw_payload = {
        "schema_version": 1,
        "contract": ASR_RAW_RESULT_CONTRACT,
        "episode_id": episode_id,
        "component_id": component_id,
        "engine_family": family,
        "completed": True,
        "exit_code": 0,
        "provider_output": provider_ref,
        "transcript": transcript,
        "segments": segments,
    }
    raw_result = _canonical_bytes(raw_payload)
    try:
        raw_relative = raw_result_output.resolve().relative_to(root).as_posix()
        evidence_output.resolve().relative_to(root)
    except ValueError as exc:
        raise SubtitleReleaseError("evidence outputs must stay inside episode root") from exc
    evidence_payload = {
        "schema_version": 1,
        "contract": ASR_EVIDENCE_CONTRACT,
        "episode_id": episode_id,
        "component_id": component_id,
        "cue_numbers": list(cue_numbers),
        "normalized_audio": {
            "sha256": audio_ref["sha256"],
            "size_bytes": audio_ref["size_bytes"],
        },
        "clip": {
            "file": clip_ref,
            "start_ms": clip_start_ms,
            "end_ms": clip_end_ms,
            "pcm": pcm,
        },
        "target": {"start_ms": target_start_ms, "end_ms": target_end_ms},
        "engine": {
            "family": family,
            "model": model,
            "revision": revision,
            "adapter": adapter,
            "runtime": runtime,
        },
        "raw_result": {
            "path": raw_relative,
            "sha256": _sha256(raw_result),
            "size_bytes": len(raw_result),
        },
        "execution": {"completed": True, "exit_code": 0},
        "recognition": {
            "text": transcript,
            "segments": segments,
            "raw_result_sha256": _sha256(raw_result),
        },
    }
    evidence = _canonical_bytes(evidence_payload)
    for path, payload in (
        (raw_result_output.resolve(), raw_result),
        (evidence_output.resolve(), evidence),
    ):
        if path.exists() and path.read_bytes() != payload:
            raise SubtitleReleaseError(f"evidence overwrite refused: {path}")
    _write_atomic(raw_result_output.resolve(), raw_result)
    _write_atomic(evidence_output.resolve(), evidence)
    return raw_result, evidence


def _emit(payload: bytes, output: Path | None) -> None:
    if output is None:
        sys.stdout.buffer.write(payload)
        return
    # Operator status receipts are mutable phase snapshots. Terminal release
    # artifacts remain immutable and continue to use _write_atomic/finalize.
    _replace_atomic(output.resolve(), payload)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    init = subparsers.add_parser(
        "init", help="create a resumable request with standard expected paths"
    )
    init.add_argument("--episode-root", type=Path, required=True)
    init.add_argument("--episode-id", required=True)
    init.add_argument("--request-output", type=Path)
    init.add_argument(
        "--path",
        action="append",
        default=[],
        metavar="ROLE=RELATIVE_PATH",
        help="override one standard input path",
    )
    init.add_argument(
        "--without-audio-reading",
        action="store_true",
        help="pre-v3 role set (no Reader C input) for replaying v1/v2 episodes",
    )
    status_parser = subparsers.add_parser("status", help="report the resumable phase")
    status_parser.add_argument("--request", type=Path, required=True)
    status_parser.add_argument("--status-output", type=Path)
    finalize_parser = subparsers.add_parser(
        "finalize", help="verify all evidence and commit the release bundle"
    )
    finalize_parser.add_argument("--request", type=Path, required=True)
    finalize_parser.add_argument("--status-output", type=Path)
    seal = subparsers.add_parser("seal", help="seal hashes for every input that currently exists")
    seal.add_argument("--request", type=Path, required=True)
    seal.add_argument("--status-output", type=Path)
    legacy = subparsers.add_parser(
        "verify-legacy", help="read-only verification for the former degraded bundle"
    )
    legacy.add_argument("--legacy-root", type=Path, required=True)
    legacy.add_argument("--expected-srt-sha256")
    legacy.add_argument("--status-output", type=Path)
    evidence = subparsers.add_parser(
        "build-asr-evidence", help="wrap one completed ASR run in typed evidence"
    )
    evidence.add_argument("--episode-root", type=Path, required=True)
    evidence.add_argument("--episode-id", required=True)
    evidence.add_argument("--component-id", required=True)
    evidence.add_argument("--cue-numbers", required=True)
    evidence.add_argument("--normalized-audio", type=Path, required=True)
    evidence.add_argument("--clip", type=Path, required=True)
    evidence.add_argument("--clip-start-ms", type=int, required=True)
    evidence.add_argument("--clip-end-ms", type=int, required=True)
    evidence.add_argument("--target-start-ms", type=int, required=True)
    evidence.add_argument("--target-end-ms", type=int, required=True)
    evidence.add_argument("--family", choices=("faster", "qwen"), required=True)
    evidence.add_argument("--model", required=True)
    evidence.add_argument("--revision", required=True)
    evidence.add_argument("--adapter", required=True)
    evidence.add_argument("--runtime", required=True)
    evidence.add_argument("--provider-output", type=Path, required=True)
    evidence.add_argument("--transcript")
    evidence.add_argument("--segments-json", type=Path)
    evidence.add_argument("--raw-result-output", type=Path, required=True)
    evidence.add_argument("--evidence-output", type=Path, required=True)
    prepare = subparsers.add_parser(
        "prepare-major-audio",
        help=(
            "deterministically cut normalized-audio clips for every unresolved "
            "component (v2 default; --schema-version 1 = legacy major-risk only)"
        ),
    )
    prepare.add_argument("--request", type=Path, required=True)
    prepare.add_argument("--padding-ms", type=int, default=5000)
    prepare.add_argument("--plan-output", type=Path)
    prepare.add_argument("--schema-version", type=int, choices=(1, 2), default=2)
    run_asr = subparsers.add_parser(
        "run-major-asr", help="run Faster-Whisper or Qwen3-ASR over every job of an audio plan"
    )
    run_asr.add_argument("--episode-root", type=Path, required=True)
    run_asr.add_argument("--plan", type=Path, required=True)
    run_asr.add_argument("--family", choices=("faster", "qwen"), required=True)
    run_asr.add_argument("--model", required=True)
    run_asr.add_argument("--revision", required=True)
    run_asr.add_argument("--device", default="cuda")
    run_asr.add_argument("--compute-type", default="float16")
    run_asr.add_argument("--forced-aligner")
    run_asr.add_argument("--forced-aligner-revision")
    decisions = subparsers.add_parser(
        "build-audio-decisions",
        help="deterministically adjudicate the audio plan population from both ASR manifests",
    )
    decisions.add_argument("--request", type=Path, required=True)
    decisions.add_argument("--faster-manifest", type=Path, required=True)
    decisions.add_argument("--qwen-manifest", type=Path, required=True)
    decisions.add_argument("--output", type=Path)
    reading = subparsers.add_parser(
        "prepare-audio-reading",
        help="write Reader C's input packet for every component dual-ASR did not accept (v3)",
    )
    reading.add_argument("--request", type=Path, required=True)
    reading.add_argument("--output", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "prepare-major-audio":
        request = seal_request(args.request)
        payload = prepare_major_audio(
            request,
            padding_ms=args.padding_ms,
            plan_output=args.plan_output,
            schema_version=args.schema_version,
        )
        _emit(payload, None)
        return 0
    if args.command == "run-major-asr":
        payload = run_major_asr(
            episode_root=args.episode_root,
            plan_path=args.plan,
            family=args.family,
            model=args.model,
            revision=args.revision,
            device=args.device,
            compute_type=args.compute_type,
            forced_aligner=args.forced_aligner,
            forced_aligner_revision=args.forced_aligner_revision,
        )
        _emit(payload, None)
        return 0
    if args.command == "build-audio-decisions":
        request = seal_request(args.request)
        payload = build_audio_decisions(
            request,
            faster_manifest=args.faster_manifest,
            qwen_manifest=args.qwen_manifest,
            output=args.output,
        )
        _emit(payload, None)
        return 0
    if args.command == "prepare-audio-reading":
        request = seal_request(args.request)
        packet = prepare_audio_reading(request, output=args.output)
        destination = (
            args.output.resolve()
            if args.output is not None
            else request.root / DEFAULT_AUDIO_READING_INPUT
        )
        _emit(
            _canonical_bytes(
                {
                    "contract": AUDIO_READING_INPUT_CONTRACT,
                    "path": destination.relative_to(request.root).as_posix(),
                    "sha256": _sha256(packet),
                    "size_bytes": len(packet),
                    "component_count": _load_json(packet, label="audio reading input")[
                        "component_count"
                    ],
                    "audio_reading_output": request.refs["audio_reading"].path,
                    "status": "awaiting_audio_reading",
                }
            ),
            None,
        )
        return 0
    if args.command == "build-asr-evidence":
        try:
            cue_numbers = tuple(int(value) for value in args.cue_numbers.split(","))
        except ValueError as exc:
            raise SubtitleReleaseError("--cue-numbers must be comma-separated integers") from exc
        _, evidence = build_asr_evidence(
            episode_root=args.episode_root,
            episode_id=args.episode_id,
            component_id=args.component_id,
            cue_numbers=cue_numbers,
            normalized_audio=args.normalized_audio,
            clip=args.clip,
            clip_start_ms=args.clip_start_ms,
            clip_end_ms=args.clip_end_ms,
            target_start_ms=args.target_start_ms,
            target_end_ms=args.target_end_ms,
            family=args.family,
            model=args.model,
            revision=args.revision,
            adapter=args.adapter,
            runtime=args.runtime,
            provider_output=args.provider_output,
            transcript=args.transcript,
            segments_json=args.segments_json,
            raw_result_output=args.raw_result_output,
            evidence_output=args.evidence_output,
        )
        _emit(
            _canonical_bytes(
                {
                    "contract": ASR_EVIDENCE_CONTRACT,
                    "evidence_sha256": _sha256(evidence),
                    "status": "complete",
                }
            ),
            None,
        )
        return 0
    if args.command == "init":
        request_path = init_request(
            args.episode_root,
            episode_id=args.episode_id,
            request_path=args.request_output,
            overrides=args.path,
            audio_reading=not args.without_audio_reading,
        )
        exit_code, payload = status(load_request(request_path))
        _emit(payload, None)
        return exit_code
    if args.command == "verify-legacy":
        payload = verify_legacy_bundle(args.legacy_root, expected_sha256=args.expected_srt_sha256)
        _emit(payload, args.status_output)
        return 0
    request = load_request(args.request)
    if args.command == "status":
        exit_code, payload = status(request)
        _emit(payload, args.status_output)
        return exit_code
    if args.command == "seal":
        request = seal_request(args.request)
        exit_code, payload = status(request)
        _emit(payload, args.status_output)
        return exit_code
    request = seal_request(args.request)
    pending_code, pending_payload = status(request)
    if pending_code != 0:
        _emit(pending_payload, args.status_output)
        return pending_code
    finalize(request)
    exit_code, payload = status(request)
    _emit(payload, args.status_output)
    return exit_code


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SubtitleReleaseError as exc:
        print(f"subtitle release failed: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
