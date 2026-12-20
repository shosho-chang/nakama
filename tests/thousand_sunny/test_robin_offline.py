"""Robin 離線閱讀的伺服器端（修修 2026-12-20，階段二）。

離線閱讀由三塊組成：``/robin/sw.js``（service worker）、``static/robin_offline.js``
（頁面端：註冊、把一本書存到裝置）、以及這裡鎖住的「離線清單」——一本書離線時
需要的每一個網址。清單少一項，閱讀器上的表現是開飛航模式後某個畫面載不出來，
而且只在那個檔案剛好被用到時才壞，所以完整性在這裡用測試守。
"""

from __future__ import annotations

import importlib
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.shared._epub_fixtures import epub_clean

_ROOT = Path(__file__).resolve().parents[2]
_STATIC = _ROOT / "thousand_sunny" / "static"
_FOLIATE = _ROOT / "vendor" / "foliate-js"
_SW_URL = "/robin/sw.js"
# foliate 是 git submodule。沒有初始化時（CI 的 checkout 就是）資料夾在、裡面是空的，
# 所以看的是檔案在不在，不是資料夾在不在。
_FOLIATE_PRESENT = (_FOLIATE / "view.js").is_file()


def _client(monkeypatch, tmp_path) -> TestClient:
    import shared.state as state_module
    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.books as books_module

    monkeypatch.delenv("DISABLE_ROBIN", raising=False)
    monkeypatch.setenv("NAKAMA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NAKAMA_BOOKS_DIR", str(tmp_path / "books"))
    monkeypatch.setenv("VAULT_PATH", str(tmp_path / "vault"))
    (tmp_path / "vault").mkdir(parents=True, exist_ok=True)
    state_module._conn = None
    importlib.reload(auth_module)
    importlib.reload(books_module)
    importlib.reload(app_module)
    return TestClient(app_module.app, follow_redirects=False)


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.delenv("WEB_PASSWORD", raising=False)
    monkeypatch.delenv("WEB_SECRET", raising=False)
    return _client(monkeypatch, tmp_path)


def _upload(tc: TestClient, book_id: str = "alpha") -> None:
    files = {"bilingual": (f"{book_id}.epub", epub_clean(), "application/epub+zip")}
    data = {"book_id": book_id, "title": "T", "mode": "bilingual-en-zh", "lang_pair": "en-zh"}
    r = tc.post("/robin/books/upload", data=data, files=files)
    assert r.status_code == 303, f"upload failed: {r.status_code} {r.text}"


def _manifest(tc: TestClient, book_id: str = "alpha") -> dict:
    r = tc.get(f"/robin/api/books/{book_id}/offline-manifest")
    assert r.status_code == 200, r.text
    return r.json()


class _Assets(HTMLParser):
    """Collect what a page needs before it can run: scripts and stylesheets."""

    def __init__(self) -> None:
        super().__init__()
        self.urls: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script" and a.get("src"):
            self.urls.append(a["src"])
        if tag == "link" and a.get("rel") == "stylesheet" and a.get("href"):
            self.urls.append(a["href"])


def _page_assets(html: str) -> list[str]:
    p = _Assets()
    p.feed(html)
    return p.urls


# ---------------------------------------------------------------------------
# Service worker
# ---------------------------------------------------------------------------


def test_service_worker_is_served_from_the_robin_path(client):
    """A service worker 只能管它自己所在路徑以下的頁面；要管 /robin/books/*，
    檔案就得從 /robin/ 底下送出來（放在 /static/ 管不到）。"""
    r = client.get(_SW_URL)
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]
    assert "addEventListener('fetch'" in r.text


def test_service_worker_is_never_cached_by_http(client):
    """瀏覽器靠逐位元組比對 sw.js 來發現新版；被 HTTP 快取住就更新不了。"""
    r = client.get(_SW_URL)
    assert r.headers.get("cache-control") == "no-cache"


def test_service_worker_needs_no_app_login(monkeypatch, tmp_path):
    """登入過期時瀏覽器仍會在背景檢查 sw.js。被導去登入頁的回應不能當 service
    worker，會被記成一次更新失敗；內容只有程式，沒有使用者資料，所以不檢查登入。"""
    monkeypatch.setenv("WEB_PASSWORD", "pw")
    monkeypatch.setenv("WEB_SECRET", "s3cret")
    tc = _client(monkeypatch, tmp_path)
    r = tc.get(_SW_URL)
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# Offline manifest
# ---------------------------------------------------------------------------


def test_offline_manifest_404_when_book_missing(client):
    assert client.get("/robin/api/books/ghost/offline-manifest").status_code == 404


def test_offline_manifest_requires_login(monkeypatch, tmp_path):
    monkeypatch.setenv("WEB_PASSWORD", "pw")
    monkeypatch.setenv("WEB_SECRET", "s3cret")
    tc = _client(monkeypatch, tmp_path)
    r = tc.get("/robin/api/books/alpha/offline-manifest")
    assert r.status_code in (401, 403)


