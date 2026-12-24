"""Public crew / system-architecture overview page (`/crew`).

A single-page tour of the whole Nakama + LifeOS setup for an outside reader:
the 8-crew roster (with honest shipped / in-dev / planned status), the
seven-layer content pipeline, the daily cron rhythm, the operating
principles, and the runtime permission policy. Modelled structurally on
cebillhsu.xyz/ai-employee-setup but rendered in the `--sho-*` design system.

Public route (no auth) AND indexable on purpose: it's a marketing-grade
showcase meant to be linked from shosho.tw and shared. Contrast with
`/architecture`, which is the internal noindex URL-planning doc.

The page itself lives in ``docs/pages/crew.html`` (content-only edits take the
CI fast lane — see ``thousand_sunny/doc_pages.py``); its CSS and logo stay in
``static/``. ``__ASSET_VERSION__`` is a hash over the page plus those assets to
bypass Cloudflare's 4h CDN cache (any CSS edit → new hash → new URL). The render
is cached by file modification time, so an edit shows up without a restart.
"""

import hashlib
import threading
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from thousand_sunny import doc_pages

router = APIRouter()

_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
_PAGE_PATH = doc_pages.DOC_PAGES_DIR / "crew.html"

_VERSIONED_ASSETS = (
    _PAGE_PATH,
    _STATIC_DIR / "crew" / "crew.css",
    _STATIC_DIR / "shosho" / "tokens.css",
    _STATIC_DIR / "shosho" / "brand" / "logo_1.png",
)

_lock = threading.Lock()
_cache: dict[str, object] = {}


def _rendered_html() -> str:
    sig = doc_pages.signature(_VERSIONED_ASSETS)
    with _lock:
        if _cache.get("sig") == sig:
            return _cache["html"]  # type: ignore[return-value]
    h = hashlib.sha1()
    for f in _VERSIONED_ASSETS:
        h.update(f.read_bytes())
    version = h.hexdigest()[:8]
    page = doc_pages.read_text(_PAGE_PATH).replace("__ASSET_VERSION__", version)
    with _lock:
        _cache.update(sig=sig, html=page)
    return page


@router.api_route("/crew", methods=["GET", "HEAD"], include_in_schema=False)
async def crew_page() -> HTMLResponse:
    return HTMLResponse(_rendered_html(), media_type="text/html; charset=utf-8")
