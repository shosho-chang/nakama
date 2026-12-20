"""/bridge/podcast-pipeline — Podcast 全流程圖＋開發進度頁。

內容手工維護在 ``docs/pages/podcast_pipeline.yaml``（走 docs 快速通道）；這裡驗：頁面要登入、
流程圖每一段都畫出來、每個節點都在畫布裡、開發進度三類都在且每條都附證據。
快速通道不跑 CI 測試，所以改內容之前要在本機跑這支（見 ``docs/pages/README.md``）。
"""

from __future__ import annotations

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import thousand_sunny.auth as auth
from thousand_sunny import podcast_pipeline_map as pmap
from thousand_sunny.routers import podcast_pipeline


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(podcast_pipeline.page_router)
    return TestClient(app)


def test_page_renders_progress_and_diagram(monkeypatch):
    # 桌機 .env 有 WEB_PASSWORD（CI 沒有）——明確走 dev bypass，本機與 CI 才會一致
    monkeypatch.setattr(auth, "_DEV_AUTH_BYPASS", True)
    r = _client().get("/bridge/podcast-pipeline", follow_redirects=False)
    assert r.status_code == 200
    body = r.text
    # 掛在 Ops 下拉、而且是目前頁
    assert re.search(
        r'<a href="/bridge/podcast-pipeline" role="menuitem" class="active" '
        r'aria-current="page">PIPELINE <span class="zh">Podcast 流程',
        body,
    )
    assert "chassis-dropdown is-active" in body
    # 流程圖六段都在
    assert '<svg class="pp-svg"' in body
    doc = pmap.load()
    for phase in doc.phases:
        assert f">{phase['code']}<" in body
        assert f">{phase['name']}<" in body
    # 開發進度：每一類、每一條都出現在頁面上
    for group in doc.progress:
        assert f'id="pp-{group["key"]}"' in body
        for item in group["items"]:
            assert item["name"] in body


def test_page_requires_login(monkeypatch):
    monkeypatch.setattr(auth, "_DEV_AUTH_BYPASS", False)
    monkeypatch.setattr(auth, "WEB_PASSWORD", "")
    monkeypatch.setenv("NAKAMA_ALLOW_OPEN_AUTH", "0")
    r = _client().get("/bridge/podcast-pipeline", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "/login?next=/bridge/podcast-pipeline"


def test_progress_groups_are_the_three_kinds_with_evidence():
    progress = pmap.load().progress
    assert [g["key"] for g in progress] == ["live", "rough", "planned"]
    for group in progress:
        assert group["label"] and group["marker"] and group["glyph"]
        assert group["items"], f"{group['key']} 沒有任何項目"
        for item in group["items"]:
            for field in ("stage", "name", "evidence"):
                assert item.get(field, "").strip(), f"{group['key']} 有一條缺 {field}: {item}"


def test_every_box_stays_inside_the_canvas():
    svg = pmap.load().svg
    w, h = (float(v) for v in re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', svg).groups())
    rects = re.findall(
        r'<rect class="pp-(?:bx|bar)[^"]*" x="([\d.-]+)" y="([\d.-]+)" '
        r'width="([\d.]+)" height="([\d.]+)"',
        svg,
    )
    assert len(rects) > 50
    for x, y, rw, rh in rects:
        x, y, rw, rh = float(x), float(y), float(rw), float(rh)
        assert 0 <= x and x + rw <= w, f"框超出左右邊界：x={x} w={rw}"
        assert 0 <= y and y + rh <= h, f"框超出上下邊界：y={y} h={rh}"


@pytest.mark.parametrize("needle", ["<script", "javascript:"])
def test_svg_has_no_script(needle):
    # 內容會用 |safe 插進頁面——確保產生出來的 SVG 只有圖形與跳脫過的文字
    assert needle not in pmap.load().svg


def test_join_bar_reaches_the_main_axis_when_only_one_side_rejoins():
    # 12/04 S7：標題那條不收回、只有右邊 S7E 收回——粗條要延伸到主軸，下一個箭頭才接得上
    phases = [
        {
            "code": "X",
            "name": "測試",
            "sub": "只有右邊收回",
            "rows": [
                {"t": "上一步"},
                {
                    "par": True,
                    "label": "平行",
                    "branches": [
                        {"join": False, "items": [{"t": "左：不收回"}]},
                        {"items": [{"t": "右：收回"}]},
                    ],
                },
                {"t": "下一步"},
            ],
        }
    ]
    svg = pmap.render_svg(phases, "起點")
    bars = [
        (float(x), float(w))
        for x, w in re.findall(
            r'<rect class="pp-bar[^"]*" x="([\d.-]+)" y="[\d.-]+" width="([\d.]+)"', svg
        )
    ]
    assert len(bars) == 2  # 分頭＋收回
    for x, w in bars:
        assert x <= pmap.MAINX <= x + w, f"粗條沒碰到主軸：x={x} w={w}"
