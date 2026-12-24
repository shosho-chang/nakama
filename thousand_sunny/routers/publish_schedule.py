"""發布排程頁：單集或全部集數，條列或月曆（修修 2026-12-21）。

``/bridge/publish`` 就是這一頁（PUBLISH 只留一個入口）；舊的 ``/bridge/publish/schedule``
與發布月曆 ``/bridge/publish/calendar`` 導回來。資料怎麼來見
``thousand_sunny/publish_schedule.py``。排時間在這一頁做（``POST /bridge/publish/time``）。
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Optional
from urllib.parse import quote, unquote, urlencode, urlsplit

from fastapi import APIRouter, Cookie, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.requests import Request

from shared.config import get_vault_path
from shared.heartbeat import get_heartbeat
from shared.publish_calendar import parse_month, shift_month, short_due_worker_health
from shared.publish_plan import set_plan, valid_piece
from shared.release_store import get_release, set_release_campaign_anchor
from thousand_sunny import acceptance
from thousand_sunny import episode_deliverables as ed
from thousand_sunny import publish_schedule as ps
from thousand_sunny.auth import check_auth
from thousand_sunny.episode_bar import build as build_episode_bar
from thousand_sunny.episode_bar import here_of
from thousand_sunny.routers import carousel_review, publish_review, social_post_review

page_router = APIRouter(prefix="/bridge/publish", tags=["bridge-publish-schedule"])
_templates = Jinja2Templates(
    directory=str(Path(__file__).resolve().parent.parent / "templates" / "bridge")
)

_SHORT_DUE_WORKER_JOB = "usopp-short-due-dispatcher"  # 同 scripts/publish_due.py 的心跳
_SLOT = re.compile(r"^(long|short)-plan:[1-9][0-9]?$")
_EDIT_KINDS = ("plan", "release", "carousel", "fb-post", "youtube")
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
    return "/bridge/publish?" + urlencode(
        {"ep": ep, "view": view, "month": month.strftime("%Y-%m")}
    )


def _safe_name(value: str, limit: int = 120) -> bool:
    return (
        bool(value)
        and len(value) <= limit
        and value not in {".", ".."}
        and not any(c in value for c in ("/", "\\", ":", "\x00"))
    )


def _back_url(back: str, episode: str) -> str:
    """存完回到原本那一頁：排程頁本身，或某一支的發布頁（那一頁也用同一個排時間視窗）。
    其他一律回這一集的排程。"""
    fallback = "/bridge/publish?" + urlencode({"ep": episode})
    decoded = unquote(back or "")
    if not decoded or "\\" in decoded or any(ord(c) < 32 or ord(c) == 127 for c in decoded):
        return fallback
    parsed = urlsplit(decoded)
    if parsed.scheme or parsed.netloc or parsed.fragment:
        return fallback
    if parsed.path == "/bridge/publish":
        return back
    parts = parsed.path.split("/")
    # /bridge/publish/<集數>/<cut>：剛好兩段、都不是空的，也不是 . 或 ..
    if (
        len(parts) == 5
        and parts[:3] == ["", "bridge", "publish"]
        and not parsed.query
        and all(part and part not in {".", ".."} for part in parts[3:])
        and parts[3] not in {"media", "thumb", "subs", "time", "schedule", "calendar"}
    ):
        return back
    return fallback


def _time_from_form(op: str, value: str) -> Optional[datetime]:
    if op == "clear":
        return None
    if op != "set" or not value.strip():
        raise HTTPException(status_code=400, detail="沒有選時間")
    try:
        local = datetime.fromisoformat(value.strip())
    except ValueError as error:
        raise HTTPException(status_code=400, detail="看不懂這個時間") from error
    if local.tzinfo is not None:
        raise HTTPException(status_code=400, detail="時間要用台北時間")
    return local.replace(tzinfo=ps.TAIPEI).astimezone(UTC)


def _release_cut(key: str) -> Optional[str]:
    if key == "full-youtube":
        return ed.FULL_CUT_ID
    if key.startswith(("long:", "short:")):
        return key.split(":", 1)[1]
    return None


def _shift(month: date, offset: int) -> Optional[date]:
    try:
        return shift_month(month, offset)
    except (OverflowError, ValueError):
        return None


@page_router.get("/schedule", response_model=None)
def old_schedule_url(request: Request) -> RedirectResponse:
    """發布排程原本在這裡；現在 ``/bridge/publish`` 就是它。"""
    query = request.url.query
    return RedirectResponse("/bridge/publish" + (f"?{query}" if query else ""), status_code=303)


@page_router.get("/calendar", response_model=None)
def old_calendar_url(episode: str = "all", month: Optional[str] = None) -> RedirectResponse:
    """舊的發布月曆（修修 2026-12-21：「完全不知道要做什麼」）拿掉了；月曆就是這一頁的
    月曆檢視，排時間也在這一頁。舊連結導過來。"""
    params = {"ep": episode if episode else "all", "view": "month"}
    try:
        params["month"] = parse_month(month).strftime("%Y-%m")
    except ValueError:
        pass
    return RedirectResponse("/bridge/publish?" + urlencode(params), status_code=303)


@page_router.post("/time", response_model=None)
def set_time(
    episode: str = Form(...),
    key: str = Form(...),
    kind: str = Form(...),
    id: str = Form(""),
    token: str = Form(""),
    slot: str = Form(""),
    at: str = Form(""),
    op: str = Form("set"),
    back: str = Form(""),
    nakama_auth: Optional[str] = Cookie(None),
) -> RedirectResponse:
    """排一列的時間（一樣內容一個時間，各平台共用；ADR-055 D4）。

    - ``release``：還沒上傳的成品，寫 Release 的 Campaign Anchor（compare-and-set）
    - ``carousel``、``fb-post``：已經在發布頁排定的圖卡、貼文，跟在那一頁改一樣（FB 貼文
      會一起改 FB 上的排程）；清除就是取消排定
    - ``youtube``：傳到 YouTube、還沒公開的長片，改 YouTube 上的排程
    - ``plan``：還沒排定、也沒有成品紀錄的內容，先寫預定時間，發布頁會帶入
    寫到成品上之後，選段前那一格與這一列原本的預定時間一併清掉，不留兩個時間。
    """
    if not check_auth(nakama_auth):
        raise HTTPException(status_code=401, detail="要先登入")
    if not _safe_name(episode) or not valid_piece(key) or kind not in _EDIT_KINDS:
        raise HTTPException(status_code=400, detail="不認得這一列")
    if slot and not _SLOT.fullmatch(slot):
        raise HTTPException(status_code=400, detail="不認得這一列")
    anchor = _time_from_form(op, at)
    root = ed.episodes_root()
    episode_dir = ed.resolve_episode_dir(root, episode) if root is not None else None
    try:
        if kind == "release":
            if not _safe_name(id, 160):
                raise HTTPException(status_code=400, detail="不認得這一支成品")
            set_release_campaign_anchor(episode, id, anchor, expected_anchor_token=token)
        elif kind == "carousel":
            carousel_review.change_schedule(episode, op, at)
        elif kind == "youtube":
            if not _safe_name(id, 160):
                raise HTTPException(status_code=400, detail="不認得這一支影片")
            acceptance.refuse("上傳或發布")
            publish_review.change_youtube_time(episode, id, op, at)
        elif kind == "fb-post":
            if episode_dir is None:
                raise HTTPException(status_code=404, detail="找不到這一集")
            social_post_review.change_schedule(episode, episode_dir, op, at)
        else:
            now = datetime.now(UTC)
            if episode_dir is not None and key in ps.social_times(episode_dir, now):
                raise HTTPException(status_code=409, detail="這一則已經排定或發出去了，重新整理")
            cut = _release_cut(key)
            if cut is not None and get_release(episode, cut) is not None:
                # 頁面開著的時候成品登錄了：時間要寫到成品上，重新整理再排
                raise HTTPException(status_code=409, detail="這一支已經有成品了，重新整理再排")
            set_plan(episode, key, anchor)
        for piece in {key, slot} - {""}:
            if kind != "plan" or piece != key:
                set_plan(episode, piece, None)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return RedirectResponse(_back_url(back, episode), status_code=303)


@page_router.get("", response_class=HTMLResponse, response_model=None)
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
    episodes = ps.build(None if no_root else root, get_vault_path(), now=now)
    if ep != "all" and ep not in {e.episode for e in episodes}:
        raise HTTPException(
            status_code=404,
            detail="找不到這一集：沒有還在進行的專案連到它（封存的專案不列）",
        )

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
            "back": str(request.url.path) + (f"?{request.url.query}" if request.url.query else ""),
            "ebar": build_episode_bar(ep, here_of(request)) if ep != "all" else None,
            "weekdays": "一二三四五六日",
            "due_warning": due_warning,
            "worker_state": _WORKER_STATE.get(worker.state, worker.state),
            "asset_version": _asset_version(),
        },
    )
