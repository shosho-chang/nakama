"""Tests for thousand_sunny.routers.books — Slice 1D Reader Web layer."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.shared._epub_fixtures import epub_clean, epub_with_script_tag


@pytest.fixture
def books_dir(tmp_path: Path, monkeypatch) -> Path:
    """Route NAKAMA_BOOKS_DIR to tmp so each test owns its fs slice."""
    d = tmp_path / "books"
    d.mkdir()
    monkeypatch.setenv("NAKAMA_BOOKS_DIR", str(d))
    return d


@pytest.fixture
def app_client(books_dir, monkeypatch):
    """TestClient against the real app (CSP middleware + books router + static mount)."""
    monkeypatch.delenv("WEB_PASSWORD", raising=False)
    monkeypatch.delenv("WEB_SECRET", raising=False)
    monkeypatch.delenv("DISABLE_ROBIN", raising=False)

    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.books as books_module

    importlib.reload(auth_module)
    importlib.reload(books_module)
    importlib.reload(app_module)

    return TestClient(app_module.app, follow_redirects=False), books_module


def _epub_upload(file_bytes: bytes, name: str = "book.epub"):
    return ("bilingual", (name, file_bytes, "application/epub+zip"))


# ---------------------------------------------------------------------------
# GET /robin/books
# ---------------------------------------------------------------------------


def test_books_library_empty(app_client):
    tc, _ = app_client
    r = tc.get("/robin/books")
    assert r.status_code == 200
    assert "text/html" in r.headers.get("content-type", "")
    assert "書架是空的" in r.text


def test_books_library_lists_inserted_book(app_client, books_dir):
    tc, _ = app_client
    blob = epub_clean()
    files = {"bilingual": ("c.epub", blob, "application/epub+zip")}
    data = {"book_id": "alpha", "title": "Alpha Book", "lang_pair": "en-zh"}
    r = tc.post("/robin/books/upload", data=data, files=files)
    assert r.status_code == 303

    r2 = tc.get("/robin/books")
    assert r2.status_code == 200
    assert "Alpha Book" in r2.text
    # bilingual-en-zh mode renders as the human-readable 「EN→中」 badge
    # (template fix in #569); the raw ``en-zh`` lang_pair string is only
    # surfaced in the DB row, not the rendered HTML.
    assert "EN→中" in r2.text


# ---------------------------------------------------------------------------
# GET /robin/books/upload
# ---------------------------------------------------------------------------


def test_books_upload_form_renders(app_client):
    tc, _ = app_client
    r = tc.get("/robin/books/upload")
    assert r.status_code == 200
    assert "上傳新書" in r.text
    assert 'name="bilingual"' in r.text
    assert 'name="original"' in r.text
    # Form fields the new UI no longer surfaces — verify they are gone so the
    # simplified contract stays simple.
    assert 'name="book_id"' not in r.text
    assert 'name="title"' not in r.text
    assert 'name="lang_pair"' not in r.text
    # Drag-and-drop bootstrap is served from origin (CSP-safe).
    assert "/static/book_upload.js" in r.text


# ---------------------------------------------------------------------------
# POST /robin/books/upload
# ---------------------------------------------------------------------------


def test_books_upload_happy_path(app_client, books_dir):
    tc, _ = app_client
    blob = epub_clean()
    files = {"bilingual": ("c.epub", blob, "application/epub+zip")}
    data = {"book_id": "happy-id", "title": "Happy Book", "lang_pair": "en-zh"}
    r = tc.post("/robin/books/upload", data=data, files=files)
    assert r.status_code == 303
    assert r.headers["location"] == "/robin/books/happy-id"

    stored = books_dir / "happy-id" / "bilingual.epub"
    assert stored.exists()
    assert stored.stat().st_size > 0

    from shared.book_storage import get_book

    row = get_book("happy-id")
    assert row is not None
    assert row.title == "Happy Book"
    assert row.lang_pair == "en-zh"
    assert row.book_version_hash and len(row.book_version_hash) == 64
    assert row.has_original is False


def test_books_upload_rejects_path_traversal_id(app_client):
    tc, _ = app_client
    blob = epub_clean()
    files = {"bilingual": ("c.epub", blob, "application/epub+zip")}
    data = {"book_id": "../etc", "title": "T", "lang_pair": "en-zh"}
    r = tc.post("/robin/books/upload", data=data, files=files)
    assert r.status_code == 400


def test_books_upload_rejects_empty_bilingual(app_client):
    tc, _ = app_client
    files = {"bilingual": ("empty.epub", b"", "application/epub+zip")}
    data = {"book_id": "empty-x", "title": "T", "lang_pair": "en-zh"}
    r = tc.post("/robin/books/upload", data=data, files=files)
    assert r.status_code == 400


def test_books_upload_sanitizes_script_tags(app_client, books_dir):
    tc, _ = app_client
    import io
    import zipfile

    blob = epub_with_script_tag()
    # Fixture sanity: the deflated zip still has <script> inside ch1.xhtml.
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        assert any(b"<script" in zf.read(n) for n in zf.namelist() if n.endswith(".xhtml"))

    files = {"bilingual": ("dirty.epub", blob, "application/epub+zip")}
    data = {"book_id": "dirty-id", "title": "Dirty", "lang_pair": "en-zh"}
    r = tc.post("/robin/books/upload", data=data, files=files)
    assert r.status_code == 303

    stored = books_dir / "dirty-id" / "bilingual.epub"
    assert stored.exists()
    raw = stored.read_bytes()
    # Sanitizer rebuilds the zip; <script> should not survive in any chapter.
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        for name in zf.namelist():
            if name.endswith(".xhtml"):
                assert b"<script" not in zf.read(name)


def test_books_upload_derives_book_id_from_epub_title_when_form_omits_it(app_client, books_dir):
    """Simplified UI sends only files; backend slugifies the EPUB title for book_id.

    EPUBSpec default title is "The Tracer" — slugify keeps the space → hyphen and
    preserves case, giving "The-Tracer".
    """
    tc, _ = app_client
    files = {"bilingual": ("c.epub", epub_clean(), "application/epub+zip")}

    r = tc.post("/robin/books/upload", files=files)
    assert r.status_code == 303
    assert r.headers["location"] == "/robin/books/The-Tracer"

    from shared.book_storage import get_book

    row = get_book("The-Tracer")
    assert row is not None
    assert row.title == "The Tracer"  # original title preserved on the row
    assert row.author == "Anon"
    assert row.lang_pair == "en-zh"
    assert (books_dir / "The-Tracer" / "bilingual.epub").exists()


def test_books_upload_falls_back_to_hash_id_when_title_missing(app_client, books_dir):
    """If the EPUB has no title at all, derive an id from book_version_hash."""
    from tests.shared._epub_fixtures import epub_minimal_metadata

    tc, _ = app_client
    files = {"bilingual": ("c.epub", epub_minimal_metadata(), "application/epub+zip")}

    r = tc.post("/robin/books/upload", files=files)
    assert r.status_code == 303
    location = r.headers["location"]
    assert location.startswith("/robin/books/")
    book_id = location[len("/robin/books/") :]
    # "Untitled" slugifies to "Untitled"; only when slugify returns empty (e.g. title
    # is whitespace or all-stripped chars) does the hash-prefixed id kick in. Both
    # shapes are valid, so accept either.
    assert book_id == "Untitled" or (book_id.startswith("book-") and len(book_id) == 17)


def test_books_upload_with_original(app_client, books_dir):
    tc, _ = app_client
    bi = epub_clean()
    en = epub_clean()
    files = {
        "bilingual": ("c.epub", bi, "application/epub+zip"),
        "original": ("o.epub", en, "application/epub+zip"),
    }
    data = {"book_id": "with-orig", "title": "With Original", "lang_pair": "en-zh"}
    r = tc.post("/robin/books/upload", data=data, files=files)
    assert r.status_code == 303
    assert (books_dir / "with-orig" / "original.epub").exists()

    from shared.book_storage import get_book

    row = get_book("with-orig")
    assert row is not None
    assert row.has_original is True


# ---------------------------------------------------------------------------
# Mode-aware upload — Phase 1 monolingual-zh pilot.
# ---------------------------------------------------------------------------


def test_upload_zh_epub_auto_detects_monolingual_zh(app_client, books_dir):
    """The simplified UI sends ``mode=auto`` (or omits the param, which
    defaults to ``auto``). Detection must read EPUB metadata.lang=zh-TW
    and store the book as monolingual-zh."""
    from tests.shared._epub_fixtures import epub_monolingual_zh

    tc, _ = app_client
    blob = epub_monolingual_zh()
    files = {"bilingual": ("zh.epub", blob, "application/epub+zip")}
    data = {"book_id": "zh-pilot-auto"}
    r = tc.post("/robin/books/upload", data=data, files=files)
    assert r.status_code == 303

    from shared.book_storage import get_book

    row = get_book("zh-pilot-auto")
    assert row is not None
    assert row.mode == "monolingual-zh"
    assert row.lang_pair == "zh-zh"
    assert row.has_original is False


def test_upload_zh_epub_without_metadata_lang_falls_back_to_body_sample(app_client, books_dir):
    """When EPUB metadata.lang is absent, the route extracts a body sample
    and falls back to ``shared.lang_detect``. zh body → monolingual-zh."""
    from tests.shared._epub_fixtures import epub_monolingual_zh

    tc, _ = app_client
    blob = epub_monolingual_zh(declare_lang=False)
    files = {"bilingual": ("zh-no-lang.epub", blob, "application/epub+zip")}
    data = {"book_id": "zh-body-fallback"}
    r = tc.post("/robin/books/upload", data=data, files=files)
    assert r.status_code == 303

    from shared.book_storage import get_book

    row = get_book("zh-body-fallback")
    assert row is not None
    assert row.mode == "monolingual-zh"


def test_upload_en_epub_resolves_to_bilingual_en_zh(app_client, books_dir):
    """Existing English-only upload path must keep its previous behaviour —
    ``mode=auto`` sees ``language=en`` and resolves to bilingual-en-zh."""
    tc, _ = app_client
    blob = epub_clean()  # EPUBSpec default language="en"
    files = {"bilingual": ("en.epub", blob, "application/epub+zip")}
    data = {"book_id": "en-default"}
    r = tc.post("/robin/books/upload", data=data, files=files)
    assert r.status_code == 303

    from shared.book_storage import get_book

    row = get_book("en-default")
    assert row is not None
    assert row.mode == "bilingual-en-zh"


def test_upload_explicit_mode_overrides_detection(app_client, books_dir):
    """Caller can pin ``mode=monolingual-zh`` even on an English EPUB —
    operator override path. Useful when metadata.lang is misleading."""
    tc, _ = app_client
    blob = epub_clean()  # English
    files = {"bilingual": ("forced.epub", blob, "application/epub+zip")}
    data = {"book_id": "forced-zh", "mode": "monolingual-zh"}
    r = tc.post("/robin/books/upload", data=data, files=files)
    assert r.status_code == 303

    from shared.book_storage import get_book

    row = get_book("forced-zh")
    assert row is not None
    assert row.mode == "monolingual-zh"


def test_upload_invalid_mode_value_returns_400(app_client):
    tc, _ = app_client
    blob = epub_clean()
    files = {"bilingual": ("c.epub", blob, "application/epub+zip")}
    data = {"book_id": "bad-mode", "mode": "klingon"}
    r = tc.post("/robin/books/upload", data=data, files=files)
    assert r.status_code == 400
    assert "invalid mode" in r.text


def test_upload_with_only_original_field_succeeds(app_client, books_dir):
    """Per PRD §4.5 S2: bilingual is optional. If only ``original`` is
    supplied, route promotes it into the bilingual slot so the Reader has
    a display copy, treats book as bilingual-only (has_original=False)."""
    tc, _ = app_client
    blob = epub_clean()
    files = {"original": ("only-orig.epub", blob, "application/epub+zip")}
    data = {"book_id": "orig-only"}
    r = tc.post("/robin/books/upload", data=data, files=files)
    assert r.status_code == 303

    # bilingual.epub slot should still exist (promoted from the original
    # bytes), so the Reader can render the book.
    assert (books_dir / "orig-only" / "bilingual.epub").exists()

    from shared.book_storage import get_book

    row = get_book("orig-only")
    assert row is not None
    # No paired original archived → has_original=False
    assert row.has_original is False


def test_upload_with_neither_field_returns_400(app_client):
    tc, _ = app_client
    r = tc.post("/robin/books/upload", data={"book_id": "ghost"})
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# GET /robin/books/{book_id}
# ---------------------------------------------------------------------------


def test_book_reader_404_when_missing(app_client):
    tc, _ = app_client
    r = tc.get("/robin/books/no-such-book")
    assert r.status_code == 404


def test_book_reader_200_when_exists(app_client):
    tc, _ = app_client
    blob = epub_clean()
    files = {"bilingual": ("c.epub", blob, "application/epub+zip")}
    data = {"book_id": "render-me", "title": "Render", "lang_pair": "en-zh"}
    tc.post("/robin/books/upload", data=data, files=files)

    r = tc.get("/robin/books/render-me")
    assert r.status_code == 200
    assert "Render" in r.text
    assert "foliate-view" in r.text
    # Reader bootstrap JS lives in /static/ (not inline) so CSP `script-src
    # 'self'` lets it execute. The reader module then imports the foliate-js
    # ESM entry from /vendor/foliate-js/.
    assert "/static/book_reader.js" in r.text


def test_book_reader_renders_keyboard_shortcuts_help(app_client):
    """The keyboard shortcut affordances (button in nav, help dialog) must
    survive future template refactors — the JS handler reaches into the DOM by
    id, so dropping these silently breaks Ctrl+B / ? / etc."""
    tc, _ = app_client
    blob = epub_clean()
    files = {"bilingual": ("c.epub", blob, "application/epub+zip")}
    data = {"book_id": "kbd-book", "title": "K", "lang_pair": "en-zh"}
    tc.post("/robin/books/upload", data=data, files=files)

    r = tc.get("/robin/books/kbd-book")
    assert r.status_code == 200
    # Nav button that opens the help dialog
    assert 'id="kbdHelpBtn"' in r.text
    # Help dialog itself
    assert 'id="kbdHelpDialog"' in r.text
    # Sentinel keymap entries — if any go missing the dialog has been gutted
    assert "Ctrl</kbd>+<kbd>B" in r.text  # highlight
    assert "Ctrl</kbd>+<kbd>I" in r.text  # annotation
    assert "Ctrl</kbd>+<kbd>M" in r.text  # reflection


# ---------------------------------------------------------------------------
# GET /robin/api/books/{id}/file
# ---------------------------------------------------------------------------


def test_api_book_file_returns_bilingual_bytes(app_client):
    tc, _ = app_client
    blob = epub_clean()
    files = {"bilingual": ("c.epub", blob, "application/epub+zip")}
    data = {"book_id": "fetch-me", "title": "Fetch", "lang_pair": "en-zh"}
    tc.post("/robin/books/upload", data=data, files=files)

    r = tc.get("/robin/api/books/fetch-me/file?lang=bilingual")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/epub+zip"
    # Sanitized blob is rebuilt so byte-equal to original is not guaranteed,
    # but it must be a valid zip with content.opf inside.
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        assert "META-INF/container.xml" in zf.namelist()


def test_api_book_file_en_404_when_no_original(app_client):
    tc, _ = app_client
    blob = epub_clean()
    files = {"bilingual": ("c.epub", blob, "application/epub+zip")}
    data = {"book_id": "no-orig", "title": "T", "lang_pair": "en-zh"}
    tc.post("/robin/books/upload", data=data, files=files)

    r = tc.get("/robin/api/books/no-orig/file?lang=en")
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# CSP middleware
# ---------------------------------------------------------------------------


def test_csp_header_present_on_books_routes(app_client):
    tc, _ = app_client
    r = tc.get("/robin/books")
    csp = r.headers.get("content-security-policy", "")
    assert csp, "CSP header missing on /robin/books"
    assert "script-src 'self'" in csp
    # foliate-js rewrites each chapter's stylesheet <link> to a blob: URL, so
    # style-src must allow blob: or the book renders with no publisher CSS and
    # <h6>-tagged headings collapse below body size. Regression guard.
    assert "style-src" in csp
    assert "blob:" in csp.split("style-src", 1)[1].split(";", 1)[0]


def test_csp_header_present_on_api_books_routes(app_client):
    tc, _ = app_client
    blob = epub_clean()
    files = {"bilingual": ("c.epub", blob, "application/epub+zip")}
    data = {"book_id": "csp-id", "title": "T", "lang_pair": "en-zh"}
    tc.post("/robin/books/upload", data=data, files=files)

    r = tc.get("/robin/api/books/csp-id/file?lang=bilingual")
    assert r.status_code == 200
    csp = r.headers.get("content-security-policy", "")
    assert "script-src 'self'" in csp


def test_csp_header_absent_on_root(app_client):
    tc, _ = app_client
    r = tc.get("/")
    # / is the Robin inbox — must not get the strict reader CSP because it
    # legitimately uses inline <script> blocks.
    assert "content-security-policy" not in {k.lower() for k in r.headers}


# ---------------------------------------------------------------------------
# GET /robin/api/books/{book_id} — book metadata (book_version_hash for Reader JS)
# ---------------------------------------------------------------------------


def test_api_book_metadata_returns_book_row(app_client):
    tc, _ = app_client
    blob = epub_clean()
    files = {"bilingual": ("c.epub", blob, "application/epub+zip")}
    data = {"book_id": "meta-id", "title": "Meta", "lang_pair": "en-zh"}
    tc.post("/robin/books/upload", data=data, files=files)

    r = tc.get("/robin/api/books/meta-id")
    assert r.status_code == 200
    body = r.json()
    assert body["book_id"] == "meta-id"
    assert body["title"] == "Meta"
    assert body["lang_pair"] == "en-zh"
    assert body["has_original"] is False
    assert isinstance(body["book_version_hash"], str)
    assert len(body["book_version_hash"]) == 64
    assert "created_at" in body


def test_api_book_metadata_404(app_client):
    tc, _ = app_client
    r = tc.get("/robin/api/books/no-such-book")
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Legacy redirects — /books/* + /api/books/* → /robin/* (R5)
# ---------------------------------------------------------------------------


def test_legacy_books_library_redirects_301(app_client):
    tc, _ = app_client
    r = tc.get("/books")
    assert r.status_code == 301
    assert r.headers["location"] == "/robin/books"


def test_legacy_books_upload_get_redirects_301(app_client):
    tc, _ = app_client
    r = tc.get("/books/upload")
    assert r.status_code == 301
    assert r.headers["location"] == "/robin/books/upload"


def test_legacy_books_upload_post_redirects_308(app_client):
    """POST /books/upload must 308 (method+body preserving) so a form
    replay lands at the new URL as a POST, not a downgraded GET."""
    tc, _ = app_client
    blob = epub_clean()
    files = {"bilingual": ("c.epub", blob, "application/epub+zip")}
    data = {"book_id": "legacy-308", "title": "Legacy", "lang_pair": "en-zh"}
    r = tc.post("/books/upload", data=data, files=files)
    assert r.status_code == 308
    assert r.headers["location"] == "/robin/books/upload"


def test_legacy_book_reader_redirects_301(app_client):
    tc, _ = app_client
    r = tc.get("/books/any-id")
    assert r.status_code == 301
    assert r.headers["location"] == "/robin/books/any-id"


def test_legacy_api_book_metadata_redirects_301(app_client):
    tc, _ = app_client
    r = tc.get("/api/books/any-id")
    assert r.status_code == 301
    assert r.headers["location"] == "/robin/api/books/any-id"


def test_legacy_api_book_file_redirects_301_preserves_query(app_client):
    tc, _ = app_client
    r = tc.get("/api/books/any-id/file?lang=bilingual")
    assert r.status_code == 301
    assert r.headers["location"] == "/robin/api/books/any-id/file?lang=bilingual"


def test_legacy_api_book_cover_redirects_301(app_client):
    tc, _ = app_client
    r = tc.get("/api/books/any-id/cover")
    assert r.status_code == 301
    assert r.headers["location"] == "/robin/api/books/any-id/cover"


def test_legacy_api_annotations_get_redirects_301(app_client):
    tc, _ = app_client
    r = tc.get("/api/books/any-id/annotations")
    assert r.status_code == 301
    assert r.headers["location"] == "/robin/api/books/any-id/annotations"


def test_legacy_api_annotations_post_redirects_308(app_client):
    tc, _ = app_client
    r = tc.post("/api/books/any-id/annotations", json={"items": []})
    assert r.status_code == 308
    assert r.headers["location"] == "/robin/api/books/any-id/annotations"


def test_legacy_api_progress_get_redirects_301(app_client):
    tc, _ = app_client
    r = tc.get("/api/books/any-id/progress")
    assert r.status_code == 301
    assert r.headers["location"] == "/robin/api/books/any-id/progress"


def test_legacy_api_progress_put_redirects_308(app_client):
    tc, _ = app_client
    r = tc.put("/api/books/any-id/progress", json={"book_id": "any-id"})
    assert r.status_code == 308
    assert r.headers["location"] == "/robin/api/books/any-id/progress"


def test_legacy_api_delete_book_redirects_308(app_client):
    tc, _ = app_client
    r = tc.delete("/api/books/any-id")
    assert r.status_code == 308
    assert r.headers["location"] == "/robin/api/books/any-id"


def test_legacy_post_replays_at_new_url_preserves_body(app_client):
    """Method-preservation smoke test: POST to legacy URL, then follow the
    308 manually and assert the body lands at the new URL as a POST (not
    downgraded to GET). This is what saves in-flight form replays."""
    tc, _ = app_client
    blob = epub_clean()
    # Follow-redirects=True replays through the 308.
    tc_follow = TestClient(tc.app, follow_redirects=True)
    files = {"bilingual": ("c.epub", blob, "application/epub+zip")}
    data = {"book_id": "replay-id", "title": "Replay", "lang_pair": "en-zh"}
    r = tc_follow.post("/books/upload", data=data, files=files)
    # Final response should be the upload's 303 redirect to /robin/books/{id}
    # (since the upload handler responds with 303 on success). With
    # follow_redirects=True the test client chases until a non-3xx; here it
    # follows 308 → 303 → 200, so we end up on the reader page.
    assert r.status_code == 200
    assert "replay-id" in r.url.path or "Replay" in r.text


# ---------------------------------------------------------------------------
# POST /robin/api/books/{id}/original — 替已上傳的書補英文原檔
# ---------------------------------------------------------------------------


def _upload_bilingual_only(tc, book_id: str) -> None:
    files = {"bilingual": ("c.epub", epub_clean(), "application/epub+zip")}
    data = {"book_id": book_id, "title": "No Original Yet", "lang_pair": "en-zh"}
    r = tc.post("/robin/books/upload", data=data, files=files)
    assert r.status_code == 303


def _original_upload(blob: bytes, name: str = "orig.epub"):
    return {"original": (name, blob, "application/epub+zip")}


def test_add_original_happy_path_keeps_hash_progress_and_bilingual(app_client, books_dir):
    from shared.book_storage import get_book

    tc, _ = app_client
    _upload_bilingual_only(tc, "late-orig")
    before = get_book("late-orig")
    assert before is not None and before.has_original is False
    bilingual_before = (books_dir / "late-orig" / "bilingual.epub").read_bytes()

    progress = {
        "book_id": "late-orig",
        "last_cfi": "epubcfi(/6/4!/4/2/1:0)",
        "last_chapter_ref": "ch2.xhtml",
        "last_spread_idx": 3,
        "percent": 42.5,
        "total_reading_seconds": 1234,
        "updated_at": "2026-12-01T00:00:00+00:00",
    }
    assert tc.put("/robin/api/books/late-orig/progress", json=progress).status_code == 200

    en = epub_clean()
    r = tc.post("/robin/api/books/late-orig/original", files=_original_upload(en))
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "has_original": True}

    # 檔案落地，且是原封不動的上傳位元組
    assert (books_dir / "late-orig" / "original.epub").read_bytes() == en
    assert not (books_dir / "late-orig" / "original.epub.tmp").exists()
    # 對照本沒被碰
    assert (books_dir / "late-orig" / "bilingual.epub").read_bytes() == bilingual_before

    after = get_book("late-orig")
    assert after is not None
    assert after.has_original is True
    assert after.book_version_hash == before.book_version_hash
    assert after.mode == before.mode
    assert after.created_at == before.created_at

    # 閱讀進度不能被 INSERT OR REPLACE 的 cascade 清掉
    got = tc.get("/robin/api/books/late-orig/progress").json()
    for key, value in progress.items():
        assert got[key] == value

    # GET metadata 反映 has_original；en blob 可讀
    assert tc.get("/robin/api/books/late-orig").json()["has_original"] is True
    r_en = tc.get("/robin/api/books/late-orig/file?lang=en")
    assert r_en.status_code == 200
    assert r_en.content == en


def test_add_original_hides_button_on_reader_page(app_client):
    tc, _ = app_client
    _upload_bilingual_only(tc, "btn-book")
    page = tc.get("/robin/books/btn-book").text
    assert 'id="addOriginalBtn"' in page
    assert 'id="originalFileInput"' in page

    r = tc.post("/robin/api/books/btn-book/original", files=_original_upload(epub_clean()))
    assert r.status_code == 200
    assert 'id="addOriginalBtn"' not in tc.get("/robin/books/btn-book").text


def test_add_original_can_replace_existing_original(app_client, books_dir):
    from tests.shared._epub_fixtures import epub_multi_chapter_ordered

    tc, _ = app_client
    files = {
        "bilingual": ("c.epub", epub_clean(), "application/epub+zip"),
        "original": ("o.epub", epub_clean(), "application/epub+zip"),
    }
    data = {"book_id": "swap-orig", "title": "Swap", "lang_pair": "en-zh"}
    assert tc.post("/robin/books/upload", data=data, files=files).status_code == 303

    replacement = epub_multi_chapter_ordered()
    r = tc.post("/robin/api/books/swap-orig/original", files=_original_upload(replacement))
    assert r.status_code == 200
    assert (books_dir / "swap-orig" / "original.epub").read_bytes() == replacement


def test_add_original_404_when_book_missing(app_client, books_dir):
    tc, _ = app_client
    r = tc.post("/robin/api/books/no-such-book/original", files=_original_upload(epub_clean()))
    assert r.status_code == 404
    assert not (books_dir / "no-such-book").exists()


@pytest.mark.parametrize(
    "blob",
    [
        pytest.param(b"this is not a zip", id="not-zip"),
        pytest.param(b"", id="empty"),
    ],
)
def test_add_original_rejects_non_epub(app_client, books_dir, blob):
    from shared.book_storage import get_book

    tc, _ = app_client
    _upload_bilingual_only(tc, "bad-orig")
    r = tc.post("/robin/api/books/bad-orig/original", files=_original_upload(blob))
    assert r.status_code == 400
    assert r.json()["detail"]
    assert not (books_dir / "bad-orig" / "original.epub").exists()
    assert get_book("bad-orig").has_original is False


def test_add_original_rejects_zip_without_container(app_client, books_dir):
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("hello.txt", "not an epub")
    tc, _ = app_client
    _upload_bilingual_only(tc, "zip-orig")
    r = tc.post("/robin/api/books/zip-orig/original", files=_original_upload(buf.getvalue()))
    assert r.status_code == 400
    assert "EPUB" in r.json()["detail"]
    assert not (books_dir / "zip-orig" / "original.epub").exists()


def test_add_original_rejects_epub_without_text(app_client, books_dir):
    from tests.shared._epub_fixtures import EPUBSpec, make_epub_blob

    blank = make_epub_blob(
        EPUBSpec(
            chapters={
                "ch1.xhtml": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>x</title></head>'
                    "<body></body></html>"
                )
            }
        )
    )
    tc, _ = app_client
    _upload_bilingual_only(tc, "blank-orig")
    r = tc.post("/robin/api/books/blank-orig/original", files=_original_upload(blank))
    assert r.status_code == 400
    assert "抽不出" in r.json()["detail"]
    assert not (books_dir / "blank-orig" / "original.epub").exists()
