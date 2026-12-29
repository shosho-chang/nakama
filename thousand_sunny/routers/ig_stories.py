"""Bridge — 一集的 IG 限時動態（修修 2026-12-29）。

- ``GET  /bridge/ig-stories/{episode}``             — 四張圖、貼紙文字、連結、時間
- ``GET  /bridge/ig-stories/{episode}/{kind}.png``  — 圖（``?small=1`` 是 360px 寬）
- ``POST /bridge/ig-stories/{episode}/make``        — 在背景做圖，順便抓連結
- ``GET  /bridge/ig-stories/{episode}/making``      — 做到哪了（JSON）
- ``POST /bridge/ig-stories/{episode}/links``       — 抓 Spotify／Apple Podcasts 的單集連結
- ``POST /bridge/ig-stories/{episode}``             — 存台詞、貼紙文字、時間、不發

換了台詞就當場重出那一張圖（幾秒）。這一頁不會發文：排進 Meta 是另外一步
（``shared/ig_stories.py`` 開頭寫了為什麼）。
"""

from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Cookie, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.requests import Request

from shared import ig_stories as igs
from shared.export_paths import FULL_CUT_ID
from shared.log import get_logger
from shared.publish_plan import get_plans, set_plan
from thousand_sunny import episode_bar, ig_stories_make, publish_time
from thousand_sunny import episode_deliverables as ed
from thousand_sunny.auth import check_auth

logger = get_logger("nakama.web.ig_stories")

page_router = APIRouter(prefix="/bridge/ig-stories", tags=["bridge-ig-stories"])
_templates = Jinja2Templates(
    directory=str(Path(__file__).resolve().parent.parent / "templates" / "bridge")
)
_THUMB_CACHE = Path(tempfile.gettempdir()) / "nakama-ig-story-thumbs"


def _asset_version() -> str:
    static = Path(__file__).resolve().parent.parent / "static" / "shosho"
    h = hashlib.sha1()
    for name in ("tokens.css", "bridge.css", "bridge-pages.css", "bridge-projects.css"):
        h.update((static / name).read_bytes())
    h.update((static / "ig-stories.css").read_bytes())
    return h.hexdigest()[:10]


def _page_url(episode: str, **query: str) -> str:
    return f"/bridge/ig-stories/{quote(episode, safe='')}" + (
        "?" + urlencode(query) if query else ""
    )


def _episode_dir(episode: str, nakama_auth: Optional[str]) -> Path:
    if not check_auth(nakama_auth):
        raise HTTPException(status_code=401, detail="要先登入")
    path = ed.resolve_episode_dir(ed.episodes_root(), episode)
    if path is None:
        raise HTTPException(status_code=404, detail="找不到集數資料夾")
    return path


def _full_target(episode: str) -> dict:
    return ed._youtube_target(ed._default_release(episode, FULL_CUT_ID)) or {}


def _stories(episode: str, episode_dir: Path) -> tuple[igs.Story, ...]:
    return igs.stories(
        episode_dir,
        times=ed.story_times(episode),
        video_id=_full_target(episode).get("video_id"),
    )


def _release_day(episode: str, target: dict) -> Optional[datetime]:
    """完整節目公開的時間：實際的、排定的，或排程頁上預定的。"""
    for key in ("published_at", "platform_publish_at", "publish_at"):
        if moment := publish_time.from_iso(target.get(key)):
            return moment
    if target and (anchor := ed._default_anchor(episode, FULL_CUT_ID)):
        return anchor
    return get_plans(episode).get((episode, "full-youtube"))


def suggested(release: Optional[datetime], now: datetime) -> dict[str, datetime]:
    """還沒選時間的先帶一個：三個平台版在節目上線當晚 22:00 起連著發，節目版隔天同一時間。

    22:00 是 Meta 後台照他的粉絲活躍時間建議的。過了的不帶。
    """
    if release is None:
        return {}
    day = release.astimezone(publish_time.TAIPEI).date()
    night = datetime.combine(day, time(22, 0), publish_time.TAIPEI)
    if release > night:
        night += timedelta(days=1)
    out = {k: night + timedelta(minutes=n) for n, k in enumerate(("youtube", "spotify", "apple"))}
    out["show"] = night + timedelta(days=1)
    return {k: at for k, at in out.items() if at > now}


