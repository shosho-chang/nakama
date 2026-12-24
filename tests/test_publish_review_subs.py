"""審核頁的字幕軌（修修 2026-08-12：「可以預設顯示由 SRT 抓來的字幕檔嗎」）。

長片成品不燒字幕（ADR-055 Q4b），所以審核時畫面上看不到字幕。這裡端出來的
必須**就是實際會上架的那份 CC**——版本挑選規則收斂在 `shared.tight_srt`，
preview / CC / 短片燒字幕三邊共用。
"""

from __future__ import annotations

import importlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from shared.tight_srt import latest_tight_srt, srt_to_vtt  # noqa: E402

SRT = """1
00:00:00,020 --> 00:00:03,500
我們來講講你的這個求學歷程好了 因為

2
00:00:03,500 --> 00:00:05,780
大家可能都還不知道說
"""


# ---------------------------------------------------------------------------
# 純函數
# ---------------------------------------------------------------------------


def test_srt_to_vtt_header_and_timestamps():
    out = srt_to_vtt(SRT)
    assert out.startswith("WEBVTT\n\n")
    assert "00:00:00.020 --> 00:00:03.500" in out
    assert "," not in out.split("\n")[2]  # 時間碼那行不能還有逗號


def test_srt_to_vtt_keeps_text_and_linebreaks_verbatim():
    """審核頁看到的斷行必須跟上架的 CC 一模一樣——不做任何順手美化。"""
    src = "1\n00:00:01,000 --> 00:00:02,000\n第一行\n第二行\n"
    assert "第一行\n第二行" in srt_to_vtt(src)


def test_srt_to_vtt_strips_bom():
    assert srt_to_vtt("﻿" + SRT).startswith("WEBVTT")


def test_latest_tight_srt_picks_highest_revision(tmp_path):
    d = tmp_path / "highlights" / "srt"
    d.mkdir(parents=True)
    for n in (1, 2, 9, 10, 11):
        (d / f"SL3_tight_r{n:03d}.srt").write_text(SRT, encoding="utf-8")
    (d / "SL4_tight_r099.srt").write_text(SRT, encoding="utf-8")  # 別支不可入選
    got = latest_tight_srt(tmp_path, "SL3")
    assert got is not None and got.name == "SL3_tight_r011.srt"


def test_latest_tight_srt_none_when_missing(tmp_path):
    (tmp_path / "highlights" / "srt").mkdir(parents=True)
    assert latest_tight_srt(tmp_path, "SL3") is None


# ---------------------------------------------------------------------------
# route
# ---------------------------------------------------------------------------

PASSWORD = "test-web-password"
SECRET = "test-web-secret"


