"""Robin routes — KB ingest UI, reader, and search."""

import asyncio
import datetime
import json
import os
import platform
import queue
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Cookie, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from agents.robin.agent import (
    EXTENSION_TO_RAW_DIR,
    EXTENSION_TO_SOURCE_TYPE,
    SOURCE_TYPE_TO_RAW_DIR,
)
from agents.robin.image_fetcher import fetch_images
from agents.robin.ingest import IngestPipeline, estimate_ingest_seconds
from agents.robin.kb_search import search_kb
from shared.annotation_store import (
    AnnotationSet,
    AnnotationStore,
    annotation_slug,
    get_annotation_store,
    upgrade_to_v3,
)
from shared.book_raw import extract_book_text_info, prepare_book_raw
from shared.book_storage import list_books
from shared.config import get_agent_config, get_vault_path
from shared.discard_service import DiscardService
from shared.epub_text import EPUBTextError
from shared.llm_context import set_current_agent
from shared.log import get_logger
from shared.reading_source_lister import RegistryReadingSourceLister
from shared.reading_source_registry import InboxKey, ReadingSourceRegistry, YouTubeKey
from shared.schemas.annotations import (
    AnnotationSetV3,
    AnnotationV3,
    HighlightV3,
)
from shared.schemas.youtube_watchlist import YouTubeWatchlistEntry
from shared.state import is_file_read, mark_file_processed, mark_file_read
from shared.translator import translate_document
from shared.utils import extract_frontmatter, read_text, slugify
from shared.video_transcript_writer import write_video_transcript_md
from shared.webvtt import format_cue_label, parse_webvtt, webvtt_to_prose
from shared.youtube_ingest import (
    InvalidYouTubeURL,
    NoCaptionAvailable,
    YtDlpError,
    fetch_caption,
    fetch_metadata,
)
from thousand_sunny.auth import check_auth, require_auth_or_key
from thousand_sunny.helpers import safe_resolve, sse

logger = get_logger("nakama.web.robin")
# ``router`` keeps the root-prefix routes (ingest flow: ``/``, ``/start``,
# ``/processing``, etc.) that were not part of the R6 rename group.
router = APIRouter()
# ``robin_router`` hosts the R6 canonical reader endpoints under ``/robin/*``
# (9 endpoints: ``/robin/read``, ``/robin/files/*``, ``/robin/events/*``,
# ``/robin/save-annotations``, ``/robin/sync-annotations/*``,
# ``/robin/mark-read``, ``/robin/discard-info``, ``/robin/discard``,
# ``/robin/translate``). Codex audit §1: keep query-string shape —
# path-segment slug migration is a separate ADR.
robin_router = APIRouter(prefix="/robin")
# ``legacy_router`` preserves the legacy root-prefix paths as 301 (GET) /
# 308 (POST) redirects to the new ``/robin/*`` URLs.
legacy_router = APIRouter()
_TEMPLATE_ROOT = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(
    directory=[str(_TEMPLATE_ROOT / "robin"), str(_TEMPLATE_ROOT / "bridge")]
)
pipeline = IngestPipeline()


def _shosho_asset_version() -> str:
    """Return an 8-char hash of the Shosho design-system CSS files.

    Used to bust Cloudflare's /static/* edge cache when tokens.css,
    bridge.css, bridge-pages.css, reader.css or robin.css change.
    Bridge CSS is included because ``robin/index.html`` now carries
    chassis-nav (ADR-029 / #665).
    """
    import hashlib

    static_root = Path(__file__).resolve().parent.parent / "static"
    static_dir = static_root / "shosho"
    h = hashlib.sha1()
    for css in (
        "tokens.css",
        "bridge.css",
        "bridge-pages.css",
        "reader.css",
        "robin.css",
        "av-reader.css",
        "av-reader.js",
        "ingest-confirm.css",
        "ingest-confirm.js",
        "theme.js",
        # 修修 2026-08-29: the Reader's own stylesheet was missing here, so a
        # book_reader.css change shipped behind a stale edge cache.
        "book_reader.css",
    ):
        path = static_dir / css
        if path.exists():
            h.update(path.read_bytes())
    # The reader module lives outside shosho/ but is linked with the same ?v=
    # (template patched alongside) — hash it too or the JS goes stale as well.
    # ⚠ The book reader page itself is NOT stamped by this function: it is rendered
    # by routers/books.py, which has its own _shosho_asset_version (2026-12-19).
    reader_js = static_root / "book_reader.js"
    if reader_js.exists():
        h.update(reader_js.read_bytes())
    return h.hexdigest()[:8]


_SHOSHO_ASSET_VERSION = _shosho_asset_version()


def _send_to_recycle_bin(path: Path) -> None:
    """刪除檔案至回收桶（Windows）或直接刪除（Linux）。遵守 CLAUDE.md 刪除規則。"""
    if platform.system() == "Windows":
        ps_cmd = (
            "Add-Type -AssemblyName Microsoft.VisualBasic; "
            "[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile("
            f"'{path}', 'OnlyErrorDialogs', 'SendToRecycleBin')"
        )
        subprocess.run(["powershell", "-Command", ps_cmd], check=False)
    else:
        path.unlink(missing_ok=True)


# ── Session store ─────────────────────────────────────────────────────────────

sessions: dict[str, dict] = {}
SESSION_TTL = 7200

# 長 ingest 步驟（書本 map-reduce 摘要可達數分鐘）期間每隔這麼久送一個 SSE
# heartbeat，讓反向代理（Cloudflare / nginx ~100s idle）不切線。<100s 即可。
_SSE_HEARTBEAT_SECONDS = 15


def _new_session(**kwargs) -> str:
    sid = str(uuid.uuid4())
    sessions[sid] = {"created_at": time.time(), **kwargs}
    _cleanup_sessions()
    return sid


def _get_session(sid: str | None) -> dict | None:
    if not sid:
        return None
    return sessions.get(sid)


def _cleanup_sessions():
    now = time.time()
    expired = [k for k, v in sessions.items() if now - v["created_at"] > SESSION_TTL]
    for k in expired:
        del sessions[k]


# ── Vault helpers ─────────────────────────────────────────────────────────────


def _inbox_rel() -> str:
    """Vault-relative inbox path from config (ADR-028: ``Inbox/web``)."""
    cfg = get_agent_config("robin")
    return cfg.get("inbox_path", "Inbox/web")


def _get_inbox() -> Path:
    return get_vault_path() / _inbox_rel()


def _get_sources() -> Path:
    """KB/Wiki/Sources — 已 ingest 的文件（含 PubMed source pages 與雙語閱讀版本）。"""
    return get_vault_path() / "KB" / "Wiki" / "Sources"


# Reader 可讀寫的基底目錄白名單；外部路徑遭拒，防止路徑穿越。
_READER_BASES = {
    "inbox": _get_inbox,
    "sources": _get_sources,
}


def _resolve_reader_base(base: str) -> Path:
    """依白名單取得基底目錄；不在白名單直接 400。"""
    resolver = _READER_BASES.get(base)
    if resolver is None:
        raise HTTPException(400, detail=f"未知的 reader base：{base}")
    return resolver()


def _looks_like_web_clipper(fm: dict) -> bool:
    """True when frontmatter looks like Obsidian Web Clipper output.

    Web Clipper writes ``tags: [clippings, ...]`` (YAML list) or rarely a bare
    string. We also accept any md with a ``source`` URL but no ``original_url``
    key as a permissive fallback (covers Web Clipper variants with custom tag
    templates).
    """
    tags = fm.get("tags")
    if isinstance(tags, list) and "clippings" in tags:
        return True
    if isinstance(tags, str) and tags.strip() == "clippings":
        return True
    if fm.get("source") and not fm.get("original_url"):
        return True
    return False


def _get_inbox_files() -> list[dict]:
    inbox = _get_inbox()
    if not inbox.exists():
        return []
    supported = set(EXTENSION_TO_RAW_DIR.keys())
    # Collapse `{stem}.md` + `{stem}-bilingual.md` siblings: when the bilingual
    # variant exists, hide the raw `{stem}.md` so the inbox lists one row per
    # logical source. The bilingual file is what the user reads + annotates;
    # the raw sibling stays on disk for re-translation but is not user-facing.
    bilingual_stems = {
        f.name[: -len("-bilingual.md")]
        for f in inbox.iterdir()
        if f.is_file() and f.name.endswith("-bilingual.md")
    }
    files = []
    for f in sorted(inbox.iterdir()):
        if f.is_file() and f.suffix.lower() in supported:
            if f.suffix.lower() == ".md" and not f.name.endswith("-bilingual.md"):
                if f.stem in bilingual_stems:
                    continue
            size_kb = f.stat().st_size // 1024
            # Slice 1 (issue #352): inbox row status icon — read frontmatter
            # ``fulltext_status`` if present (URL ingest pipeline writes it).
            # Files without that field (manual drops, legacy placeholders) get
            # an empty status string so the template suppresses the icon.
            status = ""
            source_label = ""
            display_source = ""
            title = ""
            fm_source_type = ""
            fm_content_nature = ""
            if f.suffix.lower() == ".md":
                try:
                    fm, _ = extract_frontmatter(read_text(f))
                    status = str(fm.get("fulltext_status", "") or "")
                    source_label = str(fm.get("fulltext_source", "") or "")
                    title = str(fm.get("title", "") or "").strip()
                    fm_source_type = str(fm.get("source_type", "") or "").strip()
                    fm_content_nature = str(fm.get("content_nature", "") or "").strip()
                    # Obsidian Web Clipper files (Chrome plugin) drop into
                    # Inbox/web/ with their own frontmatter shape (no
                    # fulltext_status / fulltext_source — just title / source /
                    # author / tags=[clippings]). Synthesise a display row so
                    # the inbox lists them as "ready" with a "Web Clipper"
                    # source label, without rewriting the user's vault file.
                    if not status and _looks_like_web_clipper(fm):
                        status = "ready"
                        if not source_label:
                            source_label = "Web Clipper"
                    # Inbox-row source label: prefer Defuddle's site_name (news-coo
                    # writes it via getSiteName), fall back to the source URL host.
                    # `site_name` that's a bare hostname (e.g. "sciencedirect.com")
                    # is no better than the URL fallback, so skip it and let the
                    # hostname extraction run.
                    site_name = str(fm.get("site_name") or "").strip()
                    if site_name and "." in site_name and " " not in site_name:
                        site_name = ""
                    if site_name:
                        display_source = site_name
                    else:
                        url = str(fm.get("source") or fm.get("original_url") or "")
                        host_match = re.match(r"https?://([^/]+)", url)
                        if host_match:
                            display_source = host_match.group(1).removeprefix("www.")
                except OSError:
                    pass
            files.append(
                {
                    "name": f.name,
                    "title": title,
                    "size": f"{size_kb} KB" if size_kb >= 1 else f"{f.stat().st_size} B",
                    "type": fm_source_type
                    or EXTENSION_TO_SOURCE_TYPE.get(f.suffix.lower(), "article"),
                    "content_nature": fm_content_nature or "popular_science",
                    "annotatable": f.suffix.lower() in (".md", ".txt"),
                    "is_read": is_file_read(f),
                    "fulltext_status": status,
                    "fulltext_source": source_label,
                    "display_source": display_source,
                }
            )
    return files


# ── Routes ────────────────────────────────────────────────────────────────────


def _render_inbox(request: Request) -> HTMLResponse:
    files = _get_inbox_files()
    return templates.TemplateResponse(
        request,
        "index.html",
        {"files": files, "asset_version": _SHOSHO_ASSET_VERSION},
    )


