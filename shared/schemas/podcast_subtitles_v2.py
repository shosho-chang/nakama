"""Closed, immutable contracts kept from Podcast Subtitle V2.

ADR-056 (Podcast Subtitle V2) was retired on 2026-11-13 and its pipeline was
removed.  This module keeps only the contracts that the remaining Memo helpers
under ``agents/brook/podcast_subtitles/`` still use: the normalization receipt,
recognition evidence, and the canonical transcript with its review issues and
generation warnings.  Rendered cue numbers and whitespace are never persistent
identity or transcript truth.  Canonical integrity is the ordered sequence of
``(token_id, lexeme)`` pairs.

Closed-set extension protocol
-----------------------------
Every ``Literal`` in this module is closed for ``schema_version=1``.  Adding a
member, changing a field's meaning, or weakening an invariant requires a
schema-version bump and an explicit downstream migration.  Silent extension
is forbidden.

This module is pure Pydantic: no ASR, GPU, LLM, storage, or domain service
imports are permitted.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from datetime import timezone
from typing import Annotated, Literal, TypeAlias

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

SchemaVersion = Literal[1]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]

TranscriptStatus = Literal["draft", "accepted"]
ReceiptStatus = Literal["draft", "accepted"]
IssueStatus = Literal["unresolved", "resolved", "waived"]
GenerationWarningStatus = Literal["requires_full_audit", "mitigated"]
RiskSeverity = Literal["info", "low", "medium", "high", "blocking"]
RiskKind = Literal["text", "timing", "speaker", "semantic", "projection", "provenance"]
NormalizationOutcome = Literal["completed", "failed", "unknown"]
NormalizationProductionSource = Literal["created", "reused", "legacy_unknown"]
NormalizationSourceBindingMethod = Literal[
    "upload_in_current_request",
    "provider_checksum",
    "verified_upstream_handoff",
    "heuristic_filename_duration",
    "legacy_unknown",
]
NormalizationAlignmentMethod = Literal[
    "cross_correlation",
    "identity",
    "fixed_seconds",
    "not_requested",
    "legacy_unverified",
]
NormalizationParameterScope = Literal["algorithm", "output", "adapter"]
CanonicalTimingBasis = Literal[
    "recognition",
    "coarse_span",
    "forced_alignment",
    "human_alignment",
]
CanonicalSpanAlignment = Literal["lexeme_exact", "coarse"]
ParameterScalar: TypeAlias = str | int | float | bool | None


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _ordered_token_pairs(
    tokens: tuple[CanonicalToken, ...] | list[CanonicalToken],
) -> list[list[str]]:
    return [[token.id, token.text] for token in tokens]


def canonical_content_hash(tokens: tuple[CanonicalToken, ...] | list[CanonicalToken]) -> str:
    """Hash canonical truth without rendered whitespace, cues, or timestamps."""

    payload = json.dumps(
        _ordered_token_pairs(tokens), ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _hash_json(payload: object) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _validate_nonblank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be blank")
    return value


_BIDI_CONTROL_CHARACTERS = frozenset(
    {
        "\u061c",
        "\u200e",
        "\u200f",
        "\u202a",
        "\u202b",
        "\u202c",
        "\u202d",
        "\u202e",
        "\u2066",
        "\u2067",
        "\u2068",
        "\u2069",
    }
)


def _validate_bounded_metadata(value: str, field_name: str, *, maximum: int) -> str:
    value = _validate_nonblank(value, field_name)
    if len(value) > maximum:
        raise ValueError(f"{field_name} exceeds {maximum} Unicode scalars")
    if any(
        unicodedata.category(character) in {"Cc", "Cs"} or character in _BIDI_CONTROL_CHARACTERS
        for character in value
    ):
        raise ValueError(f"{field_name} contains forbidden control characters")
    return value


def _validate_subtitle_text(value: str, field_name: str) -> str:
    """Reject hidden physical lines and directional/control injection.

    Subtitle lexemes may contain ordinary Unicode spaces, but one logical token
    or rendered line must never smuggle CR/LF, line/paragraph separators,
    surrogates, or formatting controls into the physical SRT representation.
    """

    value = _validate_nonblank(value, field_name)
    forbidden = {
        character
        for character in value
        if unicodedata.category(character) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
    }
    if forbidden:
        points = ", ".join(f"U+{ord(character):04X}" for character in sorted(forbidden))
        raise ValueError(f"{field_name} contains forbidden subtitle controls: {points}")
    return value


def _validate_timed_tokens(tokens: tuple[EvidenceToken, ...]) -> None:
    seen: set[str] = set()
    previous_end = 0
    for index, token in enumerate(tokens):
        if token.id in seen:
            raise ValueError(f"duplicate token id: {token.id!r}")
        seen.add(token.id)
        if index and token.start_ms < previous_end:
            raise ValueError(
                f"tokens must be monotonic and non-overlapping: {token.id!r} "
                f"starts at {token.start_ms} before prior end {previous_end}"
            )
        previous_end = token.end_ms


class ArtifactDigest(_Contract):
    """Content-addressed immutable artifact reference."""

    schema_version: SchemaVersion = 1
    uri: str
    sha256: Sha256
    size_bytes: int = Field(ge=0)

    @field_validator("uri")
    @classmethod
    def _uri_not_blank(cls, value: str) -> str:
        return _validate_nonblank(value, "uri")


class NormalizationParameter(_Contract):
    """One exact scalar setting submitted to a normalization provider."""

    schema_version: SchemaVersion = 1
    scope: NormalizationParameterScope
    name: str
    value: ParameterScalar

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str) -> str:
        return _validate_nonblank(value, "name")


class NormalizationMetric(_Contract):
    """One immutable measurement used to verify the normalized audio clock."""

    schema_version: SchemaVersion = 1
    name: str
    value: float = Field(allow_inf_nan=False)
    unit: str

    @field_validator("name", "unit")
    @classmethod
    def _metric_text_not_blank(cls, value: str, info: object) -> str:
        return _validate_nonblank(value, getattr(info, "field_name", "value"))


def normalization_settings_hash(
    parameters: tuple[NormalizationParameter, ...] | list[NormalizationParameter],
    *,
    preset: str | None,
) -> str:
    """Hash the settings the provider actually used, never current defaults."""

    ordered = sorted(
        (
            {
                "scope": parameter.scope,
                "name": parameter.name,
                "value": parameter.value,
            }
            for parameter in parameters
        ),
        key=lambda item: (item["scope"], item["name"]),
    )
    return _hash_json({"parameters": ordered, "preset": preset})


class AudioClockMap(_Contract):
    """Verified origin mapping from source audio to normalized audio."""

    schema_version: SchemaVersion = 1
    source_origin_ms: int = Field(ge=0)
    normalized_origin_ms: int = Field(ge=0)
    verified: bool
    drift_ms: float = Field(allow_inf_nan=False)


class NormalizationReceipt(_Contract):
    """Provider-neutral, replayable proof of one normalization execution."""

    schema_version: SchemaVersion = 1
    status: ReceiptStatus = "draft"
    provider: str
    production_id: str | None = None
    production_source: NormalizationProductionSource = "legacy_unknown"
    source_identity_verified: bool = False
    source_binding_method: NormalizationSourceBindingMethod = "legacy_unknown"
    provider_outcome: NormalizationOutcome = "unknown"
    provider_status_code: int | None = None
    provider_status: str | None = None
    source: ArtifactDigest
    normalized: ArtifactDigest
    source_duration_ms: int | None = Field(default=None, gt=0)
    normalized_duration_ms: int | None = Field(default=None, gt=0)
    request_started_at: AwareDatetime | None = None
    completed_at: AwareDatetime | None = None
    provider_created_at: AwareDatetime | None = None
    provider_completed_at: AwareDatetime | None = None
    requested_parameters: tuple[NormalizationParameter, ...] = ()
    submitted_parameters: tuple[NormalizationParameter, ...] | None = None
    preset: str | None = None
    settings_hash: Sha256
    reuse_reason: str | None = None
    original_production_id: str | None = None
    clock_map: AudioClockMap
    alignment_method: NormalizationAlignmentMethod = "legacy_unverified"
    alignment_metrics: tuple[NormalizationMetric, ...] = ()
    alignment_failure_reason: str | None = None

    @field_validator("provider")
    @classmethod
    def _provider_not_blank(cls, value: str) -> str:
        return _validate_nonblank(value, "provider")

    @field_validator(
        "production_id",
        "provider_status",
        "preset",
        "reuse_reason",
        "original_production_id",
        "alignment_failure_reason",
    )
    @classmethod
    def _optional_receipt_text_not_blank(cls, value: str | None, info: object) -> str | None:
        if value is not None:
            return _validate_nonblank(value, getattr(info, "field_name", "value"))
        return value

    @field_validator("provider_status_code", mode="before")
    @classmethod
    def _provider_status_code_is_an_exact_integer(cls, value: object) -> object:
        if value is not None and type(value) is not int:
            raise ValueError("provider_status_code must be an exact integer")
        return value

    @model_validator(mode="after")
    def _receipt_invariants(self) -> NormalizationReceipt:
        for label, parameters in (
            ("requested_parameters", self.requested_parameters),
            ("submitted_parameters", self.submitted_parameters or ()),
        ):
            keys = [(parameter.scope, parameter.name) for parameter in parameters]
            if len(set(keys)) != len(keys):
                raise ValueError(f"{label} contains duplicate scope/name pairs")
            if keys != sorted(keys):
                raise ValueError(f"{label} must be sorted by scope/name")

        metric_names = [metric.name for metric in self.alignment_metrics]
        if len(set(metric_names)) != len(metric_names):
            raise ValueError("alignment_metrics names must be unique")

        for field_name in (
            "request_started_at",
            "completed_at",
            "provider_created_at",
            "provider_completed_at",
        ):
            timestamp = getattr(self, field_name)
            if timestamp is not None and timestamp.utcoffset() != timezone.utc.utcoffset(timestamp):
                raise ValueError(f"{field_name} must use UTC")
        if (
            self.request_started_at is not None
            and self.completed_at is not None
            and self.completed_at < self.request_started_at
        ):
            raise ValueError("completed_at must not precede request_started_at")

        if self.production_source == "created":
            if self.reuse_reason is not None or self.original_production_id is not None:
                raise ValueError("created production cannot have reuse lineage")
        elif self.production_source == "reused":
            if not self.reuse_reason or not self.original_production_id:
                raise ValueError(
                    "reused production requires reuse_reason and original_production_id"
                )

        verified_binding_methods = {
            "upload_in_current_request",
            "provider_checksum",
            "verified_upstream_handoff",
        }
        if self.source_identity_verified != (
            self.source_binding_method in verified_binding_methods
        ):
            raise ValueError(
                "source_identity_verified must exactly match a cryptographic/current-upload "
                "source binding method"
            )
        if self.production_source == "created" and self.source_binding_method not in {
            "upload_in_current_request",
            "provider_checksum",
        }:
            raise ValueError(
                "created production requires current-upload or provider-checksum source binding"
            )

        if self.alignment_method in {"fixed_seconds", "not_requested", "legacy_unverified"}:
            if self.clock_map.verified:
                raise ValueError(
                    f"{self.alignment_method} alignment cannot claim a verified clock map"
                )
        if self.alignment_method in {"cross_correlation", "identity"}:
            if not self.clock_map.verified:
                raise ValueError(f"{self.alignment_method} alignment requires a verified clock map")

        if self.status == "accepted":
            if not self.source_identity_verified:
                raise ValueError("accepted normalization receipt requires verified source identity")
            if self.provider_outcome != "completed":
                raise ValueError("accepted normalization receipt requires completed outcome")
            if self.provider.casefold() == "auphonic":
                if self.provider_status_code != 3:
                    raise ValueError(
                        "accepted Auphonic normalization receipt requires provider status code 3"
                    )
                if self.provider_status is None:
                    raise ValueError(
                        "accepted Auphonic normalization receipt requires provider status"
                    )
            if not self.production_id:
                raise ValueError("accepted normalization receipt requires production_id")
            if self.production_source not in {"created", "reused"}:
                raise ValueError("accepted normalization receipt requires known production source")
            if self.submitted_parameters is None or not self.submitted_parameters:
                raise ValueError("accepted normalization receipt requires submitted parameters")
            expected_settings_hash = normalization_settings_hash(
                self.submitted_parameters,
                preset=self.preset,
            )
            if self.settings_hash != expected_settings_hash:
                raise ValueError(
                    "settings_hash does not match the submitted normalization parameters"
                )
            if self.source_duration_ms is None or self.normalized_duration_ms is None:
                raise ValueError("accepted normalization receipt requires audio durations")
            if self.request_started_at is None or self.completed_at is None:
                raise ValueError("accepted normalization receipt requires execution timestamps")
            if self.alignment_method not in {"cross_correlation", "identity"}:
                raise ValueError(
                    "accepted normalization receipt requires verified cross-correlation or identity"
                )
            if not self.clock_map.verified:
                raise ValueError("accepted normalization receipt requires a verified clock map")
        return self


class EvidenceToken(_Contract):
    """One immutable recognition hypothesis token on the normalized clock."""

    schema_version: SchemaVersion = 1
    id: str
    text: str
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    speaker: str | None = None
    evidence_refs: tuple[str, ...] = ()

    @field_validator("id")
    @classmethod
    def _required_text(cls, value: str, info: object) -> str:
        return _validate_nonblank(value, getattr(info, "field_name", "value"))

    @field_validator("text")
    @classmethod
    def _safe_text(cls, value: str) -> str:
        return _validate_subtitle_text(value, "text")

    @field_validator("speaker")
    @classmethod
    def _optional_speaker_is_safe(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_bounded_metadata(value, "speaker", maximum=256)

    @model_validator(mode="after")
    def _positive_range(self) -> EvidenceToken:
        if self.end_ms <= self.start_ms:
            raise ValueError("end_ms must be greater than start_ms")
        return self


class RecognitionEvidence(_Contract):
    """Complete, versioned output of one recognition adapter invocation."""

    schema_version: SchemaVersion = 1
    episode_id: str
    invocation_id: str
    adapter: str
    model: str
    language: str
    config_hash: Sha256
    raw_output: ArtifactDigest
    raw_output_hash: Sha256
    normalized_audio_hash: Sha256
    tokens: tuple[EvidenceToken, ...]

    @model_validator(mode="after")
    def _ordered_unique_tokens(self) -> RecognitionEvidence:
        for field_name in ("episode_id", "invocation_id", "adapter", "model", "language"):
            _validate_nonblank(getattr(self, field_name), field_name)
        if self.raw_output_hash != self.raw_output.sha256:
            raise ValueError("raw_output_hash must equal raw_output.sha256")
        if not self.tokens:
            raise ValueError("recognition evidence requires at least one token")
        _validate_timed_tokens(self.tokens)
        return self


class CanonicalToken(_Contract):
    """Accepted lexeme; exact timing is optional and never inferred from text width.

    ``coarse_span`` lexemes intentionally carry no individual timestamps.  Their
    reviewed outer AudioSpan lives on :class:`CanonicalSpan`; lexeme edges remain
    valid semantic/display edges but are not cue boundaries.
    """

    schema_version: SchemaVersion = 1
    id: str
    text: str
    start_ms: int | None = Field(default=None, ge=0)
    end_ms: int | None = Field(default=None, gt=0)
    timing_basis: CanonicalTimingBasis = "recognition"
    alignment_evidence_ids: tuple[str, ...] = ()
    speaker: str | None = None
    evidence_ids: tuple[str, ...] = ()
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)

    @field_validator("id")
    @classmethod
    def _required_text(cls, value: str, info: object) -> str:
        return _validate_nonblank(value, getattr(info, "field_name", "value"))

    @field_validator("text")
    @classmethod
    def _safe_text(cls, value: str) -> str:
        return _validate_subtitle_text(value, "text")

    @field_validator("speaker")
    @classmethod
    def _optional_speaker_is_safe(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_bounded_metadata(value, "speaker", maximum=256)

    @model_validator(mode="after")
    def _timing_shape(self) -> CanonicalToken:
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("evidence_ids must be unique")
        if len(set(self.alignment_evidence_ids)) != len(self.alignment_evidence_ids):
            raise ValueError("alignment_evidence_ids must be unique")
        if self.timing_basis == "coarse_span":
            if self.start_ms is not None or self.end_ms is not None:
                raise ValueError("coarse_span lexeme cannot claim individual timestamps")
            if self.alignment_evidence_ids:
                raise ValueError("coarse_span lexeme cannot claim alignment Evidence")
            return self
        if self.start_ms is None or self.end_ms is None:
            raise ValueError(f"{self.timing_basis} lexeme requires exact timestamps")
        if self.end_ms <= self.start_ms:
            raise ValueError("end_ms must be greater than start_ms")
        if self.timing_basis in {"forced_alignment", "human_alignment"} and not (
            self.alignment_evidence_ids
        ):
            raise ValueError(f"{self.timing_basis} lexeme requires alignment Evidence")
        return self


class CanonicalSpan(_Contract):
    """Stable review address and the exact outer AudioSpan for its lexemes."""

    schema_version: SchemaVersion = 1
    id: str
    token_ids: tuple[str, ...]
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    alignment: CanonicalSpanAlignment = "lexeme_exact"
    alignment_evidence_ids: tuple[str, ...] = ()
    lineage: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _nonempty_unique_tokens(self) -> CanonicalSpan:
        if not self.token_ids:
            raise ValueError("canonical span requires token_ids")
        if len(set(self.token_ids)) != len(self.token_ids):
            raise ValueError("canonical span token_ids must be unique")
        if self.end_ms <= self.start_ms:
            raise ValueError("canonical span end_ms must be greater than start_ms")
        if len(set(self.alignment_evidence_ids)) != len(self.alignment_evidence_ids):
            raise ValueError("canonical span alignment_evidence_ids must be unique")
        if self.alignment == "coarse" and self.alignment_evidence_ids:
            raise ValueError("coarse canonical span cannot claim alignment Evidence")
        if self.id in self.lineage:
            raise ValueError("canonical span cannot list itself in lineage")
        return self


class ReviewIssue(_Contract):
    """Open or resolved risk attached to stable canonical spans."""

    schema_version: SchemaVersion = 1
    id: str
    risk: RiskKind
    severity: RiskSeverity
    code: str
    span_ids: tuple[str, ...]
    audio_evidence_ids: tuple[str, ...] = ()
    reference_evidence_ids: tuple[str, ...] = ()
    candidates: tuple[str, ...] = ()
    status: IssueStatus = "unresolved"

    @model_validator(mode="after")
    def _evidence_ids_are_unique(self) -> ReviewIssue:
        if not self.span_ids:
            raise ValueError("review issue requires span_ids")
        if len(set(self.span_ids)) != len(self.span_ids):
            raise ValueError("review issue span_ids must be unique")
        for label, values in (
            ("audio_evidence_ids", self.audio_evidence_ids),
            ("reference_evidence_ids", self.reference_evidence_ids),
        ):
            if len(set(values)) != len(values):
                raise ValueError(f"{label} must be unique")
        for candidate in self.candidates:
            _validate_subtitle_text(candidate, "review issue candidate")
        return self


class GenerationWarning(_Contract):
    """Generation-wide provenance limitation without a fabricated span address."""

    schema_version: SchemaVersion = 1
    id: str
    code: Literal["recognizer_confidence_unavailable"]
    severity: Literal["medium"] = "medium"
    status: GenerationWarningStatus = "requires_full_audit"
    evidence_hashes: tuple[Sha256, ...]
    adapter_ids: tuple[str, ...]
    affected_token_count: int = Field(gt=0)
    mitigation_receipt_set_hash: Sha256 | None = None

    @model_validator(mode="after")
    def _warning_shape(self) -> GenerationWarning:
        if not self.evidence_hashes or len(set(self.evidence_hashes)) != len(self.evidence_hashes):
            raise ValueError("generation warning requires unique Evidence hashes")
        if not self.adapter_ids or any(not value.strip() for value in self.adapter_ids):
            raise ValueError("generation warning requires nonblank Adapter IDs")
        if len(set(self.adapter_ids)) != len(self.adapter_ids):
            raise ValueError("generation warning Adapter IDs must be unique")
        if self.status == "requires_full_audit" and self.mitigation_receipt_set_hash:
            raise ValueError("unmitigated warning cannot carry a mitigation receipt")
        if self.status == "mitigated" and self.mitigation_receipt_set_hash is None:
            raise ValueError("mitigated warning requires a receipt-set hash")
        return self


class AcceptancePolicySnapshot(_Contract):
    """Versioned acceptance rule persisted with every Canonical Generation.

    ``policy_hash`` identifies the complete effective pipeline policy, but a
    hash cannot be reversed after restart.  This deliberately small snapshot
    carries the rule required to re-evaluate whether unresolved low-severity
    issues are allowed in an accepted transcript.
    """

    schema_version: SchemaVersion = 1
    permit_unresolved_low_risk: bool = True


class CanonicalTranscript(_Contract):
    """The sole text truth; accepted state is guarded by hard invariants."""

    schema_version: Literal[1, 2] = 1
    episode_id: str
    generation_id: str
    revision: int = Field(ge=1)
    status: TranscriptStatus = "draft"
    source_audio_hash: Sha256
    normalized_audio_hash: Sha256
    normalization_receipt_hash: Sha256
    evidence_hash: Sha256
    orthographic_projection_evidence_hash: Sha256 | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    reference_evidence_hash: Sha256
    ledger_hash: Sha256
    policy_hash: Sha256
    acceptance_policy: AcceptancePolicySnapshot
    tokens: tuple[CanonicalToken, ...]
    spans: tuple[CanonicalSpan, ...] = ()
    review_issues: tuple[ReviewIssue, ...] = ()
    generation_warnings: tuple[GenerationWarning, ...] = ()
    full_audit_receipt_set_hash: Sha256 | None = None
    verified_speech_coverage_receipt_hash: Sha256 | None = None
    content_hash: Sha256

    @model_validator(mode="after")
    def _canonical_invariants(self) -> CanonicalTranscript:
        if self.schema_version == 1 and self.orthographic_projection_evidence_hash is not None:
            raise ValueError("Canonical schema v1 cannot claim Orthographic Projection Evidence")
        if self.schema_version == 2 and self.orthographic_projection_evidence_hash is None:
            raise ValueError("Canonical schema v2 requires Orthographic Projection Evidence")
        if not self.tokens:
            raise ValueError("canonical transcript requires at least one token")
        token_ids = [token.id for token in self.tokens]
        if len(set(token_ids)) != len(token_ids):
            raise ValueError("canonical token IDs must be unique")
        expected_hash = canonical_content_hash(self.tokens)
        if self.content_hash != expected_hash:
            raise ValueError(
                f"content_hash mismatch: expected {expected_hash}, got {self.content_hash}"
            )

        token_order = {token.id: index for index, token in enumerate(self.tokens)}
        token_by_id = {token.id: token for token in self.tokens}
        if not self.spans:
            raise ValueError("canonical transcript requires a complete span partition")
        span_ids: set[str] = set()
        flattened_span_tokens: list[str] = []
        previous_span_end = 0
        spans_overlap = False
        for span in self.spans:
            if span.id in span_ids:
                raise ValueError(f"duplicate canonical span id: {span.id!r}")
            span_ids.add(span.id)
            try:
                positions = [token_order[token_id] for token_id in span.token_ids]
            except KeyError as exc:
                raise ValueError(f"span references unknown token id: {exc.args[0]!r}") from exc
            if positions != list(range(positions[0], positions[-1] + 1)):
                raise ValueError(f"span {span.id!r} token_ids must be ordered and contiguous")
            if flattened_span_tokens and span.start_ms < previous_span_end:
                spans_overlap = True
            previous_span_end = span.end_ms
            span_tokens = tuple(token_by_id[token_id] for token_id in span.token_ids)
            if span.alignment == "coarse":
                if any(token.timing_basis != "coarse_span" for token in span_tokens):
                    raise ValueError(
                        f"coarse span {span.id!r} may contain only coarse_span lexemes"
                    )
            else:
                if any(token.timing_basis == "coarse_span" for token in span_tokens):
                    raise ValueError(f"lexeme_exact span {span.id!r} cannot contain coarse lexemes")
                previous_token_end: int | None = None
                for token in span_tokens:
                    if token.start_ms is None or token.end_ms is None:
                        raise ValueError(f"lexeme_exact span {span.id!r} requires timed lexemes")
                    if previous_token_end is not None and token.start_ms < previous_token_end:
                        raise ValueError(f"lexeme_exact span {span.id!r} token timing overlaps")
                    previous_token_end = token.end_ms
                if (
                    span_tokens[0].start_ms != span.start_ms
                    or span_tokens[-1].end_ms != span.end_ms
                ):
                    raise ValueError(
                        f"lexeme_exact span {span.id!r} outer timing must match its lexemes"
                    )
            flattened_span_tokens.extend(span.token_ids)

        canonical_token_ids = [token.id for token in self.tokens]
        if flattened_span_tokens != canonical_token_ids:
            raise ValueError(
                "canonical spans must form an ordered, non-overlapping, complete token partition"
            )
        if spans_overlap:
            raise ValueError("canonical spans must be monotonic and non-overlapping")

        issue_ids: set[str] = set()
        for issue in self.review_issues:
            if issue.id in issue_ids:
                raise ValueError(f"duplicate review issue id: {issue.id!r}")
            issue_ids.add(issue.id)
            unknown = set(issue.span_ids) - span_ids
            if unknown:
                raise ValueError(f"review issue references unknown span ids: {sorted(unknown)!r}")

        warning_ids = [warning.id for warning in self.generation_warnings]
        if len(set(warning_ids)) != len(warning_ids):
            raise ValueError("generation warning IDs must be unique")
        mitigation_hashes = {
            warning.mitigation_receipt_set_hash
            for warning in self.generation_warnings
            if warning.status == "mitigated"
        }
        if mitigation_hashes and mitigation_hashes != {self.full_audit_receipt_set_hash}:
            raise ValueError("warning mitigation must bind the transcript audit receipt set")
        # Audio full-audit is universal.  It may additionally mitigate a
        # recognizer-confidence warning, but its receipt set remains required
        # even when every Recognizer supplied token confidence.

        if self.status == "accepted":
            blocking_severities = {"medium", "high", "blocking"}
            if not self.acceptance_policy.permit_unresolved_low_risk:
                blocking_severities.add("low")
            unresolved = [
                issue.id
                for issue in self.review_issues
                if issue.status == "unresolved" and issue.severity in blocking_severities
            ]
            if unresolved:
                raise ValueError(
                    "accepted transcript cannot contain unresolved medium/high/blocking "
                    "or policy-blocking low "
                    f"issues: {unresolved!r}"
                )
            pending_warnings = [
                warning.id
                for warning in self.generation_warnings
                if warning.status == "requires_full_audit"
            ]
            if pending_warnings:
                raise ValueError(
                    "accepted transcript cannot contain an unmitigated generation warning: "
                    f"{pending_warnings!r}"
                )
            if self.full_audit_receipt_set_hash is None:
                raise ValueError(
                    "accepted transcript requires a complete audio full-audit receipt set"
                )
            if self.verified_speech_coverage_receipt_hash is None:
                raise ValueError(
                    "accepted transcript requires verified independent speech coverage"
                )
        return self


__all__ = [
    "AcceptancePolicySnapshot",
    "ArtifactDigest",
    "AudioClockMap",
    "CanonicalSpan",
    "CanonicalToken",
    "CanonicalTranscript",
    "EvidenceToken",
    "GenerationWarning",
    "NormalizationMetric",
    "NormalizationParameter",
    "NormalizationReceipt",
    "NormalizationSourceBindingMethod",
    "RecognitionEvidence",
    "ReviewIssue",
    "canonical_content_hash",
    "normalization_settings_hash",
]
