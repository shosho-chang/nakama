"""發布排程頁：單集或全部集數，條列或月曆（修修 2026-12-21）。

資料怎麼來見 ``thousand_sunny/publish_schedule.py``。這一版只讀：時間只顯示、不能改，
排時間與到點發布是下一步。
"""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Cookie, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.requests import Request

from shared.config import get_vault_path
from shared.heartbeat import get_heartbeat
from shared.publish_calendar import parse_month, shift_month, short_due_worker_health
from thousand_sunny import episode_deliverables as ed
from thousand_sunny import publish_schedule as ps
from thousand_sunny.auth import check_auth

page_router = APIRouter(prefix="/bridge/publish", tags=["bridge-publish-schedule"])
_templates = Jinja2Templates(
    directory=str(Path(__file__).resolve().parent.parent / "templates" / "bridge")
)

_SHORT_DUE_WORKER_JOB = "usopp-short-due-dispatcher"  # 同 routers/publish_calendar.py
_WORKER_STATE = {"never_seen": "還沒啟動", "stale": "停了", "failing": "一直失敗"}
_VIEWS = ("list", "month")


def _asset_version() -> str:
    static_dir = Path(__file__).resolve().parent.parent / "static" / "shosho"
    digest = hashlib.sha1()
    for name in ("tokens.css", "bridge.css", "bridge-pages.css", "publish-schedule.css"):
        asset = static_dir / name
        if asset.is_file():
            digest.update(asset.read_bytes())
    return digest.hexdigest()[:8]


def schedule_url(ep: str, view: str, month: date) -> str:
    return "/bridge/publish/schedule?" + urlencode(
        {"ep": ep, "view": view, "month": month.strftime("%Y-%m")}
    )


def _shift(month: date, offset: int) -> Optional[date]:
    try:
        return shift_month(month, offset)
    except (OverflowError, ValueError):
        return None


@page_router.get("/schedule", response_class=HTMLResponse, response_model=None)
def publish_schedule_page(
    request: Request,
    ep: str = "all",
    view: str = "list",
    month: Optional[str] = None,
    nakama_auth: Optional[str] = Cookie(None),
) -> HTMLResponse | RedirectResponse:
    if not check_auth(nakama_auth):
        relative_next = request.url.path
        if request.url.query:
            relative_next += f"?{request.url.query}"
        return RedirectResponse(f"/login?next={quote(relative_next, safe='')}", status_code=302)
    if view not in _VIEWS:
        view = "list"
    try:
        month_start = parse_month(month)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    now = datetime.now(UTC)
    today = now.astimezone(ps.TAIPEI).date()
    root = ed.episodes_root()
    no_root = root is None or not root.is_dir()
    episodes = () if no_root else ps.build(root, get_vault_path(), now=now)
    if ep != "all" and ep not in {e.episode for e in episodes}:
        raise HTTPException(status_code=404, detail="找不到這一集（要先在專案頁連好集數資料夾）")

    selected = [e for e in episodes if ep == "all" or e.episode == ep]
    posts = [p for e in selected for p in e.posts]
    worker = short_due_worker_health(get_heartbeat(_SHORT_DUE_WORKER_JOB), now=now)
    due_warning = worker.state != "online" and ps.needs_due_dispatcher(posts, now)
    current = next((e for e in selected if ep != "all"), None)
    previous_month, next_month = _shift(month_start, -1), _shift(month_start, 1)

    def url(ep_: str = ep, view_: str = view, month_: date = month_start) -> str:
        return schedule_url(ep_, view_, month_)

    backlog = ps.unscheduled(posts)
    backlog_by_episode = []
    for e in selected:
        items = [p for p in backlog if p.episode == e.episode]
        if items:
            backlog_by_episode.append((e, items, ps.counts(items).total))
    return _templates.TemplateResponse(
        request,
        "publish_schedule.html",
        {
            "no_root": no_root,
            "no_root_error": ed.NO_ROOT_ERROR,
            "episodes": episodes,
            "ep": ep,
            "view": view,
            "current": current,
            "selected": selected,
            "counts": ps.counts(posts),
            "today": today,
            "upcoming": ps.upcoming(posts, today),
            "overdue": ps.overdue(posts, today),
            "backlog": backlog,
            "backlog_counts": ps.counts(backlog),
            "backlog_by_episode": backlog_by_episode,
            "summary": ps.summary,
            "month_start": month_start,
            "weeks": ps.month_grid(posts, month_start),
            "month_days": ps.in_month(posts, month_start),
            "previous_url": url(month_=previous_month) if previous_month else None,
            "next_url": url(month_=next_month) if next_month else None,
            "url": url,
            "weekdays": "一二三四五六日",
            "due_warning": due_warning,
            "worker_state": _WORKER_STATE.get(worker.state, worker.state),
            "asset_version": _asset_version(),
        },
    )
