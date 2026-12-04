"""docs/pages 文件頁：內容改了不用重啟，寫壞了要回一頁說清楚錯在哪。

六頁（/progress、/bridge/inventory、/architecture、/bridge/podcast-pipeline、/crew、
/centaur_zettel）的內容都在 ``docs/pages/``，PR 只改那裡時走 CI 快速通道、不跑這些測試——
所以改內容之前要在本機跑這支（見 ``docs/pages/README.md``）。
"""

from __future__ import annotations

import os
import shutil

import pytest
from fastapi import FastAPI, Request
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import thousand_sunny.auth as auth
from thousand_sunny import doc_pages
from thousand_sunny import podcast_pipeline_map as pmap
from thousand_sunny.routers import (
    architecture,
    centaur_zettel,
    crew,
    inventory,
    podcast_pipeline,
    progress,
)

PAGES = [
    ("/progress", "progress.html"),
    ("/bridge/inventory", "inventory.html"),
    ("/architecture", "architecture.html"),
    ("/bridge/podcast-pipeline", "podcast_pipeline.html"),
    ("/crew", "crew.html"),
    ("/centaur_zettel", "centaur_zettel.html"),
]


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(progress.router)
    app.include_router(inventory.page_router)
    app.include_router(architecture.router)
    app.include_router(podcast_pipeline.page_router)
    app.include_router(crew.router)
    app.include_router(centaur_zettel.router)
    return TestClient(app)


def _bump_mtime(path):
    """確保修改時間真的往前跳（有些檔案系統的時間解析度很粗）。"""
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))


@pytest.mark.parametrize(("url", "name"), PAGES)
def test_every_doc_page_renders_from_docs_pages(monkeypatch, url, name):
    # 桌機 .env 有 WEB_PASSWORD（CI 沒有）——明確走 dev bypass，本機與 CI 才會一致
    monkeypatch.setattr(auth, "_DEV_AUTH_BYPASS", True)
    assert (doc_pages.DOC_PAGES_DIR / name).is_file()
    r = _client().get(url, follow_redirects=False)
    assert r.status_code == 200, r.text[:500]
    assert r.headers["content-type"].startswith("text/html")
    assert "這頁的內容檔有錯" not in r.text


def test_read_text_picks_up_edits_without_restart(tmp_path):
    page = tmp_path / "page.html"
    page.write_text("<p>第一版</p>", encoding="utf-8")
    assert doc_pages.read_text(page) == "<p>第一版</p>"
    page.write_text("<p>第二版，長一點</p>", encoding="utf-8")
    _bump_mtime(page)
    assert doc_pages.read_text(page) == "<p>第二版，長一點</p>"


def test_pipeline_yaml_reloads_when_the_file_changes(tmp_path):
    copy = tmp_path / "podcast_pipeline.yaml"
    shutil.copyfile(pmap.DATA_PATH, copy)
    first = pmap.load(copy)
    text = copy.read_text(encoding="utf-8")
    copy.write_text(text.replace(f"as_of: '{first.as_of}'", "as_of: '2099-01-01'"), "utf-8")
    _bump_mtime(copy)
    assert pmap.load(copy).as_of == "2099-01-01"


@pytest.mark.parametrize(
    ("content", "needle"),
    [
        ("phases: [\n  - code: x\n", "不是合法的 YAML"),
        ("as_of: '2026-12-04'\nstart: x\nphases: []\nprogress: []\n", "phases"),
    ],
)
def test_broken_pipeline_yaml_gets_an_explanatory_error_page(
    monkeypatch, tmp_path, content, needle
):
    monkeypatch.setattr(auth, "_DEV_AUTH_BYPASS", True)
    bad = tmp_path / "podcast_pipeline.yaml"
    bad.write_text(content, encoding="utf-8")
    monkeypatch.setattr(pmap, "DATA_PATH", bad)
    r = _client().get("/bridge/podcast-pipeline", follow_redirects=False)
    assert r.status_code == 500
    assert "docs/pages/podcast_pipeline.yaml" in r.text
    assert needle in r.text
    assert "不用重啟" in r.text


def test_progress_item_without_evidence_is_rejected(tmp_path):
    copy = tmp_path / "podcast_pipeline.yaml"
    text = pmap.DATA_PATH.read_text(encoding="utf-8")
    first_evidence = text.index("    evidence:")
    line_end = text.index("\n", first_evidence)
    copy.write_text(text[:first_evidence] + "    evidence: ''" + text[line_end:], "utf-8")
    with pytest.raises(pmap.PipelineDocError, match="每一條都要附證據"):
        pmap.load(copy)


def test_broken_template_names_the_file_and_line(monkeypatch, tmp_path):
    (tmp_path / "broken.html").write_text("<p>ok</p>\n<p>{% if %}</p>\n", encoding="utf-8")
    monkeypatch.setattr(doc_pages, "templates", Jinja2Templates(directory=[tmp_path]))
    app = FastAPI()

    @app.get("/broken")
    def broken(request: Request):
        return doc_pages.render(request, "broken.html", {})

    r = TestClient(app).get("/broken")
    assert r.status_code == 500
    assert "docs/pages/broken.html" in r.text
    assert "第 2 行" in r.text


def test_error_page_escapes_the_detail():
    r = doc_pages.error_response("x.html", "<script>alert(1)</script>")
    assert b"<script>alert" not in r.body
    assert b"&lt;script&gt;" in r.body