def test_offline_manifest_identifies_the_copy(client):
    """頁面端靠這兩個值判斷裝置上的副本是不是還新：程式換版看 asset_version，
    書被重新上傳看 book_version_hash。"""
    import thousand_sunny.routers.books as books

    _upload(client)
    m = _manifest(client)
    assert m["book_id"] == "alpha"
    assert m["asset_version"] == books._SHOSHO_ASSET_VERSION
    assert re.fullmatch(r"[0-9a-f]{64}", m["book_version_hash"])


def test_offline_manifest_urls_are_same_origin_paths_without_duplicates(client):
    _upload(client)
    urls = _manifest(client)["urls"]
    assert urls, "empty manifest"
    assert all(u.startswith("/") and not u.startswith("//") for u in urls)
    assert len(urls) == len(set(urls))


def test_offline_manifest_covers_the_book_itself(client):
    _upload(client)
    m = _manifest(client)
    urls = set(m["urls"])
    for needed in (
        "/robin/books/alpha",
        "/robin/books",
        "/robin/api/books/alpha",
        "/robin/api/books/alpha/annotations",
        "/robin/api/books/alpha/progress",
        "/robin/api/books/alpha/file?lang=bilingual",
    ):
        assert needed in urls, needed
    # 封面可有可無（沒有封面的書回 404），不能讓它擋住整本書的下載。
    assert m["optional"] == ["/robin/api/books/alpha/cover"]
    assert "/robin/api/books/alpha/cover" not in urls


@pytest.mark.parametrize("page", ["/robin/books/alpha", "/robin/books"])
def test_offline_manifest_covers_every_script_and_stylesheet_of_the_page(client, page):
    """用實際渲染出來的頁面比對，不是比對一份手抄的清單：模板多連一個檔案而
    清單沒跟上，這裡就會失敗。"""
    _upload(client)
    html = client.get(page).text
    assets = _page_assets(html)
    assert assets, f"{page}: found no scripts or stylesheets — parser out of date?"
    urls = set(_manifest(client)["urls"])
    missing = [a for a in assets if a not in urls]
    assert not missing, f"{page} links these but the offline manifest does not list them: {missing}"


def test_offline_manifest_covers_the_webfonts_the_stylesheets_load(client):
    """字型只收 woff2：tokens.css 每個字重都先列 woff2，Chrome 不會去抓後面的 woff。"""
    _upload(client)
    urls = set(_manifest(client)["urls"])
    css = (_STATIC / "shosho" / "tokens.css").read_text(encoding="utf-8")
    woff2 = re.findall(r"url\('(/static/[^']+\.woff2)'\)", css)
    assert woff2, "tokens.css no longer declares woff2 fonts — update this test"
    assert not [u for u in woff2 if u not in urls]
    assert not [u for u in urls if u.endswith(".woff")]


def _foliate_imports(path: Path) -> set[Path]:
    src = path.read_text(encoding="utf-8")
    found = re.findall(r"""(?:from|import)\s*\(?\s*['"](\.{1,2}/[^'"]+)['"]""", src)
    return {(path.parent / rel).resolve() for rel in found}


def test_offline_manifest_covers_every_module_the_reader_can_reach(client):
    """foliate 的模組大多是用到才載入（翻到下一章、開搜尋）。從閱讀器實際 import 的
    兩個入口沿著 import 走完，走得到的都要在清單裡；PDF 引擎除外（13 MB，只有開
    PDF 才會載，Robin 只收 EPUB）。"""
    if not _FOLIATE_PRESENT:
        pytest.skip("vendor/foliate-js submodule not checked out")
    _upload(client)
    urls = set(_manifest(client)["urls"])
    pdf_engine = (_FOLIATE / "vendor" / "pdfjs").resolve()

    seen: set[Path] = set()
    todo = [(_FOLIATE / "view.js").resolve(), (_FOLIATE / "overlayer.js").resolve()]
    while todo:
        path = todo.pop()
        if path in seen or pdf_engine in path.parents or not path.is_file():
            continue
        seen.add(path)
        todo.extend(_foliate_imports(path))

    assert len(seen) > 5, "import walk found almost nothing — regex out of date?"
    needed = {"/vendor/foliate-js/" + p.relative_to(_FOLIATE.resolve()).as_posix() for p in seen}
    assert not sorted(needed - urls)
    assert not [u for u in urls if "/pdfjs/" in u]


def test_every_static_file_in_the_manifest_exists(client):
    """清單裡有、磁碟上沒有的檔案，會讓整本書的離線下載失敗。"""
    _upload(client)
    for u in _manifest(client)["urls"]:
        path = u.split("?", 1)[0]
        if path.startswith("/static/"):
            assert (_STATIC / path[len("/static/") :]).is_file(), u
        elif path.startswith("/vendor/foliate-js/") and _FOLIATE_PRESENT:
            assert (_FOLIATE / path[len("/vendor/foliate-js/") :]).is_file(), u


