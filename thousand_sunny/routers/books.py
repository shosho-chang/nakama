"""Books routes — bilingual EPUB library + foliate-js reader.

Slice 1D tracer bullet (issue #379): upload bilingual EPUB → list on
``/robin/books`` → read on ``/robin/books/{id}`` via foliate-js.
Read-only; annotation / progress / ingest land in later slices.

Per /architecture v2 R5 (issue #619), the canonical URLs live under
``/robin/books/*`` and ``/robin/api/books/*``. Legacy ``/books/*`` and
``/api/books/*`` paths are preserved as redirects via ``legacy_router``:
GETs return 301 and POST/PUT/DELETEs return 308 (method+body preserving)
so in-flight bookmarks + cached form actions don't break.
"""

from __future__ import annotations

import hashlib
import io
import threading
import zipfile
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Cookie,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from fastapi.templating import Jinja2Templates

from shared.annotation_ops import AnnotationOpsRequest, apply_ops
from shared.annotation_store import (
    AnnotationSetV2,
    AnnotationSetV3,
    get_annotation_store,
    list_annotation_conflicts,
    upgrade_to_v3,
)
from shared.book_storage import (
    BookStorageError,
    delete_book_files,
    get_book,
    insert_book,
    list_books,
    read_book_blob,
    read_cover_blob,
    set_has_original,
    store_book_files,
    store_original_file,
)
from shared.book_storage import (
    delete_book as delete_book_row,
)
from shared.config import get_vault_path
from shared.epub_metadata import MalformedEPUBError, extract_metadata
from shared.epub_sanitizer import EPUBStructureError, sanitize_epub
from shared.epub_text import EPUBTextError, extract_text
from shared.log import get_logger
from shared.schemas.books import Book, BookProgress
from shared.source_mode import Mode, detect_book_mode
from shared.state import _get_conn
from shared.utils import slugify
from thousand_sunny.auth import check_auth, require_auth_or_key, set_auth_cookie

# Allowed values for the upload form ``mode`` parameter. ``"auto"`` triggers
# server-side detection from EPUB metadata.lang + body sample.
_VALID_MODE_FORM_VALUES = {"auto", "monolingual-zh", "bilingual-en-zh"}

_COVER_EXT_MEDIA_TYPES = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "gif": "image/gif",
    "webp": "image/webp",
    "svg": "image/svg+xml",
}


_BODY_SAMPLE_CHARS = 1500
"""How many characters of EPUB body to feed langdetect when metadata.lang is
absent. ~1.5K is plenty for confident classification and stays small enough
that the upload route remains snappy."""


def _extract_body_sample(epub_bytes: bytes) -> str | None:
    """Pull a short text sample from the first XHTML chapter for lang
    detection fallback. Returns ``None`` on any parse failure — caller
    treats absence of a body sample as "rely on default mode".
    """
    try:
        with zipfile.ZipFile(io.BytesIO(epub_bytes)) as zf:
            xhtml_names = [n for n in zf.namelist() if n.lower().endswith((".xhtml", ".html"))]
            if not xhtml_names:
                return None
            # Sort to pick the first content document deterministically;
            # nav.xhtml may be present but it's TOC noise — skip it.
            xhtml_names.sort()
            for name in xhtml_names:
                if "nav" in name.lower():
                    continue
                raw = zf.read(name).decode("utf-8", errors="replace")
                # Strip tags crudely — we only need a representative chunk
                # for langdetect; perfect HTML stripping isn't required.
                import re as _re

                stripped = _re.sub(r"<[^>]+>", " ", raw)
                stripped = _re.sub(r"\s+", " ", stripped).strip()
                if len(stripped) >= 100:
                    return stripped[:_BODY_SAMPLE_CHARS]
            return None
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError):
        return None


def _extract_cover_bytes(epub_bytes: bytes, cover_path: str | None) -> tuple[bytes, str] | None:
    """Return ``(bytes, ext)`` for the cover entry inside an EPUB zip, or None."""
    if not cover_path:
        return None
    ext = PurePosixPath(cover_path).suffix.lower()
    if ext not in {f".{k}" for k in _COVER_EXT_MEDIA_TYPES}:
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(epub_bytes)) as zf:
            return zf.read(cover_path), ext
    except (KeyError, zipfile.BadZipFile):
        return None


logger = get_logger("nakama.web.books")
router = APIRouter(prefix="/robin")
legacy_router = APIRouter()


# ── Legacy redirects (R5) ────────────────────────────────────────────────────
# GETs → 301, POST/PUT/DELETE → 308 (method+body preserving). One handler
# per legacy path. Kept until Phase 2 alias drop.