@page_router.get("/{episode}", response_class=HTMLResponse)
def stories_page(
    request: Request,
    episode: str,
    saved: int = 0,
    error: str = "",
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return RedirectResponse(f"/login?next={_page_url(episode)}", status_code=302)
    episode_dir = _episode_dir(episode, nakama_auth)
    return _page(request, episode, episode_dir, saved=bool(saved), error=error)


def _page(
    request: Request,
    episode: str,
    episode_dir: Path,
    *,
    saved: bool = False,
    error: str = "",
    typed: Optional[Mapping] = None,
):
    """``typed``：存不成時他剛填的那一份，原樣放回去。"""
    now = datetime.now(UTC)
    target = _full_target(episode)
    stories = igs.stories(
        episode_dir, times=ed.story_times(episode), video_id=target.get("video_id"), now=now
    )
    hints = suggested(_release_day(episode, target), now)
    try:
        igs.source(episode_dir)
        blocked = ""
    except igs.NotReady as reason:
        blocked = str(reason)
    cards = []
    for story in stories:
        who, action = ed._story_step(story)
        key = story.kind.key
        mine = typed if typed is not None and f"at_{key}" in typed else {}
        at = publish_time.to_input(story.at or story.meta_at or hints.get(key))
        skipped = story.state in (igs.SKIPPED, igs.CANCEL)
        line = (igs.line_of(episode_dir, story.kind) or {}).get("id")
        cards.append(
            {
                "s": story,
                "who": who,
                "who_label": ed.WHO_LABEL[who],
                "action": action,
                "at": mine.get(f"at_{key}", at),
                "sticker": mine.get(f"sticker_{key}", story.sticker),
                "skipped": mine.get(f"skip_{key}") == "1" if mine else skipped,
                "link_label": igs.PLATFORM_LABEL[story.kind.platform],
                "version": int(story.image.stat().st_mtime) if story.image else 0,
                "line": mine.get(f"line_{key}", line),
            }
        )
    made, step = all(s.image for s in stories), ig_stories_make.running(episode_dir)
    failed = "" if step else ig_stories_make.failure(episode_dir)
    return _templates.TemplateResponse(
        request,
        "ig_stories.html",
        {
            "episode": episode,
            "base": _page_url(episode),
            "asset_version": _asset_version(),
            "ebar": episode_bar.build(episode, episode_bar.here_of(request)),
            "cards": cards,
            "made": made,
            "blocked": blocked,
            "outdated": made and igs.outdated(episode_dir),
            "handed": any(s.locked for s in stories),
            "find_links": any(not s.link and s.kind.platform != "youtube" for s in stories),
            "step": step,
            "lines": igs.lines(episode_dir),
            "error": error[:200] or failed,
            "saved": saved,
            "sticker_max": igs.STICKER_MAX,
        },
        status_code=422 if typed is not None else 200,
    )


@page_router.get("/{episode}/{kind}.png")
def story_png(episode: str, kind: str, small: int = 0, nakama_auth: str | None = Cookie(None)):
    episode_dir = _episode_dir(episode, nakama_auth)
    path = episode_dir / igs.STORIES_DIR / f"{kind}.png"
    if kind not in igs.BY_KEY or not path.is_file():
        raise HTTPException(status_code=404, detail="還沒做這張圖")
    if small:
        from PIL import Image

        _THUMB_CACHE.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha1(f"{path}|{path.stat().st_mtime_ns}".encode()).hexdigest()
        out = _THUMB_CACHE / f"{key}.jpg"
        if not out.is_file():
            image = Image.open(path).convert("RGB")
            image.thumbnail((360, 640))
            image.save(out, quality=88)
        path = out
    return FileResponse(path, headers={"Cache-Control": "private, no-cache"})


@page_router.post("/{episode}/make")
def make(episode: str, nakama_auth: str | None = Cookie(None)):
    episode_dir = _episode_dir(episode, nakama_auth)
    if any(s.locked for s in _stories(episode, episode_dir)):
        raise HTTPException(status_code=409, detail="已經有限動排進 Meta 了，圖不能重做。")
    try:
        ig_stories_make.start(episode_dir)
    except OSError:  # 原因已經寫進 receipt，頁面會顯示
        logger.exception("限動圖開不了工：%s", episode)
    return RedirectResponse(_page_url(episode), status_code=303)


@page_router.get("/{episode}/making")
def making(episode: str, nakama_auth: str | None = Cookie(None)):
    return {"step": ig_stories_make.running(_episode_dir(episode, nakama_auth))}


@page_router.post("/{episode}/links")
def links(episode: str, nakama_auth: str | None = Cookie(None)):
    episode_dir = _episode_dir(episode, nakama_auth)
    try:
        found = igs.refresh_links(episode_dir)
    except igs.NotReady as reason:
        return RedirectResponse(_page_url(episode, error=str(reason)), status_code=303)
    missing = [igs.PLATFORM_LABEL[p] for p in ("spotify", "apple") if not found.get(p)]
    if missing:
        text = f"{'、'.join(missing)} 上還找不到這一集。"
        return RedirectResponse(_page_url(episode, error=text), status_code=303)
    return RedirectResponse(_page_url(episode), status_code=303)


@page_router.post("/{episode}")
async def save(request: Request, episode: str, nakama_auth: str | None = Cookie(None)):
    """整頁一起存。有一格不對就全部不存，免得只存了一半他不知道。"""
    episode_dir = _episode_dir(episode, nakama_auth)
    if ig_stories_make.running(episode_dir):
        raise HTTPException(status_code=409, detail="限動圖正在做，做好再存。")
    form = await request.form()
    now = datetime.now(UTC)
    known = {x["id"] for x in igs.lines(episode_dir)}
    redraw: dict[str, dict] = {}  # 換了台詞的那幾張 → 原本用哪一句
    items: dict[str, dict] = {}
    times: dict[str, Optional[datetime]] = {}
    try:
        for story in _stories(episode, episode_dir):
            kind = story.kind
            if story.state in (igs.POSTED, igs.CHECK) or f"at_{kind.key}" not in form:
                continue
            skip = form.get(f"skip_{kind.key}") == "1"
            item: dict = {"skip": True if skip else None}
            if not story.locked:
                sticker = igs.clean_sticker(str(form.get(f"sticker_{kind.key}") or ""), kind)
                item["sticker"] = sticker if sticker != kind.sticker else None
                line = str(form.get(f"line_{kind.key}") or "")
                if kind.quote and line in known:
                    before = (igs.line_of(episode_dir, kind) or {}).get("id")
                    if line != before:
                        redraw[kind.key] = {"line": before}
                        item["line"] = line
            items[kind.key] = item
            if skip:
                times[kind.key] = None
                continue
            raw = str(form.get(f"at_{kind.key}") or "").strip()
            at = publish_time.parse_local(raw) if raw else None
            if at is None and story.meta_at is not None:
                raise ValueError(f"{kind.label} 已經排進 Meta，不發的話勾「不發」。")
            if at is not None and at != story.at and at != story.meta_at and at <= now:
                raise ValueError(f"{kind.label} 選的時間已經過了。")
            times[kind.key] = at
    except ValueError as error:
        return _page(request, episode, episode_dir, error=str(error), typed=form)
    igs.update(episode_dir, {"items": items, "error": None})
    for key, at in times.items():
        set_plan(episode, igs.piece(key), at)
    if redraw:
        from scripts.render_ig_stories import render

        try:
            await run_in_threadpool(render, episode_dir, kinds=list(redraw))
        except Exception:  # 原因已經寫進紀錄，頁面會顯示；圖還是舊的，台詞也退回去
            logger.exception("換台詞重出圖沒做成：%s", episode)
            igs.update(episode_dir, {"items": redraw})
            return RedirectResponse(_page_url(episode), status_code=303)
    return RedirectResponse(_page_url(episode, saved="1"), status_code=303)
