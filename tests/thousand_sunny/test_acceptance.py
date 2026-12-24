"""驗收站開關：開著的時候，輸出影片、上傳、IG 圖卡背景出圖都要擋下來。

2026-12-21：驗收站拿舊資料庫副本，Approve 照設計開 Resolve 重新輸出，蓋掉了 G 槽上
傑克飛的完整版。這組測試釘住「驗收站不會真的做」那幾條路。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi import HTTPException

from thousand_sunny import acceptance


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(acceptance.ENV, "1")


@pytest.fixture
def no_spawn(monkeypatch):
    """任何一條路真的去開子程序，就是測試失敗。"""

    def boom(*args, **kwargs):  # pragma: no cover - 走到這裡就是 bug
        raise AssertionError(f"acceptance site spawned a process: {args[:1]}")

    monkeypatch.setattr(subprocess, "Popen", boom)


class TestSwitch:
    def test_off_by_default(self, monkeypatch):
        monkeypatch.delenv(acceptance.ENV, raising=False)
        assert acceptance.active() is False
        acceptance.refuse("用 Resolve 輸出影片")  # 正式站：什麼都不做

    @pytest.mark.parametrize("value", ["1", "true", "YES", " on "])
    def test_on_values(self, monkeypatch, value):
        monkeypatch.setenv(acceptance.ENV, value)
        assert acceptance.active() is True

    @pytest.mark.parametrize("value", ["", "0", "false", "no"])
    def test_off_values(self, monkeypatch, value):
        monkeypatch.setenv(acceptance.ENV, value)
        assert acceptance.active() is False

    def test_refuse_says_what_it_did_not_do(self, on):
        with pytest.raises(HTTPException) as caught:
            acceptance.refuse("用 Resolve 輸出影片")
        assert caught.value.status_code == 409
        assert caught.value.detail == "這是驗收站，不會真的用 Resolve 輸出影片。"


class TestGuardedPaths:
    def test_packaging_export_refused(self, on, no_spawn, tmp_path, monkeypatch):
        from thousand_sunny.routers import packaging

        (tmp_path / "ep").mkdir()
        monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(tmp_path))
        with pytest.raises(HTTPException) as caught:
            packaging._ensure_publish_prep("ep", "full")
        assert caught.value.status_code == 409
        assert not (tmp_path / "ep" / "highlights").exists()

    def test_highlight_export_refused(self, on, no_spawn, tmp_path):
        from thousand_sunny.routers import highlight_review

        with pytest.raises(HTTPException) as caught:
            highlight_review._start_publish_prep(tmp_path, "long-1")
        assert caught.value.status_code == 409
        assert not (tmp_path / "highlights").exists()

    def test_upload_workers_refused(self, on, no_spawn):
        from thousand_sunny.routers import publish_review

        with pytest.raises(HTTPException):
            publish_review._spawn_publish_worker("ep", "full")
        with pytest.raises(HTTPException):
            publish_review._spawn_upload_worker("ep", "full", "--run")

    def test_carousel_autorun_off(self, on, monkeypatch):
        from thousand_sunny.routers import carousel_review

        monkeypatch.setenv("NAKAMA_CAROUSEL_AUTORUN", "1")
        assert carousel_review._autorun_enabled() is False
        # 修修在驗收站改圖卡的字要會出圖：只放行這一項
        monkeypatch.setenv("NAKAMA_ACCEPTANCE_ALLOW", "fb_post,carousel_edit")
        assert carousel_review._autorun_enabled() is True

    def test_carousel_autorun_untouched_off_site(self, monkeypatch):
        from thousand_sunny.routers import carousel_review

        monkeypatch.delenv(acceptance.ENV, raising=False)
        monkeypatch.setenv("NAKAMA_CAROUSEL_AUTORUN", "1")
        assert carousel_review._autorun_enabled() is True


class TestUploadRoutesRefuseBeforeWriting:
    """擋在最前面：不能先把狀態寫成 approved 再發現不能上傳。"""

    @pytest.mark.parametrize(
        "path",
        [
            "/bridge/publish/ep/full/approve-upload",
            "/bridge/publish/ep/full/retry-cc",
            "/bridge/publish/ep/full/retry/youtube",
        ],
    )
    def test_refused(self, on, no_spawn, monkeypatch, path):
        from fastapi.testclient import TestClient

        from thousand_sunny.routers import publish_review

        touched: list[str] = []
        monkeypatch.setattr(publish_review, "check_auth", lambda _cookie: True)
        monkeypatch.setattr(
            publish_review, "update_target", lambda *a, **k: touched.append("update")
        )
        monkeypatch.setattr(
            publish_review, "_yt_target", lambda *a, **k: touched.append("read") or ({}, {})
        )
        from fastapi import FastAPI

        app = FastAPI()
        app.include_router(publish_review.page_router)
        response = TestClient(app).post(path, data={})
        assert response.status_code == 409, response.text
        assert "驗收站" in response.json()["detail"]
        assert touched == []


def test_build_endpoint_reports_acceptance(on, monkeypatch):
    from thousand_sunny.routers import bridge

    assert bridge.build_identity()["acceptance"] is True
    monkeypatch.delenv(acceptance.ENV)
    assert bridge.build_identity()["acceptance"] is False


def test_chip_renders_acceptance():
    js = (
        Path(__file__).resolve().parents[2] / "thousand_sunny" / "static" / "chassis_nav.js"
    ).read_text(encoding="utf-8")
    assert "build.acceptance" in js
    assert "驗收站" in js