@legacy_router.get("/books")
async def _legacy_books_library_redirect():
    return RedirectResponse("/robin/books", status_code=301)


@legacy_router.get("/books/upload")
async def _legacy_books_upload_form_redirect():
    return RedirectResponse("/robin/books/upload", status_code=301)


@legacy_router.post("/books/upload")
async def _legacy_books_upload_post_redirect():
    return RedirectResponse("/robin/books/upload", status_code=308)


@legacy_router.get("/books/{book_id}")
async def _legacy_book_reader_redirect(book_id: str):
    return RedirectResponse(f"/robin/books/{book_id}", status_code=301)


@legacy_router.get("/api/books/{book_id}")
async def _legacy_book_metadata_redirect(book_id: str):
    return RedirectResponse(f"/robin/api/books/{book_id}", status_code=301)


@legacy_router.get("/api/books/{book_id}/cover")
async def _legacy_book_cover_redirect(book_id: str):
    return RedirectResponse(f"/robin/api/books/{book_id}/cover", status_code=301)


@legacy_router.delete("/api/books/{book_id}")
async def _legacy_delete_book_redirect(book_id: str):
    return RedirectResponse(f"/robin/api/books/{book_id}", status_code=308)


@legacy_router.get("/api/books/{book_id}/file")
async def _legacy_book_file_redirect(book_id: str, request: Request):
    target = f"/robin/api/books/{book_id}/file"
    qs = request.url.query
    if qs:
        target = f"{target}?{qs}"
    return RedirectResponse(target, status_code=301)


@legacy_router.get("/api/books/{book_id}/annotations")
async def _legacy_get_annotations_redirect(book_id: str):
    return RedirectResponse(f"/robin/api/books/{book_id}/annotations", status_code=301)


@legacy_router.post("/api/books/{book_id}/annotations")
async def _legacy_post_annotations_redirect(book_id: str):
    return RedirectResponse(f"/robin/api/books/{book_id}/annotations", status_code=308)


@legacy_router.get("/api/books/{book_id}/progress")
async def _legacy_get_progress_redirect(book_id: str):
    return RedirectResponse(f"/robin/api/books/{book_id}/progress", status_code=301)


@legacy_router.put("/api/books/{book_id}/progress")
async def _legacy_put_progress_redirect(book_id: str):
    return RedirectResponse(f"/robin/api/books/{book_id}/progress", status_code=308)


# Serialize writes to the shared SQLite connection. Python's sqlite3 wrapper
# isn't fully thread-safe at the connection-state level (commit/rollback
# interleave under concurrent threads); see memory/claude/reference_sqlite_python_pitfalls.md.
_progress_write_lock = threading.Lock()
_TEMPLATE_ROOT = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(
    directory=[str(_TEMPLATE_ROOT / "robin"), str(_TEMPLATE_ROOT / "bridge")]
)


# Every static asset the three templates this router renders link with
# ``?v={{ asset_version }}`` (book_reader.html / books_library.html /
# book_upload.html), relative to ``thousand_sunny/static``.
# tests/test_reader_typography.py derives the expected set from the templates
# themselves, so a newly linked asset that is missing here fails CI.
_VERSIONED_ASSETS = (
    "shosho/tokens.css",
    "shosho/bridge.css",
    "shosho/bridge-pages.css",
    "shosho/books.css",
    "shosho/book_reader.css",
    "shosho/theme.js",
    "shosho/ingest-confirm.css",
    "shosho/ingest-confirm.js",
    "book_reader.js",
    "books_library.js",
    "book_upload.js",
    "robin_offline.js",
    "robin_annotation_queue.js",
    # Linked from the web app manifest below, not from a template.
    "shosho/brand/robin-app-192.png",
    "shosho/brand/robin-app-512.png",
    "shosho/brand/robin-app-maskable-512.png",
)


def _shosho_asset_version() -> str:
    """Return an 8-char hash of every static asset this surface links.

    Cloudflare caches ``/static/*`` at the edge for 4h keyed by the full URL, so
    the ``?v=`` stamp is the only thing that makes a deploy visible. It must
    cover **every** file the templates link, not only the CSS:

    2026-12-19 — #1517 changed only ``static/book_reader.js``. The reader page is
    rendered here, but this hash covered CSS only, so the stamp did not move and
    the reader kept loading the previous script after the deploy (修修's e-reader
    still showed the old column width). The 2026-08-29 fix for the same class of
    bug had added ``book_reader.js`` to ``routers/robin.py``'s hash — which does
    not stamp this page — and the test guarded that function too.
    """
    static_root = Path(__file__).resolve().parent.parent / "static"
    h = hashlib.sha1()
    for rel in _VERSIONED_ASSETS:
        path = static_root / rel
        if path.exists():
            h.update(path.read_bytes())
    return h.hexdigest()[:8]


