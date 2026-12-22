"""thousand_sunny.episode_deliverables — Project 頁「產出」區的狀態投影。

每一條都對到一個檔或一個 Release Target 欄位：照著修修 2026-12-05 那集（毛巾）
當下真實的樣子建 fixture，再推到後面幾個階段。DB 走 conftest 的 isolated_db。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from shared import release_store
from thousand_sunny import episode_deliverables as ed
from thousand_sunny import social_post_review as spr

NOW = datetime(2026, 12, 5, 4, 0, tzinfo=UTC)  # 12/05 12:00 台北
EP = "20261128 毛巾"


def _write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _json(path: Path, payload: object) -> Path:
    return _write(path, json.dumps(payload, ensure_ascii=False))


@pytest.fixture
def episode(tmp_path: Path) -> Path:
    d = tmp_path / "Footages" / EP
    _write(d / "editorial-master" / "v1" / "EDITORIAL-MASTER.json", "{}")
    return d


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    return tmp_path / "vault"


def _approve_packaging(vault: Path, *cut_ids: str, titles: int = 5, packages: int = 3) -> None:
    slug = vault / "Attachments" / "packaging" / "20261128-maojin"
    cuts = [{"cut_id": c, "titles": [{}] * titles, "packages": [{}] * packages} for c in cut_ids]
    _json(slug / "packages.json", {"episode": EP, "cuts": cuts})
    _json(
        slug / "approval.json",
        {"episode": EP, "approvals": [{"cut_id": c, "approved": True} for c in cut_ids]},
    )


def _release(cut_id: str, fmt: str = "long", duration: float = 4476.0, **targets) -> None:
    rid = release_store.register_release(
        EP, cut_id, fmt, f"G:/x/{cut_id}.mp4", duration_sec=duration
    )
    for platform, fields in (targets or {"youtube": {}}).items():
        tid = release_store.ensure_target(rid, platform)
        if fields:
            release_store.update_target(tid, **fields)


def _collect(episode: Path, vault: Path | None = None, **kw) -> dict[str, ed.Deliverable]:
    kw.setdefault("carousel_lookup", lambda _ep: None)
    kw.setdefault("finished_lookup", lambda _dir: {})
    result = ed.collect(episode, vault=vault, now=NOW, **kw)
    return {d.key: d for d in result.items}


class TestFullEpisode:
    def test_uploaded_private_without_schedule_is_your_move_in_studio(self, episode, vault):
        """毛巾 12/05 的真實狀態：已上傳、私人、YouTube 處理中、沒排公開時間。"""
        _approve_packaging(vault, "full")
        _release(
            "full",
            youtube={
                "status": "uploaded",
                "platform_privacy_status": "private",
                "video_processing_status": "processing",
                "caption_status": "serving",
                "thumbnail_status": "set",
                "title": "AI 時代除了工作",
                "thumbnail_path": "Attachments/packaging/20261128-maojin/pkg-full-1.png",
            },
        )
        d = _collect(episode, vault)["full-youtube"]
        assert d.stages[d.at] == "公開"
        assert (d.who, d.action) == ("you", "到 YouTube Studio 設公開")
        assert d.title == "AI 時代除了工作"
        assert d.targets[0].text == "已上傳・私人・處理中"
        assert "74.6 分" in d.meta and "字幕 CC 已上" in d.meta and "封面已設" in d.meta
        assert d.href == "/bridge/publish/20261128%20%E6%AF%9B%E5%B7%BE/full"
        assert d.thumb_url == "/bridge/publish/thumb/20261128%20%E6%AF%9B%E5%B7%BE/full"

    def test_future_publish_time_waits(self, episode, vault):
        _approve_packaging(vault, "full")
        _release(
            "full",
            youtube={
                "status": "uploaded",
                "platform_privacy_status": "private",
                "platform_publish_at": "2026-12-07T12:00:00+00:00",
            },
        )
        d = _collect(episode, vault)["full-youtube"]
        assert (d.who, d.action) == ("wait", "12/07 20:00 公開")

    def test_public_is_done(self, episode, vault):
        _approve_packaging(vault, "full")
        _release("full", youtube={"status": "uploaded", "platform_privacy_status": "public"})
        d = _collect(episode, vault)["full-youtube"]
        assert d.at == len(d.stages) and d.who == "done"
        assert d.targets[0].text == "已發布"

    def test_later_evidence_covers_a_missing_packaging_record(self, episode, vault):
        """舊集數沒有 approval.json，但影片早就上傳了——不能說它卡在標題封面。"""
        _release("full", youtube={"status": "uploaded", "platform_privacy_status": "private"})
        d = _collect(episode, vault)["full-youtube"]
        assert d.stages[d.at] == "公開"

    def test_packaging_ready_but_not_approved_points_to_the_gate(self, episode, vault):
        slug = vault / "Attachments" / "packaging" / "20261128-maojin"
        _json(
            slug / "packages.json",
            {"episode": EP, "cuts": [{"cut_id": "full", "titles": [{}] * 5, "packages": [{}] * 3}]},
        )
        _release("full")  # 定稿後完整版先輸出（2026-12-21 起「輸出」排在「標題封面」前面）
        d = _collect(episode, vault)["full-youtube"]
        assert (d.stages[d.at], d.who, d.action) == ("封面", "you", "挑標題封面")
        assert d.href == "/bridge/packaging/20261128-maojin?cut=full"

    def test_before_the_master_is_sealed_the_full_row_walks_your_resolve_steps(self, tmp_path):
        """剪正片、片頭片尾、定稿是修修在 Resolve 與對話裡做的事；工作台讀檔案就知道到哪。"""
        bare = tmp_path / "Footages" / EP
        bare.mkdir(parents=True)
        items = _collect(bare)
        full = items["full-youtube"]
        assert (full.stages[full.at], full.who, full.action) == ("剪輯", "you", "剪正片")
        assert items["podcast-audio"].who == "wait"
        assert items["long-pick"].who == "wait"

        _write(bare / "intro-outro" / "C5497.16k.wav")  # 「剪好了」之後才開始做片頭片尾
        full = _collect(bare)["full-youtube"]
        assert (full.stages[full.at], full.who) == ("片頭", "me")

        _write(bare / "intro-outro" / "intro-outro.cues.json", "{}")  # 片頭片尾字幕上軌了
        full = _collect(bare)["full-youtube"]
        assert (full.stages[full.at], full.who, full.action) == ("定稿", "you", "看完整版、定稿")
        assert full.href is None

    def test_sealed_but_not_exported_offers_the_export_button(self, episode, vault):
        d = _collect(episode, vault)["full-youtube"]
        assert (d.stages[d.at], d.who, d.action) == ("輸出", "you", "輸出完整版")
        assert d.export is True

    def test_a_running_export_is_the_machines_and_hides_the_button(self, episode, vault):
        from shared.background_job import new_job

        _json(
            episode / "highlights" / "exports" / ".publish_prep_full.json",
            new_job(status="rendering", timeout_seconds=7200, episode=EP, cut_id="full"),
        )
        result = ed.collect(episode, vault=vault, now=NOW, carousel_lookup=lambda _ep: None)
        d = {x.key: x for x in result.items}["full-youtube"]
        assert (d.stages[d.at], d.who, d.action, d.export) == (
            "輸出",
            "me",
            "Resolve 輸出中",
            False,
        )
        assert result.running.startswith("Resolve：輸出完整節目")

    def test_session_export_without_a_receipt_is_still_running(self, episode, vault):
        """定稿後 session 自己跑 publish_prep --cut full：沒有 receipt，成品檔一邊輸出一邊長。
        這時不能再給按鈕，否則會開第二個 Resolve 輸出。"""
        _write(episode / "final" / f"{EP}.mp4")
        d = _collect(episode, vault)["full-youtube"]
        assert (d.who, d.action, d.export) == ("me", "Resolve 輸出中", False)


class TestPodcastAudio:
    def test_audio_and_description_ready_waits_for_spotify(self, episode):
        _write(episode / "final" / f"{EP}.mp3")
        _write(episode / "final" / "description-full.txt")
        d = _collect(episode)["podcast-audio"]
        assert (d.stages[d.at], d.who, d.action) == ("上傳", "you", "上傳 Spotify")
        assert d.mark == "spotify" and not d.marked
        assert d.targets[0].text == "沒有上傳紀錄"

    def test_manual_mark_finishes_it(self, episode):
        _write(episode / "final" / f"{EP}.mp3")
        _write(episode / "final" / "description-full.txt")
        ed.write_mark(episode, "spotify", True, now=NOW)
        d = _collect(episode)["podcast-audio"]
        assert d.who == "done" and d.marked
        assert d.targets[0].text == "已上傳（12/05 你標記）"

    def test_missing_description_is_my_job(self, episode):
        _write(episode / "final" / f"{EP}.mp3")
        d = _collect(episode)["podcast-audio"]
        assert (d.stages[d.at], d.who) == ("節目敘述", "me")
        assert d.mark is None


class TestHighlights:
    def _candidates(self, episode: Path, long: int, short: int) -> None:
        rows = [{"format": "long"}] * long + [{"format": "short"}] * short
        _json(episode / "highlights" / "candidates.json", {"candidates": rows})

    def test_ranked_candidates_wait_for_your_pick(self, episode, monkeypatch):
        self._candidates(episode, 15, 27)
        monkeypatch.setattr(ed, "_panel_ready", lambda hl, fmt: True)
        items = _collect(episode)
        long, short = items["long-pick"], items["short-pick"]
        assert (long.who, long.action, long.meta) == ("you", "挑選段", "15 個候選已排名")
        assert long.href == "/bridge/highlights/20261128%20%E6%AF%9B%E5%B7%BE?format=long"
        assert short.meta == "27 個候選已排名" and short.href.endswith("?format=short")
        assert [t.label for t in short.targets] == ["YouTube Shorts", "IG Reels", "FB Reels"]

    def test_unranked_candidates_are_still_in_review(self, episode, monkeypatch):
        self._candidates(episode, 3, 0)
        monkeypatch.setattr(ed, "_panel_ready", lambda hl, fmt: False)
        items = _collect(episode)
        assert (items["long-pick"].who, items["long-pick"].action) == ("me", "盲審中")
        assert items["short-pick"].who == "idle"

    def test_winners_become_one_row_each(self, episode, vault):
        hl = episode / "highlights"
        _json(hl / "winners.json", {"winners": [{"id": "story-L1", "title": "夫妻創業"}]})
        _json(
            hl / "winners.short.json",
            {"winners": [{"id": "punch-S1", "title": "背對背砍怪"}, {"id": "value-S2"}]},
        )
        _write(hl / "exports" / "punch-S1.mp4")
        _approve_packaging(vault, "punch-S1", titles=1, packages=0)
        _release(
            "punch-S1",
            "short",
            duration=108,
            youtube={"status": "published"},
            instagram_reels={"status": "uploaded"},
            facebook_reels={},
        )
        items = _collect(episode, vault, anchor_lookup=lambda *_: None)
        assert "long-pick" not in items and "short-pick" not in items
        long = items["long:story-L1"]
        assert (long.title, long.stages[long.at], long.who) == ("夫妻創業", "剪輯", "me")
        s1 = items["short:punch-S1"]
        assert s1.title == "背對背砍怪" and s1.meta == "punch-S1 · 1:48"
        assert [t.text for t in s1.targets] == ["已發布", "已上傳", "超過 60 秒・不發"]
        assert (s1.stages[s1.at], s1.who) == ("發布", "me")  # FB 不算，IG 還在發
        assert items["short:value-S2"].title == "value-S2"  # winners 沒寫標題就用 cut id

    def test_short_draft_target_needs_your_approval(self, episode, vault):
        hl = episode / "highlights"
        _json(hl / "winners.short.json", {"winners": [{"id": "punch-S1", "title": "t"}]})
        _approve_packaging(vault, "punch-S1", titles=1, packages=0)
        _release("punch-S1", "short", duration=50, youtube={})
        d = _collect(episode, vault, anchor_lookup=lambda *_: None)["short:punch-S1"]
        assert (d.who, d.action) == ("you", "核准發布")
        assert d.href == "/bridge/publish/20261128%20%E6%AF%9B%E5%B7%BE/punch-S1"


class TestCarousel:
    def _rendered(self, episode: Path, decision: str | None) -> None:
        root = episode / "ig-carousel"
        _write(episode / "transcript_prose.md")
        _json(root / "editorial" / "r001" / "copy_spec.v1.json", {})
        _json(root / "current.json", {"revision": "r001", "manifest_sha256": "abc"})
        if decision:
            _json(
                root / "review_feedback.v1.json",
                {
                    "revisions": [
                        {
                            "carousel_revision": "r001",
                            "manifest_sha256": "abc",
                            "decision": decision,
                        }
                    ]
                },
            )

    def test_no_prose_transcript_is_not_started(self, episode):
        d = _collect(episode)["carousel"]
        assert (d.at, d.who, d.note) == (0, "idle", "缺 transcript_prose.md")
        assert d.href is None

    def test_copy_waits_for_the_final_post(self, episode):
        """修修 2026-12-20：「Carousel 就等我看過貼文再做」——文案從定稿的 FB 貼文做。"""
        _write(episode / "transcript_prose.md")
        _write(episode / "repurpose" / "fb.md", "貼文")
        d = _collect(episode)["carousel"]
        assert (d.stages[d.at], d.who, d.action) == ("文案", "wait", "等貼文定稿")
        spr.finalize(episode)
        d = _collect(episode)["carousel"]
        # 定稿了、背景還沒開工（例如這個功能上線前就定稿）：給一顆「開始做圖卡」
        assert (d.stages[d.at], d.who, d.action, d.start) == (
            "文案",
            "you",
            "開始做圖卡",
            "開始做圖卡",
        )

    def _final_with_job(self, episode: Path, **job) -> None:
        _write(episode / "transcript_prose.md")
        _write(episode / "repurpose" / "fb.md", "EP127｜貼文")
        spr.finalize(episode)
        _json(episode / "ig-carousel" / ".autostart.json", job)

    def test_running_job_is_my_move_and_shows_in_the_machine_line(self, episode):
        """修修 2026-12-22：定稿鈕直接開工——背景在做的時候，那一列寫我在做、做到哪。"""
        self._final_with_job(
            episode,
            status="running",
            step="盲審",
            started_at="2026-12-22T02:05:00+00:00",
            deadline_at="2099-01-01T00:00:00+00:00",
        )
        result = ed.collect(
            episode, now=NOW, carousel_lookup=lambda _ep: None, finished_lookup=lambda _d: {}
        )
        d = {x.key: x for x in result.items}["carousel"]
        assert (d.who, d.action, d.note, d.start) == ("me", "做圖卡", "盲審・10:05 開始", None)
        assert result.running == "Claude：做 IG 圖卡，10:05 開始"

    def test_failed_job_is_stuck_with_the_reason_and_a_retry(self, episode):
        self._final_with_job(episode, status="failed", error="定稿的貼文裡沒有 EP 編號")
        d = _collect(episode)["carousel"]
        assert (d.who, d.action, d.note, d.start) == (
            "stuck",
            "圖卡沒做成",
            "定稿的貼文裡沒有 EP 編號",
            "再試一次",
        )

    def test_a_job_that_never_reported_back_counts_as_failed(self, episode):
        self._final_with_job(episode, status="running", deadline_at="2000-01-01T00:00:00+00:00")
        d = _collect(episode)["carousel"]
        assert (d.who, d.start) == ("stuck", "再試一次")

    def test_fb_post_is_listed_above_the_cards(self, episode):
        """修修 2026-12-22：圖卡是從定稿的貼文做的，貼文要排在上面。"""
        keys = [
            d.key
            for d in ed.collect(
                episode, now=NOW, carousel_lookup=lambda _e: None, finished_lookup=lambda _d: {}
            ).items
        ]
        assert keys.index("fb-post") < keys.index("carousel")

    def test_rendered_waits_for_your_review(self, episode):
        self._rendered(episode, None)
        d = _collect(episode)["carousel"]
        assert (d.stages[d.at], d.who, d.action) == ("審核", "you", "審圖卡")
        assert d.href == "/bridge/ig-cards/20261128%20%E6%AF%9B%E5%B7%BE"

    def test_submitted_corrections_are_my_move(self, episode):
        self._rendered(episode, "draft")
        assert _collect(episode)["carousel"].who == "me"

    def test_published_job_finishes_it(self, episode):
        self._rendered(episode, "approved")
        item = SimpleNamespace(
            phase="published",
            calendar_at=None,
            targets=(
                SimpleNamespace(platform="instagram", status="published"),
                SimpleNamespace(platform="facebook_page", status="published"),
            ),
        )
        d = _collect(episode, carousel_lookup=lambda _ep: item)["carousel"]
        assert d.who == "done" and d.at == len(d.stages)
        assert [t.text for t in d.targets] == ["已發布", "已發布", "手動"]

    def test_approved_without_job_asks_you_to_create_one(self, episode):
        self._rendered(episode, "approved")
        d = _collect(episode)["carousel"]
        assert (d.who, d.action) == ("you", "建立發布")
        assert d.href.endswith("/publish")


class TestFbPost:
    def test_draft_waits_for_you_and_links_to_the_review_page(self, episode):
        _write(episode / "transcript_prose.md")
        _write(episode / "social_brief.md")
        _write(episode / "repurpose" / "fb.md")
        d = _collect(episode)["fb-post"]
        assert (d.stages[d.at], d.who, d.action, d.mark) == (
            "定稿",
            "you",
            "看草稿、定稿",
            "fb_post",
        )
        assert d.href == "/bridge/social-post/20261128%20%E6%AF%9B%E5%B7%BE" and d.note == ""

    def test_final_moves_it_to_publishing_until_the_text_changes(self, episode):
        _write(episode / "transcript_prose.md")
        _write(episode / "social_brief.md")
        _write(episode / "repurpose" / "fb.md", "第一版")
        spr.finalize(episode)
        d = _collect(episode)["fb-post"]
        assert (d.stages[d.at], d.who, d.action) == ("發布", "you", "發布")
        assert ed.post_final(episode)
        _write(episode / "repurpose" / "fb.md", "定稿後又改了一個字")
        d = _collect(episode)["fb-post"]
        assert (d.stages[d.at], d.note) == ("定稿", "定稿後改過")
        assert not ed.post_final(episode)

    def test_publishing_also_finalizes(self, episode):
        _write(episode / "repurpose" / "fb.md", "發出去的那一版")
        ed.write_mark(episode, "fb_post", True, now=NOW)
        assert (episode / spr.FINAL_PATH).read_text(encoding="utf-8") == "發出去的那一版"
        assert ed.post_final(episode)
        # 取消標記不刪定稿：定稿是他看過的那一版，跟有沒有發出去無關
        ed.write_mark(episode, "fb_post", False)
        assert ed.post_final(episode)

    def test_review_page_is_linked_once_there_is_something_to_read(self, episode):
        # 只有逐字稿：審核頁是空的，不給連結
        _write(episode / "transcript_prose.md")
        d = _collect(episode)["fb-post"]
        assert d.href is None and d.who == "idle"
        # 對過方向（還沒草稿）就可以點進去看 brief
        _write(episode / "social_brief.md")
        assert _collect(episode)["fb-post"].href is not None
        assert ed.fb_post(episode).href == _collect(episode)["fb-post"].href

    def test_mark_publishes_it(self, episode):
        _write(episode / "repurpose" / "fb.md")
        ed.write_mark(episode, "fb_post", True, now=NOW)
        d = _collect(episode)["fb-post"]
        assert d.who == "done" and d.targets[0].text.startswith("已發布")


class TestFiltersAndMarks:
    def test_filter_counts_group_me_and_wait(self, episode, vault):
        _approve_packaging(vault, "full")
        _release(
            "full",
            youtube={
                "status": "uploaded",
                "platform_privacy_status": "private",
                "platform_publish_at": "2026-12-07T12:00:00+00:00",
            },
        )
        result = ed.collect(episode, vault=vault, now=NOW, carousel_lookup=lambda _ep: None)
        counts = {f["key"]: f["count"] for f in result.filters}
        assert counts["all"] == len(result.items) == 6
        assert counts["doing"] >= 1  # 排程中的完整節目算在「進行中」

    def test_unmark_and_unknown_key(self, episode):
        ed.write_mark(episode, "spotify", True, now=NOW)
        ed.write_mark(episode, "spotify", False)
        assert ed.read_marks(episode) == {}
        with pytest.raises(ValueError):
            ed.write_mark(episode, "tiktok", True)

    def test_episode_dir_rejects_path_syntax(self, tmp_path):
        root = tmp_path / "Footages"
        (root / EP).mkdir(parents=True)
        assert ed.resolve_episode_dir(root, EP) == root / EP
        for bad in ("..", "../x", "a/b", "C:x", ""):
            assert ed.resolve_episode_dir(root, bad) is None
        assert ed.resolve_episode_dir(None, EP) is None

    def test_for_project_without_root_says_so(self, monkeypatch):
        monkeypatch.delenv("PODCAST_EPISODES_ROOT", raising=False)
        result = ed.for_project(EP, vault=None)
        assert result is not None and "PODCAST_EPISODES_ROOT" in result.error

    def test_for_project_missing_folder(self, monkeypatch, tmp_path):
        monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(tmp_path))
        assert "找不到集數資料夾" in ed.for_project("不存在", vault=None).error

    def test_episode_folders_newest_first(self, tmp_path):
        for name in ("20260721 呂冠緯", "20261128 毛巾", "_work", ".tmp"):
            (tmp_path / name).mkdir()
        assert ed.list_episode_folders(tmp_path) == ["20261128 毛巾", "20260721 呂冠緯"]

    def test_non_episode_folders_go_last(self, tmp_path):
        # 真實 G:/Footages 底下有「直播錄影」「pipeline_out」這類不是集數的資料夾；
        # 純字串倒序會把它們排到最前面（中文、英文字母都大於數字）。
        for name in ("pipeline_out", "直播錄影", "20261128 毛巾", "20261201 初剪測試"):
            (tmp_path / name).mkdir()
        assert ed.list_episode_folders(tmp_path) == [
            "20261201 初剪測試",
            "20261128 毛巾",
            "pipeline_out",
            "直播錄影",
        ]

    def test_suggest_episode_matches_project_name(self):
        folders = ["20261201 初剪測試", "20261128 毛巾", "20260721 呂冠緯"]
        assert ed.suggest_episode("【Pod】毛巾", folders) == "20261128 毛巾"
        assert ed.suggest_episode("毛巾", folders) == "20261128 毛巾"

    def test_suggest_episode_never_guesses(self):
        assert ed.suggest_episode("【Pod】毛巾", ["20261128 毛巾", "20261205 毛巾"]) == ""
        assert ed.suggest_episode("【Pod】毛", ["20261128 毛巾"]) == ""
        assert ed.suggest_episode("【Pod】", ["20261128 毛巾"]) == ""
        assert ed.suggest_episode("直播錄影", ["直播錄影"]) == ""


def _d(key: str, who: str, *, at: int = 1, action: str = "", note: str = "", href=None):
    return ed.Deliverable(
        key=key,
        group="x",
        shape="r169",
        icon="play",
        fmt="x",
        title=key,
        stages=("選段", "剪輯", "標題封面", "上架"),
        at=at,
        who=who,
        action=action,
        href=href,
        note=note,
    )


def _result(*items: ed.Deliverable) -> ed.EpisodeDeliverables:
    return ed.EpisodeDeliverables(episode=EP, groups=(ed.DeliverableGroup("x", items),))


class TestOverview:
    """專案總覽（修修 2026-12-05）：一列一集、一欄一種產出。"""

    def test_columns_follow_the_deliverable_list(self):
        assert [c[1] for c in ed.OVERVIEW_COLUMNS] == [
            "完整影片",
            "Podcast",
            "知識型圖卡",
            "社群貼文",
            "精華影片",
            "短影片",
        ]
        keys = {
            "full-youtube": "full",
            "podcast-audio": "pod",
            "carousel": "card",
            "fb-post": "post",
            "long-pick": "long",
            "long:punch-L5": "long",
            "short-pick": "short",
            "short:hook-S2": "short",
            "longform": None,  # 認不得的不硬塞
        }
        for key, col in keys.items():
            assert ed.overview_column(key) == col

    def test_most_urgent_cut_speaks_for_the_cell(self):
        cells = ed.overview_cells(
            _result(
                _d("short:a", ed.DONE, at=4),
                _d("short:b", ed.YOU, at=2, action="選封面", href="/bridge/x"),
                _d("short:c", ed.ME, at=1),
            ),
            "/bridge/projects/P",
        )
        c = cells["short"]
        assert (c.who, c.text, c.href, c.cuts) == (ed.YOU, "3 支 · 選封面", "/bridge/x", 3)
        assert [s["state"] for s in c.stage_rows] == ["done", "done", "cur", "todo"]

    def test_done_only_when_every_cut_is_done(self):
        cells = ed.overview_cells(
            _result(_d("long:a", ed.DONE, at=4), _d("long:b", ed.DONE, at=4)),
            "/bridge/projects/P",
        )
        assert cells["long"].who == ed.DONE
        assert cells["long"].text == "2 支"  # 做完了不再寫目前那一段

    def test_nothing_to_review_yet_links_back_to_the_project_row(self):
        cells = ed.overview_cells(
            _result(_d("fb-post", ed.IDLE, at=0, note="還沒有貼文"), _d("long-pick", ed.ME, at=0)),
            "/bridge/projects/%E3%80%90Pod%E3%80%91%E6%AF%9B%E5%B7%BE",
        )
        assert cells["post"].href.endswith("#dl-fb-post")
        assert cells["post"].text == "還沒有貼文"
        assert cells["long"].text == "選段"  # 沒有下一步、沒有備註 → 目前那一段
        assert cells["long"].cuts == 0


class TestWatchFinishedCuts:
    """2026-12-21：長精華、短片多了「看成片」「輸出」兩步，狀態讀看成片頁存的審核紀錄。"""

    def _winners(self, episode: Path) -> None:
        _json(
            episode / "highlights" / "winners.json",
            {"winners": [{"id": "story-L1", "rank": 1, "title": "夫妻創業"}]},
        )

    def _long(self, episode: Path, vault: Path, status: str | None) -> ed.Deliverable:
        lookup = {"long": {"story-L1": status}} if status else {}
        return _collect(episode, vault, finished_lookup=lambda _dir: lookup)["long:story-L1"]

    def test_a_finished_cut_waiting_for_you_links_to_the_watch_page(self, episode, vault):
        self._winners(episode)
        d = self._long(episode, vault, "pending")
        assert (d.stages[d.at], d.who, d.action) == ("看片", "you", "看成片")
        assert d.href == "/bridge/highlights/20261128%20%E6%AF%9B%E5%B7%BE/finished"

    def test_asked_for_changes_is_the_machines_turn(self, episode, vault):
        self._winners(episode)
        d = self._long(episode, vault, "needs_changes")
        assert (d.stages[d.at], d.who, d.action) == ("看片", "me", "照你的意見改")

    def test_ok_but_not_exported_asks_you_to_export(self, episode, vault):
        self._winners(episode)
        d = self._long(episode, vault, "approved")
        assert (d.stages[d.at], d.who, d.action) == ("輸出", "you", "輸出成品")
        assert d.href.endswith("/finished")

    def test_no_finished_cut_yet_is_the_machine_cutting(self, episode, vault):
        self._winners(episode)
        d = self._long(episode, vault, None)
        assert (d.stages[d.at], d.who, d.action) == ("剪輯", "me", "剪成片")


class TestYouTubeNextStep:
    """修修 2026-12-22：YouTube 沒有「標記已公開」的鈕——Bridge 自己問 YouTube。
    設公開那一步直接開 Studio；剛設完不想等定時檢查，按「現在確認」。"""

    def _full(self, episode, vault, **youtube):
        _approve_packaging(vault, "full")
        _release("full", youtube={"status": "uploaded", "video_id": "bwTXdVCqgCE", **youtube})
        return _collect(episode, vault)["full-youtube"]

    def test_private_without_schedule_opens_studio_and_offers_a_check(self, episode, vault):
        d = self._full(episode, vault, platform_privacy_status="private")
        assert (d.who, d.action) == ("you", "到 YouTube Studio 設公開")
        assert d.action_href == "https://studio.youtube.com/video/bwTXdVCqgCE/edit"
        assert d.check == "full"
        assert d.href == "/bridge/publish/20261128%20%E6%AF%9B%E5%B7%BE/full"  # 整列還是進發布頁

    def test_scheduled_waits_but_can_still_be_checked(self, episode, vault):
        d = self._full(
            episode,
            vault,
            platform_privacy_status="private",
            platform_publish_at="2026-12-07T12:00:00+00:00",
        )
        assert d.who == "wait" and d.action_href is None and d.check == "full"

    def test_public_needs_nothing(self, episode, vault):
        d = self._full(episode, vault, platform_privacy_status="public")
        assert d.who == "done" and d.action_href is None and d.check is None

    def test_not_uploaded_has_no_check(self, episode, vault):
        _approve_packaging(vault, "full")
        _release("full", youtube={"title": "x"})
        d = _collect(episode, vault)["full-youtube"]
        assert d.check is None and d.action_href is None
