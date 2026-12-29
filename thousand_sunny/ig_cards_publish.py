"""IG 圖卡的發布：排時間、現在發、改時間、取消，與「不確定有沒有發出去」的收尾。

修修 2026-12-24：「我希望之後能夠在這裡選擇發佈的時間，設定完之後，時間到了就會自動
發佈出去」。在這之前，發布頁只建立一筆工作，要他把指令貼給 agent 去認領。

IG 的 API 沒有排程，所以時間由 Bridge 自己看（``thousand_sunny/due_publish.py``），
到點那台電腦要開著。一筆發布工作（``ig-carousel/publish_jobs/pj-*.json``）的生命：

- ``queued`` 沒有時間：還沒排（取消排定之後也是這樣），文案留著
- ``queued`` 有時間：已排定；到點認領、送出。晚超過一小時就不自己補發，改成問他
- ``claimed``／``in_progress``：正在發（``scripts/publish_dispatch.py`` 在背景跑）
- ``completed``／``failed``：每個平台各有結果；失敗的可以再發，已經發出去的不會重發
- ``in_progress`` 但停住了：送出那一下斷線，平台可能已經收下 → 他看過再決定，不自動重發
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from scripts.podcast_carousel_publish_job import (
    UNSURE_STEP,
    PublishJobTransitionError,
    carousel_campaign_anchor_token,
    checkpoint_publish_target,
    claim_publish_job,
    complete_publish_job,
    fail_publish_job,
    list_publish_jobs,
    publish_job_path,
    set_publish_job_campaign_anchor,
    start_publish_target,
    supersede_queued_publish_job,
)
from shared.log import get_logger
from shared.schemas.carousel_publish import CarouselPublishJobV1, CarouselPublishPlatformResult
from thousand_sunny import publish_time

logger = get_logger("nakama.web.ig_cards_publish")

_ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = (("instagram", "Instagram"), ("facebook_page", "FB 粉專"))
LABELS = dict(PLATFORMS)

NEW, SCHEDULED, RUNNING = "new", "scheduled", "running"
DONE, FAILED, UNSURE = "done", "failed", "unsure"

LEASE_SECONDS = 15 * 60  # 九張圖傳完、等 IG 處理，平常一兩分鐘；停了這麼久就是斷了
_INTERRUPTED = "做到一半中斷了，沒有發出去。"

Spawn = Callable[[list[str], Path], object]


class NotReady(ValueError):
    """現在不能這樣做；訊息直接給他看。"""


@dataclass(frozen=True)
class View:
    """發布頁、工作台、排程頁共用的狀態。"""

    state: str = NEW
    job: Optional[CarouselPublishJobV1] = None
    at: Optional[datetime] = None
    step: str = ""
    message: str = ""
    published: dict[str, CarouselPublishPlatformResult] = field(default_factory=dict)
    unsure: tuple[str, ...] = ()


def published_on(jobs: list[CarouselPublishJobV1]) -> dict[str, CarouselPublishPlatformResult]:
    return {r.platform: r for job in jobs for r in job.results if r.status == "published"}


def _lease_over(job: CarouselPublishJobV1, now: datetime) -> bool:
    return job.claim is None or now >= job.claim.lease_expires_at


def _refusal(platform: str, error: str) -> str:
    """平台退回來的理由，拿掉前面那段 API 路徑（``Meta POST …/media_publish failed: ``）。"""
    name, (head, sep, reason) = LABELS.get(platform, platform), error.partition(" failed: ")
    return f"{name} 沒有收：{reason}" if sep and head.startswith("Meta ") else f"{name}：{error}"


def view(jobs: list[CarouselPublishJobV1], now: Optional[datetime] = None) -> View:
    """``jobs``：同一版圖卡的發布工作，舊到新。"""
    now = now or datetime.now(UTC)
    published = published_on(jobs)
    live = [job for job in jobs if job.status != "superseded"]
    job = live[-1] if live else (jobs[-1] if jobs else None)
    if job is None or job.status == "superseded":
        return View(job=job, published=published)
    base = {"job": job, "published": published, "at": job.campaign_anchor_at}
    if job.status == "queued":
        at = job.campaign_anchor_at
        if at is None:
            return View(**base)
        if at > now:
            return View(state=SCHEDULED, **base)
        if publish_time.is_late(at, now):
            missed = f"{publish_time.stamp(at)} 沒有發出去，那時候 Bridge 沒有在跑。"
            return View(message=missed, **base)
        return View(state=RUNNING, step="準備發布", **base)
    if job.status in {"claimed", "in_progress"}:
        last = job.progress[-1] if job.progress else None
        stopped = (
            _lease_over(job, now)
            or (last is not None and last.step == UNSURE_STEP)
            or any(s.reconcile_required for s in job.target_states)
        )
        if not stopped:
            return View(state=RUNNING, step=last.step if last else "準備發布", **base)
        open_ = tuple(s.platform for s in job.target_states if s.status == "in_progress")
        if open_:
            names = "、".join(LABELS.get(p, p) for p in open_)
            why = f"不確定 {names} 有沒有發出去。先去看一下。"
            return View(state=UNSURE, message=why, unsure=open_, **base)
        return View(state=FAILED, message=_INTERRUPTED, **base)
    if job.status == "failed":
        why = [_refusal(r.platform, r.error) for r in job.results if r.error]
        return View(state=FAILED, message="\n".join(why) or str(job.error or ""), **base)
    return View(state=DONE, **base)


def episode_view(package_root: Path, now: Optional[datetime] = None) -> View:
    """這一集目前這一版圖卡的發布狀態，給工作台與排程頁。「發過了沒」看整集。"""
    current = json.loads((package_root / "current.json").read_text(encoding="utf-8"))
    jobs = list_publish_jobs(package_root)
    mine = [
        job
        for job in jobs
        if job.source_revision == current.get("revision")
        and job.source_manifest_sha256 == current.get("manifest_sha256")
    ]
    return replace(view(mine, now), published=published_on(jobs))


def went_out(now: View) -> bool:
    """這一集的圖卡發出去了沒。發過之後又改圖、還沒再發，也算發過。"""
    return now.state == DONE or (now.state == NEW and not now.message and bool(now.published))


# ── 動作 ─────────────────────────────────────────────────────────────────────


def _path(package_root: Path, job: CarouselPublishJobV1) -> Path:
    return publish_job_path(package_root, job.job_id)


def _claim(path: Path, now: Optional[datetime] = None) -> str:
    job = claim_publish_job(
        path,
        executor="host_agent",
        executor_id="bridge",
        executor_capabilities=["meta_api"],
        lease_seconds=LEASE_SECONDS,
        now=now,
    )
    assert job.claim is not None
    return job.claim.claim_token


def close_interrupted(package_root: Path, jobs: list[CarouselPublishJobV1]) -> None:
    """做到一半就斷、而且確定沒有送出去的那一次：收成失敗，才能改圖或重發。

    會自己拿 publish_release_lock，呼叫端不能已經握著。
    """
    now = datetime.now(UTC)
    for job in jobs:
        if job.status not in {"claimed", "in_progress"} or not _lease_over(job, now):
            continue
        if any(s.status == "in_progress" for s in job.target_states):
            continue  # 不確定的要他決定
        path = _path(package_root, job)
        try:
            fail_publish_job(path, claim_token=_claim(path), error=_INTERRUPTED)
        except PublishJobTransitionError:
            logger.warning("interrupted carousel publish not closed: %s", path, exc_info=True)


def withdraw_queued(
    package_root: Path, jobs: list[CarouselPublishJobV1], reason: str, *, keep: str = ""
) -> None:
    """還沒發的工作作廢（換了文案、平台，或圖卡要改）。呼叫端要握著 publish_release_lock。"""
    for job in jobs:
        if job.status == "queued" and job.job_id != keep:
            supersede_queued_publish_job(
                _path(package_root, job), reason=reason, release_locked=True
            )


def set_time(package_root: Path, job: CarouselPublishJobV1, at: Optional[datetime]) -> None:
    """排定、改時間、取消（``None``）。已經開始發就改不了。"""
    if at is not None and at <= datetime.now(UTC):
        raise NotReady("這個時間已經過了；要馬上發就按「現在發布」。")
    try:
        set_publish_job_campaign_anchor(
            _path(package_root, job),
            campaign_anchor_at=at,
            expected_anchor_token=carousel_campaign_anchor_token(job.campaign_anchor_at),
        )
    except PublishJobTransitionError as error:
        raise NotReady("這組圖卡剛剛已經開始發布，或時間被改過了。重新整理看一下。") from error


def launch(package_root: Path, job: CarouselPublishJobV1, *, spawn: Optional[Spawn] = None) -> None:
    """認領這筆工作、在背景送出。按「現在發布」與到點自動發都走這裡。"""
    path = _path(package_root, job)
    try:
        token = _claim(path)
    except PublishJobTransitionError as error:
        logger.warning("carousel publish claim refused: %s: %s", path, error)
        raise NotReady("圖卡或核准剛剛變過，沒有發出去。重新整理看一下。") from error
    command = [sys.executable, str(_ROOT / "scripts" / "publish_dispatch.py")]
    command += ["--carousel-job", str(path), "--execute", "--claim-token", token]
    try:
        (spawn or _spawn)(command, _log_dir() / f"{job.job_id}.log")
    except Exception as error:
        logger.exception("carousel publish did not start: %s", path)
        fail_publish_job(path, claim_token=token, error=f"沒有開始：{error}"[:4000])
        raise NotReady("沒有發出去——背景程式開不起來。") from error


def _spawn(command: list[str], log_path: Path) -> "subprocess.Popen[bytes]":
    if "PYTEST_CURRENT_TEST" in os.environ:
        raise RuntimeError("tests must pass spawn=")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as log:
        return subprocess.Popen(command, cwd=str(_ROOT), stdout=log, stderr=subprocess.STDOUT)


def _log_dir() -> Path:
    configured = os.environ.get("NAKAMA_DATA_DIR", "").strip()
    if configured:
        return Path(configured) / "ig_cards_publish"
    from shared.config import get_db_path

    return get_db_path().parent / "ig_cards_publish"


def resolve(
    package_root: Path,
    job: CarouselPublishJobV1,
    platform: str,
    *,
    posted: bool,
    url: str = "",
) -> None:
    """他到平台上看過了：這個平台 ``posted`` 已經發出去／沒有。

    全部平台都有答案之後才收尾；還沒輪到就斷掉的平台一律算沒發。
    """
    now = datetime.now(UTC)
    if platform not in view([job], now).unsure:
        raise NotReady("這組圖卡的狀態變了，重新整理看一下。")
    path = _path(package_root, job)
    assert job.claim is not None
    token = _claim(path) if _lease_over(job, now) else job.claim.claim_token

    def settle(current: CarouselPublishJobV1, name: str, sent: bool) -> CarouselPublishJobV1:
        state = next(s for s in current.target_states if s.platform == name)
        outcome = (
            {"status": "published", "receipt_id": "confirmed-by-user", "permalink": url or None}
            if sent
            else {"status": "failed", "error": "沒有發出去。"}
        )
        result = CarouselPublishPlatformResult(
            platform=state.platform,
            strategy=state.strategy,
            idempotency_key=state.idempotency_key,
            attempt_id=state.attempt_id,
            completed_at=datetime.now(UTC),
            **outcome,
        )
        return checkpoint_publish_target(path, claim_token=token, result=result)

    job = settle(job, platform, posted)
    if any(s.status == "in_progress" for s in job.target_states):
        return
    for name in [s.platform for s in job.target_states if s.status == "pending"]:
        job = settle(start_publish_target(path, claim_token=token, platform=name), name, False)
    complete_publish_job(path, claim_token=token, results=job.results)


def due(jobs: list[CarouselPublishJobV1], now: datetime) -> list[CarouselPublishJobV1]:
    """時間到了、還沒超過一小時、而且能用程式發的工作。"""
    return [
        job
        for job in jobs
        if job.status == "queued"
        and job.campaign_anchor_at is not None
        and timedelta(0) <= now - job.campaign_anchor_at
        and not publish_time.is_late(job.campaign_anchor_at, now)
        and all(target.strategy == "meta_api" for target in job.targets)
    ]