_SHOSHO_ASSET_VERSION = _shosho_asset_version()


# ---------------------------------------------------------------------------
# Web app manifest — 把 Robin 裝成閱讀器桌面上的獨立應用（修修 2026-12-19，階段零）
# ---------------------------------------------------------------------------
#
# 目標：在電子閱讀器（文石 Air 6C、Chrome）桌面點一下圖示就進書架，畫面上沒有瀏覽器
# 的分頁列與網址列。這一階段只加描述檔與圖示 —— 沒有 service worker、沒有離線。
#
# - display 選 standalone 而不是 fullscreen：standalone 拿掉網址列但保留系統狀態列
#   （時間、電量），閱讀器上看得到電量比多幾十像素重要。
# - scope 限在 /robin/：書架、閱讀頁、文獻筆記都在裡面；/login 與 Bridge 在外面，
#   進到那些頁面時瀏覽器會暫時顯示自己的網址列。
# - 顏色是 tokens.css 的 --sho-bg（淺色）換算成 sRGB —— 描述檔吃不到 CSS 變數。
# - 圖示是 static/favicon.svg 那條閃電放在 --sho-bg（深色）底上；maskable 版把閃電
#   縮進中央 80% 的安全區，給 Android 的圓形／圓角方形遮罩裁。
#
# 這條路由刻意不檢查登入：內容只有名稱與圖示路徑，而且瀏覽器抓描述檔時預設不帶
# cookie（模板上的 <link> 已加 crossorigin="use-credentials" 讓它帶著過 Cloudflare
# Access）。app 這一層再擋一次只會多一個安裝失敗的原因。
_WEB_MANIFEST_BG = "#fcfbf9"  # --sho-bg light: oklch(0.988 0.003 80)
# 階段一（2026-12-19）：圖示點開先到這裡，由伺服器轉去上次讀的那本書。
_CONTINUE_URL = "/robin/continue"


