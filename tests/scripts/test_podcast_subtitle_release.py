from __future__ import annotations

import hashlib
import inspect
import io
import json
import wave
from pathlib import Path

import pytest

from agents.brook.podcast_subtitles.hashing import canonical_json_bytes
from agents.brook.podcast_subtitles.memo_bundled_runner import (
    MemoBundledRunnerExecutionReceiptV1,
)
from scripts import podcast_subtitle_release as release
from scripts import podcast_subtitle_v2_simple_step7 as simple


@pytest.fixture
def tmp_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("subtitle-release") / "fixture-episode"
    root.mkdir()
    return root


def _canonical(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _srt(cue_count: int = 4) -> bytes:
    blocks = []
    for cue in range(1, cue_count + 1):
        blocks.append(f"{cue}\n00:00:{cue:02d},000 --> 00:00:{cue:02d},900\n原文{cue}")
    return ("\n\n".join(blocks) + "\n").encode()


def _record(proposal: str, *, major_risk: bool = True) -> dict[str, object]:
    return {
        "cue_numbers": [2],
        "start": "00:00:02,000",
        "end": "00:00:02,900",
        "original": "原文2",
        "proposed": proposal,
        "confidence": 0.99,
        "category": "proper_noun",
        "reason": "fixture",
        "evidence": "fixture",
        "major_risk": major_risk,
    }


def _audit(agent: str, cue_count: int, findings: list[dict[str, object]]) -> bytes:
    payload: dict[str, object] = {
        "agent": agent,
        "cues_reviewed": cue_count,
        "audio_reviewed": False,
        "findings": findings,
    }
    if agent == "B":
        payload["risk_cues"] = []
    return _canonical(payload)


def _write(root: Path, relative: str, raw: bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return path


def _ref(root: Path, path: Path) -> dict[str, object]:
    raw = path.read_bytes()
    return {
        "path": path.relative_to(root).as_posix(),
        "sha256": _digest(raw),
        "size_bytes": len(raw),
    }


def _pcm_wav(
    duration_ms: int = 3000,
    *,
    sample_width_bytes: int = 2,
    channels: int = 1,
) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(sample_width_bytes)
        handle.setframerate(16_000)
        frame = b"\0" * (sample_width_bytes * channels)
        handle.writeframes(frame * (16_000 * duration_ms // 1000))
    return buffer.getvalue()


def _memo_execution_lineage(root: Path, *, audio: bytes, memo: bytes) -> dict[str, object]:
    input_wav = _write(root, release._DEFAULT_INPUT_PATHS["normalized_audio"], audio)
    output_srt = _write(root, release._DEFAULT_INPUT_PATHS["memo_srt"], memo)
    runner = _write(root, "subtitle-v2/runtime/memo-whisper.exe", b"memo-runner")
    model = _write(root, "subtitle-v2/runtime/ggml-large-v2.bin", b"large-v2-model")
    stdout = _write(root, "subtitle-v2/memo.stdout", b"")
    stderr = _write(root, "subtitle-v2/memo.stderr", b"")
    receipt_path = root / "subtitle-v2/memo-execution.v1.json"
    invocation_input = root / "subtitle-v2/.memo-staging/normalized.wav"
    prompt = "fixture prompt"
    argv = [
        str(runner.resolve()),
        "-m",
        str(model.resolve()),
        "-l",
        "zh",
        "--prompt",
        prompt,
        "--no-colors",
        "--use-gpu",
        "auto",
        "--output-srt",
        "--max-context",
        "0",
        "--max-len",
        "0",
        "-f",
        str(invocation_input.resolve()),
    ]
    receipt_draft = _canonical(
        {
            "schema_version": 1,
            "contract": "memo-bundled-runner-execution-v1",
            "argv": argv,
            "runner_path": str(runner.resolve()),
            "runner_sha256": _digest(runner.read_bytes()),
            "runner_size_bytes": runner.stat().st_size,
            "model_path": str(model.resolve()),
            "model_sha256": _digest(model.read_bytes()),
            "model_size_bytes": model.stat().st_size,
            "input_wav_path": str(input_wav.resolve()),
            "input_wav_sha256": _digest(audio),
            "input_wav_size_bytes": len(audio),
            "invocation_input_path": str(invocation_input.resolve()),
            "gpu": "auto",
            "language": "zh",
            "prompt": prompt,
            "max_context": 0,
            "max_len": 0,
            "started_at": "2026-08-19T00:00:00+00:00",
            "completed_at": "2026-08-19T00:01:00+00:00",
            "exit_code": 0,
            "stdout_sha256": _digest(b""),
            "stdout_size_bytes": 0,
            "stderr_sha256": _digest(b""),
            "stderr_size_bytes": 0,
            "output_srt_path": str(output_srt.resolve()),
            "output_srt_sha256": _digest(memo),
            "output_srt_size_bytes": len(memo),
        }
    )
    receipt = canonical_json_bytes(
        MemoBundledRunnerExecutionReceiptV1.model_validate_json(receipt_draft, strict=True)
    )
    receipt_path = _write(root, "subtitle-v2/memo-execution.v1.json", receipt)
    return {
        "contract": "memo-bundled-runner-execution-v1",
        "path": receipt_path.relative_to(root).as_posix(),
        "runner_path": str(runner.resolve()),
        "model_path": str(model.resolve()),
        "input_wav_path": input_wav.relative_to(root).as_posix(),
        "output_srt_path": output_srt.relative_to(root).as_posix(),
        "stdout_path": stdout.relative_to(root).as_posix(),
        "stderr_path": stderr.relative_to(root).as_posix(),
        "sha256": _digest(receipt),
        "size_bytes": len(receipt),
        "runner_sha256": _digest(runner.read_bytes()),
        "model_sha256": _digest(model.read_bytes()),
        "input_wav_sha256": _digest(audio),
        "output_srt_sha256": _digest(memo),
        "stdout_sha256": _digest(b""),
        "stderr_sha256": _digest(b""),
        "exit_code": 0,
    }


def _early_inputs(root: Path, *, cue_count: int = 4, audio: bytes | None = None) -> bytes:
    audio = audio or _pcm_wav(max(6000, (cue_count + 1) * 1000))
    memo = _srt(cue_count)
    memo_execution = _memo_execution_lineage(root, audio=audio, memo=memo)
    handoff = _canonical(
        {
            "schema_version": 1,
            "contract": "normalized-audio-handoff-v1",
            "accepted_at": "fixture",
            "normalized_audio_sha256": _digest(audio),
            "normalized_audio_size_bytes": len(audio),
            "normalized_audio_duration_ms": cue_count * 1000,
        }
    )
    recognition = _canonical(
        {
            "schema_version": 1,
            "contract": "memo-recognition-evidence-v1",
            "memo_version": "1.7.5",
            "model": "ggml-large-v2.bin",
            "normalized_audio_sha256": _digest(audio),
            "normalized_audio_size_bytes": len(audio),
            "source_export_sha256": _digest(memo),
            "source_export_size_bytes": len(memo),
            "memo_execution_receipt": memo_execution,
            "tokens": [{"text": f"原文{cue}"} for cue in range(1, cue_count + 1)],
            "unresolved_findings": [],
        }
    )
    recognition_review_sha = _digest(b"fixture-recognition-review")
    recognition_audits = []
    for worker in ("worker-a", "worker-b"):
        audit_path = _write(
            root,
            f"subtitle-v2/audits/recognition-{worker}.json",
            _canonical(
                {
                    "schema_version": 1,
                    "contract": "memo-recognition-worker-audit-v1",
                    "episode_id": root.name,
                    "worker_id": worker,
                    "normalized_audio_sha256": _digest(audio),
                    "normalized_audio_size_bytes": len(audio),
                    "source_export_sha256": _digest(memo),
                    "source_export_size_bytes": len(memo),
                    "review_manifest_sha256": recognition_review_sha,
                    "token_export_sha256": _digest(memo),
                    "memo_execution_receipt_sha256": memo_execution["sha256"],
                    "reviewed_item_count": cue_count,
                    "qc_passed": True,
                    "accepted": True,
                    "unresolved_findings": [],
                }
            ),
        )
        recognition_audits.append(
            {
                "contract": "memo-recognition-worker-audit-v1",
                "worker_id": worker,
                **_ref(root, audit_path),
            }
        )
    recognition_acceptance = _canonical(
        {
            "schema_version": 1,
            "contract": "accepted-memo-recognition-v1",
            "accepted": True,
            "normalized_handoff_manifest_sha256": _digest(handoff),
            "normalized_audio_sha256": _digest(audio),
            "source_export_sha256": _digest(memo),
            "source_export_size_bytes": len(memo),
            "review_manifest_sha256": recognition_review_sha,
            "token_export_sha256": _digest(memo),
            "memo_execution_receipt": memo_execution,
            "reviewer": "agent-quorum",
            "episode_id": root.name,
            "agent_audits": recognition_audits,
            "unresolved_findings": [],
        }
    )
    cue_review_sha = _digest(b"fixture-cue-review")
    cue_audits = []
    for worker in ("worker-c", "worker-d"):
        audit_path = _write(
            root,
            f"subtitle-v2/audits/cue-{worker}.json",
            _canonical(
                {
                    "schema_version": 1,
                    "contract": "memo-cue-worker-audit-v1",
                    "episode_id": root.name,
                    "worker_id": worker,
                    "normalized_audio_sha256": _digest(audio),
                    "normalized_audio_size_bytes": len(audio),
                    "source_export_sha256": _digest(memo),
                    "source_export_size_bytes": len(memo),
                    "review_manifest_sha256": cue_review_sha,
                    "recognition_manifest_sha256": _digest(recognition),
                    "reviewed_item_count": cue_count,
                    "qc_passed": True,
                    "accepted": True,
                    "unresolved_findings": [],
                }
            ),
        )
        cue_audits.append(
            {
                "contract": "memo-cue-worker-audit-v1",
                "worker_id": worker,
                **_ref(root, audit_path),
            }
        )
    cue_acceptance = _canonical(
        {
            "schema_version": 1,
            "contract": "accepted-memo-gui-srt-v1",
            "accepted": True,
            "source_export_sha256": _digest(memo),
            "source_export_size_bytes": len(memo),
            "recognition_manifest_sha256": _digest(recognition),
            "review_manifest_sha256": cue_review_sha,
            "reviewer": "agent-quorum",
            "episode_id": root.name,
            "agent_audits": cue_audits,
            "unresolved_findings": [],
        }
    )
    roles = {
        "normalized_audio": audio,
        "normalized_handoff": handoff,
        "memo_srt": memo,
        "memo_recognition_evidence": recognition,
        "memo_recognition_acceptance": recognition_acceptance,
        "memo_cue_acceptance": cue_acceptance,
    }
    for role, raw in roles.items():
        _write(root, release._DEFAULT_INPUT_PATHS[role], raw)
    return memo


def _text_inputs(
    root: Path, *, cue_count: int = 4, unresolved: str = "major"
) -> tuple[bytes, bytes]:
    memo = (root / release._DEFAULT_INPUT_PATHS["memo_srt"]).read_bytes()
    major_risk = unresolved == "major"
    findings_a = [] if unresolved == "none" else [_record("甲", major_risk=major_risk)]
    findings_b = [] if unresolved == "none" else [_record("乙", major_risk=major_risk)]
    audit_a = _audit("A", cue_count, findings_a)
    audit_b = _audit("B", cue_count, findings_b)
    base_srt, base_ledger, base_needs = simple.merge_official_text_audits(
        srt_bytes=memo, audit_a_bytes=audit_a, audit_b_bytes=audit_b
    )
    if unresolved == "none":
        items: list[dict[str, object]] = []
    else:
        items = [
            {
                "a_proposals": ["甲"],
                "b_proposals": ["乙"],
                "b_risks": [],
                "confidence": "low",
                "cue_numbers": [2],
                "decision": "keep_unresolved",
                "evidence": "fixture",
                "major_risk": unresolved == "major",
                "original": "原文2",
                "reason": "fixture",
                "replacement": None,
            }
        ]
    arbitration = _canonical(
        {
            "schema_version": 1,
            "contract": simple._OFFICIAL_ARBITRATION_CONTRACT,
            "policy_version": simple._OFFICIAL_POLICY_VERSION,
            "episode_id": "fixture-episode",
            "input_hashes": {
                "srt_sha256": _digest(memo),
                "audit_a_sha256": _digest(audit_a),
                "audit_b_sha256": _digest(audit_b),
                "base_queue_sha256": _digest(base_needs),
            },
            "accepted_count": 0,
            "unresolved_count": len(items),
            "items": items,
        }
    )
    text_srt, text_ledger, unresolved_raw = simple.apply_official_arbitration(
        episode_id="fixture-episode",
        srt_bytes=memo,
        audit_a_bytes=audit_a,
        audit_b_bytes=audit_b,
        base_corrected_bytes=base_srt,
        base_ledger_bytes=base_ledger,
        base_needs_audio_bytes=base_needs,
        arbitration_bytes=arbitration,
    )
    roles = {
        "text_audit_a": audit_a,
        "text_audit_b": audit_b,
        "base_corrected_srt": base_srt,
        "base_consensus_ledger": base_ledger,
        "base_needs_audio": base_needs,
        "arbitration": arbitration,
        "text_corrected_srt": text_srt,
        "text_arbitration_ledger": text_ledger,
        "unresolved_components": unresolved_raw,
    }
    for role, raw in roles.items():
        _write(root, release._DEFAULT_INPUT_PATHS[role], raw)
    return text_srt, unresolved_raw


def _audio_inputs(
    root: Path,
    *,
    text_srt: bytes,
    unresolved_raw: bytes,
    population: str = "major",
    decision: str = "retain",
    include_qwen: bool = True,
    reason_code: str | None = None,
) -> None:
    evidence_root = root / "subtitle-work/memo-dual-audit-v1/evidence/cue-2"
    relative_root = evidence_root.relative_to(root).as_posix()
    clip = _write(root, relative_root + "/clip.wav", _pcm_wav())
    observed = "甲" if decision == "accept" else "原文2"
    segments = _write(
        root,
        relative_root + "/segments.json",
        _canonical({"segments": [{"start_ms": 1000, "end_ms": 1900, "text": observed}]}),
    )
    evidence_paths: dict[str, Path] = {}
    for family, model, adapter in (
        ("faster", "faster-whisper-large-v3", "faster-word-timestamps"),
        ("qwen", "Qwen3-ASR-1.7B", "qwen-forced-alignment"),
    ):
        engine = {
            "family": family,
            "model": model,
            "revision": "a" * 40,
            "adapter": adapter,
            "runtime": "fixture-runtime",
        }
        provider = _write(
            root,
            f"{relative_root}/{family}-provider.json",
            _canonical(
                {
                    "schema_version": 1,
                    "contract": release.ASR_PROVIDER_OUTPUT_CONTRACT,
                    "episode_id": "fixture-episode",
                    "component_id": "cue-2",
                    "engine": engine,
                    "clip": _ref(root, clip),
                    "completed": True,
                    "exit_code": 0,
                    "transcript": observed,
                    "segments": [{"start_ms": 1000, "end_ms": 1900, "text": observed}],
                    "provider_result": {"provider": family, "result": "原文2"},
                }
            ),
        )
        raw_result = root / f"{relative_root}/{family}-raw-result.json"
        evidence_path = root / f"{relative_root}/{family}-evidence.json"
        release.build_asr_evidence(
            episode_root=root,
            episode_id="fixture-episode",
            component_id="cue-2",
            cue_numbers=(2,),
            normalized_audio=root / release._DEFAULT_INPUT_PATHS["normalized_audio"],
            clip=clip,
            clip_start_ms=1000,
            clip_end_ms=4000,
            target_start_ms=2000,
            target_end_ms=2900,
            family=family,
            model=model,
            revision="a" * 40,
            adapter=adapter,
            runtime="fixture-runtime",
            provider_output=provider,
            transcript=observed,
            segments_json=segments,
            raw_result_output=raw_result,
            evidence_output=evidence_path,
        )
        evidence_paths[family] = evidence_path
    major: list[dict[str, object]] = []
    nonmajor: list[dict[str, object]] = []
    if population == "major":
        evidence: dict[str, object] = {
            "clip": _ref(root, clip),
            "faster": {"file": _ref(root, evidence_paths["faster"])},
        }
        if include_qwen:
            evidence["qwen"] = {"file": _ref(root, evidence_paths["qwen"])}
        accepted = decision == "accept"
        major.append(
            {
                "component_id": "cue-2",
                "cue_numbers": [2],
                "decision": "accept_replacement" if accepted else "retain_memo_original",
                "reason_code": reason_code
                or ("dual_asr_consensus" if accepted else "dual_asr_conflict"),
                "original": {"2": "原文2"},
                "replacements": {"2": "甲"} if accepted else {},
                "evidence": evidence,
            }
        )
    elif population == "nonmajor":
        nonmajor.append(
            {
                "component_id": "cue-2",
                "cue_numbers": [2],
                "original": {"2": "原文2"},
            }
        )
    audio = _canonical(
        {
            "schema_version": 1,
            "contract": release.AUDIO_DECISIONS_CONTRACT,
            "episode_id": "fixture-episode",
            "source_srt_sha256": _digest(text_srt),
            "source_unresolved_sha256": _digest(unresolved_raw),
            "major_components": major,
            "nonmajor_retained_original_components": nonmajor,
        }
    )
    _write(root, release._DEFAULT_INPUT_PATHS["audio_decisions"], audio)


def _complete_fixture(
    root: Path,
    *,
    cue_count: int = 4,
    population: str = "major",
    decision: str = "retain",
) -> Path:
    _early_inputs(root, cue_count=cue_count)
    unresolved = "none" if population == "zero" else population
    text_srt, unresolved_raw = _text_inputs(root, cue_count=cue_count, unresolved=unresolved)
    _audio_inputs(
        root,
        text_srt=text_srt,
        unresolved_raw=unresolved_raw,
        population=population if population != "zero" else "zero",
        decision=decision,
    )
    request_path = release.init_request(root, episode_id="fixture-episode", audio_reading=False)
    release.seal_request(request_path)
    return request_path


def _refresh_audio_decision_refs(root: Path) -> None:
    audio_path = root / release._DEFAULT_INPUT_PATHS["audio_decisions"]
    audio = json.loads(audio_path.read_bytes())
    evidence_root = root / "subtitle-work/memo-dual-audit-v1/evidence/cue-2"
    audio["major_components"][0]["evidence"]["clip"] = _ref(root, evidence_root / "clip.wav")
    for family in ("faster", "qwen"):
        audio["major_components"][0]["evidence"][family]["file"] = _ref(
            root, evidence_root / f"{family}-evidence.json"
        )
    audio_path.write_bytes(_canonical(audio))


def _mutate_evidence(root: Path, family: str, mutation) -> None:
    path = root / f"subtitle-work/memo-dual-audit-v1/evidence/cue-2/{family}-evidence.json"
    payload = json.loads(path.read_bytes())
    mutation(payload)
    path.write_bytes(_canonical(payload))
    _refresh_audio_decision_refs(root)


def test_init_status_progresses_to_finalize_without_future_hashes(tmp_path: Path) -> None:
    _early_inputs(tmp_path)
    request_path = release.init_request(tmp_path, episode_id="fixture-episode", audio_reading=False)
    request_raw = json.loads(request_path.read_bytes())
    assert request_raw["inputs"]["text_audit_a"]["sha256"] is None
    code, raw = release.status(release.load_request(request_path))
    assert code == 3
    assert json.loads(raw)["phase"] == "awaiting_text_audits"

    _write(
        tmp_path,
        release._DEFAULT_INPUT_PATHS["text_audit_a"],
        _audit("A", 4, [_record("甲")]),
    )
    _write(
        tmp_path,
        release._DEFAULT_INPUT_PATHS["text_audit_b"],
        _audit("B", 4, [_record("乙")]),
    )
    request = release.seal_request(request_path)
    code, raw = release.status(request)
    assert code == 3
    assert json.loads(raw)["phase"] == "awaiting_arbitration"

    text_srt, unresolved_raw = _text_inputs(tmp_path, unresolved="major")
    request = release.seal_request(request_path)
    code, raw = release.status(request)
    assert code == 3
    assert json.loads(raw)["phase"] == "awaiting_major_dual_asr"

    _audio_inputs(tmp_path, text_srt=text_srt, unresolved_raw=unresolved_raw, population="major")
    assert release.main(["finalize", "--request", str(request_path)]) == 0
    output = tmp_path / "subtitle-release/memo-dual-audit-v1"
    assert {path.name for path in output.iterdir()} == {
        "release.srt",
        "release-ledger.json",
        "export-manifest.json",
        "STAGE5-HANDOFF.json",
    }
    assert json.loads((output / "release-ledger.json").read_bytes())["contract"] == (
        release.RELEASE_CONTRACT
    )
    assert (
        json.loads((output / "STAGE5-HANDOFF.json").read_bytes())["contract"]
        == release.STAGE5_HANDOFF_CONTRACT
    )


def test_non_2630_episode_and_conflict_retain_memo(tmp_path: Path) -> None:
    request_path = _complete_fixture(tmp_path, cue_count=3)
    bundle = release.finalize(release.load_request(request_path))
    cues = simple._parse_srt(bundle.release_srt)
    ledger = json.loads(bundle.release_ledger)
    assert len(cues) == 3
    assert cues[1].text == "原文2"
    assert ledger["cue_count"] == 3
    assert ledger["audio_audit"]["retained_major_component_count"] == 1


def test_zero_major_episode_is_valid(tmp_path: Path) -> None:
    request_path = _complete_fixture(tmp_path, population="zero")
    bundle = release.build_release(release.load_request(request_path))
    ledger = json.loads(bundle.release_ledger)
    assert ledger["audio_audit"]["major_component_count"] == 0
    assert ledger["audio_audit"]["major_audio_reviewed_count"] == 0


def test_nonmajor_unresolved_retains_memo_without_audio(tmp_path: Path) -> None:
    request_path = _complete_fixture(tmp_path, population="nonmajor")
    bundle = release.build_release(release.load_request(request_path))
    ledger = json.loads(bundle.release_ledger)
    assert simple._parse_srt(bundle.release_srt)[1].text == "原文2"
    assert ledger["audio_audit"]["major_component_count"] == 0
    assert ledger["audio_audit"]["nonmajor_retained_original_count"] == 1


def test_dual_asr_consensus_applies_replacement(tmp_path: Path) -> None:
    request_path = _complete_fixture(tmp_path, decision="accept")
    bundle = release.build_release(release.load_request(request_path))
    assert simple._parse_srt(bundle.release_srt)[1].text == "甲"


def test_missing_one_major_asr_fails_closed(tmp_path: Path) -> None:
    _early_inputs(tmp_path)
    text_srt, unresolved_raw = _text_inputs(tmp_path, unresolved="major")
    _audio_inputs(
        tmp_path,
        text_srt=text_srt,
        unresolved_raw=unresolved_raw,
        population="major",
        include_qwen=False,
    )
    request_path = release.init_request(tmp_path, episode_id="fixture-episode", audio_reading=False)
    with pytest.raises(release.SubtitleReleaseError, match="missing keys"):
        release.build_release(release.load_request(request_path))


def test_unknown_audio_category_fails_closed(tmp_path: Path) -> None:
    _early_inputs(tmp_path)
    text_srt, unresolved_raw = _text_inputs(tmp_path, unresolved="major")
    _audio_inputs(
        tmp_path,
        text_srt=text_srt,
        unresolved_raw=unresolved_raw,
        population="major",
        reason_code="invented_category",
    )
    request_path = release.init_request(tmp_path, episode_id="fixture-episode", audio_reading=False)
    with pytest.raises(release.SubtitleReleaseError, match="unknown audio reason"):
        release.build_release(release.load_request(request_path))


def test_missing_arbitration_major_risk_cannot_downgrade_component(
    tmp_path: Path,
) -> None:
    request_path = _complete_fixture(tmp_path)
    arbitration_path = tmp_path / release._DEFAULT_INPUT_PATHS["arbitration"]
    arbitration = json.loads(arbitration_path.read_bytes())
    del arbitration["items"][0]["major_risk"]
    arbitration_path.write_bytes(_canonical(arbitration))
    request = release.seal_request(request_path)
    with pytest.raises(release.SubtitleReleaseError, match="major_risk is required"):
        release.build_release(request)


def test_missing_raw_audit_major_risk_fails_official_merge(tmp_path: Path) -> None:
    memo = _srt()
    a = _record("甲")
    del a["major_risk"]
    with pytest.raises(simple.SimpleStep7Error, match="requires boolean major_risk"):
        simple.merge_official_text_audits(
            srt_bytes=memo,
            audit_a_bytes=_audit("A", 4, [a]),
            audit_b_bytes=_audit("B", 4, [_record("乙")]),
        )


def test_fake_clip_with_synchronized_hashes_is_not_audio_evidence(tmp_path: Path) -> None:
    request_path = _complete_fixture(tmp_path)
    evidence_root = tmp_path / "subtitle-work/memo-dual-audit-v1/evidence/cue-2"
    clip = evidence_root / "clip.wav"
    clip.write_bytes(b"clip")
    for family in ("faster", "qwen"):
        evidence_path = evidence_root / f"{family}-evidence.json"
        evidence = json.loads(evidence_path.read_bytes())
        evidence["clip"]["file"] = _ref(tmp_path, clip)
        evidence_path.write_bytes(_canonical(evidence))
    _refresh_audio_decision_refs(tmp_path)
    request = release.seal_request(request_path)
    with pytest.raises(release.SubtitleReleaseError, match="valid PCM WAV"):
        release.build_release(request)


def test_valid_same_duration_clip_from_wrong_audio_window_fails_closed(
    tmp_path: Path,
) -> None:
    request_path = _complete_fixture(tmp_path)
    evidence_root = tmp_path / "subtitle-work/memo-dual-audit-v1/evidence/cue-2"
    clip = evidence_root / "clip.wav"
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16_000)
        handle.writeframes(b"\x01\x00" * (16_000 * 3))
    clip.write_bytes(buffer.getvalue())
    for family in ("faster", "qwen"):
        evidence_path = evidence_root / f"{family}-evidence.json"
        evidence = json.loads(evidence_path.read_bytes())
        evidence["clip"]["file"] = _ref(tmp_path, clip)
        evidence_path.write_bytes(_canonical(evidence))
    _refresh_audio_decision_refs(tmp_path)
    request = release.seal_request(request_path)
    with pytest.raises(release.SubtitleReleaseError, match="normalized-audio window"):
        release.build_release(request)


def test_builder_refuses_transcript_not_derived_from_provider_output(
    tmp_path: Path,
) -> None:
    _early_inputs(tmp_path)
    text_srt, unresolved_raw = _text_inputs(tmp_path)
    _audio_inputs(tmp_path, text_srt=text_srt, unresolved_raw=unresolved_raw)
    evidence_root = tmp_path / "subtitle-work/memo-dual-audit-v1/evidence/cue-2"
    with pytest.raises(release.SubtitleReleaseError, match="differs from provider"):
        release.build_asr_evidence(
            episode_root=tmp_path,
            episode_id="fixture-episode",
            component_id="cue-2",
            cue_numbers=(2,),
            normalized_audio=tmp_path / release._DEFAULT_INPUT_PATHS["normalized_audio"],
            clip=evidence_root / "clip.wav",
            clip_start_ms=1000,
            clip_end_ms=4000,
            target_start_ms=2000,
            target_end_ms=2900,
            family="faster",
            model="faster-whisper-large-v3",
            revision="a" * 40,
            adapter="faster-word-timestamps",
            runtime="fixture-runtime",
            provider_output=evidence_root / "faster-provider.json",
            transcript="偽造文字",
            segments_json=None,
            raw_result_output=evidence_root / "should-not-exist-raw.json",
            evidence_output=evidence_root / "should-not-exist-evidence.json",
        )
    assert not (evidence_root / "should-not-exist-raw.json").exists()


def test_model_adapter_only_json_is_not_asr_evidence(tmp_path: Path) -> None:
    request_path = _complete_fixture(tmp_path)
    evidence_path = (
        tmp_path / "subtitle-work/memo-dual-audit-v1/evidence/cue-2/faster-evidence.json"
    )
    evidence_path.write_bytes(_canonical({"model": "faster", "adapter": "faster"}))
    _refresh_audio_decision_refs(tmp_path)
    request = release.seal_request(request_path)
    with pytest.raises(release.SubtitleReleaseError, match="missing keys"):
        release.build_release(request)


@pytest.mark.parametrize(
    ("family", "mutation", "message"),
    [
        (
            "faster",
            lambda item: item.update({"episode_id": "wrong-episode"}),
            "another episode",
        ),
        (
            "faster",
            lambda item: item["normalized_audio"].update({"sha256": "0" * 64}),
            "audio binding",
        ),
        (
            "faster",
            lambda item: item["target"].update({"start_ms": 2001}),
            "target window",
        ),
        (
            "faster",
            lambda item: item["engine"].update(
                {"model": "not-the-configured-family", "adapter": "not-faster"}
            ),
            "model family",
        ),
        (
            "qwen",
            lambda item: item["engine"].update({"family": "faster"}),
            "wrong ASR family",
        ),
    ],
)
def test_wrong_typed_asr_identity_fails_closed(
    tmp_path: Path, family: str, mutation, message: str
) -> None:
    request_path = _complete_fixture(tmp_path)
    _mutate_evidence(tmp_path, family, mutation)
    request = release.seal_request(request_path)
    with pytest.raises(release.SubtitleReleaseError, match=message):
        release.build_release(request)


def test_tampered_provider_result_fails_closed(tmp_path: Path) -> None:
    request_path = _complete_fixture(tmp_path)
    provider = tmp_path / "subtitle-work/memo-dual-audit-v1/evidence/cue-2/faster-provider.json"
    provider.write_bytes(b"tampered")
    with pytest.raises(release.SubtitleReleaseError, match="evidence drift"):
        release.build_release(release.load_request(request_path))


def test_official_outputs_contain_no_legacy_degraded_provenance(tmp_path: Path) -> None:
    request_path = _complete_fixture(tmp_path)
    bundle = release.build_release(release.load_request(request_path))
    for raw in (
        bundle.release_ledger,
        bundle.export_manifest,
        bundle.stage5_handoff,
    ):
        assert b"degraded" not in raw
        assert simple._ARBITRATION_MIGRATED_FROM_SHA256.encode() not in raw


def test_tampered_sealed_input_fails_status(tmp_path: Path) -> None:
    request_path = _complete_fixture(tmp_path)
    audit = tmp_path / release._DEFAULT_INPUT_PATHS["text_audit_a"]
    audit.write_bytes(b"tampered")
    with pytest.raises(release.SubtitleReleaseError, match="sealed input drift"):
        release.status(release.load_request(request_path))


def test_release_rejects_missing_or_tampered_quorum_audit(tmp_path: Path) -> None:
    request_path = _complete_fixture(tmp_path)
    receipt_path = tmp_path / release._DEFAULT_INPUT_PATHS["memo_recognition_acceptance"]
    receipt = json.loads(receipt_path.read_bytes())
    audit_path = tmp_path / receipt["agent_audits"][0]["path"]
    audit_path.write_bytes(b"tampered")
    with pytest.raises(release.SubtitleReleaseError, match="evidence drift"):
        release.build_release(release.load_request(request_path))

    receipt["agent_audits"][0]["path"] = "subtitle-v2/audits/missing.json"
    receipt_path.write_bytes(_canonical(receipt))
    request = release.seal_request(request_path)
    with pytest.raises(release.SubtitleReleaseError, match="missing major audio evidence"):
        release.build_release(request)


def test_release_rejects_cross_episode_worker_audit_with_fresh_hash(
    tmp_path: Path,
) -> None:
    request_path = _complete_fixture(tmp_path)
    receipt_path = tmp_path / release._DEFAULT_INPUT_PATHS["memo_cue_acceptance"]
    receipt = json.loads(receipt_path.read_bytes())
    audit_path = tmp_path / receipt["agent_audits"][0]["path"]
    audit = json.loads(audit_path.read_bytes())
    audit["episode_id"] = "another-episode"
    audit_path.write_bytes(_canonical(audit))
    receipt["agent_audits"][0].update(_ref(tmp_path, audit_path))
    receipt_path.write_bytes(_canonical(receipt))
    request = release.seal_request(request_path)
    with pytest.raises(release.SubtitleReleaseError, match="source/review binding"):
        release.build_release(request)


@pytest.mark.parametrize(
    "ref_field",
    [
        "path",
        "runner_path",
        "model_path",
        "output_srt_path",
        "stdout_path",
        "stderr_path",
    ],
)
def test_release_fresh_replay_rejects_tampered_memo_execution_artifact(
    tmp_path: Path, ref_field: str
) -> None:
    request_path = _complete_fixture(tmp_path)
    recognition = json.loads(
        (tmp_path / release._DEFAULT_INPUT_PATHS["memo_recognition_evidence"]).read_bytes()
    )
    ref = recognition["memo_execution_receipt"]
    artifact = Path(ref[ref_field])
    if not artifact.is_absolute():
        artifact = tmp_path / artifact
    artifact.write_bytes(artifact.read_bytes() + b"tamper")

    with pytest.raises(release.SubtitleReleaseError, match="Memo execution|sealed input drift"):
        release.build_release(release.load_request(request_path))


def test_release_rejects_missing_memo_execution_receipt(tmp_path: Path) -> None:
    request_path = _complete_fixture(tmp_path)
    recognition_path = tmp_path / release._DEFAULT_INPUT_PATHS["memo_recognition_evidence"]
    acceptance_path = tmp_path / release._DEFAULT_INPUT_PATHS["memo_recognition_acceptance"]
    recognition = json.loads(recognition_path.read_bytes())
    acceptance = json.loads(acceptance_path.read_bytes())
    recognition["memo_execution_receipt"]["path"] = "subtitle-v2/missing.json"
    acceptance["memo_execution_receipt"]["path"] = "subtitle-v2/missing.json"
    recognition_path.write_bytes(_canonical(recognition))
    acceptance_path.write_bytes(_canonical(acceptance))
    request = release.seal_request(request_path)

    with pytest.raises(release.SubtitleReleaseError, match="Memo execution"):
        release.build_release(request)


def test_official_release_rejects_legacy_recognition_without_execution_lineage(
    tmp_path: Path,
) -> None:
    request_path = _complete_fixture(tmp_path)
    recognition_path = tmp_path / release._DEFAULT_INPUT_PATHS["memo_recognition_evidence"]
    acceptance_path = tmp_path / release._DEFAULT_INPUT_PATHS["memo_recognition_acceptance"]
    recognition = json.loads(recognition_path.read_bytes())
    acceptance = json.loads(acceptance_path.read_bytes())
    recognition.pop("memo_execution_receipt")
    acceptance.pop("memo_execution_receipt")
    recognition_path.write_bytes(_canonical(recognition))
    acceptance_path.write_bytes(_canonical(acceptance))
    request = release.seal_request(request_path)

    with pytest.raises(release.SubtitleReleaseError, match="invalid Memo execution"):
        release.build_release(request)


def test_release_rejects_execution_reference_path_escape(tmp_path: Path) -> None:
    request_path = _complete_fixture(tmp_path)
    recognition_path = tmp_path / release._DEFAULT_INPUT_PATHS["memo_recognition_evidence"]
    acceptance_path = tmp_path / release._DEFAULT_INPUT_PATHS["memo_recognition_acceptance"]
    recognition = json.loads(recognition_path.read_bytes())
    acceptance = json.loads(acceptance_path.read_bytes())
    recognition["memo_execution_receipt"]["path"] = "../another-episode/receipt.json"
    acceptance["memo_execution_receipt"]["path"] = "../another-episode/receipt.json"
    recognition_path.write_bytes(_canonical(recognition))
    acceptance_path.write_bytes(_canonical(acceptance))
    request = release.seal_request(request_path)

    with pytest.raises(release.SubtitleReleaseError, match="invalid Memo execution"):
        release.build_release(request)


def test_tampered_dual_asr_evidence_fails_closed(tmp_path: Path) -> None:
    request_path = _complete_fixture(tmp_path)
    evidence = tmp_path / "subtitle-work/memo-dual-audit-v1/evidence/cue-2/faster-evidence.json"
    evidence.write_bytes(b"tampered")
    with pytest.raises(release.SubtitleReleaseError, match="evidence drift"):
        release.build_release(release.load_request(request_path))


def test_request_path_escape_is_rejected(tmp_path: Path) -> None:
    _early_inputs(tmp_path)
    request_path = release.init_request(tmp_path, episode_id="fixture-episode", audio_reading=False)
    payload = json.loads(request_path.read_bytes())
    payload["inputs"]["normalized_audio"]["path"] = "../escape.wav"
    request_path.write_bytes(_canonical(payload))
    with pytest.raises(release.SubtitleReleaseError, match="escapes"):
        release.load_request(request_path)


def test_init_rejects_episode_id_different_from_episode_directory(
    tmp_path: Path,
) -> None:
    with pytest.raises(release.SubtitleReleaseError, match="episode directory"):
        release.init_request(tmp_path, episode_id="wrong-episode")


def test_load_rejects_tampered_episode_id(tmp_path: Path) -> None:
    _early_inputs(tmp_path)
    request_path = release.init_request(tmp_path, episode_id="fixture-episode", audio_reading=False)
    payload = json.loads(request_path.read_bytes())
    payload["episode_id"] = "tampered-episode"
    request_path.write_bytes(_canonical(payload))
    with pytest.raises(release.SubtitleReleaseError, match="episode directory"):
        release.load_request(request_path)


def test_cli_status_output_is_replaceable_across_phase_transitions(
    tmp_path: Path,
) -> None:
    _early_inputs(tmp_path)
    request_path = release.init_request(tmp_path, episode_id="fixture-episode", audio_reading=False)
    status_path = tmp_path / "subtitle-release/memo-dual-audit-v1/status.json"
    assert (
        release.main(
            [
                "status",
                "--request",
                str(request_path),
                "--status-output",
                str(status_path),
            ]
        )
        == 3
    )
    assert json.loads(status_path.read_bytes())["phase"] == "awaiting_text_audits"

    text_srt, unresolved_raw = _text_inputs(tmp_path, unresolved="major")
    assert (
        release.main(
            [
                "seal",
                "--request",
                str(request_path),
                "--status-output",
                str(status_path),
            ]
        )
        == 3
    )
    assert json.loads(status_path.read_bytes())["phase"] == "awaiting_major_dual_asr"

    _audio_inputs(
        tmp_path,
        text_srt=text_srt,
        unresolved_raw=unresolved_raw,
        population="major",
    )
    assert (
        release.main(
            [
                "finalize",
                "--request",
                str(request_path),
                "--status-output",
                str(status_path),
            ]
        )
        == 0
    )
    assert json.loads(status_path.read_bytes())["phase"] == "complete"


def test_partial_destination_conflict_writes_nothing_else(tmp_path: Path) -> None:
    request_path = _complete_fixture(tmp_path)
    request = release.load_request(request_path)
    output = tmp_path / request.output_directory
    output.mkdir(parents=True)
    (output / "release-ledger.json").write_bytes(b"conflict")
    with pytest.raises(release.SubtitleReleaseError, match="overwrite refused"):
        release.finalize(request)
    assert not (output / "release.srt").exists()
    assert not (output / "export-manifest.json").exists()
    assert not (output / "STAGE5-HANDOFF.json").exists()


def test_same_input_rerun_is_byte_identical(tmp_path: Path) -> None:
    request_path = _complete_fixture(tmp_path)
    request = release.load_request(request_path)
    first = release.finalize(request)
    second = release.finalize(request)
    assert first == second


def test_init_rerun_is_byte_identical(tmp_path: Path) -> None:
    _early_inputs(tmp_path)
    first = release.init_request(tmp_path, episode_id="fixture-episode", audio_reading=False)
    first_raw = first.read_bytes()
    second = release.init_request(tmp_path, episode_id="fixture-episode", audio_reading=False)
    assert second == first
    assert second.read_bytes() == first_raw


def test_production_runner_has_no_formal_module_import() -> None:
    source = inspect.getsource(release)
    assert "agents.brook.podcast_subtitles.module" not in source
    assert "PodcastSubtitleV2" not in source
    assert "VerifiedProjection" not in source


def test_prepare_major_audio_and_run_both_official_asr_families(
    tmp_path: Path,
) -> None:
    _early_inputs(
        tmp_path,
        audio=_pcm_wav(6000, sample_width_bytes=3, channels=2),
    )
    _text_inputs(tmp_path, unresolved="major")
    request_path = release.init_request(tmp_path, episode_id="fixture-episode", audio_reading=False)
    request = release.seal_request(request_path)

    # Legacy v1 producer: still reachable for replaying already-finished episodes.
    plan_raw = release.prepare_major_audio(request, padding_ms=1000, schema_version=1)
    plan_path = tmp_path / release.DEFAULT_MAJOR_AUDIO_PLAN
    assert plan_path.read_bytes() == plan_raw
    plan = json.loads(plan_raw)
    assert plan["contract"] == release.MAJOR_AUDIO_PLAN_CONTRACT
    assert plan["schema_version"] == 1
    assert len(plan["jobs"]) == 1
    assert plan["jobs"][0]["target"] == {"start_ms": 2000, "end_ms": 2900}
    clip = tmp_path / plan["jobs"][0]["clip"]["path"]
    with wave.open(str(clip), "rb") as handle:
        assert handle.getnchannels() == 2
        assert handle.getsampwidth() == 3
        assert handle.getnframes() == 16_000 * 2_900 // 1000

    calls: list[str] = []

    def fake_provider(**kwargs):
        calls.append(kwargs["family"])
        return {
            "transcript": "原文2",
            "segments": [{"start_ms": 1000, "end_ms": 1900, "text": "原文2"}],
            "provider_result": {
                "family": kwargs["family"],
                "completed": True,
                "clip_sha256": _digest(kwargs["clip"].read_bytes()),
            },
            "runtime": f"{kwargs['family']}-fixture-runtime",
        }

    for family, model in (
        ("faster", "Systran/faster-whisper-large-v3"),
        ("qwen", "Qwen/Qwen3-ASR-1.7B"),
    ):
        manifest_raw = release.run_major_asr(
            episode_root=tmp_path,
            plan_path=plan_path,
            family=family,
            model=model,
            revision="a" * 40,
            device="cpu",
            compute_type="int8",
            forced_aligner="Qwen/Qwen3-ForcedAligner-0.6B" if family == "qwen" else None,
            forced_aligner_revision="b" * 40 if family == "qwen" else None,
            provider_runner=fake_provider,
        )
        manifest = json.loads(manifest_raw)
        assert manifest["contract"] == release.MAJOR_ASR_RUN_CONTRACT
        evidence_path = tmp_path / manifest["evidence"][0]["file"]["path"]
        evidence = json.loads(evidence_path.read_bytes())
        assert evidence["engine"]["family"] == family
        assert evidence["component_id"] == "cue-2"
    assert calls == ["faster", "qwen"]
    for family, model in (
        ("faster", "Systran/faster-whisper-large-v3"),
        ("qwen", "Qwen/Qwen3-ASR-1.7B"),
    ):
        release.run_major_asr(
            episode_root=tmp_path,
            plan_path=plan_path,
            family=family,
            model=model,
            revision="a" * 40,
            device="cpu",
            compute_type="int8",
            forced_aligner="Qwen/Qwen3-ForcedAligner-0.6B" if family == "qwen" else None,
            forced_aligner_revision="b" * 40 if family == "qwen" else None,
            provider_runner=fake_provider,
        )
    assert calls == ["faster", "qwen"]

    decisions = json.loads(
        release.build_audio_decisions(
            request,
            faster_manifest=(
                tmp_path / "subtitle-work/memo-dual-audit-v1/major-audio/asr/faster/manifest.json"
            ),
            qwen_manifest=(
                tmp_path / "subtitle-work/memo-dual-audit-v1/major-audio/asr/qwen/manifest.json"
            ),
        )
    )
    assert decisions["major_components"][0]["decision"] == "retain_memo_original"


def test_audio_decision_accepts_only_exact_audit_candidate_and_replays(
    tmp_path: Path,
) -> None:
    _early_inputs(tmp_path)
    _text_inputs(tmp_path, unresolved="major")
    request_path = release.init_request(tmp_path, episode_id="fixture-episode", audio_reading=False)
    request = release.load_request(request_path)
    release.prepare_major_audio(request, padding_ms=1000, schema_version=1)
    plan_path = tmp_path / release.DEFAULT_MAJOR_AUDIO_PLAN

    def candidate_provider(**_kwargs):
        return {
            "transcript": "甲",
            "segments": [{"start_ms": 1000, "end_ms": 1900, "text": "甲"}],
            "provider_result": {"completed": True},
            "runtime": "fixture-runtime",
        }

    for family, model in (
        ("faster", "Systran/faster-whisper-large-v3"),
        ("qwen", "Qwen/Qwen3-ASR-1.7B"),
    ):
        release.run_major_asr(
            episode_root=tmp_path,
            plan_path=plan_path,
            family=family,
            model=model,
            revision="a" * 40,
            device="cpu",
            compute_type="int8",
            forced_aligner="Qwen/Qwen3-ForcedAligner-0.6B" if family == "qwen" else None,
            forced_aligner_revision="b" * 40 if family == "qwen" else None,
            provider_runner=candidate_provider,
        )
    decisions_raw = release.build_audio_decisions(
        request,
        faster_manifest=(
            tmp_path / "subtitle-work/memo-dual-audit-v1/major-audio/asr/faster/manifest.json"
        ),
        qwen_manifest=(
            tmp_path / "subtitle-work/memo-dual-audit-v1/major-audio/asr/qwen/manifest.json"
        ),
    )
    decisions = json.loads(decisions_raw)
    assert decisions["major_components"][0]["replacements"] == {"2": "甲"}
    request = release.seal_request(request_path)
    assert simple._parse_srt(release.build_release(request).release_srt)[1].text == "甲"

    decisions["major_components"][0]["replacements"] = {"2": "任意注入"}
    decision_path = tmp_path / release._DEFAULT_INPUT_PATHS["audio_decisions"]
    decision_path.write_bytes(_canonical(decisions))
    request = release.seal_request(request_path)
    with pytest.raises(release.SubtitleReleaseError, match="fresh audit/dual-ASR"):
        release.build_release(request)


def test_audio_decision_candidates_ignore_explicit_null_audit_proposals() -> None:
    unresolved_item = {
        "a_proposals": [None],
        "b_proposals": ["既有文字候選"],
    }

    assert release._audit_candidates(unresolved_item) == ("既有文字候選",)


def test_prepare_major_audio_zero_major_is_complete_empty_plan(tmp_path: Path) -> None:
    _early_inputs(tmp_path)
    _text_inputs(tmp_path, unresolved="none")
    request = release.load_request(
        release.init_request(tmp_path, episode_id="fixture-episode", audio_reading=False)
    )
    plan = json.loads(release.prepare_major_audio(request))
    assert plan["jobs"] == []
    assert plan["major_component_count"] == 0


def test_v1_audio_decisions_retain_nonmajor_without_provider_calls(tmp_path: Path) -> None:
    """v1 only: non-major never got audio.  v2 clips every unresolved component."""
    _early_inputs(tmp_path)
    _text_inputs(tmp_path, unresolved="nonmajor")
    request = release.load_request(
        release.init_request(tmp_path, episode_id="fixture-episode", audio_reading=False)
    )
    release.prepare_major_audio(request, schema_version=1)
    plan_path = tmp_path / release.DEFAULT_MAJOR_AUDIO_PLAN

    def forbidden_provider(**_kwargs):
        raise AssertionError("zero-major plan must not invoke a provider")

    for family, model in (
        ("faster", "Systran/faster-whisper-large-v3"),
        ("qwen", "Qwen/Qwen3-ASR-1.7B"),
    ):
        release.run_major_asr(
            episode_root=tmp_path,
            plan_path=plan_path,
            family=family,
            model=model,
            revision="a" * 40,
            device="cpu",
            compute_type="int8",
            forced_aligner="Qwen/Qwen3-ForcedAligner-0.6B" if family == "qwen" else None,
            forced_aligner_revision="b" * 40 if family == "qwen" else None,
            provider_runner=forbidden_provider,
        )
    decisions = json.loads(
        release.build_audio_decisions(
            request,
            faster_manifest=(
                tmp_path / "subtitle-work/memo-dual-audit-v1/major-audio/asr/faster/manifest.json"
            ),
            qwen_manifest=(
                tmp_path / "subtitle-work/memo-dual-audit-v1/major-audio/asr/qwen/manifest.json"
            ),
        )
    )
    assert decisions["major_components"] == []
    assert decisions["nonmajor_retained_original_components"][0]["cue_numbers"] == [2]


def test_run_major_asr_rejects_plan_tamper_and_unpinned_revision(
    tmp_path: Path,
) -> None:
    _early_inputs(tmp_path)
    _text_inputs(tmp_path, unresolved="major")
    request = release.load_request(
        release.init_request(tmp_path, episode_id="fixture-episode", audio_reading=False)
    )
    release.prepare_major_audio(request)
    plan_path = tmp_path / release.DEFAULT_MAJOR_AUDIO_PLAN
    plan = json.loads(plan_path.read_bytes())
    plan["jobs"][0]["clip"]["path"] = "../escape.wav"
    plan_path.write_bytes(_canonical(plan))
    with pytest.raises(release.SubtitleReleaseError, match="escapes"):
        release.run_major_asr(
            episode_root=tmp_path,
            plan_path=plan_path,
            family="faster",
            model="Systran/faster-whisper-large-v3",
            revision="a" * 40,
            device="cpu",
            compute_type="int8",
        )


def test_major_asr_loads_once_and_resumes_only_missing_components(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _early_inputs(tmp_path)
    _text_inputs(tmp_path, unresolved="major")
    request = release.load_request(
        release.init_request(tmp_path, episode_id="fixture-episode", audio_reading=False)
    )
    release.prepare_major_audio(request, padding_ms=1000, schema_version=1)
    plan_path = tmp_path / release.DEFAULT_MAJOR_AUDIO_PLAN
    plan = json.loads(plan_path.read_bytes())
    second = json.loads(json.dumps(plan["jobs"][0]))
    second["component_id"] = "cue-3"
    second["cue_numbers"] = [3]
    second["target"] = {"start_ms": 3000, "end_ms": 3900}
    second_clip = tmp_path / second["clip"]["path"].replace("cue-2", "cue-3")
    second_clip.parent.mkdir(parents=True, exist_ok=True)
    source_clip = tmp_path / plan["jobs"][0]["clip"]["path"]
    second_clip.write_bytes(source_clip.read_bytes())
    second["clip"]["path"] = second_clip.relative_to(tmp_path).as_posix()
    plan["jobs"].append(second)
    plan["major_component_count"] = 2
    plan_path.write_bytes(_canonical(plan))

    factory_calls = 0
    provider_calls: list[str] = []

    def failing_factory(**_kwargs):
        nonlocal factory_calls
        factory_calls += 1

        def runner(**kwargs):
            provider_calls.append(kwargs["clip"].stem)
            if kwargs["clip"].stem == "cue-3":
                raise release.SubtitleReleaseError("fixture interruption")
            return {
                "transcript": "原文2",
                "segments": [{"start_ms": 1000, "end_ms": 1900, "text": "原文2"}],
                "provider_result": {"completed": True},
                "runtime": "fixture-runtime",
            }

        return runner

    monkeypatch.setattr(release, "_create_major_provider_runner", failing_factory)
    with pytest.raises(release.SubtitleReleaseError, match="fixture interruption"):
        release.run_major_asr(
            episode_root=tmp_path,
            plan_path=plan_path,
            family="faster",
            model="Systran/faster-whisper-large-v3",
            revision="a" * 40,
            device="cpu",
            compute_type="int8",
        )
    assert factory_calls == 1
    assert provider_calls == ["cue-2", "cue-3"]

    resumed_calls: list[str] = []

    def resumed_factory(**_kwargs):
        def runner(**kwargs):
            resumed_calls.append(kwargs["clip"].stem)
            return {
                "transcript": "原文3",
                "segments": [{"start_ms": 2000, "end_ms": 2900, "text": "原文3"}],
                "provider_result": {"completed": True},
                "runtime": "fixture-runtime",
            }

        return runner

    monkeypatch.setattr(release, "_create_major_provider_runner", resumed_factory)
    release.run_major_asr(
        episode_root=tmp_path,
        plan_path=plan_path,
        family="faster",
        model="Systran/faster-whisper-large-v3",
        revision="a" * 40,
        device="cpu",
        compute_type="int8",
    )
    assert resumed_calls == ["cue-3"]

    monkeypatch.setattr(
        release,
        "_create_major_provider_runner",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("must not reload")),
    )
    release.run_major_asr(
        episode_root=tmp_path,
        plan_path=plan_path,
        family="faster",
        model="Systran/faster-whisper-large-v3",
        revision="a" * 40,
        device="cpu",
        compute_type="int8",
    )
    with pytest.raises(release.SubtitleReleaseError, match="immutable 40-hex"):
        release.run_major_asr(
            episode_root=tmp_path,
            plan_path=plan_path,
            family="faster",
            model="Systran/faster-whisper-large-v3",
            revision="unpinned",
            device="cpu",
            compute_type="int8",
        )


def test_moboo_legacy_bundle_read_compatibility() -> None:
    root = Path(r"G:\Footages\20260814 抹布\subtitle-v2\degraded-audio-release-v1")
    if not root.is_dir():
        pytest.skip("read-only Moboo forensic fixture unavailable")
    raw = release.verify_legacy_bundle(
        root,
        expected_sha256=("8cf28558050e9c5d7cf4fbbcfa430fda9ba534acf20297ac7f4a0b49a674681c"),
    )
    result = json.loads(raw)
    assert result["compatible"] is True
    assert result["cue_count"] == 2630


def _asr_families() -> tuple[tuple[str, str], ...]:
    return (
        ("faster", "Systran/faster-whisper-large-v3"),
        ("qwen", "Qwen/Qwen3-ASR-1.7B"),
    )


def _run_both_families(tmp_path: Path, plan_path: Path, runner) -> None:
    for family, model in _asr_families():
        release.run_major_asr(
            episode_root=tmp_path,
            plan_path=plan_path,
            family=family,
            model=model,
            revision="a" * 40,
            device="cpu",
            compute_type="int8",
            forced_aligner="Qwen/Qwen3-ForcedAligner-0.6B" if family == "qwen" else None,
            forced_aligner_revision="b" * 40 if family == "qwen" else None,
            provider_runner=runner,
        )


def _major_audio_fixture(tmp_path: Path, *, schema_version: int = 1):
    _early_inputs(tmp_path, audio=_pcm_wav(6000, sample_width_bytes=3, channels=2))
    _text_inputs(tmp_path, unresolved="major")
    request = release.seal_request(
        release.init_request(tmp_path, episode_id="fixture-episode", audio_reading=False)
    )
    release.prepare_major_audio(request, padding_ms=1000, schema_version=schema_version)
    return request, tmp_path / release.DEFAULT_MAJOR_AUDIO_PLAN


def test_v1_silent_major_component_is_a_valid_negative_observation(tmp_path: Path) -> None:
    """跑完卻沒聽到語音 != provider 壞掉，整條線不該卡在這裡。

    2026-09-10 20260721 呂冠緯：Memo 在收工後的室內底噪上幻覺出四條 cue，兩份 text
    audit 正確判成 major risk，於是 dual-ASR 被要求去聽一段「本來就沒有語音」的音檔。
    當時三個 guard 都假設 major-risk 窗口一定有語音，release 因此整個卡死。
    靜默是合法的否定觀測：它永遠不可能支持替換，只能導向 retain_memo_original。
    """
    request, plan_path = _major_audio_fixture(tmp_path)

    def silent_provider(**kwargs):
        return {
            "transcript": "",
            "segments": [],
            "provider_result": {
                "family": kwargs["family"],
                "completed": True,
                "clip_sha256": _digest(kwargs["clip"].read_bytes()),
            },
            "runtime": f"{kwargs['family']}-fixture-runtime",
        }

    _run_both_families(tmp_path, plan_path, silent_provider)
    asr = "subtitle-work/memo-dual-audit-v1/major-audio/asr"
    decisions = json.loads(
        release.build_audio_decisions(
            request,
            faster_manifest=tmp_path / f"{asr}/faster/manifest.json",
            qwen_manifest=tmp_path / f"{asr}/qwen/manifest.json",
        )
    )
    component = decisions["major_components"][0]
    assert component["decision"] == "retain_memo_original"
    assert component["reason_code"] == "dual_asr_conflict"
    assert component["replacements"] == {}
    evidence = json.loads((tmp_path / f"{asr}/faster/cue-2/evidence.json").read_bytes())
    assert evidence["recognition"] == {
        "text": "",
        "segments": [],
        "raw_result_sha256": evidence["raw_result"]["sha256"],
    }


def test_silence_never_supports_a_candidate() -> None:
    """放寬的是「聽不到」，不是「比對」——任一邊空白就退回保留原文。"""
    item = {"a_proposals": ["甲"], "b_proposals": ["甲"]}
    assert (
        release._dual_asr_supported_candidate(item, faster_observation="甲", qwen_observation="甲")
        == "甲"
    )
    for faster, qwen in (("", "甲"), ("甲", ""), ("", ""), ("   ", "甲"), ("甲", " ")):
        assert (
            release._dual_asr_supported_candidate(
                item, faster_observation=faster, qwen_observation=qwen
            )
            is None
        )


def test_provider_transcript_and_segments_must_agree(tmp_path: Path) -> None:
    """只放寬「一致的空」；文字有、segments 沒有仍然 fail closed。"""
    _request, plan_path = _major_audio_fixture(tmp_path)

    def inconsistent_provider(**kwargs):
        return {
            "transcript": "原文2",
            "segments": [],
            "provider_result": {
                "family": kwargs["family"],
                "completed": True,
                "clip_sha256": _digest(kwargs["clip"].read_bytes()),
            },
            "runtime": f"{kwargs['family']}-fixture-runtime",
        }

    with pytest.raises(release.SubtitleReleaseError, match="transcript and segments disagree"):
        _run_both_families(tmp_path, plan_path, inconsistent_provider)


def test_clip_duration_is_read_from_the_clip_own_header(tmp_path: Path) -> None:
    clip = tmp_path / "clip.wav"
    clip.write_bytes(_pcm_wav(12_120))
    assert release._clip_duration_ms(clip) == 12_120


def test_aligner_overshoot_within_one_frame_is_clamped_to_the_clip_end() -> None:
    """80ms 量化的對齊器碰上非整除的 clip 長度，末段一定進位出界。

    20260722 李海碩 cue-1953：clip 12120ms、Qwen 回報 12160ms，被下游 2ms 容差
    擋掉整條線。片段不可能結束在音檔結束之後，所以夾回 clip 尾端。
    """
    assert release._clamped_segment_end_ms(12_160, 12_120) == 12_120
    assert release._clamped_segment_end_ms(12_120, 12_120) == 12_120
    assert release._clamped_segment_end_ms(11_040, 12_120) == 11_040


def test_gross_overshoot_is_left_alone_so_the_validator_still_fails_closed() -> None:
    """超過一幀等級的溢出代表單位或位移算錯了，不能靜默壓到結尾。"""
    assert release._clamped_segment_end_ms(12_400, 12_120) == 12_400
    assert release._clamped_segment_end_ms(12_120_000, 12_120) == 12_120_000


def test_clamped_segment_end_survives_the_evidence_boundary_check() -> None:
    """夾過之後要真的過得了 `end_ms > clip_end - clip_start + 2` 那一關。"""
    clip_start, clip_end = 3_048_340, 3_060_460
    duration = clip_end - clip_start
    assert release._clamped_segment_end_ms(12_160, duration) <= duration + 2


# --- v2 tolerant dual-ASR adjudication (ADR-063 amendment 2026-12-04) -------------


def _item(
    original: str,
    *,
    a: list[str | None],
    b: list[str | None],
    b_risks: list[str] | None = None,
    cue_numbers: list[int] | None = None,
    major_risk: bool = True,
) -> dict[str, object]:
    return {
        "a_proposals": a,
        "b_proposals": b,
        "b_risks": b_risks or [],
        "cue_numbers": cue_numbers or [1],
        "major_risk": major_risk,
        "original": original,
    }


def test_v2_normalization_converts_simplified_and_strips_fillers() -> None:
    assert release._tolerant_normalize("我们有医生") == release._tolerant_normalize("我們有醫生")
    assert release._tolerant_normalize("嗯，我们 有医生！") == "我們有醫生"
    assert release._tolerant_normalize("呃啊哦喔欸誒齁") == ""
    assert release._tolerant_normalize("ＡＢＣ") == "abc"
    # The old exact normalizer is what made v1 accept nothing.
    assert release._normalize_recognition_text("我们有医生") != (
        release._normalize_recognition_text("我們有醫生")
    )


def test_v2_semiglobal_distance_ignores_neighbour_words() -> None:
    assert release._semiglobal_edit_distance("abc", "xxabcxx") == 0
    assert release._semiglobal_edit_distance("abc", "xxabxx") == 1
    assert release._semiglobal_edit_distance("abc", "") == 3
    assert release._semiglobal_edit_distance("", "abc") == 0
    faster = "我们有医生也有做金融理财相关领域的"
    assert release._asr_distance("我們有醫生", faster) == 0
    assert release._asr_distance("我沒有醫生", faster) == 1
    assert release._match_tolerance("我們有醫生") == 1
    assert release._match_tolerance("或是來一對一都可以") == 2


@pytest.mark.parametrize(
    ("item", "faster", "qwen", "expected"),
    [
        pytest.param(
            _item("你沒去上很多課嘛", a=["你們去上很多課嘛"], b=["你不是去上很多課嘛"]),
            "你们去上很多课嘛对",
            "你们去上多课嘛",
            ("accept_replacement", "dual_asr_consensus", "你們去上很多課嘛"),
            id="cue-774",
        ),
        pytest.param(
            _item("我沒有醫生", a=["我們有醫生"], b=["我們有醫生"]),
            "我们有医生也有做金融理财相关领域的",
            "嗯我们有医生",
            ("accept_replacement", "dual_asr_consensus", "我們有醫生"),
            id="cue-1750",
        ),
        pytest.param(
            _item("或是來一堆都可以", a=["或是來一對一都可以"], b=["或是來一對一都可以"]),
            "或是来一对一都可以我们只会",
            "啊或是来对一都可以对",
            ("accept_replacement", "dual_asr_consensus", "或是來一對一都可以"),
            id="cue-2773",
        ),
        pytest.param(
            _item("你現在有三家相機", a=["你現在有三台相機"], b=["你現在有三台相機"]),
            "你现在有三家相机我也觉得不可思议",
            "少你现在三架相机",
            ("retain_memo_original", "dual_asr_conflict", None),
            id="cue-2530-memo-supported-by-faster",
        ),
        pytest.param(
            _item("就很像獵人的力者", a=["就很像獵人的念能力者"], b=["就很像獵人的念能力者"]),
            "就像戀人的戀人立則你有那個影響力",
            "就像猎人的猎能力者",
            ("flag_for_review", "memo_unsupported", None),
            id="cue-2647-zero-support",
        ),
        pytest.param(
            _item(
                "沒想到我們就看到那天航班",
                a=["沒想到我們就看到那個看板"],
                b=["沒想到我們就看到那塊看板"],
                major_risk=False,
            ),
            "没想到我们就看到那个看板",
            "没想到我们就看到那个看板",
            ("accept_replacement", "dual_asr_consensus", "沒想到我們就看到那個看板"),
            id="cue-178-nonmajor-consensus",
        ),
        pytest.param(
            _item(
                "沒想到我們就看到那天航班",
                a=["沒想到我們就看到那個看板"],
                b=["沒想到我們就看到那塊看板"],
                major_risk=False,
            ),
            "没想到我们就看到那个看板",
            "没想到我们就看到那块看板",
            ("flag_for_review", "memo_unsupported", None),
            id="cue-178-nonmajor-engines-split",
        ),
        pytest.param(
            # Real 2026-12-04 observations: Taiwanese 看板 heard as neither reading.
            # Each engine is equally far from Memo and the candidates — a tie is
            # not support, so the rejected Memo text goes to human review.
            _item(
                "沒想到我們就看到那天航班",
                a=["沒想到我們就看到那個看板"],
                b=["沒想到我們就看到那塊看板"],
                major_risk=False,
            ),
            "没想到我们就看到那边行榜",
            "没想我们就看到那边扛棒",
            ("flag_for_review", "memo_unsupported", None),
            id="cue-178-real-taiwanese-tie",
        ),
    ],
)
def test_v2_real_episode_decisions(item, faster, qwen, expected) -> None:
    memo = str(item["original"])
    assert (
        release._v2_component_decision(
            item,
            memo_text=memo,
            single_cue=True,
            faster_observation=faster,
            qwen_observation=qwen,
        )
        == expected
    )


def test_v2_silence_on_both_engines_flags_when_both_audits_flagged() -> None:
    both = _item("原文", a=["甲文"], b=[None], b_risks=["否定"])
    for faster, qwen in (("", ""), ("  ", "嗯"), ("", "。")):
        assert release._v2_component_decision(
            both,
            memo_text="原文",
            single_cue=True,
            faster_observation=faster,
            qwen_observation=qwen,
        ) == ("flag_for_review", "memo_unsupported", None)
    only_a = _item("原文", a=["甲文"], b=[])
    assert release._v2_component_decision(
        only_a, memo_text="原文", single_cue=True, faster_observation="", qwen_observation=""
    ) == ("retain_memo_original", "dual_asr_conflict", None)


def test_v2_one_engine_silent_or_disagreeing_never_accepts() -> None:
    item = _item("我沒有醫生", a=["我們有醫生"], b=["我們有醫生"])
    assert (
        release._v2_component_decision(
            item,
            memo_text="我沒有醫生",
            single_cue=True,
            faster_observation="我们有医生",
            qwen_observation="",
        )[0]
        != "accept_replacement"
    )
    assert release._v2_component_decision(
        item,
        memo_text="我沒有醫生",
        single_cue=True,
        faster_observation="我们有医生",
        qwen_observation="我没有医生",
    ) == ("retain_memo_original", "dual_asr_conflict", None)


def test_v2_multi_cue_component_never_auto_accepts() -> None:
    item = _item("我沒有\n醫生", a=["我們有\n醫生"], b=["我們有\n醫生"], cue_numbers=[1, 2])
    assert release._v2_component_decision(
        item,
        memo_text="我沒有\n醫生",
        single_cue=False,
        faster_observation="我们有医生",
        qwen_observation="我们有医生",
    ) == ("flag_for_review", "memo_unsupported", None)


def test_v2_filler_only_candidate_is_never_preferred() -> None:
    item = _item("我們有醫生", a=["嗯"], b=["嗯"])
    assert (
        release._v2_component_decision(
            item,
            memo_text="我們有醫生",
            single_cue=True,
            faster_observation="完全不同",
            qwen_observation="完全不同",
        )[0]
        != "accept_replacement"
    )


_ASR_ROOT = "subtitle-work/memo-dual-audit-v1/major-audio/asr"


def _v2_pipeline(
    tmp_path: Path,
    *,
    unresolved: str,
    observations: dict[str, str],
    context: dict[str, str] | None = None,
    audio_reading: bool = False,
) -> tuple[Path, dict[str, object], list[str]]:
    """prepare (v2 default) → both ASR families → build_audio_decisions → sealed request.

    ``context`` adds a padding-only segment (outside the target window) per family, so
    the full clip transcript differs from the target observation.
    """
    _early_inputs(tmp_path, audio=_pcm_wav(6000))
    _text_inputs(tmp_path, unresolved=unresolved)
    request_path = release.init_request(
        tmp_path, episode_id="fixture-episode", audio_reading=audio_reading
    )
    request = release.seal_request(request_path)
    plan = json.loads(release.prepare_major_audio(request, padding_ms=1000))
    assert plan["schema_version"] == 2
    assert plan["policy_version"] == release.POLICY_VERSION_V2
    calls: list[str] = []

    def provider(**kwargs):
        calls.append(f"{kwargs['family']}:{kwargs['clip'].stem}")
        text = observations[kwargs["family"]]
        prefix = (context or {}).get(kwargs["family"], "")
        segments = [{"start_ms": 0, "end_ms": 900, "text": prefix}] if prefix else []
        if text:
            segments.append({"start_ms": 1000, "end_ms": 1900, "text": text})
        return {
            "transcript": prefix + text,
            "segments": segments,
            "provider_result": {"completed": True},
            "runtime": "fixture-runtime",
        }

    _run_both_families(tmp_path, tmp_path / release.DEFAULT_MAJOR_AUDIO_PLAN, provider)
    decisions = json.loads(
        release.build_audio_decisions(
            request,
            faster_manifest=tmp_path / f"{_ASR_ROOT}/faster/manifest.json",
            qwen_manifest=tmp_path / f"{_ASR_ROOT}/qwen/manifest.json",
        )
    )
    release.seal_request(request_path)
    return request_path, decisions, calls


def test_v2_plan_clips_every_unresolved_component_including_nonmajor(tmp_path: Path) -> None:
    request_path, decisions, calls = _v2_pipeline(
        tmp_path, unresolved="nonmajor", observations={"faster": "甲", "qwen": "甲"}
    )
    plan = json.loads((tmp_path / release.DEFAULT_MAJOR_AUDIO_PLAN).read_bytes())
    assert plan["component_count"] == 1
    assert plan["major_component_count"] == 0
    assert plan["jobs"][0]["major_risk"] is False
    assert calls == ["faster:cue-2", "qwen:cue-2"]
    assert decisions["schema_version"] == 2
    component = decisions["components"][0]
    assert component["major_risk"] is False
    assert component["decision"] == "accept_replacement"
    assert component["replacements"] == {"2": "甲"}
    bundle = release.build_release(release.load_request(request_path))
    assert simple._parse_srt(bundle.release_srt)[1].text == "甲"
    gates = json.loads(bundle.stage5_handoff)["gates"]
    assert gates["major_component_count"] == 0
    assert gates["nonmajor_retained_original_count"] == 0


def test_v2_end_to_end_flagged_release_and_stage5_handoff(tmp_path: Path) -> None:
    from agents.brook.script_video.subtitle_handoff import select_stage5_subtitle

    request_path, decisions, _ = _v2_pipeline(
        tmp_path, unresolved="major", observations={"faster": "完全不同的話", "qwen": "说了别的"}
    )
    component = decisions["components"][0]
    assert (component["decision"], component["reason_code"]) == (
        "flag_for_review",
        "memo_unsupported",
    )
    bundle = release.finalize(release.load_request(request_path))
    assert simple._parse_srt(bundle.release_srt)[1].text == "原文2"
    ledger = json.loads(bundle.release_ledger)
    assert ledger["policy_version"] == release.POLICY_VERSION_V2
    assert ledger["release_policy"] == release.RELEASE_POLICY_V2
    audio = ledger["audio_audit"]
    assert audio["component_count"] == audio["audio_reviewed_count"] == 1
    assert audio["review_component_count"] == 1
    assert audio["accepted_component_count"] == audio["changed_cue_count"] == 0
    assert audio["review_items"] == [
        {
            "component_id": "cue-2",
            "cue_numbers": [2],
            "start_ms": 2000,
            "end_ms": 2900,
            "original": "原文2",
            "candidates": ["甲", "乙"],
            "faster_observation": "完全不同的話",
            "qwen_observation": "說了別的",
        }
    ]
    assert audio["evidence"][0]["decision"] == "flag_for_review"
    selection = select_stage5_subtitle(episode_root=tmp_path)
    assert selection.mode == "memo-dual-audit-v1"
    assert selection.handoff.policy_version == release.POLICY_VERSION_V2
    assert selection.handoff.review_items == tuple(audio["review_items"])
    # Same input, same bytes.
    assert release.build_release(release.load_request(request_path)) == bundle


def test_v2_accept_replays_and_rejects_tampered_decisions(tmp_path: Path) -> None:
    request_path, decisions, _ = _v2_pipeline(
        tmp_path, unresolved="major", observations={"faster": "嗯甲", "qwen": "甲。"}
    )
    assert decisions["components"][0]["replacements"] == {"2": "甲"}
    bundle = release.build_release(release.load_request(request_path))
    assert simple._parse_srt(bundle.release_srt)[1].text == "甲"
    audio = json.loads(bundle.release_ledger)["audio_audit"]
    assert audio["changed_cue_ids"] == [2]
    assert audio["review_items"] == []
    decision_path = tmp_path / release._DEFAULT_INPUT_PATHS["audio_decisions"]
    for mutate, message in (
        (lambda c: c.update(replacements={"2": "任意注入"}), "fresh audit/dual-ASR"),
        (lambda c: c.update(decision="retain_memo_original", replacements={}), "reason"),
        (
            lambda c: c.update(
                decision="retain_memo_original", reason_code="dual_asr_conflict", replacements={}
            ),
            "fresh audit/dual-ASR",
        ),
        (lambda c: c.update(major_risk=False), "major_risk"),
    ):
        tampered = json.loads(json.dumps(decisions))
        mutate(tampered["components"][0])
        decision_path.write_bytes(_canonical(tampered))
        with pytest.raises(release.SubtitleReleaseError, match=message):
            release.build_release(release.seal_request(request_path))
    tampered = json.loads(json.dumps(decisions))
    tampered["components"] = []
    decision_path.write_bytes(_canonical(tampered))
    with pytest.raises(release.SubtitleReleaseError, match="not every unresolved component"):
        release.build_release(release.seal_request(request_path))


def test_v2_build_audio_decisions_rejects_manifest_population_drift(tmp_path: Path) -> None:
    _v2_pipeline(tmp_path, unresolved="major", observations={"faster": "甲", "qwen": "甲"})
    manifest_path = tmp_path / f"{_ASR_ROOT}/qwen/manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["evidence"] = []
    manifest["evidence_count"] = 0
    manifest_path.write_bytes(_canonical(manifest))
    request = release.load_request(tmp_path / "subtitle-release-request.v1.json")
    with pytest.raises(release.SubtitleReleaseError, match="population differs"):
        release.build_audio_decisions(
            request,
            faster_manifest=tmp_path / f"{_ASR_ROOT}/faster/manifest.json",
            qwen_manifest=manifest_path,
            output=tmp_path / "subtitle-work/other-decisions.json",
        )


def test_v1_audio_decisions_still_replay_with_v1_ledger(tmp_path: Path) -> None:
    request_path = _complete_fixture(tmp_path, decision="accept")
    bundle = release.build_release(release.load_request(request_path))
    ledger = json.loads(bundle.release_ledger)
    assert ledger["policy_version"] == release.POLICY_VERSION
    assert ledger["release_policy"] == release.RELEASE_POLICY_V1
    assert set(ledger["audio_audit"]) == {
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
    assert simple._parse_srt(bundle.release_srt)[1].text == "甲"


def test_v1_and_v2_plans_cover_different_populations(tmp_path: Path) -> None:
    _early_inputs(tmp_path)
    _text_inputs(tmp_path, unresolved="nonmajor")
    request = release.load_request(
        release.init_request(tmp_path, episode_id="fixture-episode", audio_reading=False)
    )
    v1 = json.loads(release.prepare_major_audio(request, schema_version=1))
    assert v1["schema_version"] == 1 and v1["jobs"] == [] and "component_count" not in v1
    v2 = json.loads(
        release.prepare_major_audio(
            request, schema_version=2, plan_output=tmp_path / "subtitle-work/plan-v2.json"
        )
    )
    assert v2["component_count"] == 1 and v2["jobs"][0]["component_id"] == "cue-2"
    with pytest.raises(release.SubtitleReleaseError, match="schema_version"):
        release.prepare_major_audio(request, schema_version=3)


# --- v3: candidate default + Reader C audio reading (ADR-063 2026-12-04 extension) ---


@pytest.mark.parametrize(
    ("item", "faster", "qwen", "expected"),
    [
        pytest.param(
            _item(
                "沒想到我們就看到那天航班",
                a=["沒想到我們就看到那個看板"],
                b=["沒想到我們就看到那塊看板"],
            ),
            "没想到我们就看到那边行榜",
            "没想我们就看到那边扛棒",
            "沒想到我們就看到那個看板",
            id="cue-178-tie-keeps-audit-a",
        ),
        pytest.param(
            _item("我就已經被拔得很痛了", a=["我就已經被扒得很透了"], b=[None]),
            "我就已经被扒了很头了对对对",
            "就经被扒的很透了",
            "我就已經被扒得很透了",
            id="cue-447",
        ),
        pytest.param(
            _item("都是一來一去的企業家", a=[None], b=["都是億來億去的企業家"]),
            "都是亦来亦去的企业家",
            "都是易来易去的企业家",
            "都是億來億去的企業家",
            id="cue-901",
        ),
        pytest.param(
            _item("就很像獵人的力者", a=["就很像獵人的念能力者"], b=[None]),
            "就像恋人的恋人立则你有那个影响力",
            "就像猎人的猎能力者",
            "就很像獵人的念能力者",
            id="cue-2647",
        ),
        pytest.param(
            _item("原文", a=["甲文"], b=["乙文"]),
            "乙文",
            "",
            "乙文",
            id="closest-wins-and-silence-costs-full-length",
        ),
        pytest.param(
            _item("原文", a=[None], b=[None], b_risks=["同音詞"]),
            "什么都有",
            "什么都有",
            None,
            id="no-candidate-shows-memo",
        ),
        pytest.param(
            _item("原文", a=["嗯"], b=["原文"]),
            "别的",
            "别的",
            None,
            id="filler-only-and-memo-equal-candidates-are-skipped",
        ),
    ],
)
def test_v3_flagged_item_shows_closest_audit_candidate(item, faster, qwen, expected) -> None:
    assert (
        release._default_review_candidate(
            item,
            memo_text=str(item["original"]),
            faster_observation=faster,
            qwen_observation=qwen,
        )
        == expected
    )


# Real 2026-12-04 毛巾 full clip transcripts (already s2tw), copied as strings.
_MAOJIN_TRANSCRIPTS = {
    "cue-91": (
        "那種哇就是南就是就是本來本來是北漂現在回去臺南對房下初雨山哦對啊初雨山然後臺北搬到臺南"
        "然後而且而且那個空間大很多啊我住市政府旁邊",
        "那種哇就是南就就是本來是北漂現在回去臺南對房價除以三哦啊對啊除以三然搬到臺南然後而且"
        "而且那個空間大很多我住市政府旁",
    ),
    "cue-2325": (
        "超多我們以前完全沒有想過我們會去上的課也好或是探險我們也去土耳其我們然後還去還去什麼"
        "就是去上了像愛玲去上",
        "超多我們以前完全沒有想過我們會去上的課也好或是探險我們去土耳其我們然後還去還去什麼"
        "就是去上了像艾琳去上很",
    ),
    "cue-2646": (
        "他一定會變顯學然後變常態我認為未來絕對都是影響力者就很像念能力者一樣就像獵人的念能力者"
        "你有那個影響力你才有辦法在S",
        "是它一定會變顯學然後也變常態我認未來絕對都是影響力者就很像獵人獵者一樣就像獵人的獵人獵者"
        "你有你那個影響力你才有辦法在AS",
    ),
    "cue-302": (
        "因為在臺灣做科技很難因為中國太強了對對對什麼極客灣啊什麼對那真的很強對啊那太強太強"
        "我們這裡真的很難很難找到就是你",
        "因為在臺灣做科技很難因為中國太強了哦對對對什極客灣啊什麼對那真的很強對呀那太強太強"
        "們這裡真的很難很難找到就是你",
    ),
}


@pytest.mark.parametrize(
    ("component_id", "memo", "proposed", "expected"),
    [
        pytest.param("cue-91", "對 房下處理商", "對 房價除以三", True, id="cue-91-qwen-heard"),
        pytest.param("cue-2325", "我們也去吐個氣", "我們也去土耳其", True, id="cue-2325-both"),
        pytest.param(
            "cue-2646",
            "就很像獵人的力者一樣",
            "就很像獵人的念能力者一樣",
            True,
            id="cue-2646-faster-heard-memo-not",
        ),
        pytest.param("cue-302", "什麼平平", "什麼影視颶風", False, id="cue-302-nobody-heard"),
        pytest.param(
            "cue-91", "對 房下處理商", "對 房下處理商", False, id="memo-is-never-a-reading"
        ),
    ],
)
def test_v3_reading_guard_requires_an_engine_to_have_heard_it(
    component_id: str, memo: str, proposed: str, expected: bool
) -> None:
    transcripts = _MAOJIN_TRANSCRIPTS[component_id]
    assert (
        release._reading_audio_supported(proposed, memo=memo, transcripts=transcripts) is expected
    )


def test_v3_reading_guard_tie_only_counts_when_memo_is_out_of_tolerance() -> None:
    faster = _MAOJIN_TRANSCRIPTS["cue-2646"][0]
    reading, memo = "就很像獵人的念能力者一樣", "就很像獵人的力者一樣"
    # The tie clause is what admits cue 2646: equal distance, but only the reading
    # is inside its own tolerance.
    assert release._asr_distance(reading, faster) == release._asr_distance(memo, faster) == 3
    assert release._match_tolerance(reading) == 3 and release._match_tolerance(memo) == 2
    assert release._engine_heard_reading(reading, memo=memo, transcript=faster)
    # A tie where the engine also heard Memo within tolerance is not support.
    assert not release._engine_heard_reading("甲乙丙丁", memo="甲乙丙戊", transcript="甲乙丙己")
    assert not release._engine_heard_reading("甲乙", memo="丙丁", transcript="")
    assert not release._engine_heard_reading("嗯", memo="丙丁", transcript="嗯")


_READING_INPUT = "subtitle-work/memo-dual-audit-v1/audio-reading-input.json"
_READING_PATH = "subtitle-work/memo-dual-audit-v1/audio-reading.json"
_FLAG_OBSERVATIONS = {"faster": "完全不同的話", "qwen": "说了别的"}
_FLAG_CONTEXT = {"faster": "原来是丙丁", "qwen": "嗯就是丙丁啦"}


def _v3_pipeline(
    tmp_path: Path,
    *,
    observations: dict[str, str] | None = None,
    context: dict[str, str] | None = None,
) -> tuple[Path, bytes, dict[str, object]]:
    request_path, decisions, _ = _v2_pipeline(
        tmp_path,
        unresolved="major",
        observations=observations or _FLAG_OBSERVATIONS,
        context=_FLAG_CONTEXT if context is None else context,
        audio_reading=True,
    )
    packet = release.prepare_audio_reading(release.seal_request(request_path))
    assert packet == (tmp_path / _READING_INPUT).read_bytes()
    return request_path, packet, decisions


def _reading_payload(packet: bytes, **overrides) -> dict[str, object]:
    packet_value = json.loads(packet)
    readings = [
        {
            "component_id": component["component_id"],
            "cue_numbers": component["cue_numbers"],
            "proposed": overrides.get("proposed"),
            "confidence": overrides.get("confidence", "low"),
            "evidence": "Faster 全文「原來是丙丁」；cue 1 上下文"
            if overrides.get("proposed")
            else "",
            "reason": "fixture" if overrides.get("proposed") else "",
        }
        for component in packet_value["components"]
    ]
    return {
        "schema_version": 1,
        "contract": release.AUDIO_READING_CONTRACT,
        "episode_id": "fixture-episode",
        "input_packet_sha256": _digest(packet),
        "reader": "reader-c",
        "readings": readings,
    }


def _write_reading(tmp_path: Path, payload: dict[str, object]) -> None:
    _write(tmp_path, _READING_PATH, _canonical(payload))


def test_v3_status_progresses_through_awaiting_audio_reading(tmp_path: Path) -> None:
    request_path, packet, _ = _v3_pipeline(tmp_path)
    code, raw = release.status(release.seal_request(request_path))
    assert code == 3
    assert json.loads(raw)["phase"] == "awaiting_audio_reading"
    assert json.loads(raw)["expected_inputs"] == {"audio_reading": _READING_PATH}
    _write_reading(tmp_path, _reading_payload(packet))
    code, raw = release.status(release.seal_request(request_path))
    assert (code, json.loads(raw)["phase"]) == (0, "ready_to_finalize")
    assert release.main(["finalize", "--request", str(request_path)]) == 0
    code, raw = release.status(release.load_request(request_path))
    assert (code, json.loads(raw)["phase"]) == (0, "complete")


def test_v3_init_declares_audio_reading_and_legacy_init_does_not(tmp_path: Path) -> None:
    _early_inputs(tmp_path)
    v3 = json.loads(release.init_request(tmp_path, episode_id="fixture-episode").read_bytes())
    assert v3["inputs"]["audio_reading"] == {
        "path": _READING_PATH,
        "sha256": None,
        "size_bytes": None,
    }
    legacy_path = tmp_path / "legacy-request.json"
    assert (
        release.main(
            [
                "init",
                "--episode-root",
                str(tmp_path),
                "--episode-id",
                "fixture-episode",
                "--request-output",
                str(legacy_path),
                "--without-audio-reading",
            ]
        )
        == 3
    )
    assert "audio_reading" not in json.loads(legacy_path.read_bytes())["inputs"]
    with pytest.raises(release.SubtitleReleaseError, match="needs a request with audio reading"):
        release.init_request(
            tmp_path,
            episode_id="fixture-episode",
            request_path=legacy_path,
            overrides=["audio_reading=x.json"],
            audio_reading=False,
        )


def test_v3_flagged_item_defaults_to_candidate_and_keeps_marker(tmp_path: Path) -> None:
    from agents.brook.script_video.subtitle_handoff import select_stage5_subtitle

    request_path, packet, decisions = _v3_pipeline(tmp_path)
    assert decisions["components"][0]["decision"] == "flag_for_review"
    packet_value = json.loads(packet)
    [component] = packet_value["components"]
    assert component["shown_before_reading"] == {"2": "甲"}  # tie 甲/乙 → audit A
    assert component["shown_source_before_reading"] == "audit_candidate"
    assert component["faster"]["full_transcript"] == "原來是丙丁完全不同的話"
    assert component["faster"]["target_observation"] == "完全不同的話"
    assert component["neighbours"] == [
        {"cue_number": 1, "text": "原文1"},
        {"cue_number": 3, "text": "原文3"},
        {"cue_number": 4, "text": "原文4"},
    ]
    _write_reading(tmp_path, _reading_payload(packet, proposed="戊己", confidence="high"))
    bundle = release.finalize(release.seal_request(request_path))
    assert simple._parse_srt(bundle.release_srt)[1].text == "甲"
    ledger = json.loads(bundle.release_ledger)
    assert ledger["policy_version"] == release.POLICY_VERSION_V3
    assert ledger["release_policy"] == release.RELEASE_POLICY_V3
    assert "audio_reading" in ledger["inputs"]
    audio = ledger["audio_audit"]
    assert audio["review_items"] == [
        {
            "component_id": "cue-2",
            "cue_numbers": [2],
            "start_ms": 2000,
            "end_ms": 2900,
            "original": "原文2",
            "candidates": ["甲", "乙"],
            "faster_observation": "完全不同的話",
            "qwen_observation": "說了別的",
            "shown_text": "甲",
            "shown_source": "audit_candidate",
            "reading_proposed": "戊己",
            "reading_confidence": "high",
        }
    ]
    assert audio["audio_reading"]["readings"] == [
        {
            "component_id": "cue-2",
            "cue_numbers": [2],
            "proposed": "戊己",
            "confidence": "high",
            "audio_supported": False,
            "applied": False,
        }
    ]
    assert (audio["changed_cue_ids"], audio["review_candidate_shown_count"]) == ([2], 1)
    assert audio["evidence"][0]["reason_code"] == "memo_unsupported"
    selection = select_stage5_subtitle(episode_root=tmp_path)
    assert selection.handoff.policy_version == release.POLICY_VERSION_V3
    assert selection.handoff.review_items == tuple(audio["review_items"])
    # Fresh replay is byte-identical.
    assert release.build_release(release.load_request(request_path)) == bundle


def test_v3_high_confidence_heard_reading_replaces_without_marker(tmp_path: Path) -> None:
    from agents.brook.script_video.subtitle_handoff import select_stage5_subtitle

    request_path, packet, _ = _v3_pipeline(tmp_path)
    _write_reading(tmp_path, _reading_payload(packet, proposed="丙丁", confidence="high"))
    bundle = release.finalize(release.seal_request(request_path))
    assert simple._parse_srt(bundle.release_srt)[1].text == "丙丁"
    audio = json.loads(bundle.release_ledger)["audio_audit"]
    assert audio["review_items"] == []
    assert audio["reading_accepted_component_count"] == 1
    assert audio["review_component_count"] == 0
    assert audio["changed_cue_ids"] == [2]
    assert audio["evidence"][0]["decision"] == "accept_audio_reading"
    assert audio["evidence"][0]["reason_code"] == "reader_high_confidence"
    assert audio["audio_reading"]["readings"][0]["applied"] is True
    assert select_stage5_subtitle(episode_root=tmp_path).handoff.review_items == ()
    assert release.build_release(release.load_request(request_path)) == bundle


@pytest.mark.parametrize("confidence", ["medium", "low"])
def test_v3_medium_or_low_reading_is_never_applied(tmp_path: Path, confidence: str) -> None:
    request_path, packet, _ = _v3_pipeline(tmp_path)
    _write_reading(tmp_path, _reading_payload(packet, proposed="丙丁", confidence=confidence))
    bundle = release.build_release(release.seal_request(request_path))
    assert simple._parse_srt(bundle.release_srt)[1].text == "甲"
    audio = json.loads(bundle.release_ledger)["audio_audit"]
    [item] = audio["review_items"]
    assert (item["reading_proposed"], item["reading_confidence"]) == ("丙丁", confidence)
    assert audio["audio_reading"]["readings"][0]["audio_supported"] is True
    assert audio["audio_reading"]["readings"][0]["applied"] is False


def test_v3_reading_also_applies_to_retained_component(tmp_path: Path) -> None:
    # Faster heard Memo → retain_memo_original; Reader C high + Qwen heard 丙丁.
    request_path, packet, decisions = _v3_pipeline(
        tmp_path,
        observations={"faster": "原文2", "qwen": "说了别的"},
        context={"qwen": "就是丙丁"},
    )
    assert decisions["components"][0]["decision"] == "retain_memo_original"
    assert json.loads(packet)["components"][0]["shown_source_before_reading"] == "memo"
    _write_reading(tmp_path, _reading_payload(packet, proposed="丙丁", confidence="high"))
    bundle = release.build_release(release.seal_request(request_path))
    assert simple._parse_srt(bundle.release_srt)[1].text == "丙丁"
    # The same reading at medium leaves the retained Memo text, with no marker.
    _write_reading(tmp_path, _reading_payload(packet, proposed="丙丁", confidence="medium"))
    bundle = release.build_release(release.seal_request(request_path))
    assert simple._parse_srt(bundle.release_srt)[1].text == "原文2"
    assert json.loads(bundle.release_ledger)["audio_audit"]["review_items"] == []


def test_v3_accepted_component_is_not_in_the_reading_packet(tmp_path: Path) -> None:
    request_path, packet, decisions = _v3_pipeline(
        tmp_path, observations={"faster": "甲", "qwen": "甲"}, context={}
    )
    assert decisions["components"][0]["decision"] == "accept_replacement"
    assert json.loads(packet)["component_count"] == 0
    _write_reading(tmp_path, _reading_payload(packet))
    bundle = release.build_release(release.seal_request(request_path))
    assert simple._parse_srt(bundle.release_srt)[1].text == "甲"
    audio = json.loads(bundle.release_ledger)["audio_audit"]
    assert audio["audio_reading"]["reading_count"] == 0
    assert audio["accepted_component_count"] == 1


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda p: p.update(readings=[]), "population differs"),
        (lambda p: p["readings"].append(dict(p["readings"][0])), "duplicates"),
        (lambda p: p["readings"][0].update(component_id="cue-3"), "outside the input packet"),
        (lambda p: p["readings"][0].update(cue_numbers=[2, 3]), "cue_numbers differ"),
        (lambda p: p["readings"][0].update(confidence="certain"), "unknown confidence"),
        (
            lambda p: p["readings"][0].update(proposed="丙\n丁", confidence="high"),
            "multiple lines",
        ),
        (lambda p: p["readings"][0].update(proposed="   "), "proposed text is invalid"),
        (lambda p: p["readings"][0].update(proposed="丙丁", evidence=""), "must explain"),
        (lambda p: p["readings"][0].pop("reason"), "missing keys"),
        (lambda p: p.update(input_packet_sha256="0" * 64), "different input packet"),
        (lambda p: p.update(episode_id="other-episode"), "another episode"),
        (lambda p: p.update(contract="other"), "unsupported audio reading contract"),
        (lambda p: p.update(reader=" "), "reader identity"),
    ],
)
def test_v3_reading_population_and_schema_fail_closed(tmp_path: Path, mutate, message) -> None:
    request_path, packet, _ = _v3_pipeline(tmp_path)
    payload = _reading_payload(packet)
    mutate(payload)
    _write_reading(tmp_path, payload)
    with pytest.raises(release.SubtitleReleaseError, match=message):
        release.build_release(release.seal_request(request_path))


def test_v3_tampered_reading_or_rebuilt_packet_fails_closed(tmp_path: Path) -> None:
    request_path, packet, _ = _v3_pipeline(tmp_path)
    _write_reading(tmp_path, _reading_payload(packet, proposed="戊己", confidence="high"))
    request = release.seal_request(request_path)
    # Editing the reading after seal is sealed-input drift.
    _write_reading(tmp_path, _reading_payload(packet, proposed="丙丁", confidence="high"))
    with pytest.raises(release.SubtitleReleaseError, match="sealed input drift: audio_reading"):
        release.build_release(request)
    # A reading bound to a hand-edited packet does not match the fresh derivation.
    edited = json.loads(packet)
    edited["components"][0]["memo"] = {"2": "被改過"}
    forged = _canonical(edited)
    payload = _reading_payload(forged)
    _write_reading(tmp_path, payload)
    with pytest.raises(release.SubtitleReleaseError, match="different input packet"):
        release.build_release(release.seal_request(request_path))


def test_v3_prepare_audio_reading_requires_v3_request_and_refuses_overwrite(
    tmp_path: Path,
) -> None:
    request_path, _, _ = _v2_pipeline(tmp_path, unresolved="major", observations=_FLAG_OBSERVATIONS)
    with pytest.raises(release.SubtitleReleaseError, match="no audio_reading input"):
        release.prepare_audio_reading(release.load_request(request_path))


def test_v3_prepare_audio_reading_cli_receipt_and_rerun(tmp_path: Path, capsys) -> None:
    request_path, packet, _ = _v3_pipeline(tmp_path)
    capsys.readouterr()
    assert release.main(["prepare-audio-reading", "--request", str(request_path)]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt == {
        "audio_reading_output": _READING_PATH,
        "component_count": 1,
        "contract": release.AUDIO_READING_INPUT_CONTRACT,
        "path": _READING_INPUT,
        "sha256": _digest(packet),
        "size_bytes": len(packet),
        "status": "awaiting_audio_reading",
    }
    (tmp_path / _READING_INPUT).write_bytes(b"{}\n")
    with pytest.raises(release.SubtitleReleaseError, match="overwrite refused"):
        release.prepare_audio_reading(release.load_request(request_path))


def test_v3_reading_requires_v2_audio_decisions(tmp_path: Path) -> None:
    _complete_fixture(tmp_path)
    request_path = release.init_request(
        tmp_path,
        episode_id="fixture-episode",
        request_path=tmp_path / "v3-request.json",
    )
    _write_reading(tmp_path, {"placeholder": True})
    with pytest.raises(release.SubtitleReleaseError, match="requires v2 audio decisions"):
        release.build_release(release.seal_request(request_path))


def test_v3_multi_cue_reading_may_span_lines() -> None:
    packet = _canonical(
        {
            "components": [
                {"component_id": "cue-2-3", "cue_numbers": [2, 3]},
            ]
        }
    )
    payload = {
        "schema_version": 1,
        "contract": release.AUDIO_READING_CONTRACT,
        "episode_id": "fixture-episode",
        "input_packet_sha256": _digest(packet),
        "reader": "reader-c",
        "readings": [
            {
                "component_id": "cue-2-3",
                "cue_numbers": [2, 3],
                "proposed": "丙\n丁",
                "confidence": "high",
                "evidence": "fixture",
                "reason": "fixture",
            }
        ],
    }
    reader, readings = release._validated_audio_readings(
        _canonical(payload), packet_raw=packet, episode_id="fixture-episode"
    )
    assert reader == "reader-c"
    assert readings["cue-2-3"].proposed == "丙\n丁"


def test_v3_baseline_shows_candidate_only_for_single_cue_flags() -> None:
    def entry(cues: tuple[int, ...], decision: str, accepted: str | None = None):
        return release._V2Component(
            component=cues,
            component_id=release._component_id(cues),
            major_risk=True,
            decision=decision,
            accepted=accepted,
            memo_text="\n".join(f"原文{cue}" for cue in cues),
            start_ms=0,
            end_ms=1,
            clip={},
            faster={"target_observation": "别的"},
            qwen={"target_observation": ""},
            unresolved=_item("x", a=["甲"], b=["乙"], cue_numbers=list(cues)),
        )

    replay = release._V2Replay(
        cues=[],
        cue_text={cue: f"原文{cue}" for cue in range(1, 6)},
        major={},
        nonmajor={},
        components=(
            entry((1,), "accept_replacement", "甲"),
            entry((2, 3), "flag_for_review"),
            entry((4,), "flag_for_review"),
            entry((5,), "retain_memo_original"),
        ),
    )
    defaults, texts = release._v3_baseline(replay)
    assert defaults == {(2, 3): None, (4,): "甲"}
    assert texts == {1: "甲", 2: "原文2", 3: "原文3", 4: "甲", 5: "原文5"}
