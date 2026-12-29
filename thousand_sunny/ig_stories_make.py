"""「做限動圖」：在背景開 ``scripts/render_ig_stories.py``，進度寫在 receipt。

第一次做要挑台詞、配畫面，一兩分鐘，不能讓他盯著一個轉不停的頁面（外網那條通道 100 秒就斷）。
寫法跟 ``ig_cards_autostart`` 一樣：``<集數>/ig-stories/.make.json`` 記做到哪、為什麼沒做成。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Callable, Optional

import psutil

from shared.background_job import atomic_job_write, job_expired, load_job, new_job
from shared.ig_stories import STORIES_DIR, record, update
from thousand_sunny.ig_cards_autostart import _log_dir, _spawn

RECEIPT = STORIES_DIR / ".make.json"
TIMEOUT_SECONDS = 15 * 60
_ROOT = Path(__file__).resolve().parent.parent


def _dead(job: dict) -> bool:
    """receipt 還寫著在做，但時間到了，或那個行程已經不在。"""
    return job_expired(job) or bool(job.get("pid")) and not psutil.pid_exists(int(job["pid"]))


def running(episode_dir: Path) -> Optional[str]:
    """正在做的話，回做到哪一步；沒在做、或做到一半掛了就 None。"""
    job = load_job(Path(episode_dir) / RECEIPT)
    if not job or job.get("status") != "running" or _dead(job):
        return None
    return str(job.get("step") or "準備")


def failure(episode_dir: Path) -> str:
    """上一次沒做成的原因（出圖自己記的）；行程掛掉、沒留下話的也要說。"""
    job = load_job(Path(episode_dir) / RECEIPT) or {}
    if job.get("status") == "running" and _dead(job):
        return "圖沒做成：做到一半停了"
    return str(record(episode_dir).get("error") or "")


def start(
    episode_dir: Path, *, spawn: Optional[Callable[[list[str], Path], object]] = None
) -> bool:
    """開工；已經在做就不再開第二個，回 False。"""
    episode_dir = Path(episode_dir)
    if spawn is None and "PYTEST_CURRENT_TEST" in os.environ:
        raise RuntimeError("tests must pass spawn= to ig_stories_make.start")
    if running(episode_dir):
        return False
    receipt = episode_dir / RECEIPT
    job = new_job(
        status="running", timeout_seconds=TIMEOUT_SECONDS, episode=episode_dir.name, step="準備"
    )
    atomic_job_write(receipt, job)
    command = [sys.executable, str(_ROOT / "scripts" / "render_ig_stories.py")]
    command += ["--episode", str(episode_dir), "--receipt", str(receipt)]
    command += ["--attempt-id", str(job["attempt_id"])]
    try:
        process = (spawn or _spawn)(command, _log_dir() / f"stories-{episode_dir.name}.log")
    except OSError as error:
        atomic_job_write(receipt, {**job, "status": "failed"})
        update(episode_dir, {"error": f"圖沒做成：開不起來（{error}）"[:300]})
        raise
    atomic_job_write(receipt, {**job, "pid": getattr(process, "pid", None)})
    return True