def _web_manifest() -> dict:
    icon_base = "/static/shosho/brand"
    v = _SHOSHO_ASSET_VERSION
    return {
        "id": "/robin/",
        "name": "Robin Reader",
        "short_name": "Robin",
        "lang": "zh-Hant-TW",
        "start_url": _CONTINUE_URL,
        "scope": "/robin/",
        "display": "standalone",
        "background_color": _WEB_MANIFEST_BG,
        "theme_color": _WEB_MANIFEST_BG,
        "icons": [
            {
                "src": f"{icon_base}/robin-app-192.png?v={v}",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": f"{icon_base}/robin-app-512.png?v={v}",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": f"{icon_base}/robin-app-maskable-512.png?v={v}",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ],
    }


@router.get("/manifest.webmanifest", include_in_schema=False)
async def web_manifest():
    return JSONResponse(_web_manifest(), media_type="application/manifest+json")


@router.get("/continue", include_in_schema=False)
async def continue_reading(nakama_auth: str | None = Cookie(None)):
    """從桌面圖示打開時的入口：轉到最近讀過的那本書，沒有任何閱讀進度就去書架。

    「最近」看 book_progress.updated_at —— 那是閱讀器每次存進度時由前端寫入的 UTC
    ISO 時間（``…Z``），字串排序即時間排序。JOIN books 是為了略過書已刪除卻還留著
    的進度列（刪書時 FK CASCADE 會清，這裡只是不依賴它）。
    """
    if not check_auth(nakama_auth):
        return RedirectResponse(f"/login?next={_CONTINUE_URL}", status_code=302)
    row = (
        _get_conn()
        .execute(
            """SELECT p.book_id FROM book_progress AS p
               JOIN books AS b ON b.book_id = p.book_id
               ORDER BY p.updated_at DESC LIMIT 1"""
        )
        .fetchone()
    )
    if row is None:
        return RedirectResponse("/robin/books", status_code=302)
    return RedirectResponse(f"/robin/books/{quote(row[0], safe='')}", status_code=302)


# ---------------------------------------------------------------------------
# 離線閱讀（修修 2026-12-20，階段二）
# ---------------------------------------------------------------------------
#
# 目標：開飛航模式，從桌面圖示打開一本在這台裝置上讀過的書，可以正常閱讀。
#
# 三塊：
# - /robin/sw.js —— service worker（原始檔在 static/robin_sw.js）。它只能管自己所在
#   路徑以下的頁面，所以從 /robin/ 送出來，不是 /static/。連線時一律先問伺服器，
#   拿不到才用裝置上的副本，所以連線時的行為與沒有它時相同。
# - static/robin_offline.js —— 頁面端：註冊 service worker；書打開後，照下面的離線
#   清單把還沒存的檔案補齊，然後記下「這本書已存在這台裝置」。
# - 離線清單（這裡）—— 一本書離線時需要的每一個網址。放在伺服器端是因為只有這裡
#   知道模板連了哪些檔案、目前的版本戳記是多少；完整性由
#   tests/thousand_sunny/test_robin_offline.py 用實際渲染的頁面比對。
#
# 這一階段不做離線劃線與筆記（階段三，會動到標註的寫入方式，先寫 ADR）。
_SERVICE_WORKER = Path(__file__).resolve().parent.parent / "static" / "robin_sw.js"
_FOLIATE_DIR = Path(__file__).resolve().parents[2] / "vendor" / "foliate-js"
# foliate 最上層的 .js 幾乎都是用到才載入的閱讀模組；這三個是它自己的建置設定與
# 示範頁，閱讀器不會載。PDF 引擎在 vendor/pdfjs/（13 MB），Robin 只收 EPUB，不列。
_FOLIATE_NOT_FOR_READING = frozenset({"eslint.config.js", "rollup.config.js", "reader.js"})
# 書架頁經由共用的導覽列（templates/_chassis_nav.html）連到、沒有版本戳記的檔案。
_OFFLINE_UNVERSIONED = ("chassis_nav.js",)


def _offline_shell_urls() -> list[str]:
    """書架與閱讀頁共用、與哪一本書無關的檔案。"""
    static_root = Path(__file__).resolve().parent.parent / "static"
    v = _SHOSHO_ASSET_VERSION
    urls = [f"/static/{rel}?v={v}" for rel in _VERSIONED_ASSETS if rel.endswith((".css", ".js"))]
    urls += [f"/static/{rel}" for rel in _OFFLINE_UNVERSIONED]
    # 字型只收 woff2：tokens.css 每個字重都先列 woff2，瀏覽器不會去抓後面的 woff。
    fonts = sorted((static_root / "shosho" / "fonts").glob("*.woff2"))
    urls += [f"/static/shosho/fonts/{p.name}" for p in fonts]
    if _FOLIATE_DIR.is_dir():
        urls += [
            f"/vendor/foliate-js/{p.name}"
            for p in sorted(_FOLIATE_DIR.glob("*.js"))
            if p.name not in _FOLIATE_NOT_FOR_READING
        ]
        urls += [
            f"/vendor/foliate-js/vendor/{p.name}"
            for p in sorted((_FOLIATE_DIR / "vendor").glob("*.js"))
        ]
    return urls


_OFFLINE_SHELL_URLS = _offline_shell_urls()


@router.get("/sw.js", include_in_schema=False)
async def robin_service_worker():
    """不檢查登入：內容只有程式。登入過期時瀏覽器仍會在背景檢查更新，被導去登入頁
    的回應不能當 service worker。no-cache 讓瀏覽器每次都向伺服器確認是不是新版。"""
    return FileResponse(
        _SERVICE_WORKER,
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/api/books/{book_id}/offline-manifest")
async def book_offline_manifest(book_id: str, _auth=Depends(require_auth_or_key)):
    book = get_book(book_id)
    if book is None:
        raise HTTPException(404, detail=f"book not found: {book_id}")
    b = quote(book_id, safe="")
    return {
        "book_id": book_id,
        "title": book.title,
        # 裝置上的副本是不是還新：程式換版看 asset_version，書重新上傳看
        # book_version_hash。
        "asset_version": _SHOSHO_ASSET_VERSION,
        "book_version_hash": book.book_version_hash,
        "urls": [
            f"/robin/books/{b}",
            "/robin/books",
            f"/robin/api/books/{b}",
            f"/robin/api/books/{b}/annotations",
            f"/robin/api/books/{b}/progress",
            f"/robin/api/books/{b}/file?lang=bilingual",
            *_OFFLINE_SHELL_URLS,
        ],
        # 沒有也不影響閱讀的：書沒有封面時這個網址回 404。
        "optional": [f"/robin/api/books/{b}/cover"],
    }


@router.get("/books", response_class=HTMLResponse)
async def books_library(request: Request, nakama_auth: str | None = Cookie(None)):
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/robin/books", status_code=302)
    books = list_books()
    enriched = [{**b.model_dump(), "ingest_status": _ingest_status(b.book_id)} for b in books]
    return templates.TemplateResponse(
        request,
        "books_library.html",
        {"books": enriched, "asset_version": _SHOSHO_ASSET_VERSION},
    )


@router.get("/books/upload", response_class=HTMLResponse)
async def books_upload_form(request: Request, nakama_auth: str | None = Cookie(None)):
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/robin/books/upload", status_code=302)
    return templates.TemplateResponse(
        request,
        "book_upload.html",
        {"asset_version": _SHOSHO_ASSET_VERSION},
    )


@router.post("/books/upload")
async def books_upload(
    bilingual: UploadFile | None = File(None),
    original: UploadFile | None = File(None),
    book_id: str | None = Form(None),
    title: str = Form(""),
    lang_pair: str = Form(""),
    genre: str = Form(""),
    author: str = Form(""),
    mode: str = Form("auto"),
    nakama_auth: str | None = Cookie(None),
):
    """Upload an EPUB.

    Two supported shapes (PRD #507 Phase 1 minimal):

    - **monolingual** — single EPUB in the ``bilingual`` slot (Phase 1
      keeps the slot name; Phase 2 will rename to ``display``). Mode
      auto-detected from EPUB metadata.lang + body sample, or pinned
      explicitly via the ``mode`` form param.
    - **bilingual-with-original** — both ``bilingual`` (paired display
      copy) and ``original`` (English source EPUB) provided; ``mode``
      resolves to ``bilingual-en-zh`` by default. ``original``-only with
      no ``bilingual`` is also accepted (treated as "the original *is*
      what I want to read") — original bytes get copied into the
      bilingual.epub slot too so the Reader has something to render.

    The simplified UI sends only the file fields; everything else
    defaults / is derived. Form params are kept for direct API callers
    (scripted batch uploads, tests).
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login", status_code=302)

    if mode not in _VALID_MODE_FORM_VALUES:
        raise HTTPException(
            400,
            detail=(f"invalid mode={mode!r}; expected one of {sorted(_VALID_MODE_FORM_VALUES)}"),
        )

    bilingual_bytes = (
        await bilingual.read() if bilingual is not None and bilingual.filename else b""
    )
    original_bytes_raw = (
        await original.read() if original is not None and original.filename else b""
    )

    if not bilingual_bytes and not original_bytes_raw:
        raise HTTPException(
            400, detail="upload requires at least one EPUB file (bilingual or original)"
        )

    # Track whether the upload truly carries a paired ``original``. When
    # only ``original`` was uploaded, we promote it into the bilingual
    # slot (so the Reader has a display copy) but treat the book as
    # bilingual-only — there's no second variant worth archiving.
    has_paired_original = bool(bilingual_bytes) and bool(original_bytes_raw)
    if not bilingual_bytes:
        bilingual_bytes = original_bytes_raw

    try:
        sanitized = sanitize_epub(bilingual_bytes)
    except EPUBStructureError as exc:
        raise HTTPException(400, detail=f"invalid bilingual EPUB: {exc}") from exc

    try:
        meta = extract_metadata(sanitized)
    except MalformedEPUBError as exc:
        raise HTTPException(400, detail=f"could not parse EPUB metadata: {exc}") from exc

    has_original = has_paired_original
    original_bytes = original_bytes_raw if has_original else None

    sha = hashlib.sha256(sanitized).hexdigest()
    final_title = (title.strip() or (meta.title or "").strip()) or "Untitled"
    final_author = (author.strip() or (meta.author or "").strip()) or None
    final_genre = genre.strip() or None

    # Resolve mode — explicit form value wins; ``"auto"`` consults metadata
    # then a body sample.
    if mode == "auto":
        body_sample = _extract_body_sample(sanitized)
        resolved_mode: Mode = detect_book_mode(meta.lang, body_sample)
    else:
        resolved_mode = mode  # type: ignore[assignment]

    # ``lang_pair`` is the legacy free-text field; honour an explicit form
    # value, otherwise derive from the resolved mode so existing callers
    # see consistent values.
    if lang_pair.strip():
        final_lang_pair = lang_pair.strip()
    elif resolved_mode == "monolingual-zh":
        final_lang_pair = "zh-zh"
    else:
        final_lang_pair = "en-zh"

    if not book_id:
        candidate = slugify(final_title)
        book_id = candidate or f"book-{sha[:12]}"

    cover_blob = _extract_cover_bytes(sanitized, meta.cover_path)

    try:
        store_book_files(book_id, bilingual=sanitized, original=original_bytes, cover=cover_blob)
    except BookStorageError as exc:
        raise HTTPException(400, detail=str(exc)) from exc

    book = Book(
        book_id=book_id,
        title=final_title,
        author=final_author,
        mode=resolved_mode,
        lang_pair=final_lang_pair,
        genre=final_genre,
        isbn=meta.isbn,
        published_year=meta.published_year,
        has_original=has_original,
        book_version_hash=sha,
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    insert_book(book)
    logger.info(
        "uploaded book %s (title=%s, mode=%s, has_original=%s)",
        book_id,
        final_title,
        resolved_mode,
        has_original,
    )

    response = RedirectResponse(f"/robin/books/{book_id}", status_code=303)
    if nakama_auth:
        # Re-issue with the full persistent flags so the upload redirect does
        # not silently downgrade the 90-day login cookie back to a session one.
        set_auth_cookie(response, nakama_auth)
    return response


@router.get("/books/{book_id}", response_class=HTMLResponse)
async def book_reader(
    request: Request,
    book_id: str,
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return RedirectResponse(f"/login?next=/robin/books/{book_id}", status_code=302)
    try:
        book = get_book(book_id)
    except BookStorageError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    if book is None:
        raise HTTPException(404, detail=f"book not found: {book_id}")
    return templates.TemplateResponse(
        request,
        "book_reader.html",
        {"book": book, "asset_version": _SHOSHO_ASSET_VERSION},
    )


def _ingest_status(book_id: str) -> str:
    """書本是否已 ingest。同步流程（/start-book → /processing）跑完會寫
    KB/Wiki/Sources/{slug}.md，以該頁是否存在當權威（取代舊 ingest 佇列狀態，
    PR 拆掉佇列後不再有 queued/ingesting/partial）。回 "ingested" / "never"。"""
    book = get_book(book_id)
    if book is None:
        return "never"
    slug = slugify(book.title) or book_id
    src = get_vault_path() / "KB" / "Wiki" / "Sources" / f"{slug}.md"
    return "ingested" if src.exists() else "never"


@router.get("/api/books/{book_id}")
async def book_metadata(book_id: str, _auth=Depends(require_auth_or_key)):
    book = get_book(book_id)
    if book is None:
        raise HTTPException(404, detail=f"book not found: {book_id}")
    data = book.model_dump()
    data["ingest_status"] = _ingest_status(book_id)
    return data


@router.get("/api/books/{book_id}/cover")
async def book_cover(book_id: str, _auth=Depends(require_auth_or_key)):
    if get_book(book_id) is None:
        raise HTTPException(404, detail=f"book not found: {book_id}")
    blob = read_cover_blob(book_id)
    if blob is None:
        raise HTTPException(404, detail="no cover image stored for this book")
    cover_bytes, ext = blob
    return Response(
        content=cover_bytes,
        media_type=_COVER_EXT_MEDIA_TYPES.get(ext, "application/octet-stream"),
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.delete("/api/books/{book_id}")
async def delete_book_endpoint(book_id: str, nakama_auth: str | None = Cookie(None)):
    """Remove the book entirely — DB rows (books / progress), EPUB blobs, and the
    annotation file. Idempotent on partial state."""
    if not check_auth(nakama_auth):
        raise HTTPException(403, detail="not authenticated")
    if get_book(book_id) is None:
        raise HTTPException(404, detail=f"book not found: {book_id}")

    conn = _get_conn()
    with _progress_write_lock, conn:
        conn.execute("DELETE FROM book_progress WHERE book_id = ?", (book_id,))

    get_annotation_store().delete(book_id)
    delete_book_files(book_id)
    delete_book_row(book_id)

    logger.info("deleted book %s", book_id)
    return {"ok": True}


# 驗證補上的原檔是否可解析時，只需抽一小段文字確認「有內容」，不必攤平整本書。
_ORIGINAL_PROBE_CHARS = 2000


@router.post("/api/books/{book_id}/original")
async def add_book_original(
    book_id: str,
    original: UploadFile | None = File(None),
    _auth=Depends(require_auth_or_key),
):
    """替已上傳的書補（或替換）英文原檔 EPUB。

    只寫 ``original.epub`` 並把 ``has_original`` 原地改成 True；對照本
    (bilingual.epub)、``book_version_hash``、``mode``、封面、劃線與閱讀進度一律不動。
    補上之後 ``shared.book_raw`` 的 ingest 就會改讀英文原檔。
    """
    try:
        book = get_book(book_id)
    except BookStorageError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    if book is None:
        raise HTTPException(404, detail=f"book not found: {book_id}")

    blob = await original.read() if original is not None else b""
    if not blob:
        raise HTTPException(400, detail="沒有收到檔案：請選一個英文原檔 EPUB")

    # 用 ingest 實際會走的 extract_text 驗證——能抽出文字才代表 ingest 讀得動這份原檔。
    try:
        probe = extract_text(blob, max_chars=_ORIGINAL_PROBE_CHARS)
    except EPUBTextError as exc:
        raise HTTPException(400, detail=f"不是可解析的 EPUB：{exc}") from exc
    except Exception as exc:  # noqa: BLE001 — zip 內缺 OPF、壓縮格式壞掉等都是使用者檔案的問題
        raise HTTPException(400, detail=f"不是可解析的 EPUB：{type(exc).__name__}") from exc
    if not probe.strip():
        raise HTTPException(
            400,
            detail="這份 EPUB 抽不出任何文字（可能是純圖片或有 DRM 加密），ingest 無法使用",
        )

    try:
        store_original_file(book_id, blob)
    except BookStorageError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    set_has_original(book_id, True)
    logger.info(
        "attached original EPUB to book %s (replaced=%s, %d bytes)",
        book_id,
        book.has_original,
        len(blob),
    )
    return {"ok": True, "has_original": True}


@router.get("/api/books/{book_id}/file")
async def book_file(
    book_id: str,
    lang: str = "bilingual",
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        raise HTTPException(403)
    if lang not in ("bilingual", "en"):
        raise HTTPException(400, detail="lang must be 'bilingual' or 'en'")
    try:
        blob = read_book_blob(book_id, lang=lang)  # type: ignore[arg-type]
    except BookStorageError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, detail=str(exc)) from exc
    # ETag 讓離線用的 service worker 判斷書檔有沒有變：沒變就不把整本書重寫進裝置。
    return Response(
        content=blob,
        media_type="application/epub+zip",
        headers={"ETag": f'"{hashlib.sha256(blob).hexdigest()}"'},
    )


@router.get("/api/books/{book_id}/annotations")
async def get_annotations(book_id: str, _auth=Depends(require_auth_or_key)):
    book = get_book(book_id)
    if book is None:
        raise HTTPException(404, detail=f"book not found: {book_id}")
    store = get_annotation_store()
    ann_set = store.load(book_id)
    if ann_set is None:
        ann_set = _empty_annotation_set(book)
    return _annotations_response(book_id, ann_set)


def _empty_annotation_set(book: Book) -> AnnotationSetV3:
    # Fabricate a v3 set, not v2: the reader mutates this object in place and
    # POSTs it back, and its action handlers build v3-shaped items (`text`,
    # `speaker`). A v2 schema_version routed that POST to AnnotationSetV2
    # validation, so the first save on a freshly uploaded book always 422'd.
    return AnnotationSetV3(
        slug=book.book_id,
        base="books",
        book_id=book.book_id,
        book_version_hash=book.book_version_hash,
        items=[],
    )


def _annotations_response(book_id: str, ann_set) -> dict:
    # ADR-044 §B8: surface Syncthing conflict copies of this annotation file so
    # the reader can warn the user to merge them, instead of losing edits silently.
    conflicts = [asdict(c) for c in list_annotation_conflicts(book_id)]
    return {**ann_set.model_dump(), "conflicts": conflicts}


def _render_literature_in_background(slug: str) -> None:
    """N521: render the unified human-readable Literature Note from the book's
    annotation set, replacing the retired ``book_digest_writer.write_digest``
    background task. ``slug`` is the annotation-set slug (= Literature filename)."""
    try:
        from shared.literature_writer import write_literature_note  # noqa: PLC0415

        write_literature_note(slug, source_kind="book")
    except Exception:
        logger.exception("book literature render background task failed for slug=%s", slug)


@router.post("/api/books/{book_id}/annotations")
async def post_annotations(
    book_id: str,
    payload: dict,
    background_tasks: BackgroundTasks,
    _auth=Depends(require_auth_or_key),
):
    """Accept either an ``AnnotationSetV2`` (legacy book reader payloads) or an
    ``AnnotationSetV3`` (post ADR-021 §1 round-trip from a Reader that already
    received a v3 GET response). Both are upgraded/normalised to v3 on disk.
    """
    from pydantic import ValidationError

    # The GET response decorates the set with a read-only ``conflicts`` key
    # (ADR-044 §B8) and the reader POSTs the whole object back verbatim; both
    # set schemas are extra="forbid", so drop the decoration before validating.
    payload.pop("conflicts", None)

    schema_version = payload.get("schema_version")
    try:
        if schema_version == 3:
            ann_set: AnnotationSetV2 | AnnotationSetV3 = AnnotationSetV3.model_validate(payload)
        else:
            ann_set = AnnotationSetV2.model_validate(payload)
    except ValidationError as exc:
        # Surface validation failures as 422 — same shape FastAPI produced when the
        # endpoint declared ``payload: AnnotationSetV2`` directly.
        raise HTTPException(422, detail=exc.errors()) from exc

    payload_book_id = ann_set.book_id if ann_set.book_id is not None else book_id
    if payload_book_id != book_id:
        raise HTTPException(422, detail="book_id in URL does not match payload")
    book = get_book(book_id)
    if book is None:
        raise HTTPException(404, detail=f"book not found: {book_id}")
    # ADR-021 §1: book Reader still posts v2 payloads; upgrade to v3 at the save
    # boundary so the on-disk store is uniformly v3 (existing BackgroundTasks digest
    # writer pattern is preserved — only ADR-021 v1's prose regenerate hook was
    # cancelled, and that hook never landed in code).
    v3_set = upgrade_to_v3(ann_set)
    get_annotation_store().save(v3_set)
    # N521: render the unified Literature Note (replaces the retired digest writer).
    background_tasks.add_task(_render_literature_in_background, v3_set.slug)
    return {"ok": True, "digest_status": "queued"}


@router.post("/api/books/{book_id}/annotations/ops")
async def post_annotation_ops(
    book_id: str,
    payload: AnnotationOpsRequest,
    background_tasks: BackgroundTasks,
    _auth=Depends(require_auth_or_key),
):
    """逐筆寫入（ADR-072）：一批「新增」或「修改」，套用在檔案當下的內容上。

    上面的整份覆寫寫的是客戶端手上那一份；那份若是舊的（另一台裝置剛劃了線、或
    這台離線了一陣子），別人寫的就被蓋掉。這裡在同一把鎖內讀檔、逐筆套用、寫回
    一次，所以不會。每筆的結果見 ``shared.annotation_ops.OpResult``；``annotations``
    與 GET 回的形狀相同，客戶端可以直接拿來換掉手上那份。
    """
    book = get_book(book_id)
    if book is None:
        raise HTTPException(404, detail=f"book not found: {book_id}")
    ann_set, results, changed = get_annotation_store().mutate(
        book_id,
        lambda current: apply_ops(current, payload.ops),
        create=lambda: _empty_annotation_set(book),
    )
    if changed:
        background_tasks.add_task(_render_literature_in_background, ann_set.slug)
    return {
        "ok": True,
        "results": [r.model_dump(exclude_none=True) for r in results],
        "annotations": _annotations_response(book_id, ann_set),
    }


@router.get("/api/books/{book_id}/progress")
async def get_book_progress(book_id: str, _auth=Depends(require_auth_or_key)):
    if get_book(book_id) is None:
        raise HTTPException(404, detail=f"book not found: {book_id}")
    conn = _get_conn()
    row = conn.execute("SELECT * FROM book_progress WHERE book_id = ?", (book_id,)).fetchone()
    if row is None:
        return BookProgress(
            book_id=book_id,
            last_cfi=None,
            last_chapter_ref=None,
            last_spread_idx=0,
            percent=0.0,
            total_reading_seconds=0,
            updated_at=datetime.now(timezone.utc).isoformat(),
        ).model_dump()
    return dict(row)


# POST 與 PUT 同一個 handler：閱讀器離開頁面時用 navigator.sendBeacon 存最後位置
# （book_reader.js flushProgressSync），而 sendBeacon 只會送 POST。
@router.post("/api/books/{book_id}/progress")
@router.put("/api/books/{book_id}/progress")
async def put_book_progress(
    book_id: str,
    payload: BookProgress,
    _auth=Depends(require_auth_or_key),
):
    if payload.book_id != book_id:
        raise HTTPException(422, detail="book_id in URL does not match payload")
    if get_book(book_id) is None:
        raise HTTPException(404, detail=f"book not found: {book_id}")
    conn = _get_conn()
    with _progress_write_lock, conn:
        conn.execute(
            """INSERT OR REPLACE INTO book_progress
               (book_id, last_cfi, last_chapter_ref, last_spread_idx,
                percent, total_reading_seconds, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                payload.book_id,
                payload.last_cfi,
                payload.last_chapter_ref,
                payload.last_spread_idx,
                payload.percent,
                payload.total_reading_seconds,
                payload.updated_at,
            ),
        )
    return {"ok": True}
