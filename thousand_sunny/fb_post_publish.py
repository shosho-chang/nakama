"""FB 貼文審核頁的「發到粉專」：定稿那一版的字＋選好的圖，在背景發成一則粉專貼文。

修修 2026-12-21：「FB 的貼文，我也想要在我們自己的平台上面用 API 去發」。
真的打 Meta 的是 ``scripts/run_fb_post.py``；這裡只管能不能發、開工、讀進度，全部寫在
``<集數>/repurpose/.fb-publish.json``（跟著集數資料夾走，不進資料庫，哪一台 Bridge 看都一樣）。

一集最多發成一則，靠三件事：

- 已經標記發布、或正在發的時候，不會再開一次。
- 送出貼文那一步之前先記下 ``phase=posting``。之後斷線、當機、Meta 回得不清不楚，一律是
  ``unknown``：可能已經發出去了。這時不給重試，要他先到粉專看過，再選「已發布」或「再發一次」。
- 執行的那一支送出前會再看一次 receipt 是不是自己的，被別次蓋掉就不送。

排時間（修修 2026-12-24）用的是 FB 自己的排程：圖和字先傳上去，到點由 FB 公開，這台電腦
不用開著。receipt 變成 ``scheduled``，記著貼文編號與時間；到點之後 :func:`recheck` 問 FB
真的公開了沒，公開了才標記發布。排定之後字和圖都鎖住（FB 上那份不會跟著改），要改先取消。
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

from agents.usopp.meta_graph import MetaGraphRejectedError
from shared.background_job import atomic_job_write, job_expired, load_job, new_job
from thousand_sunny import publish_time
from thousand_sunny import social_post_images as spi
from thousand_sunny import social_post_review as spr

logger = logging.getLogger(__name__)

RECEIPT = Path("repurpose") / ".fb-publish.json"
TIMEOUT_SECONDS = 15 * 60
_ROOT = Path(__file__).resolve().parent.parent

RUNNING, DONE, FAILED, UNKNOWN = "running", "done", "failed", "unknown"
SCHEDULED, CANCELLED = "scheduled", "cancelled"
POSTING = "posting"
UNSURE = "不確定有沒有發出去。先到粉專看一下。"
UNSURE_SCHEDULED = "不確定有沒有排進去。"
# FB 的規定是 10 分鐘以後、最遠 30 天（兩份文件寫 30 天與 75 天，取短的）；
# 傳圖要一點時間，所以最少留 15 分鐘。
MIN_LEAD, MAX_LEAD = timedelta(minutes=15), timedelta(days=29)
_NOT_YET = timedelta(minutes=30)  # 過了排定時間這麼久 FB 還沒公開，就叫他去看
_LOCK = threading.Lock()  # 背景確認與他按的改時間／取消，不能同時改同一份 receipt

Spawn = Callable[[list[str], Path], "subprocess.Popen[bytes] | object"]


class NotReady(ValueError):
    """現在不能發；訊息直接給修修看。"""


def receipt_path(episode_dir: Path) -> Path:
    return Path(episode_dir) / RECEIPT


def state(episode_dir: Path) -> Optional[dict]:
    """現在的狀態。``running`` 但過了時限的行程大概掛了：還沒送出算沒發，送出之後算不確定。"""
    job = load_job(receipt_path(episode_dir))
    if not job:
        return None
    if job.get("status") == RUNNING and job_expired(job):
        if job.get("phase") == POSTING:
            return {**job, "status": UNKNOWN, "error": unsure_text(job)}
        return {**job, "status": FAILED, "error": "做太久沒有回報，停掉了"}
    return job


def is_running(episode_dir: Path) -> bool:
    return (state(episode_dir) or {}).get("status") == RUNNING


def is_scheduled(episode_dir: Path) -> bool:
    return (state(episode_dir) or {}).get("status") == SCHEDULED


def scheduled_at(job: Optional[dict]) -> Optional[datetime]:
    return publish_time.from_iso((job or {}).get("scheduled_at"))


def unsure_text(job: dict) -> str:
    return UNSURE_SCHEDULED if scheduled_at(job) else UNSURE


def check_time(at: datetime, now: Optional[datetime] = None) -> datetime:
    now = now or datetime.now(UTC)
    if at < now + MIN_LEAD:
        raise NotReady("FB 最少要排在 15 分鐘以後；要馬上發就按「現在發布」。")
    if at > now + MAX_LEAD:
        raise NotReady("FB 最遠只能排到 29 天後。")
    return at


def check_ready(episode_dir: Path, *, marked: bool) -> tuple[str, tuple[spi.Image, ...]]:
    """回 (定稿全文, 要發的圖照順序)；還不能發就丟 :class:`NotReady`。"""
    if marked:
        raise NotReady("這篇已經標記發布了。")
    text = spr.read_final(episode_dir)
    final = spr.final_state(episode_dir)
    if text is None or final == spr.NOT_FINAL:
        raise NotReady("貼文還沒定稿。")
    if final != spr.FINAL:
        raise NotReady("定稿之後又改過，要先重新定稿。")
    missing = spr.draft_of(text).missing
    if missing:
        raise NotReady(f"貼文裡還沒填：{'、'.join(missing)}。")
    images = spi.gallery(episode_dir).selected
    if not images:
        raise NotReady("還沒有選要發的圖。")
    return text, images


def _spawn(command: list[str], log_path: Path) -> "subprocess.Popen[bytes]":
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as log:  # Popen 會複製這個描述子
        return subprocess.Popen(command, cwd=str(_ROOT), stdout=log, stderr=subprocess.STDOUT)


def _log_dir() -> Path:
    configured = os.environ.get("NAKAMA_DATA_DIR", "").strip()
    if configured:
        return Path(configured) / "fb_post"
    from shared.config import get_db_path

    return get_db_path().parent / "fb_post"


def start(
    episode_dir: Path,
    *,
    marked: bool,
    final_sha: str,
    images: list[str],
    again: bool = False,
    at: Optional[datetime] = None,
    spawn: Optional[Spawn] = None,
    client: Any = None,
) -> str:
    """開始發；回 ``running``（已經在發，不管是這次還是上一次開的）。不能發丟 :class:`NotReady`。

    ``final_sha``／``images`` 是他在確認視窗裡看到的那一版：跟現在的不一樣就不發。
    ``again``：上次的結果是 ``unknown``，他到粉專看過、確定沒有發出去。
    ``at``：排在這個時間公開（交給 FB 排程）；沒給就是現在發。
    """
    episode_dir = Path(episode_dir)
    if spawn is None and "PYTEST_CURRENT_TEST" in os.environ:
        # 測試裡真的開下去，就是真的發一則到修修的粉專
        raise RuntimeError("tests must pass spawn= to fb_post_publish.start")
    current = state(episode_dir) or {}
    if current.get("status") == RUNNING:
        return RUNNING
    if current.get("status") == SCHEDULED:
        raise NotReady("這篇已經排定了，要改先取消排定。")
    if at is not None:
        check_time(at)
    text, chosen = check_ready(episode_dir, marked=marked)
    if current.get("status") == UNKNOWN and not again:
        raise NotReady(str(current.get("error") or UNSURE))
    if spr.sha(text) != final_sha or [i.id for i in chosen] != list(images):
        raise NotReady("貼文或圖片剛剛換過，重新整理看過再發。")
    if current.get("status") == UNKNOWN and current.get("post_id") and scheduled_at(current):
        _drop_scheduled(current, client or _client())
    receipt = receipt_path(episode_dir)
    job = new_job(
        status=RUNNING,
        timeout_seconds=TIMEOUT_SECONDS,
        episode=episode_dir.name,
        final_sha=final_sha,
        images=list(images),
        scheduled_at=at.isoformat() if at else None,
        phase="preparing",
        step="準備圖片",
    )
    atomic_job_write(receipt, job)
    command = [
        sys.executable,
        str(_ROOT / "scripts" / "run_fb_post.py"),
        str(episode_dir),
        "--receipt",
        str(receipt),
        "--attempt-id",
        str(job["attempt_id"]),
    ]
    safe = episode_dir.name.replace("/", "_").replace("\\", "_")
    try:
        (spawn or _spawn)(command, _log_dir() / f"{safe}.log")
    except OSError as exc:
        atomic_job_write(receipt, {**job, "status": FAILED, "error": f"開不起來：{exc}"})
        raise NotReady("發文的程式開不起來，貼文沒有發出去。") from exc
    logger.info("fb post publish: %s attempt=%s", episode_dir.name, job["attempt_id"])
    return RUNNING


# ── 排定之後：改時間、取消、到點確認 ─────────────────────────────────────────


def _client() -> Any:
    if "PYTEST_CURRENT_TEST" in os.environ:
        raise RuntimeError("tests must pass client=")
    from scripts.publish_dispatch import build_meta_client

    return build_meta_client()


def _save(episode_dir: Path, job: dict, **fields: object) -> dict:
    job = {**job, **fields, "updated_at": datetime.now(UTC).isoformat()}
    atomic_job_write(receipt_path(episode_dir), job)
    return job


def _open_schedule(episode_dir: Path, client: Any) -> dict:
    """要動 FB 上那則排程貼文之前：確定它還在排、還沒公開（公開了就照實記成已發布）。"""
    job = state(episode_dir) or {}
    if job.get("status") != SCHEDULED:
        raise NotReady("這篇現在沒有排定的時間，重新整理看一下。")
    if client.facebook_post(str(job["post_id"])).get("is_published"):
        _published(episode_dir, job, client)
        raise NotReady("這篇剛剛已經發出去了。")
    return job


def reschedule(
    episode_dir: Path, at: datetime, *, client: Any = None, now: Optional[datetime] = None
) -> None:
    """改排定的時間。改的是 FB 上那一則，成功了才記下來。"""
    episode_dir = Path(episode_dir)
    check_time(at, now)
    client = client or _client()
    with _LOCK:
        job = _open_schedule(episode_dir, client)
        client.reschedule_facebook_post(str(job["post_id"]), at)
        _save(episode_dir, job, scheduled_at=at.isoformat())


def cancel(episode_dir: Path, *, client: Any = None) -> Optional[datetime]:
    """取消排定：把 FB 上那一則刪掉，字和圖就能再改。回原本排的時間。"""
    episode_dir = Path(episode_dir)
    client = client or _client()
    with _LOCK:
        job = _open_schedule(episode_dir, client)
        client.delete_facebook_post(str(job["post_id"]))
        _save(episode_dir, job, status=CANCELLED, error=None)
    return scheduled_at(job)


def _drop_scheduled(job: dict, client: Any) -> None:
    """重發之前，先把上次排著、沒有公開的那一則拿掉，不然它之後還會自己冒出來。"""
    post_id = str(job["post_id"])
    try:
        if client.facebook_post(post_id).get("is_published"):
            raise NotReady("上次排的那一則已經公開了，不用再發。")
        client.delete_facebook_post(post_id)
    except MetaGraphRejectedError as error:
        if error.is_transient:
            raise NotReady("現在問不到 FB，等一下再試。") from error
        # FB 上已經沒有那一則


def _published(episode_dir: Path, job: dict, client: Any) -> None:
    from thousand_sunny import episode_deliverables

    post_id = str(job["post_id"])
    url = str(client.facebook_post(post_id).get("permalink_url") or "")
    url = url or f"https://www.facebook.com/{post_id}"
    episode_deliverables.write_mark(episode_dir, "fb_post", True, now=scheduled_at(job), url=url)
    _save(episode_dir, job, status=DONE, url=url, error=None)


def needs_recheck(job: Optional[dict], now: Optional[datetime] = None) -> bool:
    """要不要去問 FB：排定的時間到了，或當初排的時候斷線、不知道有沒有排進去。"""
    at = scheduled_at(job)
    if job is None or at is None:
        return False
    if job.get("status") == SCHEDULED:
        return at <= (now or datetime.now(UTC))
    # 不知道有沒有排進去的，過了時間一天還問不到就算了，由他到粉專看
    return job.get("status") == UNKNOWN and (now or datetime.now(UTC)) - at < timedelta(days=1)


def recheck(episode_dir: Path, *, client: Any = None, now: Optional[datetime] = None) -> str:
    """問 FB 這則排程貼文現在怎樣了，把結果記下來；回現在的狀態。"""
    episode_dir = Path(episode_dir)
    now = now or datetime.now(UTC)
    if not needs_recheck(state(episode_dir), now):
        return (state(episode_dir) or {}).get("status") or ""
    client = client or _client()
    with _LOCK:
        job = state(episode_dir) or {}
        if not needs_recheck(job, now):
            return job.get("status") or ""
        at = scheduled_at(job)
        assert at is not None
        if not job.get("post_id"):
            text = spr.read_final(episode_dir) or ""
            found = client.find_scheduled_facebook_post(message=text, scheduled_at=at)
            if found:
                _save(episode_dir, job, status=SCHEDULED, post_id=found, error=None)
            elif at > now:
                _save(episode_dir, job, status=FAILED, error="沒有排進去，再排一次就好。")
            return (state(episode_dir) or {}).get("status") or ""
        try:
            post = client.facebook_post(str(job["post_id"]))
        except MetaGraphRejectedError as error:
            if error.is_transient:
                return job["status"]
            gone = "FB 上找不到排好的那一則。先到粉專看有沒有發出去。"
            _save(episode_dir, job, status=UNKNOWN, error=gone)
            return UNKNOWN
        if post.get("is_published"):
            _published(episode_dir, job, client)
        elif now - at > _NOT_YET:
            _save(episode_dir, job, status=UNKNOWN, error="時間過了，FB 還沒有公開這篇。")
        return (state(episode_dir) or {}).get("status") or ""
