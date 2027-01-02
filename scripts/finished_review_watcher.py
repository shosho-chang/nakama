#!/usr/bin/env python3
"""Register Finished Cut revisions from Bridge feedback v3; the host agent advances them.

兩種模式（修修 2026-11-14：「把指定 codex 全部都拿掉，只交給當下的 agent」）：

- **背景常駐**（Thousand Sunny 開機帶起來）：只把 Bridge 存下的修改登錄成 revision
  command（queued → registered），**不推進**。推進會碰到 Director／DP／visual_review
  這些語意 stage，背景程式身邊沒有 agent，以前就是在這裡偷偷開 Codex。
- **`--host-agent`**（由對話中的 agent 執行）：把已登錄的 revision 一路推進到
  preview_ready／needs_review；語意 packet 攤在
  `<episode>/highlights/finished-cut-production-v1/runtime/semantic-handoff/<request_id>/`，
  agent 寫 `response.json` 後自動往下跑。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Literal, Protocol

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.brook.script_video.finished_cut_production import (
    RESOLVE_BINDING_SCHEMA,
    ProductionPaths,
    ProductionResolveConfiguration,
    ProductionStatusView,
    build_production_application,
    build_resolve_configuration,
)
from shared.config import load_config
from shared.episode_roots import extra_roots, online, primary_root

_BINDING_FILE = "resolve-binding.v1.json"

_FEEDBACK_FILE = "finished_review_feedback.v3.json"
_FEEDBACK_SCHEMA = "nakama.finished_cut_review_feedback.v3"
_JOB_CONTRACT = "finished-cut-production-revision.v3"
_ACTIVE_STATUSES = frozenset({"queued", "registered", "pending"})
# 背景迴圈只認領還沒登錄的修改；registered／pending 留給 --host-agent。
_BACKGROUND_STATUSES = frozenset({"queued"})
_IN_PROGRESS_STATUSES = frozenset({"registered", "pending"})
# 一次 --host-agent 對單一 revision 最多推進幾步——引擎每步只走一個 stage，正常
# 十步內就會到 preview_ready；上限只是防止狀態機異常時無限迴圈。
_MAX_HOST_AGENT_STEPS = 64
_JOB_STATUSES = frozenset(
    {
        *_ACTIVE_STATUSES,
        "registering",
        "needs_review",
        "preview_ready",
        "failed",
    }
)
_JOB_FIELDS = frozenset(
    {
        "contract",
        "request_id",
        "status",
        "command_id",
        "production_state",
        "reason_code",
        "requested_at",
        "updated_at",
        "error",
        "episode_id",
        "source_manifest_sha256",
        "plan_id",
        "cut_id",
        "event_id",
        "feedback",
    }
)
_MUTABLE_JOB_FIELDS = frozenset(
    {
        "status",
        "command_id",
        "production_state",
        "reason_code",
        "updated_at",
        "error",
    }
)


class ProductionApplication(Protocol):
    """Only the Finished Cut operations this watcher is allowed to call."""

    def request_revision(
        self,
        current_plan_ref: str,
        event_id: str,
        feedback: str,
    ) -> str: ...

    def advance(self, command_id: str) -> ProductionStatusView: ...


ApplicationFactory = Callable[[ProductionPaths, str], ProductionApplication]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _opaque(value: object) -> bool:
    return (
        isinstance(value, str)
        and value == value.strip()
        and 0 < len(value) <= 512
        and not any(character in value for character in "/\\{}[]\r\n\t")
    )


def _command_id(value: object) -> bool:
    if not isinstance(value, str) or not value.startswith("targeted-revision:"):
        return False
    digest = value.removeprefix("targeted-revision:")
    return len(digest) == 32 and all(character in "0123456789abcdef" for character in digest)


def _validate_job(value: object, *, episode_id: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise RuntimeError("Finished Cut revision job fields are invalid")
    # ADR-069 之前這一格叫 `release_id`。改名當下已經排進佇列的單子還躺在 feedback
    # 檔裡，鍵名對不上會被判成「欄位無效」而永遠卡住——那不是壞掉的單子，是還沒
    # 改名的單子。就地換成新名字；`_update_job` 會把正規化過的這一份寫回去，檔案
    # 本身也就遷移完了。這條跟 `publish_timeline` 與 `_active_store` 的舊鍵相容是
    # 同一個決定，當時漏了這裡。
    value = dict(value)
    if "release_id" in value and "plan_id" not in value:
        value["plan_id"] = value.pop("release_id")
    if set(value) != _JOB_FIELDS:
        raise RuntimeError("Finished Cut revision job fields are invalid")
    if value.get("contract") != _JOB_CONTRACT:
        raise RuntimeError("Finished Cut revision job contract is invalid")
    if value.get("episode_id") != episode_id:
        raise RuntimeError("Finished Cut revision job episode differs")
    request_id = value.get("request_id")
    if (
        not isinstance(request_id, str)
        or not request_id.startswith("finished-revision:")
        or not _sha256(request_id.removeprefix("finished-revision:"))
    ):
        raise RuntimeError("Finished Cut revision request identity is invalid")
    status = value.get("status")
    if status not in _JOB_STATUSES:
        raise RuntimeError("Finished Cut revision status is invalid")
    for key in ("plan_id", "cut_id", "event_id"):
        if not _opaque(value.get(key)):
            raise RuntimeError(f"Finished Cut revision {key} is invalid")
    if not _sha256(value.get("source_manifest_sha256")):
        raise RuntimeError("Finished Cut revision current-manifest identity is invalid")
    feedback = value.get("feedback")
    if not isinstance(feedback, str) or not feedback.strip() or len(feedback) > 10_000:
        raise RuntimeError("Finished Cut revision feedback is invalid")
    command_id = value.get("command_id")
    if status == "queued":
        if command_id is not None:
            raise RuntimeError("queued Finished Cut revision cannot carry a command")
    elif status in {"registered", "pending", "needs_review", "preview_ready", "failed"}:
        if command_id is not None and not _command_id(command_id):
            raise RuntimeError("Finished Cut revision command identity is invalid")
        if status in {"registered", "pending", "preview_ready"} and command_id is None:
            raise RuntimeError("advanced Finished Cut revision is missing its command")
    elif status == "registering" and command_id is not None:
        raise RuntimeError("registering Finished Cut revision cannot pre-author a command")
    return dict(value)


def _load_feedback(path: Path) -> dict[str, object]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Finished Cut feedback v3 is unreadable: {path}") from error
    if not isinstance(payload, dict) or set(payload) != {"schema", "episode_id", "revisions"}:
        raise RuntimeError("Finished Cut feedback v3 root fields are invalid")
    episode_id = payload.get("episode_id")
    revisions = payload.get("revisions")
    if (
        payload.get("schema") != _FEEDBACK_SCHEMA
        or not _opaque(episode_id)
        or not isinstance(revisions, list)
    ):
        raise RuntimeError("Finished Cut feedback v3 schema is invalid")
    for revision in revisions:
        if not isinstance(revision, dict):
            raise RuntimeError("Finished Cut feedback revision must be an object")
        jobs = revision.get("revision_jobs", [])
        if not isinstance(jobs, list):
            raise RuntimeError("Finished Cut feedback revision_jobs must be a list")
        for job in jobs:
            _validate_job(job, episode_id=str(episode_id))
    return payload


def _atomic_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    ) as temporary:
        json.dump(payload, temporary, ensure_ascii=False, indent=2)
        temporary.write("\n")
        temporary.flush()
        os.fsync(temporary.fileno())
        temporary_path = Path(temporary.name)
    os.replace(temporary_path, path)


def pending_revision_jobs(
    episodes_root: Path, *, statuses: frozenset[str] = _ACTIVE_STATUSES
) -> list[dict[str, object]]:
    """Return only active v3 event revisions from each episode's exact feedback file."""

    root = Path(episodes_root).resolve()
    if not root.is_dir():
        raise RuntimeError(f"episodes root is unavailable: {root}")
    pending: list[dict[str, object]] = []
    for episode_dir in sorted(path for path in root.iterdir() if path.is_dir()):
        feedback_path = episode_dir / "highlights" / "review" / _FEEDBACK_FILE
        if not feedback_path.is_file():
            continue
        payload = _load_feedback(feedback_path)
        episode_id = str(payload["episode_id"])
        if episode_id != episode_dir.name:
            raise RuntimeError("Finished Cut feedback v3 is stored under another episode")
        revisions = payload["revisions"]
        if not isinstance(revisions, list):  # pragma: no cover - validated above
            raise AssertionError("validated revisions changed type")
        for revision_index, revision in enumerate(revisions):
            jobs = revision.get("revision_jobs", [])
            for job_index, raw_job in enumerate(jobs):
                job = _validate_job(raw_job, episode_id=episode_id)
                if job["status"] not in statuses:
                    continue
                pending.append(
                    {
                        "episodes_root": root,
                        "episode_dir": episode_dir,
                        "episode_id": episode_id,
                        "feedback_path": feedback_path,
                        "revision_index": revision_index,
                        "job_index": job_index,
                        "request_id": job["request_id"],
                        "job": job,
                    }
                )
    return pending