@router.get("/", response_class=HTMLResponse)
async def index(request: Request, nakama_auth: str | None = Cookie(None)):
    # Home = the weekly dashboard (修修's daily landing). Robin's inbox keeps its
    # own stable entry at /robin (chassis-nav), so landing here on Weekly orphans
    # nothing. This mirrors the VPS-mode redirect in app.py and is robust whether
    # or not DISABLE_ROBIN is set — previously, with Robin running (VPS or local),
    # this handler won the `/` route and dumped users on the Robin inbox instead.
    # ROBIN_INDEX_REDIRECT overrides the target (e.g. =/robin to restore
    # Robin-as-home on a machine where that's wanted).
    # `or` (not dict-default): an env var set to "" must still fall back to
    # Weekly, not redirect to an empty Location.
    target = os.environ.get("ROBIN_INDEX_REDIRECT") or "/bridge/weekly"
    return RedirectResponse(target, status_code=302)


@robin_router.get("", response_class=HTMLResponse)
async def robin_home(request: Request, nakama_auth: str | None = Cookie(None)):
    # Stable Robin Inbox landing at /robin, used by chassis-nav so the ROBIN
    # link still works when ROBIN_INDEX_REDIRECT is set on / above.
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/robin", status_code=302)
    return _render_inbox(request)


@robin_router.get("/home", response_class=HTMLResponse)
async def reading_hub(request: Request, nakama_auth: str | None = Cookie(None)):
    """Unified reading hub — one entry to all three reading sources
    (articles / videos / books). Each source shows a count, the most-recent
    few items, an add/ingest action, and a link to its full list surface.
    The chassis ROBIN link points here so Robin opens on the hub, not a
    single source. The full per-source surfaces stay at /robin, /robin/watchlist
    and /robin/books."""
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/robin/home", status_code=302)
    articles = _get_inbox_files()
    videos = _list_watchlist_rows()
    books = list_books()
    return templates.TemplateResponse(
        request,
        "reading_hub.html",
        {
            "articles": articles[:5],
            "articles_count": len(articles),
            "videos": videos[:5],
            "videos_count": len(videos),
            "books": books[:6],
            "books_count": len(books),
            "asset_version": _SHOSHO_ASSET_VERSION,
        },
    )


# ── Watchlist list view (ADR-035 F4 — issue #763) ────────────────────────────
#
# ``GET /robin/watchlist`` enumerates ``youtube_video`` Reading Sources directly
# from ``{vault}/Watchlist/youtube/`` via ``RegistryReadingSourceLister``. It
# intentionally bypasses ``PromotionReviewService.list_pending`` because that
# surface filters by ``_PREFLIGHT_PROCEED_ACTIONS`` and currently drops every
# ``youtube_video`` candidate (preflight defers them). Operators need a
# dedicated read-only surface so the watchlist is visible regardless of
# promotion-pipeline state. Per ADR-035 §F4 review decision (PR1b #758) this
# is an independent surface — it does NOT mutate the promotion-review filter.


