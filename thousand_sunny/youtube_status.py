"""YouTube 上的影片現在怎樣了——Bridge 自己去問，不靠修修標記。

2026-12-22 修修：「YouTube 早就設公開，為什麼這邊還是顯示還沒排？」原因是 Bridge 只在
上傳完成那一刻問過 YouTube 一次，之後他在 Studio 設公開、排時間，Bridge 都不知道。
Spotify 沒有 API 才需要「傳好了」那顆鈕；YouTube 有，就該自己問。

- `check_pending()`：所有「已上傳、還沒公開」的影片一次問一批（只讀，一批 1 點配額），
  Bridge 開著時每 30 分鐘跑一次（`start_background_checks`）。
- `check_one()`：「現在確認」那顆鈕——連字幕一起問。
- `push_title_and_cover()`：影片上傳之後在標題與封面頁換了標題或封面，按了才送到
  YouTube。
- `change_time()`：影片上傳之後改公開時間、取消排定、現在公開。
"""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Optional

from shared.release_store import get_release, list_releases, update_target

_logger = logging.getLogger("nakama.youtube_status")

CHECK_EVERY_SECONDS = 30 * 60
FIRST_CHECK_AFTER_SECONDS = 60
SWITCH_ENV = "NAKAMA_YOUTUBE_STATUS_CHECK"  # 設成 0 就不在背景問
TOKEN_ENV = "NAKAMA_YOUTUBE_TOKEN"  # 憑證不在 runtime data 目錄時（驗收站）指到真的那一份

# 只有這幾個 snippet 欄位能寫回；videos.update 沒帶到的欄位會被 YouTube 清掉
# （描述、標籤），所以改標題時要把原本的整組帶回去。
_WRITABLE_SNIPPET = (
    "title",
    "description",
    "tags",
    "categoryId",
    "defaultLanguage",
    "defaultAudioLanguage",
)


def studio_url(video_id: str) -> str:
    return f"https://studio.youtube.com/video/{video_id}/edit"


def token_path() -> Path:
    configured = os.environ.get(TOKEN_ENV, "").strip()
    if configured:
        return Path(configured)
    from shared.config import get_runtime_data_dir

    return get_runtime_data_dir() / "youtube_token.json"


def load_service():
    """上傳與確認共用的那一份憑證（`scripts/youtube_auth.py` 產生）。"""
    from agents.usopp.youtube_credentials import load_youtube_client

    return load_youtube_client(token_path())


def _youtube_target(release: Optional[dict]) -> Optional[dict]:
    if not release:
        return None
    return next((t for t in release.get("targets") or [] if t.get("platform") == "youtube"), None)


def pending_targets() -> list[dict]:
    """已經傳到 YouTube、但我們還不知道它公開了的那些。"""
    found = []
    for row in list_releases(None):
        release = get_release(row["episode"], row["cut_id"])
        target = _youtube_target(release)
        if target and target.get("video_id") and target.get("status") == "uploaded":
            found.append(target)
    return found


def check_pending(service=None, *, now=None) -> int:
    """問一次 YouTube，把結果寫回。回傳問了幾支；沒有要問的就不碰憑證。"""
    from agents.usopp.youtube_publish import reconcile_privacy_batch

    targets = pending_targets()
    if not targets:
        return 0
    service = service or load_service()
    for target, fields in reconcile_privacy_batch(service, targets, now=now):
        update_target(target["id"], **fields)
    return len(targets)


def check_one(episode: str, cut_id: str, service=None) -> dict:
    """「現在確認」：問這一支（含字幕），寫回。失敗也寫回原因，頁面上看得到。"""
    from agents.usopp.youtube_publish import reconcile_and_persist

    target = _youtube_target(get_release(episode, cut_id))
    if target is None or not target.get("video_id"):
        raise LookupError("這一支還沒傳到 YouTube")
    try:
        result = reconcile_and_persist(service or load_service(), target)
    except Exception as exc:  # noqa: BLE001 — 憑證、網路、配額都要讓他看得到
        update_target(
            target["id"],
            reconciliation_error=f"YouTube 確認失敗：{str(exc)[:300]}",
            last_reconciled_at=datetime.now(UTC).isoformat(),
        )
        return {"ok": False, "error": str(exc)[:300]}
    return {"ok": True, **result.target_fields()}


