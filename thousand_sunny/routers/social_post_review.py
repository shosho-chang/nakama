"""Bridge — FB 宣傳貼文審核頁（修修 2026-12-06）。

一集 podcast 的 FB 宣傳貼文：讀草稿、直接改、看自己改了哪裡、定稿、發到粉專。
入口是 Project 頁「產出」的那一列與專案總覽的「社群貼文」那一格
（``thousand_sunny.episode_deliverables.fb_post`` 的 ``href``）。

- ``GET  /bridge/social-post/{episode}``           — 審核頁
- ``POST /bridge/social-post/{episode}/save``      — 把改過的草稿寫回 ``repurpose/fb.md``
- ``POST /bridge/social-post/{episode}/finalize``  — 定稿：現在這版存成 ``repurpose/.final/fb.md``，
                                                     IG Carousel 從這一版做（修修 2026-12-20）；
                                                     貼文還是「EP??」時一起填 EP 編號，
                                                     按下去 IG 圖卡就在背景開工（2026-12-22）
- ``POST /bridge/social-post/{episode}/mark``      — 標記／取消標記已發布（可附貼文網址）；
                                                     標記時也順手定稿，圖卡也開工
- ``POST /bridge/social-post/{episode}/ig-cards``  — 工作台上的「開始做圖卡／再試一次」
- ``GET  /bridge/social-post/{episode}/publish/preview`` — 確認視窗要的東西：發到哪個粉專、哪幾張圖
- ``POST /bridge/social-post/{episode}/publish``   — 發到粉專（修修 2026-12-21），在背景做，
                                                     發完自動標記已發布並記下網址
- ``POST /bridge/social-post/{episode}/publish/time`` — 排定之後改時間、取消，或再問一次 FB
- ``GET  /bridge/social-post/{episode}/publish/state``   — 發到哪一步了

自己手貼的照舊用「複製全文」和「已發布」。會對外送東西的只有 ``publish`` 那一條。
集數資料夾在桌機 G 槽（``PODCAST_EPISODES_ROOT``），所以只有本機 Bridge 開得出內容。
資料層在 ``thousand_sunny/social_post_review.py``；mutation 走 Bridge 慣例
（cookie auth + form post + 303）。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Cookie, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from fastapi.templating import Jinja2Templates

from agents.brook.podcast_carousel_agent import NotReady
from shared import comment_dm
from shared.comment_keyword import comment_keyword
from shared.config import get_vault_path
from shared.log import get_logger
from shared.markdown import render_markdown
from shared.project_index import list_projects
from shared.publish_plan import get_plans, set_plan
from thousand_sunny import (
    acceptance,
    comment_dm_view,
    episode_deliverables,
    ig_cards_autostart,
    publish_time,
)
from thousand_sunny import fb_post_publish as fbp
from thousand_sunny import social_post_images as spi
from thousand_sunny import social_post_review as spr
from thousand_sunny.auth import check_auth
from thousand_sunny.episode_bar import build as build_episode_bar
from thousand_sunny.episode_bar import here_of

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
        "publish-time.css",
        "comment-dm.css",
        "bridge-projects.css",
        "bridge-social-post.css",
        "bridge-social-post-images.js",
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
    "final_conflict": "草稿在你打開這頁之後被改過，這次沒有定稿。重新整理看過再定稿。",
    "empty": "內容是空的，沒有存。",
    "missing": "找不到草稿檔（repurpose/fb.md），沒有存。",
    "published": "這篇已經標記發布，草稿鎖住了。要再改請先取消標記。",
    "url": "貼文網址要是 http 或 https 開頭的完整網址，這次沒有標記。",
    "mark": "標記沒有寫進去——集數資料夾現在寫不了。",
    "write": "沒有存成功——檔案可能正被別的程式佔用，請再按一次儲存。",
    "ep": "EP 編號要填 1 到 4 位數字，這次沒有定稿。",
    "publishing": "貼文正在發到粉專，等它發完再改。",
    "scheduled": "貼文已經排定了，FB 上那一份不會跟著改。要改先取消排定。",
}
PLAN_KEY = "fb-post"  # 發布排程上這一列的 key
ACCEPTANCE_REASON = "這是驗收站，不會真的發到粉專。"
_SAVED = {
    "final": "已定稿，IG 圖卡開始做了，做好會出現在工作台。",
    "final_running": "已定稿。IG 圖卡已經在做了。",
    "final_already": "已定稿。這一版的 IG 圖卡已經做好了。",
    "final_blocked": "已定稿，但 IG 圖卡沒辦法開始，原因寫在工作台的 IG 圖卡那一列。",
}


def _start_ig_cards(episode_dir: Path) -> str:
    """定稿／標記之後讓 IG 圖卡開工；回 ``_SAVED`` 的 key。開不起來不影響定稿本身。"""
    try:
        result = ig_cards_autostart.start(episode_dir)
    except NotReady:
        return "final_blocked"
    except Exception:  # noqa: BLE001 — 定稿已經寫進去了，圖卡開不起來另外顯示
        logger.exception("ig cards autostart failed: %s", episode_dir)
        return "final_blocked"
    return {
        ig_cards_autostart.STARTED: "final",
        ig_cards_autostart.RUNNING: "final_running",
        ig_cards_autostart.ALREADY: "final_already",
    }[result]


def _episode_dir(episode: str) -> Optional[Path]:
    return episode_deliverables.resolve_episode_dir(episode_deliverables.episodes_root(), episode)


def _page_url(episode: str) -> str:
    return f"/bridge/social-post/{quote(episode, safe='')}"


def _login(episode: str) -> RedirectResponse:
    return RedirectResponse(f"/login?next={_page_url(episode)}", status_code=302)


def _images_boot(episode: str, episode_dir: Path) -> str:
    """圖片區開頁時要的東西，塞進頁面裡的一段 JSON（圖片區是 JS 畫的）。"""
    boot = {
        "base": _page_url(episode),
        "coverHref": f"/bridge/social-cover/{quote(episode, safe='')}",
        "gallery": spi.gallery(episode_dir).as_json(),
        "video": sorted(spi.video_sources(episode_dir)),
        "chapters": spi.chapters(episode_dir),
        "maxBytes": spi.MAX_BYTES,
    }
    # </script> 不能原樣出現在 inline JSON 裡
    return json.dumps(boot, ensure_ascii=False).replace("</", "<\\/")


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
        "ebar": build_episode_bar(episode, here_of(request)),
        "error_msg": error_msg,
        "saved_msg": saved_msg,
        "row": None,
        "draft": None,
        "diff": spr.Diff(),
        "brief": None,
        "published": None,
        "final_state": spr.NOT_FINAL,
        "publish": None,
        "unsaved": unsaved,
        "images_boot": None,
    }
    if episode_dir is None:
        ctx["error_msg"] = error_msg or (
            episode_deliverables.NO_ROOT_ERROR
            if episode_deliverables.episodes_root() is None
            or not episode_deliverables.episodes_root().is_dir()
            else episode_deliverables.missing_episode_error(episode)
        )
        return _templates.TemplateResponse(
            request, "social_post_review.html", ctx, status_code=status_code
        )
    row = episode_deliverables.fb_post(episode_dir)
    draft = spr.read_draft(episode_dir)
    ctx["row"] = row
    ctx["comment_dm"] = comment_dm_view.for_episode(episode_dir)
    ctx["draft"] = draft
    if draft is not None:
        ctx["diff"] = spr.diff(spr.read_baseline(episode_dir), draft.text)
        ctx["final_state"] = spr.final_state(episode_dir, draft.text)
    ctx["brief"] = spr.read_brief(episode_dir, render_markdown)
    try:
        ctx["images_boot"] = _images_boot(episode, episode_dir)
    except Exception:  # noqa: BLE001 — 圖片區壞掉不該讓人連草稿都看不到
        logger.exception("social post images failed: %s", episode_dir)
    if row.marked:
        ctx["published"] = {
            "text": row.targets[0].text,
            "url": episode_deliverables.read_mark_links(episode_dir).get(MARK_KEY, ""),
        }
    else:
        job = fbp.state(episode_dir)
        at = fbp.scheduled_at(job)
        ctx["publish"] = job
        ctx["scheduled"] = {
            "when": publish_time.stamp(at),
            "at": publish_time.to_input(at),
            "due": bool(at and at <= datetime.now(UTC)),
        }
        ctx["planned_at"] = _planned(episode)
        ctx["page_link"] = f"https://www.facebook.com/{os.environ.get('META_PAGE_ID', '').strip()}"
    return _templates.TemplateResponse(
        request, "social_post_review.html", ctx, status_code=status_code
    )


def _locked(episode_dir: Path) -> str:
    """正在發、或已經排定：字和圖都不能再改。回 :data:`_ERRORS` 的 key，沒鎖就空字串。"""
    status = (fbp.state(episode_dir) or {}).get("status")
    return {fbp.RUNNING: "publishing", fbp.SCHEDULED: "scheduled"}.get(str(status), "")


def _planned(episode: str) -> str:
    """排程頁上排給這篇的時間，帶進「發布時間」那一格；過了就不帶。"""
    at = get_plans(episode).get((episode, PLAN_KEY))
    return publish_time.to_input(at) if at and at > datetime.now(UTC) else ""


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
        saved_msg=_SAVED.get(saved, "已儲存。") if saved else "",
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
    if locked := _locked(episode_dir):
        return RedirectResponse(f"{back}?err={locked}", status_code=303)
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


@page_router.post("/{episode}/finalize")
async def social_post_finalize(
    episode: str,
    base_sha: str = Form(""),
    ep: str = Form(""),
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return _login(episode)
    episode_dir = _episode_dir(episode)
    if episode_dir is None:
        raise HTTPException(status_code=404, detail="episode not found")
    back = _page_url(episode)
    if locked := _locked(episode_dir):
        return RedirectResponse(f"{back}?err={locked}", status_code=303)
    number: Optional[int] = None
    draft = spr.read_draft(episode_dir)
    if draft is not None and spr.EP_PLACEHOLDER in draft.text:
        value = ep.strip()
        if not (value.isascii() and value.isdigit() and 1 <= len(value) <= 4 and int(value) > 0):
            return RedirectResponse(f"{back}?err=ep", status_code=303)
        number = int(value)
    try:
        spr.finalize(episode_dir, base_sha, ep=number)
    except spr.SaveError as error:
        code = "final_conflict" if error.code == "conflict" else error.code
        return RedirectResponse(f"{back}?err={code}", status_code=303)
    except OSError:
        logger.exception("social post finalize failed: %s", episode_dir)
        return RedirectResponse(f"{back}?err=write", status_code=303)
    return RedirectResponse(f"{back}?saved={_start_ig_cards(episode_dir)}", status_code=303)


def _ig_cards_back(back: str, episode: str) -> str:
    """做完回哪：只接受這一集的專案頁或這一頁，其他一律回這一頁。"""
    from urllib.parse import urlsplit

    parts = urlsplit(back)
    if (
        not parts.scheme
        and not parts.netloc
        and not parts.query
        and (parts.path.startswith("/bridge/projects/") or parts.path == _page_url(episode))
        and parts.path.count("/") == 3
    ):
        return back
    return _page_url(episode)


@page_router.post("/{episode}/ig-cards")
async def social_post_ig_cards(
    episode: str,
    back: str = Form(""),
    nakama_auth: str | None = Cookie(None),
):
    """工作台上的「開始做圖卡／再試一次」：貼文已經定稿、圖卡還沒做或上次沒做成時。"""
    if not check_auth(nakama_auth):
        return _login(episode)
    episode_dir = _episode_dir(episode)
    if episode_dir is None:
        raise HTTPException(status_code=404, detail="episode not found")
    _start_ig_cards(episode_dir)
    return RedirectResponse(_ig_cards_back(back, episode), status_code=303)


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
    if locked := _locked(episode_dir):
        return RedirectResponse(f"{back}?err={locked}", status_code=303)
    try:
        episode_deliverables.write_mark(episode_dir, MARK_KEY, bool(done), url=link)
    except OSError:
        logger.exception("social post mark failed: %s", episode_dir)
        return RedirectResponse(f"{back}?err=mark", status_code=303)
    if done:
        _start_ig_cards(episode_dir)  # 標記已發布也算定稿：圖卡照這一版開工（做過就不重做）
    return RedirectResponse(back, status_code=303)


# ── 發到粉專 ─────────────────────────────────────────────────────────────────

_PAGE_TTL = 600.0
_page_cache: dict[str, object] = {}


def _fetch_page() -> dict[str, str]:
    """問 Meta 這組設定指到哪個粉專（只讀）。token 失效、連不上在這裡就會知道。"""
    from agents.usopp.meta_graph import MetaGraphClient, MetaGraphConfig
    from scripts.publish_dispatch import UrllibMetaTransport

    config = MetaGraphConfig.from_env()
    client = MetaGraphClient(config, UrllibMetaTransport(config, timeout_seconds=10))
    page = client._request("GET", config.page_id, params={"fields": "id,name,link"})
    return {"name": str(page.get("name") or ""), "link": str(page.get("link") or "")}


def _page() -> dict[str, str]:
    now = time.monotonic()
    if not _page_cache or now - float(_page_cache["at"]) > _PAGE_TTL:  # type: ignore[arg-type]
        page = _fetch_page()
        _page_cache.update(at=now, page=page)
    return dict(_page_cache["page"])  # type: ignore[call-overload]


def _marked(episode_dir: Path) -> bool:
    return MARK_KEY in episode_deliverables.read_marks(episode_dir)


@page_router.get("/{episode}/publish/preview")
def social_post_publish_preview(episode: str, nakama_auth: str | None = Cookie(None)):
    """確認視窗：會發到哪個粉專、幾個字、哪幾張圖。``reason`` 有字就是現在不能發。"""
    episode_dir = _api_dir(episode, nakama_auth)
    payload: dict = {"reason": "", "page": None, "images": [], "lead": "", "chars": 0, "sha": ""}
    payload["dm"] = comment_dm.note(episode_dir, "")
    try:
        text, images = fbp.check_ready(episode_dir, marked=_marked(episode_dir))
    except fbp.NotReady as error:
        return JSONResponse({**payload, "reason": str(error)})
    draft = spr.draft_of(text)
    payload.update(
        sha=draft.sha,
        chars=draft.chars,
        lead=(spr.paragraphs(text) or [""])[0],
        dm=comment_dm.note(episode_dir, comment_keyword(text) or ""),
        images=[{"id": i.id, "label": i.label, "v": i.version} for i in images],
    )
    job = fbp.state(episode_dir) or {}
    if job.get("status") == fbp.DONE and job.get("url"):  # 發過、後來取消標記
        payload["before"] = job["url"]
    try:
        payload["page"] = _page()
    except Exception as error:  # noqa: BLE001 — 設定不齊、token 失效、斷線，都直接講
        logger.exception("facebook page lookup failed")
        payload["reason"] = f"連不上粉專：{str(error)[:200]}"
    if acceptance.blocks("fb_post"):
        payload["reason"] = ACCEPTANCE_REASON
    return JSONResponse(payload)


@page_router.get("/{episode}/publish/state")
def social_post_publish_state(episode: str, nakama_auth: str | None = Cookie(None)):
    job = fbp.state(_api_dir(episode, nakama_auth)) or {}
    return JSONResponse({"status": job.get("status") or "", "step": job.get("step") or ""})


@page_router.post("/{episode}/publish")
def social_post_publish(
    request: Request,
    episode: str,
    final_sha: str = Form(""),
    images: list[str] = Form([]),
    again: int = Form(0),
    op: str = Form("now"),
    at: str = Form(""),
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return _login(episode)
    episode_dir = _episode_dir(episode)
    if episode_dir is None:
        raise HTTPException(status_code=404, detail="episode not found")
    error = ""
    if acceptance.blocks("fb_post"):
        error = ACCEPTANCE_REASON
    else:
        try:
            moment = publish_time.parse_local(at) if op == "schedule" else None
            fbp.start(
                episode_dir,
                marked=_marked(episode_dir),
                final_sha=final_sha,
                images=images,
                again=bool(again),
                at=moment,
            )
            set_plan(episode, PLAN_KEY, None)  # 時間已經交給 FB 了，不留第二個
        except ValueError as not_ready:  # 含 fbp.NotReady：訊息就是給他看的
            error = str(not_ready)
        except OSError:
            logger.exception("fb post receipt write failed: %s", episode_dir)
            error = "沒有發出去——集數資料夾現在寫不了。"
    if error:
        return _render(request, episode, episode_dir, error_msg=error, status_code=409)
    return RedirectResponse(_page_url(episode), status_code=303)


@page_router.post("/{episode}/publish/time")
def social_post_publish_time(
    request: Request,
    episode: str,
    op: str = Form(""),
    at: str = Form(""),
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return _login(episode)
    episode_dir = _episode_dir(episode)
    if episode_dir is None:
        raise HTTPException(status_code=404, detail="episode not found")
    try:
        change_schedule(episode, episode_dir, op, at)
    except ValueError as error:
        return _render(request, episode, episode_dir, error_msg=str(error), status_code=409)
    return RedirectResponse(_page_url(episode), status_code=303)


def change_schedule(episode: str, episode_dir: Path, op: str, at: str) -> None:
    """改時間（``set``）、取消排定（``clear``）、再問一次 FB（``check``）。

    排程頁改這一列的時間也走這裡。做不到就丟 ValueError，訊息直接給他看。
    """
    if acceptance.blocks("fb_post"):
        raise ValueError(ACCEPTANCE_REASON)
    try:
        if op == "set":
            fbp.reschedule(episode_dir, publish_time.parse_local(at))
        elif op == "clear":
            before = fbp.cancel(episode_dir)
            if before and before > datetime.now(UTC):
                set_plan(episode, PLAN_KEY, before)  # 取消後時間還留在格子裡，不用重選
        elif op == "check":
            fbp.recheck(episode_dir)
        else:
            raise ValueError("不認得這個動作。")
    except ValueError:
        raise
    except Exception as error:  # noqa: BLE001 — token 失效、斷線、Meta 拒絕，都直接講
        logger.exception("fb schedule change failed: %s", episode_dir)
        raise ValueError(f"FB 沒有收到這次的修改：{str(error)[:200]}") from error


# ── 圖片區（JS 呼叫，回 JSON；沒登入回 401 而不是轉去登入頁） ────────────────────


def _api_dir(episode: str, nakama_auth: Optional[str]) -> Path:
    if not check_auth(nakama_auth):
        raise HTTPException(status_code=401, detail="unauthorized")
    episode_dir = _episode_dir(episode)
    if episode_dir is None:
        raise HTTPException(status_code=404, detail="episode not found")
    return episode_dir


def _gallery(episode_dir: Path, *, status_code: int = 200, **extra) -> JSONResponse:
    return JSONResponse({**spi.gallery(episode_dir).as_json(), **extra}, status_code=status_code)


@page_router.get("/{episode}/images")
def social_post_images(episode: str, nakama_auth: str | None = Cookie(None)):
    return _gallery(_api_dir(episode, nakama_auth))


@page_router.get("/{episode}/images/file")
def social_post_image_file(
    episode: str,
    id: str,
    thumb: int = 0,
    download: int = 0,
    nakama_auth: str | None = Cookie(None),
):
    image = spi.gallery(_api_dir(episode, nakama_auth)).find(id)
    if image is None:
        raise HTTPException(status_code=404, detail="image not found")
    if thumb:
        return FileResponse(spi.thumbnail(image), media_type="image/jpeg")
    return FileResponse(
        image.path,
        filename=spi.download_name(image) if download else None,
        headers={"Cache-Control": "no-cache"},
    )


@page_router.get("/{episode}/images/download")
def social_post_images_download(episode: str, nakama_auth: str | None = Cookie(None)):
    episode_dir = _api_dir(episode, nakama_auth)
    try:
        payload = spi.zip_selected(episode_dir)
    except spi.ImageError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    name = quote(f"{episode_dir.name}-fb-images.zip", safe="")
    return Response(
        payload,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{name}"},
    )


@page_router.post("/{episode}/images/upload")
async def social_post_images_upload(
    episode: str,
    files: list[UploadFile] = File(...),
    shot_at: Optional[float] = Form(None),
    nakama_auth: str | None = Cookie(None),
):
    """收圖：合照（一次可以多張）或一張訪談截圖（``shot_at`` 是成片的第幾秒）。"""
    episode_dir = _api_dir(episode, nakama_auth)
    added: list[str] = []
    errors: list[str] = []
    for upload in files:
        name = upload.filename or "image"
        data = await upload.read(spi.MAX_BYTES + 1)
        try:
            added.append(spi.add_image(episode_dir, name, data, shot_at=shot_at).id)
        except spi.ImageError as error:
            errors.append(str(error))
        except OSError:
            logger.exception("social post image upload failed: %s / %s", episode_dir, name)
            errors.append(f"「{name}」沒有存成功——集數資料夾現在寫不了。")
    return _gallery(episode_dir, status_code=200 if added else 400, added=added, errors=errors)


async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError as error:
        raise HTTPException(status_code=400, detail="invalid json") from error
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="invalid json")
    return body


def _change(episode_dir: Path, action) -> JSONResponse:
    """改清單的動作共用的收尾：做不了就把原因跟現在的清單一起回去，頁面照它重畫。"""
    if locked := _locked(episode_dir):
        return _gallery(episode_dir, status_code=409, errors=[_ERRORS[locked]])
    try:
        action()
    except spi.ImageError as error:
        return _gallery(episode_dir, status_code=409, errors=[str(error)])
    except OSError:
        logger.exception("social post images write failed: %s", episode_dir)
        return _gallery(episode_dir, status_code=500, errors=["沒有存成功——集數資料夾現在寫不了。"])
    return _gallery(episode_dir)


@page_router.post("/{episode}/images/select")
async def social_post_images_select(
    request: Request, episode: str, nakama_auth: str | None = Cookie(None)
):
    episode_dir = _api_dir(episode, nakama_auth)
    selected = (await _json_body(request)).get("selected")
    if not isinstance(selected, list) or not all(isinstance(i, str) for i in selected):
        raise HTTPException(status_code=400, detail="selected must be a list of ids")
    return _change(episode_dir, lambda: spi.save_selection(episode_dir, selected))


@page_router.post("/{episode}/images/remove")
async def social_post_images_remove(
    request: Request, episode: str, nakama_auth: str | None = Cookie(None)
):
    episode_dir = _api_dir(episode, nakama_auth)
    image_id = (await _json_body(request)).get("id")
    if not isinstance(image_id, str):
        raise HTTPException(status_code=400, detail="id required")
    return _change(episode_dir, lambda: spi.remove_image(episode_dir, image_id))


@page_router.get("/{episode}/video")
def social_post_video(episode: str, src: str = "clean", nakama_auth: str | None = Cookie(None)):
    """截圖視窗播的成片。``clean`` 沒有字幕（Editorial Master），``subs`` 是 final/ 的成片。"""
    path = spi.video_sources(_api_dir(episode, nakama_auth)).get(src)
    if path is None:
        raise HTTPException(status_code=404, detail="video not found")
    return FileResponse(path, media_type="video/mp4")
