"""thousand_sunny.youtube_status — Bridge 自己去問 YouTube，不靠修修標記。

修修 2026-12-22：「YouTube 早就設公開，為什麼這邊還是顯示還沒排？」——Bridge 只在上傳
完成那一刻問過一次 YouTube。這裡驗：定時那一批只花一次 videos.list、問完寫回；「現在確認」
連字幕一起問；上傳後換標題封面時描述與標籤原樣帶回去（videos.update 沒帶到的會被清掉）。
DB 走 conftest 的 isolated_db。
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from agents.usopp.youtube_publish import reconcile_privacy_batch
from shared import release_store
from thousand_sunny import youtube_status

NOW = datetime(2026, 12, 22, 4, 0, tzinfo=UTC)
EP = "20261218 傑克飛"


class _Req:
    def __init__(self, fn):
        self._fn = fn

    def execute(self):
        return self._fn()


class FakeYouTube:
    """只做這個模組會呼叫的那幾個 API，並記下每一次呼叫。"""

    def __init__(self, videos: dict[str, dict] | None = None, snippet: dict | None = None):
        self.videos_by_id = videos or {}
        self.snippet = snippet or {}
        self.calls: list[tuple] = []

    def videos(self):
        yt = self

        class _Videos:
            def list(self, part, id, maxResults=None):  # noqa: A002 — 跟 API 同名
                yt.calls.append(("videos.list", part, id))
                ids = id.split(",")
                if part == "snippet":
                    return _Req(
                        lambda: {
                            "items": [
                                {"id": i, "snippet": dict(yt.snippet)}
                                for i in ids
                                if i in yt.videos_by_id
                            ]
                        }
                    )
                return _Req(
                    lambda: {"items": [yt.videos_by_id[i] for i in ids if i in yt.videos_by_id]}
                )

            def update(self, part, body):
                yt.calls.append(("videos.update", part, body))
                return _Req(lambda: body)

        return _Videos()

    def thumbnails(self):
        yt = self

        class _Thumbs:
            def set(self, videoId, media_body):  # noqa: N803 — 跟 API 同名
                yt.calls.append(("thumbnails.set", videoId, media_body))
                return _Req(lambda: {})

        return _Thumbs()

    def captions(self):
        yt = self

        class _Captions:
            def list(self, part, videoId):  # noqa: N803
                yt.calls.append(("captions.list", videoId))
                return _Req(
                    lambda: {"items": [{"snippet": {"language": "zh-TW", "status": "serving"}}]}
                )

        return _Captions()


def _video(video_id: str, privacy: str, publish_at: str | None = None) -> dict:
    status = {"privacyStatus": privacy, "uploadStatus": "processed"}
    if publish_at:
        status["publishAt"] = publish_at
    return {
        "id": video_id,
        "status": status,
        "processingDetails": {"processingStatus": "succeeded"},
    }


def _uploaded(cut_id: str, video_id: str, **fields) -> int:
    rid = release_store.register_release(EP, cut_id, "long", f"G:/x/{cut_id}.mp4")
    tid = release_store.ensure_target(rid, "youtube")
    release_store.update_target(
        tid,
        status="uploaded",
        video_id=video_id,
        platform_privacy_status="private",
        caption_status="serving",
        **fields,
    )
    return tid


def _target(cut_id: str) -> dict:
    return youtube_status.target_of(EP, cut_id)


class TestBatch:
    def test_one_call_answers_public_scheduled_and_missing(self):
        yt = FakeYouTube(
            {
                "pub": _video("pub", "public"),
                "sch": _video("sch", "private", "2026-12-25T04:00:00Z"),
            }
        )
        targets = [
            {"id": 1, "video_id": "pub"},
            {"id": 2, "video_id": "sch"},
            {"id": 3, "video_id": "gone"},
        ]
        out = {t["id"]: f for t, f in reconcile_privacy_batch(yt, targets, now=NOW)}

        assert [c[0] for c in yt.calls] == ["videos.list"]  # 一批一次，不問字幕
        assert out[1]["status"] == "published" and out[1]["platform_privacy_status"] == "public"
        assert (
            out[2]["status"] == "uploaded"
            and out[2]["platform_publish_at"] == "2026-12-25T04:00:00Z"
        )
        assert (
            out[3]["status"] == "failed"
            and out[3]["reconciliation_error"] == "video missing on YouTube"
        )
        assert all("caption_status" not in f for f in out.values())

    def test_more_than_fifty_is_split(self):
        videos = {f"v{i}": _video(f"v{i}", "private") for i in range(60)}
        yt = FakeYouTube(videos)
        reconcile_privacy_batch(yt, [{"id": i, "video_id": f"v{i}"} for i in range(60)], now=NOW)
        assert [len(c[2].split(",")) for c in yt.calls] == [50, 10]


class TestCheckPending:
    def test_writes_back_what_youtube_says(self):
        """傑克飛 12/22 的樣子：資料庫還停在上傳當下的「私人」，YouTube 上已經公開。"""
        _uploaded("full", "bwTXdVCqgCE")
        yt = FakeYouTube({"bwTXdVCqgCE": _video("bwTXdVCqgCE", "public")})

        assert youtube_status.check_pending(yt, now=NOW) == 1
        t = _target("full")
        assert t["status"] == "published" and t["platform_privacy_status"] == "public"
        assert t["caption_status"] == "serving"  # 字幕沒問，原樣留著
        assert t["last_reconciled_at"].startswith("2026-12-22T04:00")

    def test_published_ones_are_not_asked_again(self):
        _uploaded("full", "a")
        release_store.update_target(_target("full")["id"], status="published")
        assert youtube_status.pending_targets() == []

    def test_nothing_to_ask_never_touches_the_credentials(self, monkeypatch):
        def boom():
            raise AssertionError("沒有要問的就不該讀憑證")

        monkeypatch.setattr(youtube_status, "load_service", boom)
        assert youtube_status.check_pending() == 0


class TestCheckOne:
    def test_asks_this_video_with_captions(self):
        _uploaded("full", "a")
        yt = FakeYouTube({"a": _video("a", "public")})
        result = youtube_status.check_one(EP, "full", service=yt)
        assert result["ok"] and result["status"] == "published"
        assert ("captions.list", "a") in yt.calls

    def test_a_failure_is_written_where_the_page_shows_it(self, monkeypatch):
        _uploaded("full", "a")

        def no_token():
            raise RuntimeError("YouTube credentials are unavailable")

        monkeypatch.setattr(youtube_status, "load_service", no_token)
        result = youtube_status.check_one(EP, "full")
        assert result == {"ok": False, "error": "YouTube credentials are unavailable"}
        assert "YouTube 確認失敗" in _target("full")["reconciliation_error"]

    def test_not_uploaded_is_refused(self):
        rid = release_store.register_release(EP, "full", "long", "G:/x/full.mp4")
        release_store.ensure_target(rid, "youtube")
        with pytest.raises(LookupError):
            youtube_status.check_one(EP, "full", service=FakeYouTube())


class TestPushTitleAndCover:
    def test_title_change_keeps_description_and_tags(self, tmp_path: Path):
        _uploaded("full", "a", title="舊標題")
        yt = FakeYouTube(
            {"a": _video("a", "public")},
            snippet={
                "title": "舊標題",
                "description": "描述不能被清掉",
                "tags": ["podcast"],
                "categoryId": "22",
                "channelId": "UC-read-only",
                "thumbnails": {"default": {}},
            },
        )
        youtube_status.push_title_and_cover(_target("full"), title="新標題", service=yt)

        update = next(c for c in yt.calls if c[0] == "videos.update")
        assert update[2]["snippet"] == {
            "title": "新標題",
            "description": "描述不能被清掉",
            "tags": ["podcast"],
            "categoryId": "22",
        }
        assert _target("full")["title"] == "新標題"
        assert not any(c[0] == "thumbnails.set" for c in yt.calls)

    def test_cover_change_uploads_the_file_and_records_it(self, tmp_path: Path):
        _uploaded("full", "a", thumbnail_path="covers/old.png")
        (tmp_path / "covers").mkdir()
        (tmp_path / "covers" / "new.png").write_bytes(b"png")
        yt = FakeYouTube({"a": _video("a", "private")})
        youtube_status.push_title_and_cover(
            _target("full"), thumbnail_ref="covers/new.png", vault=tmp_path, service=yt
        )
        assert yt.calls == [("thumbnails.set", "a", str(tmp_path / "covers" / "new.png"))]
        t = _target("full")
        assert t["thumbnail_path"] == "covers/new.png" and t["thumbnail_status"] == "set"

    def test_a_missing_cover_file_sends_nothing(self, tmp_path: Path):
        _uploaded("full", "a", thumbnail_path="covers/old.png")
        yt = FakeYouTube({"a": _video("a", "private")})
        with pytest.raises(FileNotFoundError):
            youtube_status.push_title_and_cover(
                _target("full"),
                title="新標題",
                thumbnail_ref="covers/nope.png",
                vault=tmp_path,
                service=yt,
            )
        assert yt.calls == []
        assert _target("full")["title"] is None


def test_background_checks_can_be_switched_off(monkeypatch):
    monkeypatch.setenv(youtube_status.SWITCH_ENV, "0")
    assert youtube_status.start_background_checks() is None


def test_token_path_can_point_at_the_real_one(monkeypatch, tmp_path):
    monkeypatch.setenv(youtube_status.TOKEN_ENV, str(tmp_path / "youtube_token.json"))
    assert youtube_status.token_path() == tmp_path / "youtube_token.json"
