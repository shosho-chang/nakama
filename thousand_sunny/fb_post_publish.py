"""FB 貼文審核頁的「發到粉專」：定稿那一版的字＋選好的圖，在背景發成一則粉專貼文。

修修 2026-12-21：「FB 的貼文，我也想要在我們自己的平台上面用 API 去發」。
真的打 Meta 的是 ``scripts/run_fb_post.py``；這裡只管能不能發、開工、讀進度，全部寫在
``<集數>/repurpose/.fb-publish.json``（跟著集數資料夾走，不進資料庫，哪一台 Bridge 看都一樣）。

一集最多發成一則，靠三件事：

- 已經標記發布、或正在發的時候，不會再開一次。
- 送出貼文那一步之前先記下 ``phase=posting``。之後斷線、當機、Meta 回得不清不楚，一律是
  ``unknown``：可能已經發出去了。這時不給重試，要他先到粉專看過，再選「已發布」或「再發一次」。
- 執行的那一支送出前會再看一次 receipt 是不是自己的，被別次蓋掉就不送。
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

from shared.background_job import atomic_job_write, job_expired, load_job, new_job
from thousand_sunny import social_post_images as spi
from thousand_sunny import social_post_review as spr

logger = logging.getLogger(__name__)

RECEIPT = Path("repurpose") / ".fb-publish.json"
TIMEOUT_SECONDS = 15 * 60
_ROOT = Path(__file__).resolve().parent.parent

RUNNING, DONE, FAILED, UNKNOWN = "running", "done", "failed", "unknown"
POSTING = "posting"
UNSURE = "不確定有沒有發出去。先到粉專看一下。"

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
            return {**job, "status": UNKNOWN, "error": UNSURE}
        return {**job, "status": FAILED, "error": "做太久沒有回報，停掉了"}
    return job


def is_running(episode_dir: Path) -> bool:
    return (state(episode_dir) or {}).get("status") == RUNNING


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
    spawn: Optional[Spawn] = None,
) -> str:
    """開始發；回 ``running``（已經在發，不管是這次還是上一次開的）。不能發丟 :class:`NotReady`。

    ``final_sha``／``images`` 是他在確認視窗裡看到的那一版：跟現在的不一樣就不發。
    ``again``：上次的結果是 ``unknown``，他到粉專看過、確定沒有發出去。
    """
    episode_dir = Path(episode_dir)
    if spawn is None and "PYTEST_CURRENT_TEST" in os.environ:
        # 測試裡真的開下去，就是真的發一則到修修的粉專
        raise RuntimeError("tests must pass spawn= to fb_post_publish.start")
    current = state(episode_dir) or {}
    if current.get("status") == RUNNING:
        return RUNNING
    text, chosen = check_ready(episode_dir, marked=marked)
    if current.get("status") == UNKNOWN and not again:
        raise NotReady(str(current.get("error") or UNSURE))
    if spr.sha(text) != final_sha or [i.id for i in chosen] != list(images):
        raise NotReady("貼文或圖片剛剛換過，重新整理看過再發。")
    receipt = receipt_path(episode_dir)
    job = new_job(
        status=RUNNING,
        timeout_seconds=TIMEOUT_SECONDS,
        episode=episode_dir.name,
        final_sha=final_sha,
        images=list(images),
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
