"""「自動私訊」那一塊的資料：FB 貼文、IG 圖卡、Reels 的頁面和工作台共用。

修修 2026-12-24：「整個 project 裡面有關 Facebook 跟 IG 的內容頁面，把這個狀態也設上去」。
判斷在 ``shared/comment_dm.py``，畫面在 ``templates/bridge/_comment_dm.html``。
"""

from __future__ import annotations

import logging
from pathlib import Path

from shared import comment_dm
from shared.release_store import get_release

logger = logging.getLogger("nakama.web.comment_dm")


def _full_video_id(episode: str) -> str:
    targets = (get_release(episode, "full") or {}).get("targets", [])
    return next((str(t["video_id"]) for t in targets if t.get("video_id")), "")


def for_episode(episode_dir: Path) -> comment_dm.View:
    try:
        video_id = _full_video_id(Path(episode_dir).name)
    except Exception:  # noqa: BLE001 — 查不到影片編號，不該讓整頁打不開
        logger.exception("comment dm: full video lookup failed: %s", episode_dir)
        video_id = ""
    return comment_dm.view(episode_dir, video_id)
