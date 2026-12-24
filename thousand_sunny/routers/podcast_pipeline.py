"""Podcast pipeline 全流程圖＋開發進度頁（`/bridge/podcast-pipeline`，Ops 下拉）。

內容在 ``docs/pages/podcast_pipeline.yaml``、頁面在 ``docs/pages/podcast_pipeline.html``
（手工維護、走 docs 快速通道，見 ``thousand_sunny/doc_pages.py``）；讀檔、檢查與排版在
``thousand_sunny/podcast_pipeline_map.py``。這裡只管登入、錯誤頁與 CSS 版本號。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi import APIRouter, Cookie, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from thousand_sunny import doc_pages
from thousand_sunny import podcast_pipeline_map as pmap
from thousand_sunny.auth import check_auth

page_router = APIRouter(prefix="/bridge", tags=["podcast-pipeline"])

_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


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
    try:
        doc = pmap.load()
    except pmap.PipelineDocError as exc:
        return doc_pages.error_response(pmap.DATA_PATH.name, str(exc))
    return doc_pages.render(
        request,
        "podcast_pipeline.html",
        {
            "asset_version": _ASSET_VERSION,
            "as_of": doc.as_of,
            "progress": doc.progress,
            "diagram_svg": doc.svg,
        },
    )
