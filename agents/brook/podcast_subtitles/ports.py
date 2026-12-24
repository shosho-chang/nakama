"""Request/result types and errors shared by the Memo adapters.

This is what remains of the Podcast Subtitle V2 adapter seams after ADR-056 was
retired (2026-11-13): the domain requests and results that the helpers under
``adapters/`` still exchange, and the adapter error hierarchy.  The Protocol
interfaces that used to live here had no implementation left and were removed.

The module keeps its name on purpose.  ``adapters/memo_recognition.py`` hashes
its own bytes into ``adapter_code_hash``, so renaming this module would change
that file's import line and therefore the hash.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from shared.schemas.podcast_subtitles_v2 import (
    NormalizationReceipt,
)

from .hashing import hash_object, sha256_bytes


class AdapterError(RuntimeError):
    """Base error exposed by an Adapter seam."""


class AdapterInputError(AdapterError, ValueError):
    """An Adapter input is malformed, unsupported, or internally inconsistent."""


class AdapterIntegrityError(AdapterError):
    """Input bytes do not match the content identity carried by the request."""


@dataclass(frozen=True, slots=True)
class NormalizeRequest:
    """Normalize one source file without exposing provider-specific controls."""

    source_audio: Path
    output_dir: Path | None = None
    expected_source_hash: str | None = None


@dataclass(frozen=True, slots=True)
class NormalizationResult:
    """Normalized bytes and the receipt that proves their lineage."""

    normalized_audio: Path
    receipt: NormalizationReceipt


@dataclass(frozen=True, slots=True)
class RecognitionContextPolicyV1:
    """Closed recognition request policy: language guidance, never lexical bias."""

    id: Literal["nakama-verbatim-no-lexical-context-v1"] = "nakama-verbatim-no-lexical-context-v1"
    context_bytes: bytes = b""

    def __post_init__(self) -> None:
        if self.context_bytes != b"":
            raise ValueError("production Recognition context must be exact empty bytes")

    @property
    def context_sha256(self) -> str:
        return sha256_bytes(self.context_bytes)

    @property
    def content_hash(self) -> str:
        return hash_object(
            {
                "schema_version": 1,
                "id": self.id,
                "context_sha256": self.context_sha256,
                "context_size_bytes": len(self.context_bytes),
            }
        )


NO_LEXICAL_BIAS_CONTEXT = RecognitionContextPolicyV1()


@dataclass(frozen=True, slots=True)
class RecognitionRequest:
    """Domain input for recognition on the normalized-audio clock."""

    episode_id: str
    invocation_id: str
    normalized_audio: Path
    expected_normalized_audio_hash: str | None = None
    raw_output_dir: Path | None = None
    language_hint: str | None = None
    context_policy: RecognitionContextPolicyV1 = NO_LEXICAL_BIAS_CONTEXT


@dataclass(frozen=True, slots=True)
class RecognitionModelIdentity:
    """Measured executable identity of one recognition Adapter.

    ASR output depends on substantially more than a model label.  The exact
    adapter code, pinned model and aligner revisions, Python / package / CUDA
    runtime, configuration, and execution mode are all part of the executable
    identity that must survive a fresh-process replay.
    """

    adapter_name: str
    adapter_version: str
    model: str
    model_version: str
    aligner: str
    aligner_version: str
    runtime_components: tuple[tuple[str, str], ...]
    runtime_hash: str
    adapter_code_hash: str
    config_hash: str
    execution_mode: Literal["fixture", "local", "import", "other"]

    def __post_init__(self) -> None:
        object.__setattr__(self, "runtime_components", tuple(self.runtime_components))
        for label, value in (
            ("adapter_name", self.adapter_name),
            ("adapter_version", self.adapter_version),
            ("model", self.model),
            ("model_version", self.model_version),
            ("aligner", self.aligner),
            ("aligner_version", self.aligner_version),
        ):
            if not isinstance(value, str) or not value.strip() or value != value.strip():
                raise ValueError(f"Recognition identity {label} must be non-blank and trimmed")
        if not self.runtime_components:
            raise ValueError("Recognition identity requires measured runtime components")
        component_names = tuple(name for name, _value in self.runtime_components)
        if len(set(component_names)) != len(component_names):
            raise ValueError("Recognition runtime component names must be unique")
        if self.runtime_components != tuple(sorted(self.runtime_components)):
            raise ValueError("Recognition runtime components must use canonical name order")
        for name, value in self.runtime_components:
            if (
                not isinstance(name, str)
                or not name.strip()
                or name != name.strip()
                or not isinstance(value, str)
                or not value.strip()
                or value != value.strip()
            ):
                raise ValueError(
                    "Recognition runtime components require non-blank trimmed names and values"
                )
        expected_runtime_hash = hash_object({"runtime_components": self.runtime_components})
        if self.runtime_hash != expected_runtime_hash:
            raise ValueError("Recognition runtime_hash must cover the exact runtime components")
        for label, value in (
            ("runtime_hash", self.runtime_hash),
            ("adapter_code_hash", self.adapter_code_hash),
            ("config_hash", self.config_hash),
        ):
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError(f"Recognition identity {label} must be lowercase SHA-256")

    @property
    def content_hash(self) -> str:
        return hash_object(self)


__all__ = [
    "AdapterError",
    "AdapterInputError",
    "AdapterIntegrityError",
    "NormalizationResult",
    "NormalizeRequest",
    "NO_LEXICAL_BIAS_CONTEXT",
    "RecognitionContextPolicyV1",
    "RecognitionRequest",
    "RecognitionModelIdentity",
]
