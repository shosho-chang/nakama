"""Bridge — FB 宣傳貼文審核頁（修修 2026-12-06）。

一集 podcast 的 FB 宣傳貼文：讀草稿、直接改、看自己改了哪裡、複製去貼、標記已發布。
入口是 Project 頁「產出」的那一列與專案總覽的「社群貼文」那一格
（``thousand_sunny.episode_deliverables.fb_post`` 的 ``href``）。

- ``GET  /bridge/social-post/{episode}``        — 審核頁
- ``POST /bridge/social-post/{episode}/save``   — 把改過的草稿寫回 ``repurpose/fb.md``
- ``POST /bridge/social-post/{episode}/mark``   — 標記／取消標記已發布（可附貼文網址）

發布本身還是手貼（FB 文字貼文沒有接 API）；這頁不對外送任何東西。
集數資料夾在桌機 G 槽（``PODCAST_EPISODES_ROOT``），所以只有本機 Bridge 開得出內容。
資料層在 ``thousand_sunny/social_post_review.py``；mutation 走 Bridge 慣例
（cookie auth + form post + 303）。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Cookie, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from shared.config import get_vault_path
from shared.log import get_logger
from shared.markdown import render_markdown
from shared.project_index import list_projects
from thousand_sunny import episode_deliverables, social_cover
from thousand_sunny import social_post_review as spr
from thousand_sunny.auth import check_auth

logger = get_logger("nakama.web.social_post_review")

page_router = APIRouter(prefix="/bridge/social-post")

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates" / "bridge"
_templates = Jinja2Templates(directory=str(_TEMPLATE_DIR))

MARK_KEY = "fb_post"


def _shosho_asset_version() -> str:
    static_dir = Path(__file__).resolve().parent.parent / "static" / "shosho"
    h = hashlib.sha1()
    for name in (
        "tokens.css",
        "bridge.css",
        "bridge-pages.css",
        "bridge-projects.css",
        "bridge-social-post.css",
        "theme.js",
    ):
        path = static_dir / name
        if path.exists():
            h.update(path.read_bytes())
    return h.hexdigest()[:8]


_SHOSHO_ASSET_VERSION = _shosho_asset_version()

_ERRORS = {
    "conflict": (
        "草稿在你打開這頁之後被改過，這次沒有存進去。"
        "下面留著你剛才改的內容——先複製起來，重新整理後再貼回去。"
    ),
    "empty": "內容是空的，沒有存。",
    "missing": "找不到草稿檔（repurpose/fb.md），沒有存。",
    "published": "這篇已經標記發布，草稿鎖住了。要再改請先取消標記。",
    "url": "貼文網址要是 http 或 https 開頭的完整網址，這次沒有標記。",
    "mark": "標記沒有寫進去——集數資料夾現在寫不了。",
    "write": "沒有存成功——檔案可能正被別的程式佔用，請再按一次儲存。",
}


def _episode_dir(episode: str) -> Optional[Path]:
    return episode_deliverables.resolve_episode_dir(episode_deliverables.episodes_root(), episode)


def _page_url(episode: str) -> str:
    return f"/bridge/social-post/{quote(episode, safe='')}"


def _login(episode: str) -> RedirectResponse:
    return RedirectResponse(f"/login?next={_page_url(episode)}", status_code=302)


def _back(episode: str) -> tuple[str, str]:
    """回哪裡：連結到這一集的專案頁（回到貼文那一列）；沒有專案連著就回專案總覽。"""
    try:
        for project in list_projects(get_vault_path()):
            if project.episode == episode:
                return f"/bridge/projects/{quote(project.name)}#dl-fb-post", project.name
    except Exception:  # noqa: BLE001 — 麵包屑查不到不該讓整頁掛掉
        logger.exception("social post back-link lookup failed: %s", episode)
    return "/bridge/projects", "專案"


def _render(
    request: Request,
    episode: str,
    episode_dir: Optional[Path],
    *,
    error_msg: str = "",
    saved_msg: str = "",
    unsaved: Optional[str] = None,
    status_code: int = 200,
) -> HTMLResponse:
    back_href, back_label = _back(episode)
    ctx: dict = {
        "asset_version": _SHOSHO_ASSET_VERSION,
        "episode": episode,
        "back_href": back_href,
        "back_label": back_label,
        "error_msg": error_msg,
        "saved_msg": saved_msg,
        "row": None,
        "draft": None,
        "diff": spr.Diff(),
        "brief": None,
        "published": None,
        "unsaved": unsaved,
        "cover_version": None,
    }
    if episode_dir is None:
        ctx["error_msg"] = error_msg or (
            episode_deliverables.NO_ROOT_ERROR
            if episode_deliverables.episodes_root() is None
            or not episode_deliverables.episodes_root().is_dir()
            else f"找不到集數資料夾「{episode}」。"
        )
        return _templates.TemplateResponse(
            request, "social_post_review.html", ctx, status_code=status_code
        )
    row = episode_deliverables.fb_post(episode_dir)
    draft = spr.read_draft(episode_dir)
    ctx["row"] = row
    ctx["draft"] = draft
    if draft is not None:
        ctx["diff"] = spr.diff(spr.read_baseline(episode_dir), draft.text)
    ctx["brief"] = spr.read_brief(episode_dir, render_markdown)
    try:
        ctx["cover_version"] = social_cover.status(episode_dir).get("png_version")
    except Exception:  # noqa: BLE001 — 封面配方讀不懂不該讓審核頁掛掉
        logger.exception("social cover status failed: %s", episode_dir)
    if row.marked:
        ctx["published"] = {
            "text": row.targets[0].text,
            "url": episode_deliverables.read_mark_links(episode_dir).get(MARK_KEY, ""),
        }
    return _templates.TemplateResponse(
        request, "social_post_review.html", ctx, status_code=status_code
    )


@page_router.get("/{episode}", response_class=HTMLResponse)
async def social_post_page(
    request: Request,
    episode: str,
    saved: str = "",
    err: str = "",
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return _login(episode)
    episode_dir = _episode_dir(episode)
    return _render(
        request,
        episode,
        episode_dir,
        error_msg=_ERRORS.get(err, ""),
        saved_msg="已儲存。" if saved else "",
        status_code=200 if episode_dir is not None else 404,
    )


@page_router.post("/{episode}/save")
async def social_post_save(
    request: Request,
    episode: str,
    content: str = Form(""),
    base_sha: str = Form(""),
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return _login(episode)
    episode_dir = _episode_dir(episode)
    if episode_dir is None:
        raise HTTPException(status_code=404, detail="episode not found")
    back = _page_url(episode)
    if MARK_KEY in episode_deliverables.read_marks(episode_dir):
        return RedirectResponse(f"{back}?err=published", status_code=303)
    try:
        spr.save_draft(episode_dir, content, base_sha)
    except spr.SaveError as error:
        if error.code == "conflict":
            # 轉走的話他改的字就沒了：留在這頁，把他送出的內容原樣擺回文字框
            return _render(
                request,
                episode,
                episode_dir,
                error_msg=_ERRORS["conflict"],
                unsaved=content,
                status_code=409,
            )
        return RedirectResponse(f"{back}?err={error.code}", status_code=303)
    except OSError:
        logger.exception("social post save failed: %s", episode_dir)
        return RedirectResponse(f"{back}?err=write", status_code=303)
    return RedirectResponse(f"{back}?saved=1", status_code=303)


@page_router.post("/{episode}/mark")
async def social_post_mark(
    episode: str,
    done: int = Form(1),
    url: str = Form(""),
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return _login(episode)
    episode_dir = _episode_dir(episode)
    if episode_dir is None:
        raise HTTPException(status_code=404, detail="episode not found")
    back = _page_url(episode)
    try:
        link = episode_deliverables.clean_link(url)
    except ValueError:
        return RedirectResponse(f"{back}?err=url", status_code=303)
    try:
        episode_deliverables.write_mark(episode_dir, MARK_KEY, bool(done), url=link)
    except OSError:
        logger.exception("social post mark failed: %s", episode_dir)
        return RedirectResponse(f"{back}?err=mark", status_code=303)
    return RedirectResponse(back, status_code=303)
