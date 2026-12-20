"""Robin 的 web app manifest（修修 2026-12-19，階段零）。

目標是讓電子閱讀器上的 Chrome 能把 Robin 裝成獨立應用。這裡鎖住三件會讓安裝
靜默失敗的事：描述檔缺必要欄位、圖示檔不存在或尺寸不符、模板上的連結沒帶
``crossorigin="use-credentials"``（本站在 Cloudflare Access 後面，不帶 cookie 的
描述檔請求會被導去登入頁）。
"""

from __future__ import annotations

import importlib
import struct
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_ROOT = Path(__file__).resolve().parents[2]
_STATIC = _ROOT / "thousand_sunny" / "static"
_TEMPLATES = _ROOT / "thousand_sunny" / "templates" / "robin"
_MANIFEST_URL = "/robin/manifest.webmanifest"


def _client(monkeypatch) -> TestClient:
    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.books as books_module

    monkeypatch.delenv("DISABLE_ROBIN", raising=False)
    importlib.reload(auth_module)
    importlib.reload(books_module)
    importlib.reload(app_module)
    return TestClient(app_module.app, follow_redirects=False)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("WEB_PASSWORD", raising=False)
    monkeypatch.delenv("WEB_SECRET", raising=False)
    return _client(monkeypatch)


def _png_size(path: Path) -> tuple[int, int]:
    """Width/height straight from the PNG IHDR chunk — no imaging library needed."""
    head = path.read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n", f"{path.name} is not a PNG"
    return struct.unpack(">II", head[16:24])


def test_manifest_is_served_with_the_manifest_media_type(client):
    r = client.get(_MANIFEST_URL)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/manifest+json")


def test_manifest_has_the_members_chromium_requires_for_install(client):
    """MDN「Making PWAs installable」: name 或 short_name、192 與 512 的圖示、start_url、
    display；prefer_related_applications 不能是 true。"""
    m = client.get(_MANIFEST_URL).json()
    assert m.get("name") or m.get("short_name")
    assert m["start_url"]
    assert m["display"] in {"fullscreen", "standalone", "minimal-ui"}
    assert not m.get("prefer_related_applications")
    sizes = {icon["sizes"] for icon in m["icons"]}
    assert {"192x192", "512x512"} <= sizes


def test_start_url_is_inside_the_scope(client):
    m = client.get(_MANIFEST_URL).json()
    assert m["scope"].endswith("/")
    assert (m["start_url"] + "/").startswith(m["scope"])


def test_every_icon_exists_with_the_declared_size_and_a_version_stamp(client):
    m = client.get(_MANIFEST_URL).json()
    assert any("maskable" in icon.get("purpose", "") for icon in m["icons"])
    for icon in m["icons"]:
        src, _, query = icon["src"].partition("?")
        assert query.startswith("v="), f"{src} 沒有版本戳記，換圖示後會卡在邊緣快取"
        assert src.startswith("/static/")
        path = _STATIC / src[len("/static/") :]
        assert path.exists(), src
        assert icon["type"] == "image/png"
        w, h = (int(n) for n in icon["sizes"].split("x"))
        assert _png_size(path) == (w, h), src


def test_icons_are_covered_by_the_asset_version(client):
    """圖示由描述檔連結、不在模板裡，戳記測試（test_reader_typography）抓不到它們。"""
    import thousand_sunny.routers.books as books

    m = client.get(_MANIFEST_URL).json()
    for icon in m["icons"]:
        rel = icon["src"].partition("?")[0][len("/static/") :]
        assert rel in books._VERSIONED_ASSETS, rel


def test_manifest_needs_no_app_login(monkeypatch):
    """瀏覽器與打包流程抓描述檔時不一定帶得到 app 的登入 cookie；內容不敏感，不擋。
    同一個設定下書架頁仍然要登入，確認這不是整站都開著。"""
    monkeypatch.setenv("WEB_PASSWORD", "correct horse battery staple")
    monkeypatch.delenv("NAKAMA_DEV_AUTH_BYPASS", raising=False)
    tc = _client(monkeypatch)
    assert tc.get("/robin/books").status_code == 302
    assert tc.get(_MANIFEST_URL).status_code == 200


@pytest.mark.parametrize("template", ["book_reader.html", "books_library.html"])
def test_pages_link_the_manifest_with_credentials(template):
    """本站在 Cloudflare Access 後面。MDN：描述檔需要憑證才抓得到時，<link> 必須設
    crossorigin="use-credentials"，同源也一樣。"""
    html = (_TEMPLATES / template).read_text(encoding="utf-8")
    idx = html.find('rel="manifest"')
    assert idx != -1, f"{template} 沒有連結描述檔"
    tag = html[html.rfind("<", 0, idx) : html.find(">", idx)]
    assert f'href="{_MANIFEST_URL}"' in tag
    assert 'crossorigin="use-credentials"' in tag