def _current_job(work: dict[str, object]) -> tuple[dict[str, object], dict[str, object]]:
    feedback_path = Path(work["feedback_path"])
    payload = _load_feedback(feedback_path)
    try:
        revision = payload["revisions"][int(work["revision_index"])]
        raw_job = revision["revision_jobs"][int(work["job_index"])]
    except (IndexError, KeyError, TypeError) as error:
        raise RuntimeError("Finished Cut revision queue position changed") from error
    job = _validate_job(raw_job, episode_id=str(work["episode_id"]))
    if job["request_id"] != work["request_id"]:
        raise RuntimeError("Finished Cut revision request identity changed")
    return payload, job


def _update_job(
    work: dict[str, object],
    updates: dict[str, object],
    *,
    required_status: str,
) -> dict[str, object]:
    if not set(updates) <= _MUTABLE_JOB_FIELDS:
        raise RuntimeError("Finished Cut watcher attempted an unauthorized job mutation")
    payload, current = _current_job(work)
    if current["status"] != required_status:
        raise RuntimeError("Finished Cut revision status changed before update")
    updated = {**current, **updates, "updated_at": _now()}
    _validate_job(updated, episode_id=str(work["episode_id"]))
    revision = payload["revisions"][int(work["revision_index"])]
    revision["revision_jobs"][int(work["job_index"])] = updated
    _atomic_json(Path(work["feedback_path"]), payload)
    return updated


