"""FB 貼文定稿 → IG 圖卡自己開工（修修 2026-12-22：「定稿鈕直接開工」）。

他在 ``/bridge/social-post/<集數>`` 按下定稿（或標記已發布），Bridge 就在背景開
``scripts/run_ig_cards_agent.py``：一個 Claude（訂閱）照 ``skills/ig-cards`` 做一版圖卡。
做到哪、做好沒、為什麼沒做成，都寫在 ``<集數>/ig-carousel/.autostart.json``，
工作台（``episode_deliverables``）讀它。

一份定稿只做一次：receipt 記著做的是哪一版定稿（``final_sha``），同一版做完了就不再開；
他改了貼文重新定稿，指紋不同，就再做一版。正在做的時候不會再開第二個。
"""

from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

from agents.brook.podcast_carousel_agent import FINAL_POST, NotReady, check_ready
from shared.background_job import atomic_job_write, job_expired, load_job, new_job

logger = logging.getLogger(__name__)

RECEIPT = Path("ig-carousel") / ".autostart.json"
# 代理本身最多 90 分鐘，另外最多等 30 分鐘拿 L1 名額；超過就當作沒做成
TIMEOUT_SECONDS = 2 * 60 * 60
_ROOT = Path(__file__).resolve().parent.parent

STARTED, RUNNING, ALREADY = "started", "running", "already"

Spawn = Callable[[list[str], Path], "subprocess.Popen[bytes] | object"]


def receipt_path(episode_dir: Path) -> Path:
    return Path(episode_dir) / RECEIPT


def final_sha(episode_dir: Path) -> Optional[str]:
    try:
        return hashlib.sha256((Path(episode_dir) / FINAL_POST).read_bytes()).hexdigest()
    except OSError:
        return None


def state(episode_dir: Path) -> Optional[dict]:
    """現在的狀態；``running`` 但已經超過時限的，當作 ``failed``（行程大概掛了）。"""
    job = load_job(receipt_path(episode_dir))
    if not job:
        return None
    if job.get("status") == "running" and job_expired(job):
        return {**job, "status": "failed", "error": job.get("error") or "做太久沒有回報，停掉了"}
    return job


def _spawn(command: list[str], log_path: Path) -> "subprocess.Popen[bytes]":
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as log:  # Popen 會複製這個描述子
        return subprocess.Popen(command, cwd=str(_ROOT), stdout=log, stderr=subprocess.STDOUT)


def _log_dir() -> Path:
    configured = os.environ.get("NAKAMA_DATA_DIR", "").strip()
    if configured:
        return Path(configured) / "ig_cards"
    from shared.config import get_db_path

    return get_db_path().parent / "ig_cards"


def start(episode_dir: Path, *, spawn: Optional[Spawn] = None) -> str:
    """開工；回 ``started``（開了）、``running``（已經在做）、``already``（這份定稿做過了）。

    還不能開工（沒定稿、沒 EP 編號、缺逐字稿或去背圖）丟 :class:`NotReady`，
    並把原因寫進 receipt，工作台那一列會寫出來。
    """
    episode_dir = Path(episode_dir)
    if spawn is None and "PYTEST_CURRENT_TEST" in os.environ:
        # 測試裡真的開下去，就是用修修的訂閱跑一整輪 Claude：一律要測試自己給 spawn
        raise RuntimeError("tests must pass spawn= to ig_cards_autostart.start")
    receipt = receipt_path(episode_dir)
    current = state(episode_dir)
    if current and current.get("status") == "running":
        return RUNNING
    try:
        check_ready(episode_dir)
    except NotReady as exc:
        atomic_job_write(
            receipt,
            {
                **new_job(status="failed", timeout_seconds=0, episode=episode_dir.name),
                "error": str(exc),
            },
        )
        raise
    sha = final_sha(episode_dir)
    if current and current.get("status") == "done" and current.get("final_sha") == sha:
        return ALREADY
    job = new_job(
        status="running",
        timeout_seconds=TIMEOUT_SECONDS,
        episode=episode_dir.name,
        final_sha=sha,
        step="排隊",
    )
    atomic_job_write(receipt, job)
    command = [
        sys.executable,
        str(_ROOT / "scripts" / "run_ig_cards_agent.py"),
        str(episode_dir),
        "--receipt",
        str(receipt),
        "--attempt-id",
        str(job["attempt_id"]),
    ]
    safe = episode_dir.name.replace("/", "_").replace("\\", "_")
    try:
        process = (spawn or _spawn)(command, _log_dir() / f"{safe}.log")
    except OSError as exc:
        atomic_job_write(receipt, {**job, "status": "failed", "error": f"開不起來：{exc}"})
        raise
    atomic_job_write(receipt, {**job, "pid": getattr(process, "pid", None)})
    logger.info("ig cards autostart: %s attempt=%s", episode_dir.name, job["attempt_id"])
    return STARTED
