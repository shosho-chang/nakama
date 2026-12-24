"""到點自動發：Bridge 開著時，每分鐘看一次有沒有時間到了的內容。

修修 2026-12-24：「設定完之後，時間到了就會自動發佈出去」。YouTube、FB Reels、FB 貼文是
上傳時就把時間交給平台；IG 沒有排程的 API，IG 圖卡與 IG Reels 要由這裡到點送出，所以
那個時間電腦要開著。晚了一小時以上（電腦關著）就不自己補發，頁面會問他要現在發還是改時間。

- IG 圖卡：``ig_cards_publish.launch`` 在背景送出
- FB 貼文：到點之後問 FB 公開了沒，公開了才標記發布
- IG Reels：``scripts/publish_due.py`` 的一輪

只有設了 ``NAKAMA_DUE_PUBLISH=1`` 的那台會跑（``scripts/start_thousand_sunny.ps1``），
VPS 與開發用的 Bridge 不會——同一則不能有兩台在發。驗收站讀的是資料庫副本，Reels 的狀態
在資料庫裡，所以那裡只跑圖卡與 FB 貼文，而且各自要先放行（``acceptance``）。
"""

from __future__ import annotations

import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Optional

from scripts.podcast_carousel_publish_job import list_publish_jobs
from shared import heartbeat
from shared.log import get_logger
from thousand_sunny import acceptance, publish_time
from thousand_sunny import fb_post_publish as fbp
from thousand_sunny import ig_cards_publish as igp

logger = get_logger("nakama.web.due_publish")

ENV = "NAKAMA_DUE_PUBLISH"
EVERY_SECONDS = 60
FIRST_AFTER_SECONDS = 15


def enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def _cards(episode_dir: Path, now: datetime, spawn: Optional[igp.Spawn]) -> int:
    package = episode_dir / "ig-carousel"
    if not (package / "publish_jobs").is_dir():
        return 0
    jobs = igp.due(list_publish_jobs(package), now)
    for job in jobs:
        igp.launch(package, job, spawn=spawn)
        logger.info("到點發布 IG 圖卡：%s %s", episode_dir.name, job.job_id)
    return len(jobs)


def _fb_post(episode_dir: Path, now: datetime, client: Any) -> int:
    if not fbp.receipt_path(episode_dir).is_file():
        return 0
    if not fbp.needs_recheck(fbp.state(episode_dir), now):
        return 0
    status = fbp.recheck(episode_dir, client=client, now=now)
    logger.info("排定的 FB 貼文：%s %s", episode_dir.name, status)
    return 1


def run_once(
    root: Optional[Path],
    *,
    now: Optional[datetime] = None,
    spawn: Optional[igp.Spawn] = None,
    client: Any = None,
) -> dict[str, int]:
    """看一輪；一集壞掉不影響別集。回這一輪各做了幾件（給 log 與測試）。"""
    now = now or datetime.now(UTC)
    done = {"cards": 0, "fb_posts": 0, "errors": 0}
    folders = sorted(p for p in root.iterdir() if p.is_dir()) if root and root.is_dir() else []
    for episode_dir in folders:
        for key, blocked, action, extra in (
            ("cards", "carousel_post", _cards, spawn),
            ("fb_posts", "fb_post", _fb_post, client),
        ):
            if acceptance.blocks(blocked):
                continue
            try:
                done[key] += action(episode_dir, now, extra)
            except Exception:  # noqa: BLE001 — 下一分鐘再試；晚過一小時就改成問他
                done["errors"] += 1
                logger.exception("到點發布出錯：%s %s", key, episode_dir.name)
    return done


def _reels(now: datetime) -> None:
    from scripts import publish_due

    if acceptance.active():
        heartbeat.record_success(publish_due.JOB_NAME)  # 這台的到點發布活著；Reels 不歸它
        return
    publish_due.run_cycle(execute=True, now=now, max_late=publish_time.LATE_AFTER)


def _loop() -> None:
    from thousand_sunny.episode_deliverables import episodes_root

    time.sleep(FIRST_AFTER_SECONDS)
    while True:
        now = datetime.now(UTC)
        for step in (lambda: run_once(episodes_root(), now=now), lambda: _reels(now)):
            try:
                step()
            except Exception:  # noqa: BLE001 — 背景執行緒不能停
                logger.exception("到點發布這一輪沒跑完")
        time.sleep(EVERY_SECONDS)


def start_background() -> Optional[threading.Thread]:
    if not enabled():
        return None
    thread = threading.Thread(target=_loop, name="due-publish", daemon=True)
    thread.start()
    return thread