# ---------------------------------------------------------------------------
# 前後端要對得上的常數
# ---------------------------------------------------------------------------


def test_page_and_worker_agree_on_where_offline_copies_live():
    """頁面端寫進去、service worker 讀出來，兩邊各自寫了一份快取名稱與標記路徑。"""
    sw = (_STATIC / "robin_sw.js").read_text(encoding="utf-8")
    page = (_STATIC / "robin_offline.js").read_text(encoding="utf-8")
    for const in ("CACHE", "META"):
        a = re.search(rf"const {const} = '([^']+)';", sw)
        b = re.search(rf"const {const} = '([^']+)';", page)
        assert a and b, f"{const} not declared in both files"
        assert a.group(1) == b.group(1), const


def test_offline_script_is_covered_by_the_asset_version():
    import thousand_sunny.routers.books as books

    assert "robin_offline.js" in books._VERSIONED_ASSETS


# ---------------------------------------------------------------------------
# 書檔的版本識別
# ---------------------------------------------------------------------------


def test_book_file_says_which_version_it_is(client):
    """書檔有好幾 MB。service worker 靠 ETag 判斷內容沒變，就不把整本書重寫進裝置。"""
    import hashlib

    _upload(client)
    r = client.get("/robin/api/books/alpha/file?lang=bilingual")
    assert r.status_code == 200
    assert r.headers["etag"] == f'"{hashlib.sha256(r.content).hexdigest()}"'
    again = client.get("/robin/api/books/alpha/file?lang=bilingual")
    assert again.headers["etag"] == r.headers["etag"]


# ---------------------------------------------------------------------------
# 頁面與 service worker 的接線
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("template", "main_script"),
    [("book_reader.html", "book_reader.js"), ("books_library.html", "books_library.js")],
)
def test_offline_script_loads_before_the_page_script(template, main_script):
    """頁面的主程式一開始就會用 window.robinOffline，所以離線模組要排在它前面。"""
    html = (_ROOT / "thousand_sunny" / "templates" / "robin" / template).read_text(encoding="utf-8")
    offline = html.index("/static/robin_offline.js?v={{ asset_version }}")
    assert offline < html.index(f"/static/{main_script}?v=")


def test_worker_leaves_writes_and_uploads_to_the_network():
    """存檔、上傳、刪除一律直接送伺服器；service worker 只處理讀取。"""
    sw = (_STATIC / "robin_sw.js").read_text(encoding="utf-8")
    assert "if (request.method !== 'GET') return;" in sw
    assert "if (path === '/robin/books/upload') return null;" in sw


def test_worker_only_stores_what_the_server_itself_answered():
    """登入過期時 Cloudflare Access 回的是轉址；那種回應不能存成書頁的副本。"""
    sw = (_STATIC / "robin_sw.js").read_text(encoding="utf-8")
    assert "if (response.ok && response.type === 'basic') {" in sw


def test_worker_does_not_rewrite_a_file_that_has_not_changed():
    sw = (_STATIC / "robin_sw.js").read_text(encoding="utf-8")
    assert "have.headers.get('ETag') === tag" in sw


def test_annotations_from_the_device_are_never_the_base_for_a_save():
    """標註的儲存是整份覆寫。裝置上的副本可能是舊的，不能拿來當覆寫的底。

    service worker 交出副本時會標 X-Robin-Offline；閱讀器看到這個標頭就把標註當成
    「還沒載入」，#1520 加的保護（存檔前先向伺服器補載，補不到就不存）才會生效。
    """
    sw = (_STATIC / "robin_sw.js").read_text(encoding="utf-8")
    reader = (_STATIC / "book_reader.js").read_text(encoding="utf-8")
    assert "headers.set('X-Robin-Offline', '1');" in sw
    assert "annotationsFromDevice = r.headers.get('X-Robin-Offline') === '1';" in reader
    assert "annotationsLoaded = !annotationsFromDevice;" in reader


def test_deleting_a_book_also_removes_it_from_the_device():
    reader = (_STATIC / "book_reader.js").read_text(encoding="utf-8")
    assert "await window.robinOffline.forgetBook(BOOK_ID);" in reader


def test_status_toasts_do_not_borrow_the_error_colour():
    """「已存到這台裝置」「目前連不上網路」是告知狀態，不是錯誤，不用紅底。"""
    reader = (_STATIC / "book_reader.js").read_text(encoding="utf-8")
    css = (_STATIC / "shosho" / "book_reader.css").read_text(encoding="utf-8")
    assert "toast.classList.toggle('info', kind === 'info');" in reader
    assert "showToast('目前連不上網路，顯示的是存在這台裝置上的內容', 5000, 'info');" in reader
    rule = css.split("body.sho #ann-toast.info {", 1)[1].split("}", 1)[0]
    assert "var(--sho-ink)" in rule
