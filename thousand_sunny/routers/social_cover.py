"""Bridge — Podcast 集數的社群貼文封面調整頁（修修 2026-12-06）。

1080×1080 的貼文封面：拖曳搬位置、滾輪調大小、右欄改內容，存配方後出圖。
做法比照 YouTube 封面頁（``routers/youtube_packaging.py``）：配方是唯一真相，
預覽與出圖吃同一份 ``static/shosho/social-cover.{css,js}``。

- ``GET  /bridge/social-cover/{episode}``            — 調整頁
- ``GET  /bridge/social-cover/{episode}/asset?p=``   — 本集去背原檔（給預覽）
- ``GET  /bridge/social-cover/{episode}/thumb?p=``   — 去背小圖（給挑選格）
- ``GET  /bridge/social-cover/{episode}/cover.png``  — 出圖成品（``?small=1`` 是 320px）
- ``GET  /bridge/social-cover/{episode}/status``     — 出圖狀態（頁面輪詢）
- ``POST /bridge/social-cover/{episode}/cover``      — 存配方並出圖

跟 YouTube 封面不同的地方：配方與成品都放在集數資料夾 ``<episode>/social-cover/``，
不進 vault。集數資料夾只在桌機（``PODCAST_EPISODES_ROOT``），所以開得出這頁的那台 Bridge
就是出圖的機器——存配方後直接在背景執行緒出圖，不經 render_watcher。
入口在 FB 宣傳貼文審核頁（``/bridge/social-post/<集數>``）。
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import threading
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Cookie, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from starlette.requests import Request

from shared.log import get_logger
from shared.schemas.social_cover import SocialCoverRecipeV1
from thousand_sunny import episode_deliverables, social_cover
from thousand_sunny.auth import check_auth

logger = get_logger("nakama.web.social_cover")

page_router = APIRouter(prefix="/bridge/social-cover", tags=["bridge-social-cover"])
_templates = Jinja2Templates(
    directory=str(Path(__file__).resolve().parent.parent / "templates" / "bridge")
)
_THUMB_CACHE = Path(tempfile.gettempdir()) / "nakama-social-cover-thumbs"


def _asset_version() -> str:
    static = Path(__file__).resolve().parent.parent / "static" / "shosho"
    h = hashlib.sha1()
    for name in (
        "social-cover.js",
        "social-cover.css",
        "bridge-social-cover.js",
        "bridge-social-cover.css",
        "bridge-youtube-packaging.css",
    ):
        p = static / name
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()[:10]


def _episode_dir(episode: str) -> Path:
    path = episode_deliverables.resolve_episode_dir(episode_deliverables.episodes_root(), episode)
    if path is None:
        raise HTTPException(status_code=404, detail="找不到集數資料夾")
    return path


def _page_url(episode: str) -> str:
    return f"/bridge/social-cover/{quote(episode, safe='')}"


def _require(nakama_auth: Optional[str]) -> None:
    if not check_auth(nakama_auth):
        raise HTTPException(status_code=401, detail="unauthorized")


# ── 出圖（背景執行緒；同一集同時只跑一個） ──────────────────────────────────

_rendering: set[str] = set()
_render_lock = threading.Lock()


def _render_loop(episode_dir: Path) -> None:
    from scripts.render_social_cover import render_cover

    try:
        for _ in range(3):  # 出圖途中又存了一次配方 → 再出一次；最多三輪，不無限轉
            doc = social_cover.load_file(episode_dir)
            if doc is None or not doc.needs_render():
                break
            try:
                render_cover(episode_dir)
            except Exception:  # noqa: BLE001 — 原因已回填 render_error，頁面會顯示
                logger.exception("social cover render failed: %s", episode_dir)
                break
    finally:
        with _render_lock:
            _rendering.discard(str(episode_dir))


def start_render(episode_dir: Path) -> None:
    """存配方後呼叫。已經有一個在跑就不再開：跑完那一輪會自己看到新的 requested_at。"""
    key = str(episode_dir)
    with _render_lock:
        if key in _rendering:
            return
        _rendering.add(key)
    threading.Thread(
        target=_render_loop, args=(episode_dir,), name="social-cover-render", daemon=True
    ).start()


# ── 頁面 ─────────────────────────────────────────────────────────────────────


@page_router.get("/{episode}", response_class=HTMLResponse)
def social_cover_page(request: Request, episode: str, nakama_auth: str | None = Cookie(None)):
    if not check_auth(nakama_auth):
        return RedirectResponse(f"/login?next={_page_url(episode)}", status_code=302)
    episode_dir = episode_deliverables.resolve_episode_dir(
        episode_deliverables.episodes_root(), episode
    )
    ctx = {
        "episode": episode,
        "asset_version": _asset_version(),
        "back_href": f"/bridge/social-post/{quote(episode, safe='')}",
        "error_msg": "",
        "boot_json": "null",
    }
    if episode_dir is None:
        root = episode_deliverables.episodes_root()
        ctx["error_msg"] = (
            episode_deliverables.NO_ROOT_ERROR
            if root is None or not root.is_dir()
            else episode_deliverables.missing_episode_error(episode)
        )
        return _templates.TemplateResponse(request, "social_cover.html", ctx, status_code=404)
    try:
        saved = social_cover.load_file(episode_dir)
    except (ValidationError, json.JSONDecodeError) as exc:
        ctx["error_msg"] = (
            f"配方檔讀不懂（social-cover/cover.v1.json），沒有載入：{type(exc).__name__}"
        )
        return _templates.TemplateResponse(request, "social_cover.html", ctx, status_code=500)
    recipe = saved.recipe if saved else social_cover.default_recipe(episode_dir)
    boot = {
        "episode": episode,
        "base": _page_url(episode),
        "recipe": recipe.model_dump(mode="json"),
        "saved": saved is not None,
        "status": social_cover.status(episode_dir),
        "cutouts": social_cover.cutouts(episode_dir),
        "chapters": social_cover.chapter_candidates(episode_dir),
    }
    # </script> 不能原樣出現在 inline JSON 裡
    ctx["boot_json"] = json.dumps(boot, ensure_ascii=False).replace("</", "<\\/")
    return _templates.TemplateResponse(request, "social_cover.html", ctx)


@page_router.get("/{episode}/asset")
def social_cover_asset(episode: str, p: str, nakama_auth: str | None = Cookie(None)):
    _require(nakama_auth)
    path = social_cover.cutout_path(_episode_dir(episode), p)
    if path is None:
        raise HTTPException(status_code=404, detail="asset not found")
    return FileResponse(path, media_type="image/png")


@page_router.get("/{episode}/thumb")
def social_cover_thumb(episode: str, p: str, nakama_auth: str | None = Cookie(None)):
    """挑選格用小圖。快取在暫存資料夾，key 含 mtime。"""
    _require(nakama_auth)
    src = social_cover.cutout_path(_episode_dir(episode), p)
    if src is None:
        raise HTTPException(status_code=404, detail="asset not found")
    _THUMB_CACHE.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(f"{src}|{src.stat().st_mtime}".encode()).hexdigest() + ".png"
    out = _THUMB_CACHE / key
    if not out.is_file():
        from PIL import Image

        im = Image.open(src)
        im.thumbnail((320, 320))
        im.save(out)
    return FileResponse(out, media_type="image/png")


@page_router.get("/{episode}/cover.png")
def social_cover_png(episode: str, small: int = 0, nakama_auth: str | None = Cookie(None)):
    _require(nakama_auth)
    path = social_cover.rendered_png(_episode_dir(episode), small=bool(small))
    if path is None:
        raise HTTPException(status_code=404, detail="還沒出過圖")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


@page_router.get("/{episode}/status")
def social_cover_status(episode: str, nakama_auth: str | None = Cookie(None)):
    _require(nakama_auth)
    return JSONResponse(social_cover.status(_episode_dir(episode)))


@page_router.post("/{episode}/cover")
async def social_cover_save(request: Request, episode: str, nakama_auth: str | None = Cookie(None)):
    """存配方 → 背景出圖。回傳目前的出圖狀態，頁面接著輪詢 ``/status``。"""
    _require(nakama_auth)
    episode_dir = _episode_dir(episode)
    try:
        body = await request.json()
        recipe = SocialCoverRecipeV1.model_validate((body or {}).get("recipe") or {})
    except ValidationError as exc:
        return JSONResponse({"error": f"配方格式不對：{exc.errors()[0]['msg']}"}, status_code=422)
    except (json.JSONDecodeError, AttributeError):
        return JSONResponse({"error": "送來的不是配方"}, status_code=422)
    if recipe.person.src and social_cover.cutout_path(episode_dir, recipe.person.src) is None:
        return JSONResponse({"error": f"本集沒有這張去背：{recipe.person.src}"}, status_code=422)
    try:
        social_cover.save_recipe(episode_dir, recipe)
    except OSError:
        logger.exception("social cover save failed: %s", episode_dir)
        return JSONResponse({"error": "配方沒有存進去——集數資料夾現在寫不了"}, status_code=500)
    logger.info("social cover saved: %s", episode)
    start_render(episode_dir)
    return JSONResponse(social_cover.status(episode_dir))