def _claim_registration(work: dict[str, object]) -> bool:
    request_id = str(work["request_id"])
    digest = request_id.removeprefix("finished-revision:")
    claim_dir = Path(work["feedback_path"]).parent / "revision-claims-v3"
    claim_dir.mkdir(parents=True, exist_ok=True)
    claim_path = claim_dir / f"{digest}.json"
    try:
        descriptor = os.open(
            claim_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
    except FileExistsError:
        return False
    with os.fdopen(descriptor, "w", encoding="utf-8") as claim:
        json.dump(
            {
                "contract": "finished-cut-production-revision-claim.v1",
                "request_id": request_id,
                "claimed_at": _now(),
            },
            claim,
            ensure_ascii=False,
            sort_keys=True,
        )
        claim.write("\n")
        claim.flush()
        os.fsync(claim.fileno())
    return True


def _production_paths(work: dict[str, object]) -> ProductionPaths:
    episode_dir = Path(work["episode_dir"]).resolve()
    return ProductionPaths(
        runtime_root=episode_dir / "highlights" / "finished-cut-production-v1" / "runtime",
        episodes_root=Path(work["episodes_root"]),
    )


def default_application_factory(
    paths: ProductionPaths,
    episode_id: str,
    *,
    process_runner: object | None = None,
):
    """Compose the real application, Resolve authority included.

    The binding load belongs here rather than in ``run_revision_job``: a test (or
    any other caller) that injects its own factory is deliberately opting out of
    real Resolve, and forcing the file open on that path broke that seam.
    """
    path = paths.runtime_root.parent / _BINDING_FILE
    if not path.is_file():
        raise RuntimeError(f"Resolve binding is missing: {path} (schema {RESOLVE_BINDING_SCHEMA})")
    payload = json.loads(path.read_text(encoding="utf-8"))
    options: dict[str, object] = {}
    if process_runner is not None:
        options["process_runner"] = process_runner
    return build_production_application(
        paths,
        episode_id,
        resolve_configuration=build_resolve_configuration(payload, episode_id),
        **options,
    )


def host_agent_application_factory(max_wait_sec: float | None = None) -> ApplicationFactory:
    """Compose with the handoff runner: semantic packets wait for the running agent."""

    from agents.brook.script_video.finished_cut_production._agent_handoff import (
        AgentHandoffProcessRunner,
    )

    def factory(paths: ProductionPaths, episode_id: str):
        return default_application_factory(
            paths,
            episode_id,
            process_runner=AgentHandoffProcessRunner(
                paths.runtime_root / "semantic-handoff",
                max_wait_sec=max_wait_sec,
            ),
        )

    return factory


def _resolve_configuration(work: dict[str, object]) -> ProductionResolveConfiguration:
    """Load this episode's Resolve binding; a revision that cannot finish must not start.

    Without a configuration ``build_production_application`` composes the
    dark-install lifecycle, whose transaction and probe seams raise on use.  The
    revision would then advance through its semantic stages and only die once it
    reached Resolve — burning an LLM round and leaving a half-run behind.
    """
    episode_dir = Path(work["episode_dir"]).resolve()
    path = episode_dir / "highlights" / "finished-cut-production-v1" / _BINDING_FILE
    if not path.is_file():
        raise RuntimeError(f"Resolve binding is missing: {path} (schema {RESOLVE_BINDING_SCHEMA})")
    payload = json.loads(path.read_text(encoding="utf-8"))
    return build_resolve_configuration(payload, str(work["episode_id"]))


def _durable_failure(
    work: dict[str, object],
    *,
    required_status: str,
    command_id: str | None,
    reason_code: str,
    error: Exception | str,
) -> None:
    _update_job(
        work,
        {
            "status": "needs_review",
            "command_id": command_id,
            "production_state": "needs_review",
            "reason_code": reason_code,
            "error": str(error)[-1000:],
        },
        required_status=required_status,
    )


def recover_stalled_revisions(episodes_root: Path) -> list[str]:
    """Let a revision that ran out of retries be registered again.

    A stalled revision stops at ``needs_review`` and nothing can move it:
    ``request_correction`` refuses revision runs outright, the watcher only picks
    up queued work, and the once-only registration claim means re-saving the same
    feedback just re-attaches to the same dead row — which is why the reviewer's
    second save changed nothing.

    Recovery has to do both halves together, or it does nothing: retire the claim
    that guarded the dead registration *and* put the job back in the queue.  The
    claim is renamed rather than removed, so why the retry was allowed stays on
    disk.
    """
    recovered: list[str] = []
    for work in pending_revision_jobs(episodes_root, statuses=frozenset({"needs_review"})):
        request_id = str(work["request_id"])
        digest = request_id.removeprefix("finished-revision:")
        claim = Path(work["feedback_path"]).parent / "revision-claims-v3" / f"{digest}.json"
        if claim.is_file():
            claim.rename(claim.with_suffix(f".superseded-{_now().replace(':', '')}.json"))
        _update_job(
            work,
            {
                "status": "queued",
                "command_id": None,
                "production_state": None,
                "reason_code": None,
                "error": None,
            },
            required_status="needs_review",
        )
        recovered.append(request_id)
    return recovered


def run_revision_job(
    work: dict[str, object],
    *,
    application_factory: ApplicationFactory = default_application_factory,
    advance: bool = True,
) -> bool:
    """Register once, then advance only the durable targeted revision command.

    ``advance=False`` is the background mode: register a queued job and stop.
    """

    _, job = _current_job(work)
    status = str(job["status"])
    if status not in _ACTIVE_STATUSES:
        return False

    command_id = job.get("command_id")
    if status == "queued":
        if not _claim_registration(work):
            try:
                _durable_failure(
                    work,
                    required_status="queued",
                    command_id=None,
                    reason_code="revision_registration_indeterminate",
                    error="a durable registration claim already exists",
                )
            except RuntimeError:
                pass
            return False
        job = _update_job(
            work,
            {
                "status": "registering",
                "command_id": None,
                "production_state": None,
                "reason_code": None,
                "error": None,
            },
            required_status="queued",
        )
        try:
            application = application_factory(_production_paths(work), str(work["episode_id"]))
        except Exception as error:
            _durable_failure(
                work,
                required_status="registering",
                command_id=None,
                reason_code="production_composition_failed",
                error=error,
            )
            return False
        try:
            command_id = application.request_revision(
                str(job["plan_id"]),
                str(job["event_id"]),
                str(job["feedback"]),
            )
        except Exception as error:
            _durable_failure(
                work,
                required_status="registering",
                command_id=None,
                reason_code="revision_registration_failed",
                error=error,
            )
            return False
        if not _command_id(command_id):
            _durable_failure(
                work,
                required_status="registering",
                command_id=None,
                reason_code="revision_command_invalid",
                error="Finished Cut Production returned an invalid command identity",
            )
            return False
        job = _update_job(
            work,
            {
                "status": "registered",
                "command_id": command_id,
                "production_state": "registered",
                "reason_code": None,
                "error": None,
            },
            required_status="registering",
        )
        status = "registered"
        if not advance:
            return True
    else:
        if not advance:
            return False
        try:
            application = application_factory(_production_paths(work), str(work["episode_id"]))
        except Exception as error:
            _durable_failure(
                work,
                required_status=status,
                command_id=str(command_id) if _command_id(command_id) else None,
                reason_code="production_composition_failed",
                error=error,
            )
            return False

    if not _command_id(command_id):
        _durable_failure(
            work,
            required_status=status,
            command_id=None,
            reason_code="revision_command_missing",
            error="Finished Cut revision has no durable command identity",
        )
        return False
    try:
        outcome = application.advance(str(command_id))
    except Exception as error:
        _durable_failure(
            work,
            required_status=status,
            command_id=str(command_id),
            reason_code="revision_advance_failed",
            error=error,
        )
        return False

    state = getattr(outcome, "state", None)
    if state not in {"registered", "pending", "needs_review", "preview_ready", "failed"}:
        _durable_failure(
            work,
            required_status=status,
            command_id=str(command_id),
            reason_code="revision_status_invalid",
            error="Finished Cut Production returned an invalid status",
        )
        return False
    reason_code = getattr(outcome, "reason_code", None)
    persisted_status: Literal[
        "registered", "pending", "needs_review", "preview_ready", "failed"
    ] = "needs_review" if state == "pending" and reason_code is not None else state
    _update_job(
        work,
        {
            "status": persisted_status,
            "command_id": str(command_id),
            "production_state": state,
            "reason_code": reason_code,
            "error": None,
        },
        required_status=status,
    )
    return True


def drive_with_host_agent(
    episodes_root: Path,
    *,
    application_factory: ApplicationFactory,
    episode_id: str | None = None,
) -> list[dict[str, object]]:
    """Advance every active revision until it leaves registered/pending.

    Run by the agent in the current conversation; each semantic stage blocks on
    its handoff packet until that agent writes ``response.json``.
    """

    results: list[dict[str, object]] = []
    for work in pending_revision_jobs(episodes_root):
        if episode_id is not None and work["episode_id"] != episode_id:
            continue
        for _ in range(_MAX_HOST_AGENT_STEPS):
            if not run_revision_job(work, application_factory=application_factory):
                break
            _, job = _current_job(work)
            if job["status"] not in _IN_PROGRESS_STATUSES:
                break
        _, job = _current_job(work)
        results.append(
            {
                "episode_id": work["episode_id"],
                "request_id": job["request_id"],
                "status": job["status"],
                "reason_code": job.get("reason_code"),
                "error": job.get("error"),
            }
        )
    return results


def _each_root(explicit: Path | None, work: Callable[[Path], None]) -> None:
    """對每個集數根目錄做一次 ``work``；指定了 ``--episodes-root`` 就只做那一個。

    另外掛的磁碟（NAS）斷線時跳過，主要磁碟的修改照常處理。
    """
    if explicit is not None:
        work(explicit)
        return
    work(primary_root() or Path(r"G:\Footages"))
    for root in extra_roots():
        if not online(root):
            continue
        try:
            work(root)
        except OSError as error:
            print(f"集數磁碟 {root} 這一輪沒處理完：{error}", file=sys.stderr, flush=True)


def main(
    argv: list[str] | None = None,
    *,
    application_factory: ApplicationFactory | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--episodes-root",
        type=Path,
        help="只看這個根目錄（預設：.env 設定的所有集數磁碟，見 shared/episode_roots.py）",
    )
    parser.add_argument("--interval", type=float, default=10.0)
    parser.add_argument("--once", action="store_true")
    parser.add_argument(
        "--recover-stalled",
        action="store_true",
        help="讓停在 needs_review 的修訂可以重新註冊（退休舊 claim ＋ 放回佇列）",
    )
    parser.add_argument(
        "--host-agent",
        action="store_true",
        help=(
            "由對話中的 agent 執行：把已登錄的修改推進到 preview_ready／needs_review，"
            "語意工作交給當下的 agent（handoff）。背景常駐模式不推進"
        ),
    )
    parser.add_argument("--episode", help="--host-agent 只處理這一集")
    parser.add_argument(
        "--handoff-wait-sec",
        type=float,
        help="--host-agent 每份 packet 最多等 response.json 幾秒（預設 900）",
    )
    args = parser.parse_args(argv)
    load_config()  # 集數磁碟設在 .env

    def recover(root: Path) -> None:
        for request_id in recover_stalled_revisions(root):
            print(f"recovered {request_id}")

    def drive(root: Path) -> None:
        for result in drive_with_host_agent(
            root, application_factory=factory, episode_id=args.episode
        ):
            print(json.dumps(result, ensure_ascii=False))

    def register(root: Path) -> None:
        for work in pending_revision_jobs(root, statuses=_BACKGROUND_STATUSES):
            run_revision_job(work, application_factory=factory, advance=False)

    if args.recover_stalled:
        _each_root(args.episodes_root, recover)
    if args.host_agent:
        factory = application_factory or host_agent_application_factory(args.handoff_wait_sec)
        _each_root(args.episodes_root, drive)
        return 0
    if args.interval <= 0:
        parser.error("--interval must be positive")

    factory = application_factory or default_application_factory
    while True:
        _each_root(args.episodes_root, register)
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
