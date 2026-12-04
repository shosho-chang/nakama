"""Podcast pipeline 全流程圖＋開發進度頁（`/bridge/podcast-pipeline`，Ops 下拉）。

內容在 ``thousand_sunny/podcast_pipeline_map.py``（手工維護、進 git，跟
`/progress`、`/bridge/inventory` 同一個精神），這裡只管登入、模板與 CSS 版本號。
Render pattern（auth + Jinja + asset-versioned CSS）照 ``inventory.py``。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi import APIRouter, Cookie, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from thousand_sunny import podcast_pipeline_map as pmap
from thousand_sunny.auth import check_auth

page_router = APIRouter(prefix="/bridge", tags=["podcast-pipeline"])

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates" / "bridge"
_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
_templates = Jinja2Templates(directory=str(_TEMPLATE_DIR))


def _asset_version() -> str:
    """8-char hash over the CSS/JS this page links, to bust Cloudflare's
    /static/* edge cache on any edit (matches inventory.py / progress.py)."""
    h = hashlib.sha1()
    for rel in (
        "shosho/tokens.css",
        "shosho/bridge.css",
        "shosho/theme.js",
        "progress/progress.css",
        "shosho/bridge-podcast-pipeline.css",
    ):
        path = _STATIC_DIR / rel
        if path.exists():
            h.update(path.read_bytes())
    return h.hexdigest()[:8]


_ASSET_VERSION = _asset_version()


@page_router.get("/podcast-pipeline", response_class=HTMLResponse)
def podcast_pipeline_page(request: Request, nakama_auth: str | None = Cookie(None)):
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/podcast-pipeline", status_code=302)
    return _templates.TemplateResponse(
        request,
        "podcast_pipeline.html",
        {
            "asset_version": _ASSET_VERSION,
            "as_of": pmap.AS_OF,
            "progress": pmap.PROGRESS,
            "diagram_svg": pmap.render_svg(),
        },
    )