_WRITABLE_STATUS = ("embeddable", "license", "publicStatsViewable", "selfDeclaredMadeForKids")


def change_time(
    episode: str, cut_id: str, at: Optional[datetime], *, public: bool = False, service=None
) -> None:
    """已經傳到 YouTube 的影片：改成 ``at`` 公開；``None`` 是取消排定（留私人）；
    ``public`` 是現在公開。先看 YouTube 上現在怎樣，已經公開的不動。"""
    target = _youtube_target(get_release(episode, cut_id))
    video_id = str((target or {}).get("video_id") or "").strip()
    if target is None or not video_id:
        raise LookupError("這一支還沒傳到 YouTube。")
    service = service or load_service()
    items = service.videos().list(part="status", id=video_id).execute().get("items") or []
    if not items:
        raise LookupError("YouTube 上找不到這支影片。")
    current = items[0].get("status") or {}
    if current.get("privacyStatus") == "public":
        check_one(episode, cut_id, service)
        raise ValueError("這支影片已經公開了，時間改不了。")
    status = {key: current[key] for key in _WRITABLE_STATUS if key in current}
    status["privacyStatus"] = "public" if public else "private"
    if at is not None and not public:
        status["publishAt"] = at.astimezone(UTC).isoformat().replace("+00:00", "Z")
    service.videos().update(part="status", body={"id": video_id, "status": status}).execute()
    moment = datetime.now(UTC) if public else at
    update_target(target["id"], publish_at=moment.astimezone(UTC).isoformat() if moment else None)
    check_one(episode, cut_id, service)


def push_title_and_cover(
    target: dict,
    *,
    title: Optional[str] = None,
    thumbnail_ref: Optional[str] = None,
    vault: Optional[Path] = None,
    service=None,
) -> None:
    """把新的標題／封面送到 YouTube 上那支已上傳的影片，每一樣成功才改我們的紀錄。

    `title` / `thumbnail_ref`（vault 相對路徑）給 None 表示那一樣不換。描述、標籤原樣保留。
    標題成功、封面失敗時，標題那一半已經生效也已記下——頁面會照實顯示還差封面。
    """
    thumbnail_file = None
    if thumbnail_ref is not None:
        if vault is None:
            from shared.config import get_vault_path

            vault = get_vault_path()
        thumbnail_file = vault / thumbnail_ref
        if not thumbnail_file.is_file():
            raise FileNotFoundError(f"封面檔不在：{thumbnail_ref}")
    video_id = str(target.get("video_id") or "").strip()
    if not video_id:
        raise LookupError("這一支還沒傳到 YouTube")
    service = service or load_service()
    if title is not None:
        response = service.videos().list(part="snippet", id=video_id).execute()
        items = response.get("items") or []
        if not items:
            raise LookupError("YouTube 上找不到這支影片")
        current = items[0].get("snippet") or {}
        snippet = {key: current[key] for key in _WRITABLE_SNIPPET if key in current}
        snippet["title"] = title
        service.videos().update(part="snippet", body={"id": video_id, "snippet": snippet}).execute()
        update_target(target["id"], title=title)
    if thumbnail_file is not None:
        service.thumbnails().set(videoId=video_id, media_body=str(thumbnail_file)).execute()
        update_target(target["id"], thumbnail_path=thumbnail_ref, thumbnail_status="set")


def _loop() -> None:
    time.sleep(FIRST_CHECK_AFTER_SECONDS)
    while True:
        try:
            checked = check_pending()
            if checked:
                _logger.info("問過 YouTube：%d 支", checked)
        except Exception:  # noqa: BLE001 — 背景執行緒不能把例外丟進虛空；下一輪再試
            _logger.exception("YouTube 狀態檢查失敗")
        time.sleep(CHECK_EVERY_SECONDS)


def start_background_checks() -> Optional[threading.Thread]:
    if os.environ.get(SWITCH_ENV, "").strip() == "0":
        return None
    thread = threading.Thread(target=_loop, name="youtube-status-check", daemon=True)
    thread.start()
    return thread


def target_of(episode: str, cut_id: str) -> Optional[dict[str, Any]]:
    return _youtube_target(get_release(episode, cut_id))