def _format_duration(seconds: int | None) -> str:
    """Render duration as ``H:MM:SS`` (long-form) or ``M:SS`` (short).

    Returns ``""`` for ``None`` / negative values so the template suppresses
    the slot rather than rendering ``0:00``.
    """
    if seconds is None or seconds < 0:
        return ""
    hours, rem = divmod(int(seconds), 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _watchlist_row(rs) -> dict:  # rs: shared.schemas.reading_source.ReadingSource
    """Project a ``ReadingSource(kind='youtube_video')`` into the row dict the
    ``watchlist_list.html`` template renders.

    Defensive on metadata: PR1b stores ``cast`` as a JSON-encoded string in
    ``metadata['cast']`` (F7 #765 fixes the schema upstream). We tolerate
    a missing key, malformed JSON, and non-list payloads. Same for
    ``duration_s``.
    """
    meta = rs.metadata or {}

    # ``metadata['cast']`` is JSON-encoded ``list[str]`` per the registry
    # contract (ADR-035 §D3, ``_resolve_youtube``). F7 #765 may flip it to a
    # real list later; until then we only need to parse the string form.
    # Defensive on shape: missing key / malformed JSON / non-list payload
    # all degrade to an empty cast preview rather than crashing.
    raw_cast = meta.get("cast") or ""
    try:
        decoded = json.loads(raw_cast) if raw_cast else []
    except (json.JSONDecodeError, ValueError):
        decoded = []
    cast: list[str] = [str(x) for x in decoded] if isinstance(decoded, list) else []

    # ``metadata`` is typed ``dict[str, str]`` (ReadingSource schema) — the
    # registry stores ``duration_s`` as the str form of an int. We accept
    # ``str`` of digits and treat anything else (empty / non-digit / missing)
    # as unknown rather than crashing.
    raw_duration = meta.get("duration_s") or ""
    duration_s = int(raw_duration) if raw_duration.isdigit() else None

    video_id = str(meta.get("video_id") or "")
    primary_lang = rs.primary_lang or "unknown"

    return {
        "video_id": video_id,
        "title": rs.title or video_id or "(untitled)",
        "channel": str(meta.get("channel") or rs.author or ""),
        "duration": _format_duration(duration_s),
        "primary_lang": primary_lang,
        "cast_preview": ", ".join(cast[:3]),
        "url": str(meta.get("url") or ""),
    }


def _list_watchlist_rows() -> list[dict]:
    """Walk ``{vault}/Watchlist/youtube/`` and return one row per ``youtube_video``.

    Independent of the promotion-review wiring (we construct a fresh
    registry + lister here) so a missing / mis-wired promotion service can
    never blank this surface. ``RegistryReadingSourceLister`` already skips
    broken entries (malformed manifest, video_id mismatch, unsafe paths)
    and logs them — see ``shared.reading_source_lister`` and
    ``shared.reading_source_registry._resolve_youtube``.

    Each row is a plain dict so the template never touches Pydantic
    objects directly; defensive shape coercion lives in ``_watchlist_row``.
    """
    vault = get_vault_path()
    registry = ReadingSourceRegistry(vault_root=vault)
    # We only need the YouTube arm. ``books_root`` / ``inbox_root`` are
    # required ctor args but we point them at non-existent paths so those
    # arms return [] cheaply (no DB / filesystem reads beyond ``is_dir()``).
    lister = RegistryReadingSourceLister(
        registry=registry,
        inbox_root=vault / "_unused_for_watchlist_view",
        books_root=vault / "_unused_for_watchlist_view",
        watchlist_youtube_root=vault / "Watchlist" / "youtube",
    )
    # ``_watchlist_row`` is defensive on every metadata key (string-JSON /
    # list / int / str-digit / missing), so we don't wrap the projection in
    # another try/except — the registry already drops malformed manifests
    # upstream (``youtube_watchlist_parse_failed``) and a downstream surprise
    # here would be a real bug we want to surface, not silently swallow.
    return [_watchlist_row(rs) for rs in lister.list_sources() if rs.kind == "youtube_video"]


@robin_router.get("/watchlist", response_class=HTMLResponse)
async def watchlist_list(request: Request, nakama_auth: str | None = Cookie(None)):
    """Render the YouTube watchlist (ADR-035 §F4 — issue #763)."""
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/robin/watchlist", status_code=302)
    rows = _list_watchlist_rows()
    return templates.TemplateResponse(
        request,
        "watchlist_list.html",
        {"rows": rows, "asset_version": _SHOSHO_ASSET_VERSION},
    )


@robin_router.get("/read", response_class=HTMLResponse)
async def read_source(
    request: Request,
    file: str,
    base: str = "inbox",
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return RedirectResponse("/login", status_code=302)
    base_dir = _resolve_reader_base(base)
    file_path = safe_resolve(base_dir, file)
    if not file_path.exists():
        raise HTTPException(404, detail=f"找不到檔案：{file}")
    if file_path.suffix.lower() not in (".md", ".txt"):
        raise HTTPException(400, detail="此檔案格式不支援線上閱讀")

    fetched = await asyncio.to_thread(fetch_images, file_path)
    if fetched:
        logger.info(f"已為 {file} 下載 {fetched} 張外部圖片")

    content = read_text(file_path)
    frontmatter, body = extract_frontmatter(content)

    frontmatter_raw = ""
    if frontmatter and content.startswith("---"):
        frontmatter_raw = content[: content.index("---", 3) + 3]

    # ADR-024 Slice 2 (#510): inbox-side slug derives from ReadingSourceRegistry
    # so the bilingual-sibling collapse rule mirrors _get_inbox_files. The
    # sources-side base (KB/Wiki/Sources/...) keeps the legacy ad-hoc derivation
    # since the registry only models BookKey + InboxKey today.
    if base == "inbox":
        rs = ReadingSourceRegistry().resolve(InboxKey(f"{_inbox_rel()}/{file}"))
        if rs is None:
            raise HTTPException(404, detail=f"找不到檔案：{file}")
        slug = rs.annotation_key
    else:
        slug = annotation_slug(file, frontmatter)
    ann_store: AnnotationStore = get_annotation_store()
    ann_set = ann_store.load(slug)
    annotations = [item.model_dump() for item in ann_set.items] if ann_set else []

    # Article dir relative to vault root, posix form. Reader JS prepends this
    # to relative image paths so ``![](attachments/X/img.jpg)`` — which is
    # article-dir-relative in markdown — resolves to the right vault path at
    # ``/robin/files/<article_dir>/attachments/X/img.jpg``.
    try:
        article_dir = file_path.parent.relative_to(get_vault_path()).as_posix()
    except ValueError:
        article_dir = ""

    return templates.TemplateResponse(
        request,
        "reader.html",
        {
            "filename": file,
            "base": base,
            "article_dir": article_dir,
            "slug": slug,
            "content": body,
            "frontmatter": frontmatter,
            "frontmatter_raw": frontmatter_raw,
            "annotations": annotations,
            "unsynced_count": ann_store.unsynced_count(slug),
            "source_type": str(frontmatter.get("source_type") or "").strip()
            or EXTENSION_TO_SOURCE_TYPE.get(file_path.suffix.lower(), "article"),
            "content_nature": str(frontmatter.get("content_nature") or "").strip()
            or "popular_science",
            "is_read": is_file_read(file_path),
            "is_bilingual": bool(frontmatter.get("bilingual")),
            "asset_version": _SHOSHO_ASSET_VERSION,
        },
    )


# Literature note 的 web 顯示精修（只動呈現，不改 vault 檔——^cfi 在 Obsidian 仍是有效 block-ref）。
_LIT_ANCHOR_RE = re.compile(r" \^(?:cfi-|p-|t=)[\w\-=,/.:]*")
# 裸 URL → markdown 連結（筆記裡貼的連結變可點）。前面不可緊接 ( 或 ]（避免重包既有
# markdown 連結）；URL 收尾排除空白與 CJK 標點。路徑內的成對括號保留（Wikipedia/arXiv），
# 結尾不成對的 ) 由 _linkify_url 修剪掉。
_LIT_URL_RE = re.compile(r"(?<![(\]])(https?://[^\s<>「」（）。，、\]]+)")
# 「🔗 KB 相關」(FTS5 pilot) 與其後的 RENDER_END + 記帳 ledger 都是機器用的——
# web 給人看的頁面整段隱藏（vault 檔保留，不影響機器/Obsidian）。^ 也涵蓋它在開頭的邊界。
_LIT_MACHINE_TAIL_RE = re.compile(r"(?:^|\n)#+\s*🔗 KB 相關[\s\S]*$")


def _linkify_url(m: re.Match) -> str:
    url = m.group(1)
    # 修剪結尾不成對的 )（URL 路徑內成對的 () 保留，如維基的 _(disambiguation)）
    while url.endswith(")") and url.count(")") > url.count("("):
        url = url[:-1]
    return f"[{url}]({url})"


def _prep_literature_for_web(body: str) -> str:
    """Literature note 的 web 顯示精修（只動呈現，不改 vault 檔）。"""
    # 1) 切掉機器段（🔗 KB 相關 + RENDER_END + 記帳 ledger）——人看的頁面只留標題 + 劃線與心得
    body = _LIT_MACHINE_TAIL_RE.sub("", body)
    # 2) 拿掉機器用錨點（^cfi-… / ^p-N / ^t=…）——讀者不需要看
    body = _LIT_ANCHOR_RE.sub("", body)
    # 3) note 標籤人話化（分塊已由 literature_writer 處理：note 是獨立段落 + <br> 接多段）
    body = body.replace("**note::** ", "💭 **我的筆記：** ")
    # 4) 裸 URL 變可點連結（render_markdown linkify 關閉，故在此先轉成 [url](url)）
    body = _LIT_URL_RE.sub(_linkify_url, body)
    return body


@robin_router.get("/literature/{slug}", response_class=HTMLResponse)
async def literature_view(
    request: Request,
    slug: str,
    nakama_auth: str | None = Cookie(None),
):
    """N532 — 觀看一個來源的 Literature Note（``KB/Literature/{slug}.md``）。

    三個 reader（書 / 影音 / 文章）的「觀看筆記」按鈕都連到這裡。無檔 →
    空態（劃線存檔後自動產生）。slug 走 ``safe_resolve`` 防 path traversal。
    """
    if not check_auth(nakama_auth):
        from urllib.parse import quote  # noqa: PLC0415

        nxt = quote(f"/robin/literature/{slug}", safe="/")
        return RedirectResponse(f"/login?next={nxt}", status_code=302)
    lit_dir = get_vault_path() / "KB" / "Literature"
    try:
        path = safe_resolve(lit_dir, f"{slug}.md")
    except (HTTPException, ValueError) as exc:
        # 非法 slug（traversal / null byte 等）→ 一律當找不到，不外洩、不 500
        raise HTTPException(404, detail="文獻筆記不存在") from exc
    title = slug
    body_html = ""
    exists = path.exists()
    if exists:
        from shared.markdown import render_markdown  # noqa: PLC0415

        content = read_text(path)
        frontmatter, body = extract_frontmatter(content)
        title = str(frontmatter.get("title") or slug)
        body_html = render_markdown(_prep_literature_for_web(body))
    return templates.TemplateResponse(
        request,
        "literature_view.html",
        {
            "slug": slug,
            "title": title,
            "exists": exists,
            "body_html": body_html,
            "asset_version": _SHOSHO_ASSET_VERSION,
        },
    )


@robin_router.get("/files/{path:path}")
async def serve_vault_file(path: str, nakama_auth: str | None = Cookie(None)):
    """提供 vault 中的圖片給 reader 顯示。"""
    if not check_auth(nakama_auth):
        raise HTTPException(403)
    vault = get_vault_path()
    for base_dir in (vault / "Files", vault):
        try:
            candidate = safe_resolve(base_dir, path)
        except HTTPException:
            continue
        if candidate.exists() and candidate.is_file():
            return FileResponse(candidate)
    raise HTTPException(404)


def _render_literature_in_background(slug: str) -> None:
    """Render the human-readable Literature Note from the annotation set after a
    reader save/delete (ADR-046 Slice 0B). ``source_kind`` is auto-inferred
    (``youtube_`` slug → video; else article), mirroring the book trigger at
    ``books.py:_render_literature_in_background``. Best-effort: a render failure
    must not fail the annotation write."""
    try:
        from shared.literature_writer import write_literature_note  # noqa: PLC0415

        write_literature_note(slug)
    except Exception:
        logger.exception("literature render background task failed for slug=%s", slug)


@robin_router.post("/save-annotations")
async def save_annotations(
    ann_set: AnnotationSet,
    background_tasks: BackgroundTasks,
    nakama_auth: str | None = Cookie(None),
):
    """Accept a structured AnnotationSet and persist to KB/Annotations/{slug}.md.

    The original source file is never mutated (ADR-017).
    """
    if not check_auth(nakama_auth):
        raise HTTPException(403)
    # Validate that the declared base is known (prevents arbitrary slug writes from
    # unknown bases, even though KB/Annotations/ is the uniform destination).
    _resolve_reader_base(ann_set.base)
    store: AnnotationStore = get_annotation_store()
    # ADR-021 §1: persist as v3 (the Reader UI still posts the v1 shape; we upgrade
    # at the boundary so the on-disk store is uniformly v3 going forward).
    store.save(upgrade_to_v3(ann_set))
    # ADR-046 Slice 0B: auto-render the Literature Note (article/video reader,
    # mirrors the book trigger). source_kind auto-inferred from the slug.
    background_tasks.add_task(_render_literature_in_background, ann_set.slug)
    return {"status": "ok", "unsynced_count": store.unsynced_count(ann_set.slug)}


@robin_router.post("/sync-annotations/{slug}")
async def sync_annotations(
    slug: str,
    nakama_auth: str | None = Cookie(None),
):
    """Sync AnnotationStore[slug] annotations into matching Concept page ## 個人觀點 sections.

    Returns a SyncReport with counts and any errors (ADR-017 Slice 2).
    """
    if not check_auth(nakama_auth):
        raise HTTPException(403)
    from agents.robin.annotation_merger import ConceptPageAnnotationMerger

    merger = ConceptPageAnnotationMerger()
    report = await asyncio.to_thread(merger.sync_source_to_concepts, slug)
    store: AnnotationStore = get_annotation_store()
    if not report.errors:
        await asyncio.to_thread(store.mark_synced, slug)
    report.unsynced_count = store.unsynced_count(slug)
    return report


@robin_router.post("/mark-read")
async def mark_read(
    filename: str = Form(...),
    base: str = Form("inbox"),
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        raise HTTPException(403)
    base_dir = _resolve_reader_base(base)
    file_path = safe_resolve(base_dir, filename)
    if not file_path.exists():
        raise HTTPException(404, detail=f"找不到檔案：{filename}")
    mark_file_read(file_path)
    return {"status": "ok"}


@robin_router.get("/discard-info")
async def discard_info(
    file: str,
    base: str = "inbox",
    nakama_auth: str | None = Cookie(None),
):
    """Return ``{ slug, annotation_count }`` so frontend can render confirm prompt.

    Used by the「丟掉這篇」reader header button + inbox row delete button to
    fetch the count BEFORE showing the dialog (PRD §User Stories U24
    confirm 文字「丟掉「{filename}」**和 {N} 條 annotation**？」).

    Slice 5 (issue #356).
    """
    if not check_auth(nakama_auth):
        raise HTTPException(403)
    base_dir = _resolve_reader_base(base)
    file_path = safe_resolve(base_dir, file)
    if not file_path.exists():
        raise HTTPException(404, detail=f"找不到檔案：{file}")
    service = DiscardService()
    slug, count = service.annotation_count_for(file_path)
    return {"slug": slug, "annotation_count": count}


@robin_router.post("/discard")
async def discard(
    file: str,
    base: str = "inbox",
    nakama_auth: str | None = Cookie(None),
):
    """Send a vault file (and its annotation companion) to recycle bin.

    Slice 5 (issue #356) — backs the reader header「丟掉這篇」button + inbox
    row delete button (PRD §User Stories U24/U25). The destructive logic
    lives in ``shared.discard_service.DiscardService`` so the endpoint stays
    a thin wrapper (auth + path resolution + redirect).

    Confirmation prompt 由前端 dialog 處理（POST 時已經確認過），所以後端直接
    執行；caller 不需要再傳 confirm flag。404 when the file doesn't exist
    means the inbox row was already gone (race with another tab) — frontend
    treats this as a successful discard.
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login", status_code=302)
    base_dir = _resolve_reader_base(base)
    file_path = safe_resolve(base_dir, file)
    # Idempotent: if the file is already gone we still call into the service
    # so any orphan annotation companion gets cleaned up.
    service = DiscardService()
    report = service.discard(file_path, base=base)
    logger.info(
        "discard endpoint: %s (deleted_file=%s, annotation_deleted=%s, count=%d)",
        file_path.name,
        report.deleted_file,
        report.annotation_deleted,
        report.annotation_count,
    )

    response = RedirectResponse("/robin", status_code=303)
    if nakama_auth:
        response.set_cookie("nakama_auth", nakama_auth, httponly=True)
    return response


_BILINGUAL_SUFFIX = "-bilingual.md"
_FULLTEXT_STATUS_RE = re.compile(r"^fulltext_status:\s*\S+\s*$", re.MULTILINE)
_BILINGUAL_FRONTMATTER = (
    "---\n"
    'title: "{title} — 雙語閱讀版"\n'
    'source: "{source}"\n'
    'original_url: "{source}"\n'
    "source_type: {source_type}\n"
    "content_nature: {content_nature}\n"
    "fulltext_status: translated\n"
    "fulltext_layer: {layer}\n"
    'fulltext_source: "{fulltext_source}"\n'
    "bilingual: true\n"
    'derived_from: "{inbox_rel}/{stem}.md"\n'
    "---\n\n"
)


def _bilingual_path_for(source_path: Path) -> Path:
    """Return the ``-bilingual.md`` sibling path for a Slice 3 inbox source.

    Idempotent for already-bilingual inputs: re-translating a path that
    already ends in ``-bilingual.md`` returns the SAME path (defends
    against a UI bug where the bilingual reader re-posts its own filename).
    """
    if source_path.name.endswith(_BILINGUAL_SUFFIX):
        return source_path
    return source_path.with_name(source_path.stem + _BILINGUAL_SUFFIX)


def _flip_status_to_translated(source_path: Path) -> None:
    """Mutate ``fulltext_status`` in the source frontmatter to ``translated``.

    Targeted regex replace on the single status line — keeps the rest of
    the YAML block (and the markdown body) byte-for-byte identical so
    annotation references that were anchored to the body still resolve.
    Silent no-op if the file lacks the field (manual drops, legacy
    placeholders) — we don't synthesise a status retroactively.
    """
    try:
        text = read_text(source_path)
    except OSError:
        logger.exception("could not read source for status flip: %s", source_path)
        return
    new_text, count = _FULLTEXT_STATUS_RE.subn("fulltext_status: translated", text, count=1)
    if count == 0:
        logger.info("no fulltext_status field to flip in %s — skipping", source_path.name)
        return
    source_path.write_text(new_text, encoding="utf-8")


def _flip_status_to_translating(source_path: Path) -> None:
    """Mutate ``fulltext_status`` in the source frontmatter to ``translating``.

    Mirror of :func:`_flip_status_to_translated`. The ``translating`` state
    is a transient intermediate marker (``ready`` → ``translating`` →
    ``translated``) that the inbox row can render so 修修 sees the file is
    in flight rather than (a) being dumped onto a 404 bilingual reader page
    or (b) clicking 「翻譯」 a second time. The BG task flips it forward
    to ``translated`` on completion via :func:`_flip_status_to_translated`,
    so a crash mid-translate leaves the row stuck on ``translating`` —
    intentional surface so the user can notice + retry rather than the row
    silently snapping back to ``ready`` and hiding the failure.

    Silent no-op if the file lacks the field — same contract as the
    ``translated`` flipper.
    """
    try:
        text = read_text(source_path)
    except OSError:
        logger.exception("could not read source for status flip: %s", source_path)
        return
    new_text, count = _FULLTEXT_STATUS_RE.subn("fulltext_status: translating", text, count=1)
    if count == 0:
        logger.info("no fulltext_status field to flip in %s — skipping", source_path.name)
        return
    source_path.write_text(new_text, encoding="utf-8")


def _translate_in_background(
    *,
    source_path: Path,
    bilingual_path: Path,
) -> None:
    """BackgroundTask body: run translate_document → write bilingual.md → flip status.

    On translator failure we do NOT write a partial bilingual file — the
    user can still read the original under the same inbox row.

    Thread-local agent attribution: FastAPI BackgroundTasks run in a
    threadpool that does NOT inherit the request handler's
    :mod:`shared.llm_context` ``_local``. Setting agent here (rather than
    in :func:`translate`) is what makes cost rows + ``api_calls.agent``
    say ``"robin"`` instead of ``"unknown"`` for translator LLM calls.
    """
    set_current_agent("robin")
    try:
        content = read_text(source_path)
    except OSError:
        logger.exception("translate BG: could not read source %s", source_path)
        return
    fm, body = extract_frontmatter(content)
    raw_md = body or content

    try:
        bilingual_md = translate_document(raw_md)
    except Exception:  # noqa: BLE001 — never let a BackgroundTask raise
        logger.exception("translate BG crashed for %s", source_path.name)
        return

    title = str(fm.get("title", source_path.stem) or source_path.stem)
    source_url = str(fm.get("original_url", fm.get("source", "")) or "")
    source_type = str(fm.get("source_type", "article") or "article")
    content_nature = str(fm.get("content_nature", "popular_science") or "popular_science")
    layer = str(fm.get("fulltext_layer", "readability") or "readability")
    fulltext_source = str(fm.get("fulltext_source", "Readability") or "Readability")

    frontmatter = _BILINGUAL_FRONTMATTER.format(
        title=title.replace('"', '\\"'),
        source=source_url.replace('"', '\\"'),
        source_type=source_type,
        content_nature=content_nature,
        layer=layer,
        fulltext_source=fulltext_source.replace('"', '\\"'),
        stem=source_path.stem,
        inbox_rel=_inbox_rel(),
    )
    bilingual_path.write_text(frontmatter + bilingual_md, encoding="utf-8")
    _flip_status_to_translated(source_path)
    logger.info("translate BG complete: %s", bilingual_path.name)


@robin_router.post("/translate")
async def translate(
    background_tasks: BackgroundTasks,
    file: str,
    nakama_auth: str | None = Cookie(None),
):
    """Trigger on-demand translation of an inbox source (Slice 3, issue #354).

    Flow (PRD docs/plans/2026-05-04-stage-1-ingest-unify.md §Pipeline / API):

    1. Auth gate.
    2. Validate ``file`` (markdown only, no path traversal).
    3. Short-circuit: if ``{stem}-bilingual.md`` already exists, redirect
       straight to the reader without scheduling a BG task — PRD
       §Pipeline / API "短路條件" / acceptance #6.
    4. Else flip the source row to ``fulltext_status: translating``,
       schedule ``_translate_in_background``, and redirect back to the
       Inbox (``/robin``) — NOT ``/read?file={stem}-bilingual.md``.

    Why the redirect target is the Inbox and not the bilingual reader:
    translation takes ~3min on a long article; redirecting straight to
    ``/read?file={stem}-bilingual.md`` raced the BG write and 404'd
    every long article (BMJ Medicine reproduction 2026-05-04). Sending
    the user back to the Inbox lets them refresh and click 「閱讀」 once
    the bilingual file exists. Costs one extra click but trades a 100%
    failure mode for a 0% one.

    The BG task writes ``Inbox/web/{stem}-bilingual.md`` and mutates the
    source frontmatter to ``fulltext_status: translated``. On translator
    crash the bilingual file is never written; the source row is left in
    ``translating`` so the failure is visible (mirror of the
    "no silent fallback to raw" choice in ``_translate_in_background``).
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login", status_code=302)

    inbox = _get_inbox()
    source_path = safe_resolve(inbox, file)
    if not source_path.exists():
        raise HTTPException(404, detail=f"找不到檔案：{file}")
    if source_path.suffix.lower() != ".md":
        raise HTTPException(400, detail="只有 markdown 檔案能翻譯")

    bilingual_path = _bilingual_path_for(source_path)
    if bilingual_path.exists():
        logger.info("translate short-circuit (bilingual exists): %s", bilingual_path.name)
        response = RedirectResponse(f"/robin/read?file={bilingual_path.name}", status_code=303)
        if nakama_auth:
            response.set_cookie("nakama_auth", nakama_auth, httponly=True)
        return response

    # Flip BEFORE scheduling so the source frontmatter reflects "in flight"
    # the moment the user is redirected back. Doing it inside the BG body
    # would leave a window where the row still reads ``ready`` while the
    # translate button is being processed → looks idle, invites a second
    # click.
    _flip_status_to_translating(source_path)

    background_tasks.add_task(
        _translate_in_background,
        source_path=source_path,
        bilingual_path=bilingual_path,
    )
    response = RedirectResponse("/robin", status_code=303)
    if nakama_auth:
        response.set_cookie("nakama_auth", nakama_auth, httponly=True)
    return response


@router.post("/start")
async def start(
    filename: str = Form(...),
    source_type: str = Form("article"),
    content_nature: str = Form("popular_science"),
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return RedirectResponse("/login", status_code=302)

    inbox = _get_inbox()
    file_path = safe_resolve(inbox, filename)
    if not file_path.exists():
        raise HTTPException(404, detail=f"找不到檔案：{filename}")

    raw_dir = SOURCE_TYPE_TO_RAW_DIR.get(source_type, "Articles")
    raw_dest = get_vault_path() / "KB" / "Raw" / raw_dir / filename
    raw_dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(file_path, raw_dest)

    sid = _new_session(
        step="summarizing",
        file_name=filename,
        file_path=str(file_path),
        raw_path=str(raw_dest),
        source_type=source_type,
        content_nature=content_nature,
        summary_body="",
        summary_path="",
        plan={"concepts": [], "entities": []},
        error="",
    )

    response = RedirectResponse("/processing", status_code=302)
    response.set_cookie("robin_session", sid, httponly=True)
    if nakama_auth:
        response.set_cookie("nakama_auth", nakama_auth, httponly=True)
    return response


# YouTube video id：通常 11 碼 [A-Za-z0-9_-]，放寬到 64 以防格式變動。用來擋
# 路徑穿越——video_id 來自表單，會直接組進 KB/Raw/Videos/{id}.vtt 路徑。
_VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


@router.post("/start-video")
async def start_video(
    video_id: str = Form(...),
    source_type: str = Form("video"),
    content_nature: str = Form("popular_science"),
    nakama_auth: str | None = Cookie(None),
):
    """影片 ingest 入口（Centaur route E）。

    逐字稿已由 watchlist confirm 落在 KB/Raw/Videos/{id}.vtt（canonical，ADR-046），
    不像文章從 Inbox 複製進來。故這裡不複製、不刪除原檔：raw_path 直接指向逐字稿，
    file_path 留空（executing 階段不回收它），keep_raw=True（cancel 階段也不回收）。
    後續走與文章相同的 /processing → SSE 自動流程（摘要→概念→寫入→開卡建議），
    無中途 HITL gate（ADR-043）。
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login", status_code=302)

    if not _VIDEO_ID_RE.fullmatch(video_id):
        raise HTTPException(400, detail=f"無效的 video_id：{video_id}")

    # 優先吃清理過的 .md（人讀逐字稿，已是乾淨 prose + frontmatter 帶真標題）；
    # 沒有才退回 .vtt（ingest 端會即時 webvtt_to_prose）。
    videos_dir = get_vault_path() / "KB" / "Raw" / "Videos"
    raw_md = videos_dir / f"{video_id}.md"
    raw_path = raw_md if raw_md.exists() else videos_dir / f"{video_id}.vtt"
    if not raw_path.exists():
        raise HTTPException(404, detail=f"找不到影片逐字稿：{video_id}")

    sid = _new_session(
        step="summarizing",
        file_name=f"{video_id}.vtt",
        file_path="",  # 無 Inbox 來源檔 → executing 不回收原檔
        raw_path=str(raw_path),
        keep_raw=True,  # canonical 逐字稿，cancel 不回收
        source_type=source_type,
        content_nature=content_nature,
        annotation_slug=f"youtube_{video_id}",
        summary_body="",
        summary_path="",
        plan={"concepts": [], "entities": []},
        error="",
    )

    response = RedirectResponse("/processing", status_code=302)
    response.set_cookie("robin_session", sid, httponly=True)
    if nakama_auth:
        response.set_cookie("nakama_auth", nakama_auth, httponly=True)
    return response


@router.post("/start-book")
async def start_book(
    book_id: str = Form(...),
    content_nature: str = Form("popular_science"),
    nakama_auth: str | None = Cookie(None),
):
    """書本 ingest 入口（Centaur route B，同步）。

    EPUB → 攤平文字 → KB/Raw/Books/{slug}.md（``prepare_book_raw``），再走與文章/影片
    相同的 /processing → SSE 自動流程（摘要→概念→寫入→開卡建議）。3–5 分鐘 + 進度條，
    取代舊的 ingest 佇列 + cron consumer（修修回饋：不想為書本多一個排程）。

    annotation_slug=book_id：executing 完成後從整本劃線提案永久卡
    （``collect_source_items(book_id)``）。file_path 留空、keep_raw=True：KB/Raw/Books
    是衍生檔（可由 EPUB 重生），cancel / executing 都不回收。
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login", status_code=302)

    try:
        raw_path = await asyncio.to_thread(prepare_book_raw, book_id)
    except LookupError:
        raise HTTPException(404, detail=f"找不到書本：{book_id}") from None
    except EPUBTextError as exc:
        raise HTTPException(422, detail=f"這本書無法抽取文字：{exc}") from exc

    sid = _new_session(
        step="summarizing",
        file_name=Path(raw_path).name,
        file_path="",  # 無 Inbox 來源檔 → executing 不回收原檔
        raw_path=str(raw_path),
        keep_raw=True,  # KB/Raw/Books 衍生檔，cancel 不回收
        source_type="book",
        content_nature=content_nature,
        annotation_slug=book_id,  # 整本劃線提案用（collect_source_items）
        summary_body="",
        summary_path="",
        plan={"concepts": [], "entities": []},
        error="",
    )

    response = RedirectResponse("/processing", status_code=302)
    response.set_cookie("robin_session", sid, httponly=True)
    if nakama_auth:
        response.set_cookie("nakama_auth", nakama_auth, httponly=True)
    return response


@router.post("/cancel")
async def cancel(
    robin_session: str | None = Cookie(None),
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return RedirectResponse("/login", status_code=302)

    sess = _get_session(robin_session)
    if sess:
        sess["step"] = "cancelled"
        # 清理已複製到 KB/Raw 的檔案（若尚在摘要階段，尚未產出任何 Wiki 頁面）
        raw_path = Path(sess.get("raw_path", ""))
        # keep_raw（影片 ingest）：raw_path 指向 canonical 逐字稿
        # KB/Raw/Videos/{id}.vtt，cancel 不可回收（它不是 Inbox 複製的拋棄檔）。
        if raw_path.exists() and not sess.get("summary_path") and not sess.get("keep_raw"):
            _send_to_recycle_bin(raw_path)
            logger.info(f"Cancel: 已清理 {raw_path}")

    response = RedirectResponse("/robin", status_code=302)
    response.delete_cookie("robin_session")
    return response


@router.get("/processing", response_class=HTMLResponse)
async def processing(
    request: Request,
    robin_session: str | None = Cookie(None),
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return RedirectResponse("/login", status_code=302)
    sess = _get_session(robin_session)
    if not sess:
        return RedirectResponse("/robin", status_code=302)

    step_labels = {
        "summarizing": "Robin 正在閱讀文件並產出摘要...",
        "planning": "Robin 正在分析概念與實體...",
        "executing": "Robin 正在寫入 Wiki 頁面...",
    }
    label = step_labels.get(sess["step"], "處理中...")
    return templates.TemplateResponse(
        request,
        "processing.html",
        {
            "session_id": robin_session,
            "label": label,
            "asset_version": _SHOSHO_ASSET_VERSION,
        },
    )


def _read_ingest_source(raw_path: Path) -> tuple[str, str, str]:
    """Resolve the ``(title, author, body)`` the summarizer will actually process for
    a raw file. Mirrors the summarizing-step resolution (``.md`` → strip frontmatter,
    ``.vtt`` → prose) so the pre-ingest time estimate sees the exact same text the
    ingest will. One helper → estimate and ingest never drift."""
    content = read_text(raw_path)
    title = raw_path.stem
    author = ""
    if raw_path.suffix == ".md":
        fm, body = extract_frontmatter(content)
        title = fm.get("title", title)
        author = fm.get("author", "")
        content = body if body else content
    elif raw_path.suffix.lower() == ".vtt":
        content = webvtt_to_prose(content) or content
    return title, author, content


@robin_router.get("/estimate")
async def estimate_ingest(
    source_type: str,
    source_id: str,
    nakama_auth: str | None = Cookie(None),
):
    """按 Ingest 前的時長預估（餵確認框）。依 ``source_type`` 解析「摘要實際會吃到的文字」
    字數 → 段數 → 時間範圍。唯讀:書本走 ``extract_book_text_info``(不寫 KB/Raw,使用者
    還沒確認)。回傳 JSON 給 ingest-confirm.js。

    書本超過 ``shared.book_raw`` 的字元上限會被截斷 → 回 ``truncated=True`` +
    ``full_char_count``（截斷前原長度），``detail`` 加註只讀前幾 %，確認框顯示警示。
    非書本來源不截斷：``truncated=False``、``full_char_count == char_count``。
    """
    if not check_auth(nakama_auth):
        raise HTTPException(403)

    truncated = False
    full_char_count: int | None = None
    try:
        if source_type == "book":
            info = await asyncio.to_thread(extract_book_text_info, source_id)
            text = info.text
            truncated = info.truncated
            full_char_count = info.full_char_count
        elif source_type == "video":
            videos_dir = get_vault_path() / "KB" / "Raw" / "Videos"
            raw_md = videos_dir / f"{source_id}.md"
            raw = raw_md if raw_md.exists() else videos_dir / f"{source_id}.vtt"
            if not raw.exists():
                raise HTTPException(404, detail=f"找不到影片逐字稿：{source_id}")
            _title, _author, text = await asyncio.to_thread(_read_ingest_source, raw)
        else:  # article / paper：Inbox 檔
            raw = safe_resolve(_get_inbox(), source_id)
            if not raw.exists():
                raise HTTPException(404, detail=f"找不到檔案：{source_id}")
            _title, _author, text = await asyncio.to_thread(_read_ingest_source, raw)
    except LookupError:
        raise HTTPException(404, detail=f"找不到書本：{source_id}") from None
    except EPUBTextError as exc:
        raise HTTPException(422, detail=f"這本書無法抽取文字：{exc}") from exc

    char_count = len(text)
    if full_char_count is None:
        full_char_count = char_count
    n_chunks = 1
    if char_count > pipeline.LARGE_DOC_THRESHOLD:
        from agents.robin.chunker import chunk_document

        n_chunks = len(await asyncio.to_thread(chunk_document, text))

    est = estimate_ingest_seconds(char_count, n_chunks=n_chunks)
    size = f"{char_count / 10000:.1f} 萬字" if char_count >= 10000 else f"{char_count} 字"
    detail = f"{size}，分 {n_chunks} 段" if est["is_large"] else size
    read_percent = 100
    if truncated:
        # 無條件捨去：寧可說「只讀前 76%」也不要四捨五入成看起來沒差的數字。
        read_percent = char_count * 100 // full_char_count
        detail += f"（超過上限，只讀前 {read_percent}%）"
    return {
        "ok": True,
        "char_count": char_count,
        "full_char_count": full_char_count,
        "truncated": truncated,
        "read_percent": read_percent,
        "n_chunks": est["n_chunks"],
        "is_large": est["is_large"],
        "low_seconds": est["low_seconds"],
        "high_seconds": est["high_seconds"],
        "time_label": est["time_label"],
        "detail": detail,
    }


# 整本提案 P-1 prompt 的範圍說明（「這個來源（整本書）的全部閱讀痕跡」）。
_PROPOSE_SCOPE_LABELS = {
    "book": "整本書",
    "video": "整支影片",
    "article": "整篇文章",
    "paper": "整篇論文",
}


async def _propose_source_cards(annotation_slug: str, source_type: str = "") -> bool:
    """Ingest 完成「當下」：從這個來源的劃線生永久卡候選 → 寫進收件匣（KB Review 顯示）。

    取代舊「隔天每日流才提案書本」的時間差（修修回饋 item 6）。三來源共用：書
    slug=book_id、影片 slug=youtube_{id}、文章通常無 annotation 檔 → 回 False（KB
    Review 退回 adhoc 開卡）。Best-effort——提案失敗不沉已完成的 ingest；回傳是否有候選。

    整本的全部劃線都要看過：書本不進每日流、沒有「明天」，所以不套每日流的 7 張上限，
    改走 ``build_source_candidates``（分批 P-1 + 跨批去重）。
    """
    if not annotation_slug:
        return False
    try:
        from agents.robin.daily_review import (  # noqa: PLC0415
            _local_today,
            _now,
            _read_index_text,
            build_source_candidates,
            collect_source_items,
        )
        from shared import candidate_inbox  # noqa: PLC0415

        vault = get_vault_path()
        items = await asyncio.to_thread(collect_source_items, vault, slug=annotation_slug)
        if not items:
            return False
        index_text = await asyncio.to_thread(_read_index_text, vault)
        scope_label = _PROPOSE_SCOPE_LABELS.get(source_type, "整個來源")
        cards, warnings = await asyncio.to_thread(
            build_source_candidates, items, index_text, scope_label=scope_label
        )
        for w in warnings:
            logger.warning("ingest 完成提案（%s）：%s", annotation_slug, w)
        today_iso = _local_today(_now()).isoformat()
        produced = False
        for card in cards:
            candidate_inbox.upsert_candidate(card, today=today_iso)
            produced = True
        return produced
    except Exception:  # noqa: BLE001 — 提案 best-effort，不沉已完成的 ingest
        logger.exception("ingest 完成提案失敗：%s", annotation_slug)
        return False


@robin_router.get("/events/{session_id}")
async def events(session_id: str, nakama_auth: str | None = Cookie(None)):
    if not check_auth(nakama_auth):
        raise HTTPException(403)

    sess = _get_session(session_id)
    if not sess:
        raise HTTPException(404)

    async def generate():
        # 自動化 ingest（ADR-043 Stage-3 脊椎）：摘要 → 概念 → 寫入 → 開卡建議，一條
        # 連線跑完不停。舊「審摘要 / 逐一核准概念」兩個 HITL gate 已移除——概念是 Robin
        # 的機器腦（自動寫候選），人的介入點移到 KB Review 親手寫永久卡。step 仍持久化於
        # session：連線中斷重連時從正確階段續跑（每階段先 emit phase 重新同步進度條）。
        try:
            while True:
                step = sess["step"]

                if step == "cancelled":
                    yield sse("done", {"redirect": "/robin"})
                    return

                if step == "summarizing":
                    yield sse("phase", {"step": 1, "total": 4})
                    yield sse("status", {"msg": "Robin 正在閱讀文件..."})

                    raw = Path(sess["raw_path"])
                    title, author, content = _read_ingest_source(raw)
                    sess["_title"] = title
                    sess["_author"] = author
                    sess["_content"] = content

                    is_large = len(content) > pipeline.LARGE_DOC_THRESHOLD
                    n_chunks = 1
                    if is_large:
                        from agents.robin.chunker import chunk_document

                        n_chunks = len(chunk_document(content))
                        yield sse(
                            "status",
                            {
                                "msg": f"偵測到大文件（{len(content):,} 字），"
                                f"將分 {n_chunks} 段 Map-Reduce 摘要，請耐心等候..."
                            },
                        )
                    else:
                        yield sse("status", {"msg": "正在呼叫 Claude 產出摘要（約 10-30 秒）..."})

                    # 開工就把預估時長推給進度頁（與按 Ingest 前確認框同一個 helper，數字一致），
                    # 進度條據此抓節奏、底下顯示「預計 約 N 分鐘」。is_server_available() 是同步
                    # 網路探測 → to_thread 不擋事件迴圈。
                    est = await asyncio.to_thread(estimate_ingest_seconds, len(content), n_chunks)
                    yield sse(
                        "estimate",
                        {
                            "low": est["low_seconds"],
                            "high": est["high_seconds"],
                            "n_chunks": est["n_chunks"],
                            "is_large": est["is_large"],
                            "label": est["time_label"],
                        },
                    )

                    # 大文件 map-reduce 摘要可達數分鐘（13 萬字的書 ≈ 7 段、~5 分鐘）。這期間若
                    # SSE 靜默 >~100s，反向代理（Cloudflare / nginx idle timeout）會切線、前端
                    # 誤判 fatal。摘要丟背景 task：progress_cb 把「第 i/N 段」經 thread-safe
                    # queue 即時推回 → progress 事件餵進度條；無進度時每 _SSE_HEARTBEAT_SECONDS
                    # 送 status heartbeat 保活。task 完成才取結果（例外照樣往上拋 → except）。
                    progress_q: queue.Queue = queue.Queue()
                    summary_task = asyncio.ensure_future(
                        asyncio.to_thread(
                            pipeline._generate_summary,
                            content=content,
                            title=title,
                            author=author,
                            source_type=sess["source_type"],
                            content_nature=sess.get("content_nature", ""),
                            progress_cb=lambda done, total, heading="": progress_q.put(
                                (done, total, heading)
                            ),
                        )
                    )
                    # 短輪詢（≤3s）讓「第 i/N 段」進度即時送出；heartbeat 仍以
                    # _SSE_HEARTBEAT_SECONDS（依經過時間）為準，兩者解耦。
                    poll_timeout = min(3.0, _SSE_HEARTBEAT_SECONDS)
                    last_emit = time.monotonic()
                    while not summary_task.done():
                        done_set, _ = await asyncio.wait({summary_task}, timeout=poll_timeout)
                        drained = False
                        while True:
                            try:
                                done_n, total_n, heading_n = progress_q.get_nowait()
                            except queue.Empty:
                                break
                            drained = True
                            yield sse("progress", {"step": 1, "done": done_n, "total": total_n})
                            label = f"讀完第 {done_n}/{total_n} 段"
                            if heading_n:
                                label += f"：{heading_n}"
                            yield sse("status", {"msg": label})
                        now = time.monotonic()
                        if drained:
                            last_emit = now
                        elif not done_set and now - last_emit >= _SSE_HEARTBEAT_SECONDS:
                            yield sse(
                                "status",
                                {"msg": "Robin 仍在閱讀（大文件分段摘要中，請稍候）..."},
                            )
                            last_emit = now
                    summary = summary_task.result()
                    # 收尾把最後一段（done == total）的進度也補送出去。
                    while True:
                        try:
                            done_n, total_n, heading_n = progress_q.get_nowait()
                        except queue.Empty:
                            break
                        yield sse("progress", {"step": 1, "done": done_n, "total": total_n})
                        label = f"讀完第 {done_n}/{total_n} 段"
                        if heading_n:
                            label += f"：{heading_n}"
                        yield sse("status", {"msg": label})
                    sess["summary_body"] = summary

                    from datetime import date

                    from shared.obsidian_writer import write_page

                    slug = slugify(title)
                    summary_path = f"KB/Wiki/Sources/{slug}.md"
                    try:
                        raw_relative = str(Path(sess["raw_path"]).relative_to(get_vault_path()))
                    except ValueError:
                        raw_relative = str(Path(sess["raw_path"]))

                    await asyncio.to_thread(
                        write_page,
                        summary_path,
                        {
                            "title": title,
                            "type": "source",
                            "status": "draft",
                            "created": str(date.today()),
                            "updated": str(date.today()),
                            "source_refs": [raw_relative],
                            "source_type": sess["source_type"],
                            "content_nature": sess.get("content_nature", "popular_science"),
                            # Source digest 是 AI 的綜整摘要，author 標 agent_robin
                            # （provenance 分離，Centaur 規格 §7 紅線 3）。原文作者另記在
                            # original_author，對齊 CLI pipeline agents/robin/ingest.py。
                            "author": "agent_robin",
                            "original_author": author,
                            "confidence": "medium",
                            "tags": [],
                            "related_pages": [],
                        },
                        summary,
                    )
                    sess["summary_path"] = summary_path
                    sess["step"] = "planning"
                    continue

                if step == "planning":
                    yield sse("phase", {"step": 2, "total": 4})
                    yield sse(
                        "status",
                        {
                            "msg": (
                                "Robin 正在分析概念與實體"
                                "（通常 20–60 秒，視知識庫規模與雲端負載）..."
                            )
                        },
                    )

                    plan = await asyncio.to_thread(
                        pipeline._get_concept_plan,
                        sess["summary_body"],
                        sess["summary_path"],
                        "",  # user_guidance：自動流程不再要求人類事先引導（ADR-043）
                        content_nature=sess.get("content_nature", ""),
                    )
                    sess["plan"] = plan or {"concepts": [], "entities": []}
                    # 工作記錄：把抽到的候選概念/實體用人話播報，讓使用者看到 Robin「想到什麼」。
                    _cs = sess["plan"].get("concepts", [])
                    _es = sess["plan"].get("entities", [])
                    if _cs or _es:
                        _parts = []
                        if _cs:
                            _names = "、".join(
                                (c.get("title") or c.get("slug") or "?") for c in _cs[:6]
                            )
                            _parts.append(f"{len(_cs)} 個概念：{_names}")
                        if _es:
                            _enames = "、".join((e.get("title") or "?") for e in _es[:4])
                            _parts.append(f"{len(_es)} 個實體：{_enames}")
                        yield sse("status", {"msg": "Robin 抽出候選 " + "；".join(_parts)})
                    else:
                        yield sse("status", {"msg": "這篇沒有夠強的概念候選，純摘要入庫"})
                    sess["step"] = "executing"
                    continue

                if step == "executing":
                    yield sse("phase", {"step": 3, "total": 4})
                    concepts = sess["plan"].get("concepts", [])
                    entities = sess["plan"].get("entities", [])
                    writes = sum(
                        1
                        for c in concepts
                        if c.get("action") in ("create", "update_merge", "update_conflict")
                    ) + len(entities)
                    noop_count = sum(1 for c in concepts if c.get("action") == "noop")
                    msg = f"Robin 正在寫入 {writes} 個 Wiki 頁面"
                    if noop_count:
                        msg += f"，並補充 {noop_count} 個既有頁面的引用"
                    yield sse("status", {"msg": msg + "..."})

                    # 工作記錄：逐頁播報要寫什麼（pre-announce，_execute_plan 隨後實際寫）。
                    _act_label = {
                        "create": "建立",
                        "update_merge": "合併既有",
                        "update_conflict": "標記衝突",
                        "noop": "補充引用",
                    }
                    for c in concepts:
                        _name = c.get("title") or c.get("slug") or "?"
                        _act = c.get("action", "create")
                        yield sse(
                            "status", {"msg": f"寫入概念：{_name}（{_act_label.get(_act, _act)}）"}
                        )
                    for e in entities:
                        yield sse("status", {"msg": f"寫入實體：{e.get('title') or '?'}"})

                    await asyncio.to_thread(
                        pipeline._execute_plan, sess["plan"], sess["summary_path"]
                    )

                    title = sess.get("_title", Path(sess["raw_path"]).stem)
                    slug = slugify(title)
                    await asyncio.to_thread(
                        pipeline._update_index, title, slug, sess["source_type"]
                    )
                    # Source 之外，這次寫出的 Concepts / Entities 也同步進 index.md
                    # （否則 index 兩區永遠 *(empty)*）。
                    await asyncio.to_thread(pipeline._index_plan_pages, sess["plan"])

                    # file_path 為空 = 無 Inbox 來源檔（影片 ingest）：raw_path 指向
                    # canonical 逐字稿，不可回收。只有文章 / Inbox 來源才清理原檔。
                    file_path = sess.get("file_path", "")
                    if file_path:
                        mark_file_processed(Path(file_path), "robin")
                        _send_to_recycle_bin(Path(file_path))

                    # 整本/整篇看完 → 當下從這個來源的劃線提案永久卡（取代隔天每日流的
                    # 書本提案，修修回饋 item 6：ingest 完成「當下」就看到開卡建議）。
                    # 文章從 Inbox 丟進來、沒劃線 → 無候選 → 退回 adhoc 開卡。
                    yield sse("phase", {"step": 4, "total": 4})
                    yield sse("status", {"msg": "正在整理開永久卡的建議..."})
                    produced = await _propose_source_cards(
                        sess.get("annotation_slug", ""), sess.get("source_type", "")
                    )

                    sess["source_slug"] = slug
                    if produced:
                        redirect = "/kb/review"
                    else:
                        from urllib.parse import quote  # noqa: PLC0415

                        redirect = f"/kb/review?open=adhoc&slug={quote(slug)}"
                    sess["final_redirect"] = redirect
                    sess["step"] = "done"
                    yield sse("done", {"redirect": redirect})
                    return

                if step == "done":
                    yield sse("done", {"redirect": sess.get("final_redirect", "/kb/review")})
                    return

                yield sse("error", {"msg": f"未知狀態：{step}"})
                return

        except Exception as e:
            logger.error(f"SSE error: {e}", exc_info=True)
            sess["step"] = "error"
            sess["error"] = str(e)
            yield sse("error", {"msg": str(e)})

    # no-store + X-Accel-Buffering:no → 叫 nginx 別緩衝這條 SSE（否則 heartbeat 卡在
    # 緩衝區出不去，保活失效）。Cache-Control 也擋中間層快取串流。
    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.post("/kb/research")
async def kb_research(
    query: str = Form(...),
    _auth=Depends(require_auth_or_key),
):
    """Search KB/Wiki for pages relevant to query."""
    results = await asyncio.to_thread(search_kb, query, get_vault_path())
    return {"results": results}


# ── ADR-035 PR1c-i — Watchlist ingestion (yt-dlp + cast form) ────────────────
#
# Two-step flow:
#   1. GET  /robin/watchlist/add          → URL-paste form
#   2. POST /robin/watchlist/add          → fetch metadata + caption (yt-dlp)
#                                           into tmp dir, render cast form
#   3. POST /robin/watchlist/add/confirm  → write manifest+vtt to vault,
#                                           redirect to reader (#762) or
#                                           list (#763); both 404 until
#                                           those PRs land — acceptable
#                                           since the lister already
#                                           surfaces the new entry.
#
# Auth: same Bridge HMAC cookie + login redirect pattern as the rest of
# this module (see ``read_source`` / ``translate``).


def _watchlist_youtube_root() -> Path:
    return get_vault_path() / "Watchlist" / "youtube"


def _watchlist_staging_root() -> Path:
    """Staging root for in-flight yt-dlp ingests. Lives OUTSIDE
    ``Watchlist/youtube/`` (PR #771 code-review finding #1) so the
    lister scan doesn't trip on a dot-prefixed dir as a malformed
    ``video_id`` and emit a spurious WARNING every pass.
    """
    return get_vault_path() / "Watchlist" / ".youtube_staging"


# Sweep staged-but-abandoned ingests older than this (seconds). Picked to
# match ``SESSION_TTL`` — once the session is gone the user can't confirm
# the staged content anyway, so the on-disk dir is dead weight (PR #771
# review finding #2).
_STAGING_ORPHAN_TTL = SESSION_TTL


def _sweep_orphan_staging() -> None:
    """Best-effort cleanup of ``.youtube_staging/{video_id}/`` dirs older
    than :data:`_STAGING_ORPHAN_TTL`. Called opportunistically from the
    ``/watchlist/add`` entry point so abandoned ingests don't accumulate
    forever. Silent on all ``OSError`` — this is housekeeping, not a
    hard invariant.
    """
    root = _watchlist_staging_root()
    if not root.is_dir():
        return
    cutoff = time.time() - _STAGING_ORPHAN_TTL
    try:
        children = list(root.iterdir())
    except OSError:  # pragma: no cover — defensive: race with concurrent cleanup
        return
    for child in children:
        try:
            if not child.is_dir() or child.stat().st_mtime > cutoff:
                continue
            for leftover in child.iterdir():
                try:
                    leftover.unlink()
                except OSError:  # pragma: no cover — defensive: locked / removed mid-loop
                    pass
            child.rmdir()
        except OSError:  # pragma: no cover — defensive: dir locked / removed mid-loop
            continue


@robin_router.get("/watchlist/add", response_class=HTMLResponse)
async def watchlist_add_form(request: Request, nakama_auth: str | None = Cookie(None)):
    """Render the URL-paste form (step 1)."""
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/robin/watchlist/add", status_code=302)
    return templates.TemplateResponse(
        request,
        "watchlist_add.html",
        {"asset_version": _SHOSHO_ASSET_VERSION, "error": None, "url": ""},
    )


@robin_router.post("/watchlist/add", response_class=HTMLResponse)
async def watchlist_add(
    request: Request,
    url: str = Form(...),
    nakama_auth: str | None = Cookie(None),
):
    """Fetch YT metadata + auto-caption, stash in session, render cast form.

    The caption VTT is downloaded into a per-session tmp dir under the
    vault root (``Watchlist/youtube/.staging/<sid>/``) so the confirm step
    can move it into the canonical entry directory atomically without
    re-hitting yt-dlp.
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login", status_code=302)

    def _err(msg: str) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "watchlist_add.html",
            {"asset_version": _SHOSHO_ASSET_VERSION, "error": msg, "url": url},
            status_code=400,
        )

    try:
        meta = await asyncio.to_thread(fetch_metadata, url)
    except InvalidYouTubeURL as exc:
        return _err(f"無法從這個 URL 解析出 YouTube video id：{exc}")
    except YtDlpError as exc:
        logger.warning(
            "watchlist add: yt-dlp metadata failed",
            extra={"category": "watchlist_add_metadata_failed", "stderr": exc.stderr},
        )
        return _err(
            f"yt-dlp 無法取得影片資訊（可能私人 / 地區封鎖 / 年齡限制）：{exc.stderr[:200]}"
        )

    # Staging dir: per-video so concurrent adds of different videos don't
    # collide. Reuse on retry (same video_id) is safe — fetch_caption
    # creates the dir if needed and overwrites existing vtt.
    # Opportunistic orphan sweep — keeps the staging tree bounded without
    # adding a separate cron / startup hook (PR #771 review finding #2).
    _sweep_orphan_staging()

    staging_root = _watchlist_staging_root() / meta.video_id
    try:
        vtt_path, lang = await asyncio.to_thread(fetch_caption, meta.video_id, staging_root)
    except NoCaptionAvailable:
        return _err(
            "這部影片沒有可用的 auto-caption（en / zh-Hant / zh-CN）。"
            "Phase 2 Local Whisper 上線後可手動補字幕。"
        )
    except YtDlpError as exc:
        logger.warning(
            "watchlist add: yt-dlp caption failed",
            extra={"category": "watchlist_add_caption_failed", "stderr": exc.stderr},
        )
        return _err(f"yt-dlp 抓字幕失敗：{exc.stderr[:200]}")

    # Stash the staging path + metadata in a session so the confirm step
    # doesn't have to re-fetch.
    sid = _new_session(
        step="watchlist_cast",
        video_id=meta.video_id,
        title=meta.title,
        channel=meta.channel,
        duration_s=meta.duration_s,
        url=meta.url,
        primary_lang=lang,
        staging_vtt=str(vtt_path),
    )

    response = templates.TemplateResponse(
        request,
        "watchlist_add_cast.html",
        {
            "asset_version": _SHOSHO_ASSET_VERSION,
            "video_id": meta.video_id,
            "title": meta.title,
            "channel": meta.channel,
            "duration_s": meta.duration_s,
            "url": meta.url,
            "primary_lang": lang,
        },
    )
    response.set_cookie("robin_watchlist_session", sid, httponly=True)
    if nakama_auth:
        response.set_cookie("nakama_auth", nakama_auth, httponly=True)
    return response


@robin_router.post("/watchlist/add/confirm")
async def watchlist_add_confirm(
    request: Request,
    robin_watchlist_session: str | None = Cookie(None),
    nakama_auth: str | None = Cookie(None),
):
    """Persist the staged ingest to ``Watchlist/youtube/{video_id}/``.

    Writes ``manifest.json`` (validated by :class:`YouTubeWatchlistEntry`)
    and moves the staged ``transcript.vtt`` into place. Then redirects to
    the reader detail page (PR #762; 404 until that lands — acceptable per
    issue #764 acceptance).
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login", status_code=302)

    sess = _get_session(robin_watchlist_session)
    if not sess or sess.get("step") != "watchlist_cast":
        return RedirectResponse("/robin/watchlist/add", status_code=303)

    form = await request.form()
    cast_raw = [str(v).strip() for v in form.getlist("cast")]
    cast = [name for name in cast_raw if name]  # drop blanks; empty list allowed

    video_id = str(sess["video_id"])
    # Defence-in-depth: video_id was validated at extraction time but the
    # session value is user-influenced via the cookie, so re-validate
    # before constructing any vault path. Mirrors the resolver's
    # ``_VALID_YOUTUBE_ID`` regex.
    if not re.fullmatch(r"[A-Za-z0-9_-]+", video_id):
        raise HTTPException(400, detail=f"不合法的 video_id：{video_id!r}")

    try:
        entry = YouTubeWatchlistEntry(
            video_id=video_id,
            title=str(sess["title"]),
            channel=str(sess["channel"]),
            url=str(sess["url"]),
            duration_s=int(sess["duration_s"]),
            primary_lang=str(sess["primary_lang"]),
            cast=cast,
            transcript_path="transcript.vtt",
            added_at=datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        )
    except Exception as exc:  # noqa: BLE001 — surface pydantic ValidationError as 400
        logger.warning(
            "watchlist confirm: entry validation failed",
            extra={"category": "watchlist_confirm_validation_failed", "err": str(exc)},
        )
        raise HTTPException(400, detail=f"watchlist entry 驗證失敗：{exc}") from exc

    entry_dir = _watchlist_youtube_root() / video_id
    entry_dir.mkdir(parents=True, exist_ok=True)

    # Transcript (raw content) lands in the unified raw layer
    # ``KB/Raw/Videos/{video_id}.vtt`` — alongside ``KB/Raw/Articles/`` — so
    # all three sources' raw content shares one home (ADR-046 Slice 0A). The
    # manifest (registry entry) stays under ``Watchlist/youtube/`` as the
    # "videos I've added" list. ``shutil.move`` falls back to copy+remove
    # across filesystems (e.g. tmp on a different device from vault).
    raw_videos_dir = get_vault_path() / "KB" / "Raw" / "Videos"
    raw_videos_dir.mkdir(parents=True, exist_ok=True)
    staged_vtt = Path(str(sess["staging_vtt"]))
    target_vtt = raw_videos_dir / f"{video_id}.vtt"
    if not staged_vtt.exists():
        raise HTTPException(500, detail="staged transcript missing — please re-add the URL")
    shutil.move(str(staged_vtt), str(target_vtt))

    manifest_path = entry_dir / "manifest.json"
    manifest_path.write_text(entry.model_dump_json(indent=2), encoding="utf-8")

    # 並排寫一份清理過的人讀逐字稿 KB/Raw/Videos/{id}.md（時間碼段落），同時是
    # /start-video ingest 的優先輸入。best-effort：render 失敗不該擋掉加片。
    try:
        write_video_transcript_md(get_vault_path(), video_id)
    except Exception as exc:  # noqa: BLE001 — transcript md 失敗不阻斷 watchlist add
        logger.warning(
            "transcript md render failed",
            extra={
                "category": "video_transcript_md_failed",
                "video_id": video_id,
                "err": str(exc),
            },
        )

    # Best-effort staging cleanup — remove the per-video staging dir if
    # empty (yt-dlp may have left other artefacts; ignore failures).
    staging_dir = _watchlist_staging_root() / video_id
    try:
        for leftover in staging_dir.iterdir():
            try:
                leftover.unlink()
            except OSError:  # pragma: no cover — defensive: file locked
                pass
        staging_dir.rmdir()
    except OSError:
        pass

    logger.info(
        "watchlist entry written",
        extra={
            "category": "watchlist_add_confirm",
            "video_id": video_id,
            "cast_count": len(cast),
            "primary_lang": entry.primary_lang,
        },
    )

    # Drop the session cookie + redirect to the reader detail page (or the
    # list view if/when reader lands). PR #762 / #763 will resolve these
    # 404s into real pages; until then the user lands on a 404 with a
    # known-good vault entry, which the lister surfaces.
    response = RedirectResponse(f"/robin/watchlist/{video_id}", status_code=303)
    response.delete_cookie("robin_watchlist_session")
    if nakama_auth:
        response.set_cookie("nakama_auth", nakama_auth, httponly=True)
    return response


# ── AV reader (ADR-035 PR1c-ii) ──────────────────────────────────────────────
# Registered AFTER the literal ``/watchlist/add`` + ``/watchlist/add/confirm``
# routes so FastAPI doesn't eat ``/watchlist/add`` with this parametric route.


@robin_router.get("/watchlist/{video_id}", response_class=HTMLResponse)
async def watch_video(
    request: Request,
    video_id: str,
    nakama_auth: str | None = Cookie(None),
):
    """Render the YouTube video reader for a watchlist entry.

    Read-only viewing — annotation save lands in PR2. The player is the
    YouTube IFrame API (ToS-compliant) per ADR-035 §Open question.
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login", status_code=302)

    try:
        rs = ReadingSourceRegistry().resolve(YouTubeKey(video_id))
    except ValueError:
        # Path-traversal alphabet or symlink-escape — treat as not-found
        # so the response shape stays uniform and the regex isn't leaked.
        raise HTTPException(404, detail=f"找不到影片：{video_id}")

    if rs is None or rs.kind != "youtube_video":
        raise HTTPException(404, detail=f"找不到影片：{video_id}")

    cues: list[dict] = []
    if rs.variants:
        transcript_path = get_vault_path() / rs.variants[0].path
        if transcript_path.is_file():
            cues = parse_webvtt(transcript_path.read_text(encoding="utf-8"))

    cast: list[str] = list(rs.cast) if rs.cast else []

    # ADR-035 PR2a: load existing annotations from ADR-017 store for the
    # bottom-left read-only list. The slug convention is
    # ``youtube_{video_id}`` (mirrors ``YouTubeKey.annotation_key``).
    # Items are shaped into a JS-friendly payload — only the fields needed
    # for the row markup + row-click seek are extracted; the on-disk v3
    # schema is the source of truth and is not leaked to the template.
    ann_store: AnnotationStore = get_annotation_store()
    ann_set = ann_store.load(rs.annotation_key)
    annotations: list[dict] = []
    if ann_set is not None:
        # Newest-first to match optimistic prepend on the client (PR2b
        # write flow). Store-side items are append-order (chronological);
        # we reverse here so reload and post-save renders agree.
        for item in reversed(ann_set.items):
            annotations.append(_video_annotation_row(item))
    # Cue index → has-any-mark, so the cue list can render the border-left
    # marker AND the lit ★. One mark per cue model means these collapse to
    # a single set.
    cue_marker_indices: set[int] = set()
    if annotations and cues:
        cue_starts = [c["start"] for c in cues]
        for ann in annotations:
            t = ann.get("start")
            if t is None:
                continue
            idx = _nearest_cue_index(cue_starts, t)
            if idx is not None:
                cue_marker_indices.add(idx)

    return templates.TemplateResponse(
        request,
        "av_reader.html",
        {
            "source": rs,
            "video_id": video_id,
            "channel": rs.metadata.get("channel", ""),
            "cast": cast,
            "cues": cues,
            "cues_json": json.dumps(cues, ensure_ascii=False),
            "annotations": annotations,
            "annotations_json": json.dumps(annotations, ensure_ascii=False),
            "cue_marker_indices": sorted(cue_marker_indices),
            "asset_version": _SHOSHO_ASSET_VERSION,
        },
    )


# ── Video annotation row shaping (ADR-035 PR2a + PR2b) ───────────────────────
# v3 annotation items carry ``speaker`` as of PR2b (cast chip selected at
# save). For row rendering we extract:
#   - start (float seconds)        → derived from ``cfi`` locator ``t=<start>[-<end>]``
#   - label (mm:ss)                → ``format_cue_label``
#   - excerpt (cue text snippet)
#   - note (annotation note / highlight body, or empty for highlight-only)
#   - speaker (cast chip; "" when unspecified)


_T_LOCATOR_RE = re.compile(r"t=([0-9]+(?:\.[0-9]+)?)(?:-([0-9]+(?:\.[0-9]+)?))?")


def _parse_t_locator(cfi: str | None) -> float | None:
    """Extract ``start`` seconds from an ADR-035 §D5 ``t=`` locator.

    Returns ``None`` if ``cfi`` is missing or not in the timestamp-range
    shape — callers fall back to rendering the row without a seek target.
    """
    if not cfi:
        return None
    m = _T_LOCATOR_RE.search(cfi)
    if not m:
        return None
    try:
        return float(m.group(1))
    except (TypeError, ValueError):
        return None


def _video_annotation_row(item) -> dict:
    """Shape a v3 annotation item for the read-only video annotation list."""
    cfi = getattr(item, "cfi", None)
    start = _parse_t_locator(cfi)
    excerpt = (getattr(item, "text_excerpt", "") or "").strip()
    if item.type == "highlight":
        # HighlightV3.text is the body — for a highlight-only the body
        # mirrors the excerpt, so we suppress the note field to avoid the
        # row reading "excerpt — excerpt".
        text = (getattr(item, "text", "") or "").strip()
        note = "" if text == excerpt else text
    elif item.type == "annotation":
        note = (getattr(item, "note", "") or "").strip()
    else:
        # ReflectionV3 — chapter-level; we still render it best-effort.
        note = (getattr(item, "body", "") or "").strip()
    label = format_cue_label(start) if start is not None else "--:--"
    # ADR-035 PR2b: ``speaker`` is now a first-class field on Highlight /
    # Annotation v3 items (cast chip selected at save). Existing items
    # default to ``""`` so the read-only display falls back to the
    # no-speaker row layout.
    return {
        "start": start,
        "label": label,
        "speaker": (getattr(item, "speaker", "") or "").strip(),
        "excerpt": excerpt,
        "note": note,
        "type": item.type,
        "created_at": getattr(item, "created_at", ""),
    }


def _nearest_cue_index(cue_starts: list[float], t: float, tol: float = 0.05) -> int | None:
    """Find the cue index whose start matches ``t`` within ``tol`` seconds.

    Cue boundaries are the natural anchor unit in ADR-035 §D5 (annotations
    are cue-boundary snapped at save time), so the 50ms tolerance only
    absorbs float drift from VTT re-parses. We deliberately return
    ``None`` when no cue is within tolerance — silently anchoring to a
    floor cue would mis-mark an unrelated row in the transcript when an
    annotation's locator is stale (e.g. transcript re-fetched after the
    annotation was written).
    """
    if not cue_starts:
        return None
    # Binary search for the predecessor (largest start ≤ t), then check
    # both that and the successor for a within-tolerance match.
    lo, hi = 0, len(cue_starts) - 1
    best = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        if cue_starts[mid] <= t:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    candidates = [best]
    if best + 1 < len(cue_starts):
        candidates.append(best + 1)
    for idx in candidates:
        if abs(cue_starts[idx] - t) <= tol:
            return idx
    return None


# ── Video annotation write flow (ADR-035 PR2b — issue #788) ──────────────────
#
# POST /robin/watchlist/{video_id}/annotation accepts a JSON body shaped by the
# av-reader editor (★ quick-highlight or N-key editor with note + cast chip)
# and persists a single v3 highlight or annotation item to the ADR-017 store
# under slug ``youtube_{video_id}``.
#
# The frontend handles UI state (mode machine, retarget, cancel); this route is
# the durability boundary. It is intentionally narrow: one cue range per call,
# no batch / replace / delete (PR2c #789).


class _VideoAnnotationCreate(BaseModel):
    """Request body for ``POST /robin/watchlist/{video_id}/annotation``.

    ``highlight`` distinguishes a ★ quick-highlight (``True``, ``note`` empty)
    from an N-key editor save (``False``, ``note`` non-empty). The server
    re-derives the discrimination from the actual ``note`` value so the
    on-disk shape is correct even if the client sends an inconsistent pair.
    ``speaker`` is optional and defaults to ``""`` (unspecified).
    """

    cue_start: float
    cue_end: float
    excerpt: str
    speaker: str = ""
    note: str = ""
    highlight: bool = True


def _format_t_locator(start: float, end: float) -> str:
    """Render the ADR-035 §D5 locator. Trailing ``.0`` is kept so a downstream
    regex (``_T_LOCATOR_RE``) parses both ``t=3-7`` and ``t=3.0-7.0`` symmetrically."""
    return f"t={start}-{end}"


@robin_router.post("/watchlist/{video_id}/annotation")
async def create_video_annotation(
    video_id: str,
    body: _VideoAnnotationCreate,
    background_tasks: BackgroundTasks,
    nakama_auth: str | None = Cookie(None),
):
    """Append a single annotation to ``KB/Annotations/youtube_{video_id}.md``.

    Returns ``{"annotation": <row dict>}`` shaped by ``_video_annotation_row``
    so the frontend can prepend the new row optimistically without a re-fetch.

    Errors:
    - 401 unauthenticated
    - 404 watchlist entry missing (resolver miss / invalid id)
    - 400 cue range invalid (end ≤ start, negative start) or excerpt blank
    """
    if not check_auth(nakama_auth):
        raise HTTPException(401, detail="未登入")

    # Defence-in-depth: ``video_id`` came in via the URL path — re-validate
    # against the resolver alphabet before touching the vault.
    if not re.fullmatch(r"[A-Za-z0-9_-]+", video_id):
        raise HTTPException(404, detail=f"找不到影片：{video_id}")

    try:
        rs = ReadingSourceRegistry().resolve(YouTubeKey(video_id))
    except ValueError:
        raise HTTPException(404, detail=f"找不到影片：{video_id}")
    if rs is None or rs.kind != "youtube_video":
        raise HTTPException(404, detail=f"找不到影片：{video_id}")

    # Range validation. Cue boundaries arrive from the JS layer and are
    # user-influenced via retarget; reject the obviously-wrong shapes
    # rather than silently writing bogus locators.
    if body.cue_start < 0 or body.cue_end <= body.cue_start:
        raise HTTPException(
            400, detail=f"cue range 不合法：start={body.cue_start} end={body.cue_end}"
        )
    excerpt = (body.excerpt or "").strip()
    if not excerpt:
        raise HTTPException(400, detail="excerpt 不可為空")

    note = (body.note or "").strip()
    speaker = (body.speaker or "").strip()
    # Server-side discrimination: a non-empty note flips the kind to
    # ``annotation`` regardless of the client's ``highlight`` flag — the
    # body fields differ between the two types so we don't want a malformed
    # ``HighlightV3`` (text empty) or ``AnnotationV3`` (note empty).
    is_annotation = bool(note)
    locator = _format_t_locator(body.cue_start, body.cue_end)

    if is_annotation:
        item = AnnotationV3(
            cfi=locator,
            text_excerpt=excerpt,
            note=note,
            speaker=speaker,
        )
    else:
        item = HighlightV3(
            cfi=locator,
            text_excerpt=excerpt,
            text=excerpt,  # highlight body mirrors the excerpt (PR2a convention)
            speaker=speaker,
        )

    store: AnnotationStore = get_annotation_store()
    slug = rs.annotation_key  # ``youtube_{video_id}``
    existing = store.load(slug)
    replaced = False
    if existing is None:
        ann_set = AnnotationSetV3(slug=slug, base="youtube", items=[item])
    else:
        ann_set = upgrade_to_v3(existing)
        # Upsert: one mark per cue, regardless of kind. If any item
        # already sits on this cue (within 50ms drift tolerance) — even
        # a different type — replace it in place. This is the "★ then
        # later add a note" merge model: starring then noting on the
        # same cue should produce a single annotation with the note,
        # not a highlight + annotation coexisting.
        tol = 0.05
        new_items: list = []
        for existing_item in ann_set.items:
            if not replaced:
                t = _parse_t_locator(getattr(existing_item, "cfi", None))
                if t is not None and abs(t - body.cue_start) <= tol:
                    new_items.append(item)
                    replaced = True
                    continue
            new_items.append(existing_item)
        if not replaced:
            new_items.append(item)
        ann_set.items = new_items
        ann_set.updated_at = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    store.save(ann_set)
    # ADR-046 Slice 0B: re-render the Literature Note after the save.
    background_tasks.add_task(_render_literature_in_background, slug)

    logger.info(
        "video annotation written",
        extra={
            "category": "video_annotation_create",
            "video_id": video_id,
            "type": item.type,
            "has_speaker": bool(speaker),
        },
    )

    return {"annotation": _video_annotation_row(item), "replaced": replaced}


@robin_router.delete("/watchlist/{video_id}/annotation")
async def delete_video_highlight(
    video_id: str,
    cue_start: float,
    background_tasks: BackgroundTasks,
    nakama_auth: str | None = Cookie(None),
):
    """Remove the mark anchored at ``cue_start`` for this video.

    One mark per cue (highlight or annotation). The star toggle treats
    them uniformly — clicking a lit star clears whatever is on that
    cue. Users who want to keep a note across a star-off should edit
    the note text instead (PR2c edit flow).

    Returns ``{"removed": <int>, "cue_start": <float>}``.

    Errors:
    - 401 unauthenticated
    - 404 watchlist entry missing
    - 400 cue_start negative
    """
    if not check_auth(nakama_auth):
        raise HTTPException(401, detail="未登入")

    if not re.fullmatch(r"[A-Za-z0-9_-]+", video_id):
        raise HTTPException(404, detail=f"找不到影片：{video_id}")
    if cue_start < 0:
        raise HTTPException(400, detail=f"cue_start 不合法：{cue_start}")

    try:
        rs = ReadingSourceRegistry().resolve(YouTubeKey(video_id))
    except ValueError:
        raise HTTPException(404, detail=f"找不到影片：{video_id}")
    if rs is None or rs.kind != "youtube_video":
        raise HTTPException(404, detail=f"找不到影片：{video_id}")

    store: AnnotationStore = get_annotation_store()
    slug = rs.annotation_key
    existing = store.load(slug)
    if existing is None:
        return {"removed": 0, "cue_start": cue_start}

    ann_set = upgrade_to_v3(existing)
    kept: list = []
    removed = 0
    tol = 0.05  # mirrors _nearest_cue_index drift tolerance
    for item in ann_set.items:
        t = _parse_t_locator(getattr(item, "cfi", None))
        if t is not None and abs(t - cue_start) <= tol:
            removed += 1
            continue
        kept.append(item)
    if removed > 0:
        ann_set.items = kept
        ann_set.updated_at = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        store.save(ann_set)
        # ADR-046 Slice 0B: re-render the Literature Note so deleted marks drop out.
        background_tasks.add_task(_render_literature_in_background, slug)

    logger.info(
        "video highlight removed",
        extra={
            "category": "video_annotation_delete",
            "video_id": video_id,
            "cue_start": cue_start,
            "removed": removed,
        },
    )
    return {"removed": removed, "cue_start": cue_start}


# ── Legacy redirects — root-prefix → /robin/* (R6) ───────────────────────────
# Per /architecture v2 R6: the 10 reader endpoints below were moved under the
# ``/robin/*`` prefix to teach correct Robin Knowledge-tier ownership. Legacy
# paths are preserved as 301 (GET, browser-cacheable) / 308 (POST, method+body
# preserving) redirects so in-flight bookmarks, fetch() calls, and form
# replays land at the new URL without downgrading to GET. Codex audit §1
# caveat: query-string shape is preserved (no path-segment slug migration).


@legacy_router.get("/read")
async def _legacy_read_redirect(request: Request):
    # 301 + preserve full query string (``file=...&base=...``). Codex §1: do
    # NOT rewrite into a path segment — that is a separate data-model ADR.
    qs = request.url.query
    target = "/robin/read" + (f"?{qs}" if qs else "")
    return RedirectResponse(target, status_code=301)


@legacy_router.get("/files/{path:path}")
async def _legacy_files_redirect(path: str):
    return RedirectResponse(f"/robin/files/{path}", status_code=301)


@legacy_router.get("/events/{session_id}")
async def _legacy_events_redirect(session_id: str):
    # SSE: EventSource follows 301 on the initial connection, so a legacy
    # ``/events/{sid}`` URL still resolves to the live stream at
    # ``/robin/events/{sid}``. Once the redirect is consumed the stream is
    # served by the canonical handler with no buffering wrapper.
    return RedirectResponse(f"/robin/events/{session_id}", status_code=301)


@legacy_router.post("/save-annotations")
async def _legacy_save_annotations_redirect():
    # 308 preserves method+body so the JSON POST replays at the new URL.
    return RedirectResponse("/robin/save-annotations", status_code=308)


@legacy_router.post("/sync-annotations/{slug}")
async def _legacy_sync_annotations_redirect(slug: str):
    return RedirectResponse(f"/robin/sync-annotations/{slug}", status_code=308)


@legacy_router.post("/mark-read")
async def _legacy_mark_read_redirect():
    return RedirectResponse("/robin/mark-read", status_code=308)


@legacy_router.get("/discard-info")
async def _legacy_discard_info_redirect(request: Request):
    qs = request.url.query
    target = "/robin/discard-info" + (f"?{qs}" if qs else "")
    return RedirectResponse(target, status_code=301)


@legacy_router.post("/discard")
async def _legacy_discard_redirect(request: Request):
    qs = request.url.query
    target = "/robin/discard" + (f"?{qs}" if qs else "")
    return RedirectResponse(target, status_code=308)


@legacy_router.post("/translate")
async def _legacy_translate_redirect(request: Request):
    qs = request.url.query
    target = "/robin/translate" + (f"?{qs}" if qs else "")
    return RedirectResponse(target, status_code=308)
