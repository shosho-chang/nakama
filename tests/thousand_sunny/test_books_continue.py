"""``GET /robin/continue`` — 從桌面圖示打開時的入口（修修 2026-12-19，階段一）。

轉到最近讀過的那本書；沒有任何閱讀進度就去書架；沒登入就去登入頁，登入後回來。
"""

from __future__ import annotations

import importlib
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from tests.shared._epub_fixtures import epub_clean


@pytest.fixture
def books_dir(tmp_path: Path, monkeypatch) -> Path:
    d = tmp_path / "books"
    d.mkdir()
    monkeypatch.setenv("NAKAMA_BOOKS_DIR", str(d))
    return d


def _reload_app():
    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.books as books_module

    importlib.reload(auth_module)
    importlib.reload(books_module)
    importlib.reload(app_module)
    return app_module, auth_module


@pytest.fixture
def tc(books_dir, monkeypatch) -> TestClient:
    monkeypatch.delenv("WEB_PASSWORD", raising=False)
    monkeypatch.delenv("WEB_SECRET", raising=False)
    monkeypatch.delenv("DISABLE_ROBIN", raising=False)
    app_module, _ = _reload_app()
    return TestClient(app_module.app, follow_redirects=False)


def _upload(tc: TestClient, book_id: str) -> None:
    files = {"bilingual": ("c.epub", epub_clean(), "application/epub+zip")}
    data = {"book_id": book_id, "title": "T", "lang_pair": "en-zh"}
    r = tc.post("/robin/books/upload", data=data, files=files)
    assert r.status_code == 303, f"upload failed: {r.status_code} {r.text}"


def _read(tc: TestClient, book_id: str, at: str) -> None:
    payload = {
        "book_id": book_id,
        "last_cfi": "epubcfi(/6/4!/4/2:0)",
        "last_chapter_ref": "ch1.xhtml",
        "last_spread_idx": 1,
        "percent": 0.25,
        "total_reading_seconds": 60,
        "updated_at": at,
    }
    r = tc.put(f"/robin/api/books/{quote(book_id, safe='')}/progress", json=payload)
    assert r.status_code == 200, r.text


def test_no_reading_progress_goes_to_the_library(tc):
    _upload(tc, "alpha")
    r = tc.get("/robin/continue")
    assert r.status_code == 302
    assert r.headers["location"] == "/robin/books"


def test_goes_to_the_most_recently_read_book(tc):
    for book_id in ("alpha", "beta", "gamma"):
        _upload(tc, book_id)
    _read(tc, "alpha", "2026-12-17T08:00:00.000Z")
    _read(tc, "gamma", "2026-12-19T03:00:00.000Z")
    _read(tc, "beta", "2026-12-18T21:30:00.000Z")
    r = tc.get("/robin/continue")
    assert r.status_code == 302
    assert r.headers["location"] == "/robin/books/gamma"

    # 回頭去讀 alpha 之後，入口要跟著換
    _read(tc, "alpha", "2026-12-19T04:15:00.000Z")
    assert tc.get("/robin/continue").headers["location"] == "/robin/books/alpha"


def test_book_id_is_percent_encoded_in_the_redirect(tc):
    """修修的書 id 帶中文與括號（Life-in-Perspective-拉遠看人生…）。"""
    book_id = "拉遠看人生（中英對照版）"
    _upload(tc, book_id)
    _read(tc, book_id, "2026-12-19T03:00:00.000Z")
    r = tc.get("/robin/continue")
    assert r.status_code == 302
    assert r.headers["location"] == f"/robin/books/{quote(book_id, safe='')}"
    # 轉過去的那一頁真的開得起來
    assert tc.get(r.headers["location"]).status_code == 200


def test_deleted_book_is_skipped(tc):
    _upload(tc, "alpha")
    _upload(tc, "beta")
    _read(tc, "alpha", "2026-12-18T08:00:00.000Z")
    _read(tc, "beta", "2026-12-19T08:00:00.000Z")
    assert tc.delete("/robin/api/books/beta").status_code == 200
    assert tc.get("/robin/continue").headers["location"] == "/robin/books/alpha"


def test_unauthenticated_goes_to_login_and_comes_back(books_dir, monkeypatch):
    monkeypatch.setenv("WEB_PASSWORD", "correct horse battery staple")
    monkeypatch.delenv("NAKAMA_DEV_AUTH_BYPASS", raising=False)
    monkeypatch.delenv("DISABLE_ROBIN", raising=False)
    app_module, _ = _reload_app()
    client = TestClient(app_module.app, follow_redirects=False)
    r = client.get("/robin/continue")
    assert r.status_code == 302
    assert r.headers["location"] == "/login?next=/robin/continue"


def test_manifest_starts_at_continue(tc):
    """桌面圖示的起始網址就是這個入口，而且在 scope 裡。"""
    m = tc.get("/robin/manifest.webmanifest").json()
    assert m["start_url"] == "/robin/continue"
    assert m["start_url"].startswith(m["scope"])
