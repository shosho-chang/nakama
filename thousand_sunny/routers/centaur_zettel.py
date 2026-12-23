"""Public methodology page for the Centaur Zettelkasten (`/centaur_zettel`).

Serves 修修's standalone methodology doc — "AI 增強的卡片盒 / The Compounding
Vault" — at a clean, shareable root URL.

Public route (no auth) AND indexable on purpose: it's meant to be iterated on
and shared, same posture as ``/crew``. Unlike ``crew.py`` there is no
``__ASSET_VERSION__`` cache-bust substitution: the document is fully
self-contained (inline ``<style>``, fonts from Google Fonts CDN, zero
``/static/*`` asset links), so there are no first-party asset URLs to version.

Iterate workflow: edit ``docs/pages/centaur_zettel.html`` → merge (CI fast lane)
→ ``git pull``. The page is re-read when its modification time changes, so no
restart is needed (``thousand_sunny/doc_pages.py``).
"""

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from thousand_sunny import doc_pages

router = APIRouter()

_PAGE_PATH = doc_pages.DOC_PAGES_DIR / "centaur_zettel.html"


def _rendered_html() -> str:
    return doc_pages.read_text(_PAGE_PATH)


@router.api_route("/centaur_zettel", methods=["GET", "HEAD"], include_in_schema=False)
async def centaur_page() -> HTMLResponse:
    return HTMLResponse(_rendered_html(), media_type="text/html; charset=utf-8")