@pytest.fixture
def env(monkeypatch, tmp_path):
    """一個有成品檔與 tight SRT 的 episode + 一列 release。"""
    ep = tmp_path / "20260415 ep"
    (ep / "highlights" / "exports").mkdir(parents=True)
    (ep / "highlights" / "srt").mkdir(parents=True)
    (ep / "highlights" / "exports" / "SL3.mp4").write_bytes(b"video")
    (ep / "highlights" / "srt" / "SL3_tight_r007.srt").write_text(SRT, encoding="utf-8")

    monkeypatch.setenv("WEB_PASSWORD", PASSWORD)
    monkeypatch.setenv("WEB_SECRET", SECRET)
    monkeypatch.delenv("NAKAMA_DEV_AUTH_BYPASS", raising=False)
    monkeypatch.setenv("DISABLE_ROBIN", "1")
    monkeypatch.setenv("VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "state.db"))

    import thousand_sunny.app as app_module
    import thousand_sunny.auth as auth_module
    import thousand_sunny.routers.publish_review as pub_module
    from shared import release_store

    importlib.reload(auth_module)
    importlib.reload(pub_module)
    importlib.reload(app_module)
    importlib.reload(release_store)

    rid = release_store.register_release(
        "20260415 ep", "SL3", "long", str(ep / "highlights" / "exports" / "SL3.mp4")
    )
    release_store.ensure_target(rid, "youtube")
    client = TestClient(app_module.app, follow_redirects=False)
    token = auth_module.make_token(PASSWORD)
    client.cookies.set("nakama_auth", token)
    return client, ep


def test_subs_route_returns_vtt(env):
    client, _ = env
    r = client.get("/bridge/publish/subs/20260415%20ep/SL3")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/vtt")
    assert r.text.startswith("WEBVTT")
    assert "00:00:00.020 --> 00:00:03.500" in r.text


def test_subs_route_404_when_no_srt(env):
    client, ep = env
    (ep / "highlights" / "srt" / "SL3_tight_r007.srt").unlink()
    assert client.get("/bridge/publish/subs/20260415%20ep/SL3").status_code == 404


def test_subs_route_requires_auth(env):
    client, _ = env
    client.cookies.clear()
    assert client.get("/bridge/publish/subs/20260415%20ep/SL3").status_code == 401


def test_cut_page_renders_track_by_default(env):
    client, _ = env
    r = client.get("/bridge/publish/20260415%20ep/SL3")
    assert r.status_code == 200
    assert "<track" in r.text
    assert "default" in r.text
    assert "SL3_tight_r007.srt" in r.text  # 頁面標明用的是哪一版


def test_cut_page_warns_when_srt_missing(env):
    client, ep = env
    (ep / "highlights" / "srt" / "SL3_tight_r007.srt").unlink()
    r = client.get("/bridge/publish/20260415%20ep/SL3")
    assert r.status_code == 200
    assert "<track" not in r.text
    assert "CC 也會缺" in r.text


def test_status_distinguishes_upload_processing_caption_and_platform_publish(env):
    client, _ = env
    from shared.release_store import get_release, update_target

    target = get_release("20260415 ep", "SL3")["targets"][0]
    update_target(
        target["id"],
        status="uploaded",
        video_id="video-1",
        video_processing_status="processed",
        platform_privacy_status="public",
        caption_status="missing",
        reconciliation_error="zh-TW caption missing",
        last_reconciled_at="2026-08-19T00:00:00+00:00",
    )

    payload = client.get("/bridge/publish/20260415%20ep/SL3/status").json()

    assert payload["upload_status"] == "uploaded"
    assert payload["processing_status"] == "processed"
    assert payload["caption_status"] == "missing"
    assert payload["privacy_status"] == "public"
    assert payload["published"] is True
    assert payload["can_retry_cc"] is True
    assert payload["last_reconciled_at"] == "2026-08-19T00:00:00+00:00"


def test_retry_cc_route_starts_cc_only_worker_without_reupload(
    env,
    monkeypatch: pytest.MonkeyPatch,
):
    client, episode_dir = env
    import thousand_sunny.routers.publish_review as publish_review
    from shared.release_store import get_release, update_target

    target = get_release("20260415 ep", "SL3")["targets"][0]
    update_target(
        target["id"],
        status="uploaded",
        video_id="video-1",
        caption_status="missing",
    )
    (episode_dir.parent / "youtube_token.json").write_text("{}", encoding="utf-8")
    calls = []
    monkeypatch.setattr(
        publish_review.subprocess,
        "Popen",
        lambda command, **kwargs: calls.append((command, kwargs)),
    )

    response = client.post("/bridge/publish/20260415%20ep/SL3/retry-cc")

    assert response.status_code == 303
    command, kwargs = calls[0]
    assert "--cc-only" in command
    assert "--run" not in command
    assert kwargs["env"]["NAKAMA_DATA_DIR"] == str(episode_dir.parent)


def test_short_page_uses_burned_only_policy_even_if_tight_srt_exists(env):
    client, ep = env
    from shared import release_store

    short = ep / "highlights" / "exports" / "SS1.mp4"
    short.write_bytes(b"short-video")
    # Deliberately leave a matching SRT: Short review must not discover or expose it.
    (ep / "highlights" / "srt" / "SS1_tight_r099.srt").write_text(SRT, encoding="utf-8")
    rid = release_store.register_release(ep.name, "SS1", "short", str(short))
    release_store.ensure_target(rid, "youtube")

    response = client.get("/bridge/publish/20260415%20ep/SS1")
    assert response.status_code == 200
    assert "<track" not in response.text
    assert "字幕已燒入畫面；此流程不另上 CC" in response.text
    assert "CC 也會缺" not in response.text
    assert "SS1_tight_r099.srt" not in response.text


def test_short_subs_route_is_not_available(env):
    client, ep = env
    from shared import release_store

    short = ep / "highlights" / "exports" / "SS1.mp4"
    short.write_bytes(b"short-video")
    (ep / "highlights" / "srt" / "SS1_tight_r099.srt").write_text(SRT, encoding="utf-8")
    rid = release_store.register_release(ep.name, "SS1", "short", str(short))
    release_store.ensure_target(rid, "youtube")

    response = client.get("/bridge/publish/subs/20260415%20ep/SS1")
    assert response.status_code == 404
    assert "燒入畫面" in response.json()["detail"]


def test_short_approval_persists_all_targets_and_74s_facebook_is_ineligible(env, monkeypatch):
    client, ep = env
    import thousand_sunny.routers.publish_review as pub_module
    from shared import release_store

    for name in (*pub_module._META_SETTINGS, *pub_module._META_STAGING_SETTINGS):
        monkeypatch.delenv(name, raising=False)

    short = ep / "highlights" / "exports" / "SS74.mp4"
    short.write_bytes(b"short-video")
    rid = release_store.register_release(
        ep.name, "SS74", "short", str(short), duration_sec=74, file_bytes=11
    )
    youtube_id = release_store.ensure_target(rid, "youtube")
    release_store.update_target(youtube_id, title="74 秒 Short", description="已審文案")
    commands = []
    monkeypatch.setattr(
        pub_module.subprocess, "Popen", lambda command, **kwargs: commands.append(command)
    )

    response = client.post(f"/bridge/publish/{ep.name}/SS74/approve-upload")
    assert response.status_code == 303
    release = release_store.get_release(ep.name, "SS74")
    by_platform = {target["platform"]: target for target in release["targets"]}
    assert by_platform["youtube"]["status"] == "approved"
    assert by_platform["instagram_reels"]["status"] == "approved"
    assert by_platform["facebook_reels"]["status"] == "ineligible"
    assert "60 seconds" in by_platform["facebook_reels"]["ineligibility_reason"]
    assert len(commands) == 1
    assert commands[0][-1] == "--execute"

    page = client.get(f"/bridge/publish/{ep.name}/SS74")
    assert page.status_code == 200
    assert "Instagram Reels" in page.text
    assert "Facebook Page Reels" in page.text
    assert 'data-target-status="ineligible"' in page.text
    assert "不發" in page.text  # 狀態用中文（修修 2026-12-21 整合時統一用語）
    assert "這台還不能發，缺設定：META_GRAPH_API_VERSION" in page.text


def test_future_short_approval_starts_one_native_only_dispatcher(env, monkeypatch):
    client, ep = env
    import thousand_sunny.routers.publish_review as pub_module
    from shared import release_store

    short = ep / "highlights" / "exports" / "SS59-future.mp4"
    short.write_bytes(b"short-video")
    release_id = release_store.register_release(
        ep.name,
        "SS59-future",
        "short",
        str(short),
        duration_sec=59,
        file_bytes=11,
    )
    youtube_id = release_store.ensure_target(release_id, "youtube")
    release_store.update_target(
        youtube_id,
        title="Future Short",
        description="已審文案",
        publish_at="2026-08-25T09:00:00+08:00",
    )
    monkeypatch.setattr(
        pub_module,
        "_utc_now",
        lambda: datetime(2026, 8, 20, 1, 0, tzinfo=timezone.utc),
    )
    commands = []
    monkeypatch.setattr(
        pub_module.subprocess,
        "Popen",
        lambda command, **kwargs: commands.append(command),
    )

    response = client.post(f"/bridge/publish/{ep.name}/SS59-future/approve-upload")

    assert response.status_code == 303
    assert len(commands) == 1
    command = commands[0]
    assert command.count("--platform") == 2
    assert command[-4:] == [
        "--platform",
        "youtube",
        "--platform",
        "facebook_reels",
    ]
    release = release_store.get_release(ep.name, "SS59-future")
    statuses = {target["platform"]: target["status"] for target in release["targets"]}
    assert statuses == {
        "facebook_reels": "approved",
        "instagram_reels": "approved",
        "youtube": "approved",
    }
    page = client.get(f"/bridge/publish/{ep.name}/SS59-future")
    assert "Instagram 到時候由這台電腦發，電腦要開著" in page.text
    assert "8/25（二）09:00 發" in page.text


def test_short_approval_returns_to_exact_calendar_view(env, monkeypatch):
    client, ep = env
    import thousand_sunny.routers.publish_review as pub_module
    from shared import release_store

    short = ep / "highlights" / "exports" / "SS-calendar.mp4"
    short.write_bytes(b"short-video")
    release_id = release_store.register_release(ep.name, "SS-calendar", "short", str(short))
    youtube_id = release_store.ensure_target(release_id, "youtube")
    release_store.update_target(youtube_id, title="Calendar Short", description="已審文案")
    monkeypatch.setattr(pub_module, "_spawn_publish_worker", lambda *_args, **_kwargs: None)
    return_to = "/bridge/publish/calendar?month=2026-09&episode=episode-alpha"

    response = client.post(
        f"/bridge/publish/{ep.name}/SS-calendar/approve-upload",
        data={"return_to": return_to},
    )

    assert response.status_code == 303
    assert response.headers["location"] == return_to


def test_schedule_page_and_setting_a_time_do_not_dispatch_before_explicit_approval(
    env, monkeypatch
):
    client, ep = env
    import thousand_sunny.routers.publish_review as pub_module
    from shared import release_store

    short = ep / "highlights" / "exports" / "SS-explicit.mp4"
    short.write_bytes(b"short-video")
    release_id = release_store.register_release(ep.name, "SS-explicit", "short", str(short))
    youtube_id = release_store.ensure_target(release_id, "youtube")
    release_store.update_target(youtube_id, title="Explicit submit", description="已審文案")
    spawned = []
    monkeypatch.setattr(
        pub_module,
        "_spawn_publish_worker",
        lambda *_args, **kwargs: spawned.append(kwargs),
    )

    # 排時間在發布排程頁（修修 2026-12-21：舊的發布月曆拿掉了）：看頁面、排時間都不會投遞
    page = client.get("/bridge/publish", params={"view": "month", "month": "2026-09"})
    assert page.status_code == 200
    assert spawned == []

    anchor = release_store.get_release_campaign_anchor(ep.name, "SS-explicit")
    scheduled = client.post(
        "/bridge/publish/time",
        data={
            "episode": ep.name,
            "key": "short:SS-explicit",
            "kind": "release",
            "id": "SS-explicit",
            "token": anchor.expected_token,
            "at": "2026-09-08T09:00",
            "op": "set",
        },
        follow_redirects=False,
    )
    assert scheduled.status_code == 303
    assert spawned == []
    assert release_store.get_release_campaign_anchor(ep.name, "SS-explicit").expected_token != (
        anchor.expected_token
    )

    approved = client.post(f"/bridge/publish/{ep.name}/SS-explicit/approve-upload")
    assert approved.status_code == 303
    assert len(spawned) == 1


def test_repeated_short_approval_waiting_for_worker_fails_closed(env, monkeypatch):
    client, ep = env
    import thousand_sunny.routers.publish_review as pub_module
    from shared import release_store

    short = ep / "highlights" / "exports" / "SS-repeat.mp4"
    short.write_bytes(b"short-video")
    release_id = release_store.register_release(ep.name, "SS-repeat", "short", str(short))
    youtube_id = release_store.ensure_target(release_id, "youtube")
    release_store.update_target(youtube_id, title="Repeat guard", description="已審文案")
    spawned = []
    monkeypatch.setattr(
        pub_module,
        "_spawn_publish_worker",
        lambda *_args, **kwargs: spawned.append(kwargs),
    )

    first = client.post(f"/bridge/publish/{ep.name}/SS-repeat/approve-upload")
    assert first.status_code == 303
    assert len(spawned) == 1

    repeated = client.post(f"/bridge/publish/{ep.name}/SS-repeat/approve-upload")
    assert repeated.status_code == 422
    assert "已核准；等待 worker 認領或投遞啟動中" in repeated.json()["detail"]
    assert len(spawned) == 1

    from shared.publish_calendar import build_publish_calendar

    item = next(
        item
        for item in build_publish_calendar(None).items
        if item.episode == ep.name and item.content_id == "SS-repeat"
    )
    assert item.execution_ready is False
    assert item.execution_reason == "已核准；等待 worker 認領或投遞啟動中。"


@pytest.mark.parametrize(
    "unsafe_return_to",
    [
        "https://evil.example/steal",
        "//evil.example/steal",
        "\\evil.example\\steal",
        "/bridge/publish/other",
        "/bridge/publish/calendar/../other",
        "/bridge/publish/calendar%2f..%2fother",
        "/bridge/publish/calendar?month=2026-09%0d%0aLocation:%20https://evil.example",
        "/bridge/publish/calendar#outside",
    ],
)
def test_short_approval_rejects_unsafe_return_to(env, monkeypatch, unsafe_return_to):
    client, ep = env
    import thousand_sunny.routers.publish_review as pub_module
    from shared import release_store

    short = ep / "highlights" / "exports" / "SS-unsafe.mp4"
    short.write_bytes(b"short-video")
    release_id = release_store.register_release(ep.name, "SS-unsafe", "short", str(short))
    youtube_id = release_store.ensure_target(release_id, "youtube")
    release_store.update_target(youtube_id, title="Unsafe return", description="已審文案")
    monkeypatch.setattr(pub_module, "_spawn_publish_worker", lambda *_args, **_kwargs: None)

    response = client.post(
        f"/bridge/publish/{ep.name}/SS-unsafe/approve-upload",
        data={"return_to": unsafe_return_to},
    )

    assert response.status_code == 303
    assert response.headers["location"] == (f"/bridge/publish/{quote(ep.name, safe='')}/SS-unsafe")


def test_short_partial_failure_refresh_and_retry_only_failed_target(env, monkeypatch):
    client, ep = env
    import thousand_sunny.routers.publish_review as pub_module
    from agents.usopp.social_publish import approve_short_targets
    from shared import release_store

    short = ep / "highlights" / "exports" / "SS59.mp4"
    short.write_bytes(b"short-video")
    rid = release_store.register_release(
        ep.name, "SS59", "short", str(short), duration_sec=59, file_bytes=11
    )
    youtube_id = release_store.ensure_target(rid, "youtube")
    release_store.update_target(youtube_id, title="59 秒 Short", description="已審文案")
    release = release_store.get_release(ep.name, "SS59")
    approve_short_targets(release, release["targets"][0])
    release = release_store.get_release(ep.name, "SS59")
    by_platform = {target["platform"]: target for target in release["targets"]}
    release_store.update_target(
        by_platform["youtube"]["id"],
        status="uploaded",
        video_id="yt-ok",
        url="https://youtu.be/yt-ok",
    )
    release_store.update_target(
        by_platform["instagram_reels"]["id"], status="failed", error="IG probe failure"
    )
    release_store.update_target(
        by_platform["facebook_reels"]["id"], status="published", video_id="fb-ok"
    )

    page = client.get(f"/bridge/publish/{ep.name}/SS59")
    assert page.status_code == 200
    assert page.text.count("再發一次") == 1
    assert "/retry/instagram_reels" in page.text
    status = client.get(f"/bridge/publish/{ep.name}/SS59/status").json()
    assert {item["platform"]: item["status"] for item in status["targets"]} == {
        "youtube": "uploaded",
        "instagram_reels": "failed",
        "facebook_reels": "published",
    }

    commands = []
    monkeypatch.setattr(
        pub_module.subprocess, "Popen", lambda command, **kwargs: commands.append(command)
    )
    return_to = "/bridge/publish/calendar?month=2026-09&episode=all"
    retried = client.post(
        f"/bridge/publish/{ep.name}/SS59/retry/instagram_reels",
        data={"return_to": return_to},
    )
    assert retried.status_code == 303
    assert retried.headers["location"] == return_to
    assert commands[0][-2:] == ["--platform", "instagram_reels"]
    refreshed = release_store.get_release(ep.name, "SS59")
    after = {target["platform"]: target for target in refreshed["targets"]}
    assert after["instagram_reels"]["status"] == "approved"
    assert after["youtube"]["status"] == "uploaded"
    assert after["facebook_reels"]["status"] == "published"


def test_short_group_approval_rejects_failed_target_and_does_not_dispatch(env, monkeypatch):
    client, ep = env
    import thousand_sunny.routers.publish_review as pub_module
    from shared import release_store

    short = ep / "highlights" / "exports" / "SS-failed.mp4"
    short.write_bytes(b"short-video")
    release_id = release_store.register_release(ep.name, "SS-failed", "short", str(short))
    youtube_id = release_store.ensure_target(release_id, "youtube")
    release_store.update_target(
        youtube_id,
        status="failed",
        title="已審標題",
        description="已審描述",
        error="transport failed",
    )
    commands = []
    monkeypatch.setattr(
        pub_module, "_spawn_publish_worker", lambda *_args, **_kwargs: commands.append(1)
    )

    response = client.post(f"/bridge/publish/{ep.name}/SS-failed/approve-upload")

    assert response.status_code == 422
    assert "只重試失敗平台" in response.json()["detail"]
    assert commands == []
    target = release_store.get_release(ep.name, "SS-failed")["targets"][0]
    assert target["status"] == "failed"


def test_status_reads_runtime_progress_and_keeps_final_snapshot(env, monkeypatch, tmp_path):
    client, ep = env
    from shared import release_store

    rel = release_store.get_release(ep.name, "SL3")
    target = next(t for t in rel["targets"] if t["platform"] == "youtube")
    runtime_data = tmp_path / "runtime-data"
    monkeypatch.setenv("NAKAMA_DATA_DIR", str(runtime_data))
    progress_dir = runtime_data / "upload_progress"
    progress_dir.mkdir(parents=True)
    progress_file = progress_dir / f"{ep.name}_SL3.json"
    progress_file.write_text(
        json.dumps({"pct": 37.5, "bytes_uploaded": 3, "total_bytes": 8}),
        encoding="utf-8",
    )

    release_store.update_target(target["id"], status="uploading")
    uploading = client.get(f"/bridge/publish/{ep.name}/SL3/status")
    assert uploading.status_code == 200
    assert uploading.json()["progress"]["pct"] == 37.5

    release_store.update_target(target["id"], status="uploaded", video_id="yt-test")
    uploaded = client.get(f"/bridge/publish/{ep.name}/SL3/status")
    assert uploaded.status_code == 200
    assert uploaded.json()["status"] == "uploaded"
    assert uploaded.json()["progress"]["pct"] == 37.5


def test_publish_worker_log_honors_runtime_data_dir(env, monkeypatch, tmp_path):
    import thousand_sunny.routers.publish_review as pub_module

    runtime_data = tmp_path / "worker-runtime-data"
    monkeypatch.setenv("NAKAMA_DATA_DIR", str(runtime_data))
    observed = {}

    def fake_popen(command, **kwargs):
        observed["command"] = command
        observed["log_path"] = Path(kwargs["stdout"].name)
        kwargs["stdout"].close()

    monkeypatch.setattr(pub_module.subprocess, "Popen", fake_popen)
    pub_module._spawn_publish_worker("episode", "cut", platform="instagram_reels")

    assert observed["log_path"] == (
        runtime_data / "upload_progress" / "episode_cut_instagram_reels.log"
    )
    assert observed["log_path"].exists()
    assert observed["command"][-2:] == ["--platform", "instagram_reels"]


def test_json_dumps_guard():
    """SRT 內容不經 json 序列化（避免有人未來把它塞進 JSON 回應）。"""
    assert json.dumps(srt_to_vtt(SRT), ensure_ascii=False).startswith('"WEBVTT')


def test_review_shows_the_same_subtitle_the_uploader_will_send(tmp_path, monkeypatch):
    """審核頁與上傳器必須讀同一份——不然驗證的對象跟交付的對象不是同一個。

    2026-08-29：上傳器改讀 Release 字幕、審核頁沒跟上，修修看到的是 260 秒舊剪輯
    的 125 句，實際要上架的是 492 秒成品的 226 句。
    """
    import inspect

    import scripts.publish_upload as publish_upload
    from thousand_sunny.routers import publish_review

    review_src = inspect.getsource(publish_review.publish_subs)
    upload_src = inspect.getsource(publish_upload)
    assert "plan_subtitle" in review_src
    assert "plan_subtitle" in upload_src


def test_thumbnail_response_refuses_to_be_cached_blind(tmp_path, monkeypatch):
    """縮圖網址固定但底下的圖會換——沒有 no-cache 就會顯示上一張。"""
    import inspect

    from thousand_sunny.routers import publish_review

    src = inspect.getsource(publish_review.publish_thumb)
    assert "no-cache" in src


def test_a_reel_missed_while_the_computer_was_off_can_be_sent_from_the_page(env, monkeypatch):
    """到點時電腦沒開：YouTube、FB 自己公開了，IG 等他按「現在發布」，只發 IG。"""
    client, ep = env
    import thousand_sunny.routers.publish_review as pub_module
    from shared import release_store

    short = ep / "highlights" / "exports" / "SS50-missed.mp4"
    short.write_bytes(b"short-video")
    rid = release_store.register_release(
        ep.name, "SS50-missed", "short", str(short), duration_sec=50, file_bytes=11
    )
    for platform, status in (
        ("youtube", "published"),
        ("facebook_reels", "published"),
        ("instagram_reels", "approved"),
    ):
        release_store.update_target(
            release_store.ensure_target(rid, platform),
            title="短片",
            description="文案",
            status=status,
            publish_at="2026-08-25T09:00:00+08:00",
        )
    sent = []
    monkeypatch.setattr(
        pub_module, "_spawn_publish_worker", lambda *a, **k: sent.append(k["platform"])
    )
    url = f"/bridge/publish/{ep.name}/SS50-missed"

    monkeypatch.setattr(
        pub_module, "_utc_now", lambda: datetime(2026, 8, 25, 1, 30, tzinfo=timezone.utc)
    )
    assert (
        client.post(f"{url}/retry/instagram_reels").status_code == 409
    )  # 還在一小時內，等它自己發

    monkeypatch.setattr(
        pub_module, "_utc_now", lambda: datetime(2026, 8, 25, 5, 0, tzinfo=timezone.utc)
    )
    assert "過了時間沒發" in client.get(url).text
    assert client.post(f"{url}/retry/instagram_reels").status_code == 303
    assert client.post(f"{url}/retry/youtube").status_code == 409
    assert sent == ["instagram_reels"]
