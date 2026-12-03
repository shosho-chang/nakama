"""/bridge/rental/home 買新家分頁 router 測試（修修 2026-12-03）。

Minimal app 掛 bridge_rental.page_router + dev auth bypass + ``HOME_WATCH_DB`` 指到 tmp。
"""

from __future__ import annotations

import importlib
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.franky.jobs import home_watch as hw

NOW = datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)


def _listing(**over) -> hw.HomeListing:
    base = dict(
        source="sinyi",
        listing_id="A1",
        title="景美溪旁透天",
        url="https://www.sinyi.com.tw/buy/house/A1",
        district="文山區",
        price=4500,
        area=80.0,
        lat=25.0030,  # 動物園站／木柵站約 600m、景美溪約 300m（repo 的 home-geo.yaml）
        lng=121.5768,
        detail_checked=True,
    )
    base.update(over)
    return hw.HomeListing(**base)


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch) -> Path:
    p = tmp_path / "home.db"
    monkeypatch.setenv("HOME_WATCH_DB", str(p))
    return p


@pytest.fixture
def client(db_path, monkeypatch):
    monkeypatch.setenv("NAKAMA_DEV_AUTH_BYPASS", "1")
    import thousand_sunny.auth as auth

    importlib.reload(auth)
    import thousand_sunny.routers.bridge_rental as br

    importlib.reload(br)
    app = FastAPI()
    app.include_router(br.page_router)
    return TestClient(app), br


def _seed(db_path: Path, listings: list[hw.HomeListing]) -> None:
    hw.run_once(
        db_path=db_path,
        fetchers={"sinyi": lambda h, c: list(listings)},
        http=object(),
        now=NOW,
    )


def test_empty_state_and_tabs(client):
    c, _ = client
    resp = c.get("/bridge/rental/home")
    assert resp.status_code == 200
    assert "還沒有掃描資料" in resp.text
    assert 'href="/bridge/rental/home" aria-current="page"' in resp.text
    # 租屋頁也有分頁，指向這裡
    rent = c.get("/bridge/rental")
    assert 'href="/bridge/rental/home"' in rent.text
    assert 'href="/bridge/rental" aria-current="page"' in rent.text


def test_sections_render(client, db_path):
    c, _ = client
    _seed(
        db_path,
        [
            _listing(listing_id="W1", title="敦南山林至高點別墅", price=5788, area=102.6),
            _listing(listing_id="M1"),
            _listing(listing_id="F1", title="山上透天", lat=24.9800, lng=121.6100, area=50.0),
        ],
    )
    html = c.get("/bridge/rental/home").text
    assert 'id="sec-watch"' in html and "敦南山林至高點別墅" in html
    assert "超預算 788 萬" in html
    assert 'id="sec-match"' in html and "景美溪旁透天" in html
    assert 'id="sec-far"' in html and "山上透天" in html
    assert html.index("sec-watch") < html.index("sec-match") < html.index("sec-far")


def test_feedback_marks_whole_unit(client, db_path):
    c, _ = client
    _seed(
        db_path,
        [
            _listing(listing_id="A1"),
            _listing(source="hbhousing", listing_id="YS1", lat=25.00301),  # 同一間
        ],
    )
    resp = c.post(
        "/bridge/rental/home/feedback",
        data={"key": "sinyi:A1", "verdict": "interested", "reason": "想去看"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/bridge/rental/home?saved=1")
    board = hw.load_board(db_path, hw.load_criteria(), hw.load_geo(), now=NOW)
    assert {i.listing.key: i.verdict for i in board.items} == {
        "sinyi:A1": "interested",
        "hbhousing:YS1": "interested",
    }
    page = c.get(resp.headers["location"]).text
    assert 'id="sec-interested"' in page
    assert "已把「景美溪旁透天」與同一間另 1 筆刊登標為有興趣" in page


def test_feedback_rejects_unknown_verdict(client, db_path):
    c, _ = client
    _seed(db_path, [_listing()])
    resp = c.post(
        "/bridge/rental/home/feedback",
        data={"key": "sinyi:A1", "verdict": "maybe"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/bridge/rental/home"


def test_requires_login(db_path, monkeypatch):
    monkeypatch.delenv("NAKAMA_DEV_AUTH_BYPASS", raising=False)
    monkeypatch.setenv("WEB_SECRET", "s3cret")
    import thousand_sunny.auth as auth

    importlib.reload(auth)
    import thousand_sunny.routers.bridge_rental as br

    importlib.reload(br)
    app = FastAPI()
    app.include_router(br.page_router)
    resp = TestClient(app).get("/bridge/rental/home", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?next=/bridge/rental/home"
