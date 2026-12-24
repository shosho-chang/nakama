"""FB 貼文定稿 → IG 圖卡在背景開工（修修 2026-12-22：「定稿鈕直接開工」）。

真的 Claude 不在這裡跑：``spawn`` 換成記錄指令的假行程。這裡鎖的是什麼時候開、什麼時候不開、
receipt 怎麼寫，以及代理能碰什麼（權限 hook）。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from agents.brook import podcast_carousel_agent as agent
from thousand_sunny import ig_cards_autostart as auto

EP = "20261218 傑克飛"


def _write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


@pytest.fixture
def episode(tmp_path: Path) -> Path:
    d = tmp_path / EP
    _write(d / "transcript_prose.md")
    _write(d / "packaging" / "cutouts" / "guest_v1_serious.png")
    _write(d / "repurpose" / ".final" / "fb.md", "EP127｜傑克飛：標題\n內文\n")
    _write(d / "final" / "title-full.txt", "不敢裸辭？啟動「第二曲線」 ft. 傑克飛\n")
    return d


def test_the_last_card_uses_the_episode_title_word_for_word(episode: Path) -> None:
    assert agent.episode_title(episode) == "不敢裸辭？啟動「第二曲線」 ft. 傑克飛"


class FakeSpawn:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, command: list[str], _log: Path) -> SimpleNamespace:
        self.calls.append(command)
        return SimpleNamespace(pid=4321)


def _receipt(episode: Path) -> dict:
    return json.loads((episode / auto.RECEIPT).read_text(encoding="utf-8"))


class TestStart:
    def test_final_post_starts_one_background_run(self, episode):
        spawn = FakeSpawn()
        assert auto.start(episode, spawn=spawn) == auto.STARTED
        (command,) = spawn.calls
        assert command[1].endswith("run_ig_cards_agent.py") and command[2] == str(episode)
        job = _receipt(episode)
        assert job["status"] == "running" and job["pid"] == 4321
        assert job["final_sha"] == auto.final_sha(episode)
        assert command[command.index("--attempt-id") + 1] == job["attempt_id"]

    def test_second_press_while_running_does_not_start_another(self, episode):
        spawn = FakeSpawn()
        auto.start(episode, spawn=spawn)
        assert auto.start(episode, spawn=spawn) == auto.RUNNING
        assert len(spawn.calls) == 1

    def test_same_final_already_done_is_not_redone_but_a_new_final_is(self, episode):
        spawn = FakeSpawn()
        auto.start(episode, spawn=spawn)
        job = _receipt(episode)
        _write(episode / auto.RECEIPT, json.dumps({**job, "status": "done"}))
        assert auto.start(episode, spawn=spawn) == auto.ALREADY
        _write(episode / "repurpose" / ".final" / "fb.md", "EP127｜傑克飛：改過的標題\n")
        assert auto.start(episode, spawn=spawn) == auto.STARTED
        assert len(spawn.calls) == 2

    @pytest.mark.parametrize(
        ("broken", "reason"),
        [
            ("final", "貼文還沒定稿"),
            ("ep", "定稿的貼文裡沒有 EP 編號"),
            ("title", "完整節目的標題還沒定"),
            ("prose", "缺逐字稿 transcript_prose.md"),
            ("cutouts", "缺來賓去背圖 packaging/cutouts/"),
        ],
    )
    def test_not_ready_says_why_and_starts_nothing(self, episode, broken, reason):
        target = {
            "final": episode / "repurpose" / ".final" / "fb.md",
            "title": episode / "final" / "title-full.txt",
            "prose": episode / "transcript_prose.md",
            "cutouts": episode / "packaging" / "cutouts" / "guest_v1_serious.png",
        }.get(broken)
        if broken == "ep":
            _write(episode / "repurpose" / ".final" / "fb.md", "EP??｜傑克飛\n")
        else:
            target.unlink()
        spawn = FakeSpawn()
        with pytest.raises(agent.NotReady, match=reason):
            auto.start(episode, spawn=spawn)
        assert spawn.calls == []
        assert _receipt(episode)["status"] == "failed" and _receipt(episode)["error"] == reason

    def test_a_run_that_never_reports_back_reads_as_failed(self, episode):
        _write(
            episode / auto.RECEIPT,
            json.dumps({"status": "running", "deadline_at": "2000-01-01T00:00:00+00:00"}),
        )
        assert auto.state(episode)["status"] == "failed"
        spawn = FakeSpawn()
        assert auto.start(episode, spawn=spawn) == auto.STARTED  # 可以再試

    def test_tests_can_never_spawn_the_real_thing(self, episode):
        with pytest.raises(RuntimeError):
            auto.start(episode)
        assert not (episode / auto.RECEIPT).exists()


class TestReady:
    def test_ep_number_and_guest(self, episode):
        assert agent.ep_number("EP127｜傑克飛") == 127
        assert agent.ep_number("EP 9 | x") == 9
        assert agent.ep_number("EP??｜傑克飛") is None
        assert agent.guest_name(episode) == "傑克飛"

    def test_next_revision_counts_both_folders(self, episode):
        assert agent.next_revision(episode) == "r001"
        (episode / "ig-carousel" / "editorial" / "r002").mkdir(parents=True)
        (episode / "ig-carousel" / "revisions" / "r004").mkdir(parents=True)
        assert agent.next_revision(episode) == "r005"


class TestSmallEditOfTheFinalPost:
    """貼文只改一句再定稿：沒受影響的卡照抄上一版，不要九張全部重寫。"""

    def _done(self, episode: Path, revision: str, *, rendered: bool = True) -> Path:
        ig = episode / "ig-carousel"
        _write(ig / "editorial" / revision / "draft.json", "{}")
        _write(ig / "editorial" / revision / agent.POST_COPY)
        if rendered:
            _write(ig / "revisions" / revision / "pages" / "01.png")
        work = ig / "editorial" / "r009"
        work.mkdir(parents=True, exist_ok=True)
        return work

    def _text(self, episode: Path, work: Path) -> str:
        return agent.instructions(agent.Policy(episode, work, work.name), number=127)

    def test_newest_rendered_version_is_the_one_to_copy_from(self, episode):
        self._done(episode, "r001")
        self._done(episode, "r002")
        work = self._done(episode, "r003", rendered=False)
        assert agent.previous_revision(work).name == "r002"
        text = self._text(episode, work)
        assert "/r002/post.md" in text and "照抄" in text and "<<" not in text

    def test_first_version_says_nothing_about_a_previous_one(self, episode):
        work = episode / "ig-carousel" / "editorial" / "r001"
        work.mkdir(parents=True)
        assert agent.previous_revision(work) is None
        assert "## 上一版" not in self._text(episode, work)

    def test_words_he_changed_on_the_review_page_are_handed_over(self, episode):
        def spec(revision: str, body: str) -> None:
            page = {"page_id": "point-a", "headline": "標題", "body": body}
            _write(
                episode / "ig-carousel" / "revisions" / revision / "copy_spec.v1.json",
                json.dumps({"pages": [page]}, ensure_ascii=False),
            )

        work = self._done(episode, "r001")
        spec("r001", "他都一直緊盯著。")
        assert agent.review_edits(episode) == {}
        spec("r002", "他都一直緊盯著目標。")  # 審核頁改字出的一版，沒有 draft.json
        assert agent.review_edits(episode) == {("point-a", "body"): "他都一直緊盯著目標。"}
        assert "`point-a` 的 body：他都一直緊盯著目標。" in self._text(episode, work)
        spec("r003", "他有目標。\n他都一直緊盯著目標。")  # 他只加了分段，也算他改的
        assert agent.review_edits(episode)[("point-a", "body")].count("\n") == 1
        assert "他有目標。 ⏎ 他都一直緊盯著目標。" in self._text(episode, work)

    def test_the_caption_he_used_last_time_is_handed_over(self, episode):
        work = self._done(episode, "r001")
        assert "caption.md" in self._text(episode, work)
        assert agent.PREVIOUS_CAPTION not in self._text(episode, work)
        _write(work / agent.PREVIOUS_CAPTION, "他改過的文案")
        assert f"/r009/{agent.PREVIOUS_CAPTION}" in self._text(episode, work)


class TestPolicy:
    @pytest.fixture
    def policy(self, episode: Path, tmp_path: Path) -> agent.Policy:
        work = episode / "ig-carousel" / "editorial" / "r001"
        return agent.Policy(
            episode_dir=episode,
            work_dir=work,
            revision="r001",
            repo_root=tmp_path / "repo",
            template_dir=tmp_path / "template",
            python=Path("C:/py/python.exe"),
        )

    def _bash(self, policy: agent.Policy, tail: str) -> str | None:
        return policy.decide("Bash", {"command": f'"C:/py/python.exe" {tail}'})

    def test_reads_stay_in_repo_episode_and_template_and_skip_secrets(self, policy, tmp_path):
        ok = [
            tmp_path / "repo" / "skills" / "ig-cards" / "SKILL.md",
            policy.episode_dir / "transcript_prose.md",
            tmp_path / "template" / "PodcastCarouselRender.html",
        ]
        for path in ok:
            assert policy.decide("Read", {"file_path": str(path)}) is None
        for path in (
            tmp_path / "repo" / ".env",
            tmp_path / "repo" / "data" / "youtube_token.json",
            tmp_path / "other" / "fb.md",
        ):
            assert policy.decide("Read", {"file_path": str(path)})
        assert policy.decide("Grep", {"pattern": "x"}) is None  # 沒給路徑＝repo

    def test_writes_only_inside_this_revision(self, policy):
        assert policy.decide("Write", {"file_path": str(policy.work_dir / "draft.json")}) is None
        for path in (
            policy.episode_dir / "repurpose" / ".final" / "fb.md",
            policy.episode_dir / "ig-carousel" / "current.json",
            policy.episode_dir / "ig-carousel" / "editorial" / "r002" / "draft.json",
            policy.work_dir,
        ):
            assert policy.decide("Write", {"file_path": str(path)})
            assert policy.decide("Edit", {"file_path": str(path)})

    def test_main_agent_writes_drafts_reviewers_write_reviews(self, policy):
        def write(name: str, *, subagent: bool) -> str | None:
            path = str(policy.work_dir / name)
            return policy.decide("Write", {"file_path": path}, subagent=subagent)

        for name in ("draft.json", "decisions.json", "blocked.md", "caption.txt"):
            assert write(name, subagent=False) is None
            assert write(name, subagent=True)
        for name in ("review_brand_evidence.json", "recheck_1.json"):
            assert write(name, subagent=True) is None
            assert write(name, subagent=False)
        for name in ("copy_spec.v1.json", "panel_result.v1.json", "recheck_1.input.json"):
            assert write(name, subagent=True) and write(name, subagent=False)

    def test_bash_allows_exactly_the_four_commands(self, policy):
        ep = policy.episode_dir.as_posix()
        work = policy.work_dir.as_posix()
        assert (
            self._bash(
                policy,
                f'scripts/ig_cards_tools.py materialise "{ep}" --revision r001 '
                '--guest-title "創作者"',
            )
            is None
        )
        for tool in ("panel", "caption"):
            command = f'scripts/ig_cards_tools.py {tool} "{ep}" --revision r001'
            assert self._bash(policy, command) is None
            assert self._bash(policy, command.replace("r001", "r002"))
        render = (
            f'scripts/run_podcast_carousel.py "{ep}" --copy-spec "{work}/copy_spec.v1.json" '
            f'--panel-result "{work}/panel_result.v1.json"'
        )
        assert self._bash(policy, render) is None
        assert self._bash(policy, render + " --force") is None  # 已經有 current.json 也能重出
        refused = [
            f'scripts/ig_cards_tools.py materialise "{ep}" --revision r002',  # 別一版
            f'scripts/ig_cards_tools.py materialise "{ep}" --force x',
            f'scripts/ig_cards_tools.py panel "{ep}" --revision r002',
            f'scripts/ig_cards_tools.py panel "{ep}" --guest-title x',
            f'scripts/run_podcast_carousel.py "{ep}" --copy-spec a --panel-result b',  # 工作夾外
            render + " --force 1",
            render + " && del x",
            render + " ; whoami",
            f'scripts/ig_cards_tools.py materialise "{ep}" --revision r001 > out',
            '-c "import os"',
            "scripts/other.py x y",
        ]
        for tail in refused:
            assert self._bash(policy, tail), tail
        assert policy.decide("Bash", {"command": f"python {render}"})  # 別的 python 不行

    def test_only_the_reviewer_subagent(self, policy):
        assert policy.decide("Task", {"subagent_type": agent.REVIEWER}) is None
        assert policy.decide("Agent", {"subagent_type": agent.REVIEWER}) is None
        assert policy.decide("Task", {"subagent_type": "general-purpose"})
        assert policy.decide("WebFetch", {"url": "https://example.com"})

    def test_hook_turns_a_refusal_into_a_deny(self, policy):
        guard = agent.hook_for(policy)
        denied = asyncio.run(
            guard({"tool_name": "Write", "tool_input": {"file_path": "C:/x"}}, None, None)
        )
        assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
        review = {"file_path": str(policy.work_dir / "review_brand_evidence.json")}
        from_reviewer = {"tool_name": "Write", "tool_input": review, "agent_id": "a1"}
        assert asyncio.run(guard(from_reviewer, None, None)) == {}
        allowed = asyncio.run(
            guard(
                {"tool_name": "Task", "tool_input": {"subagent_type": agent.REVIEWER}}, None, None
            )
        )
        assert allowed == {}


class TestVerify:
    def _page(self, path: Path, size: tuple[int, int]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", size).save(path)

    def test_done_only_when_current_points_here_and_every_page_is_portrait(self, episode):
        root = episode / "ig-carousel"
        ok, error, _ = agent.verify_render(episode, "r001")
        assert not ok and "current.json" in error
        _write(root / "current.json", json.dumps({"revision": "r001"}))
        self._page(root / "revisions" / "r001" / "pages" / "01.png", (1080, 1350))
        self._page(root / "revisions" / "r001" / "pages" / "02.png", (1080, 1080))
        ok, error, _ = agent.verify_render(episode, "r001")
        assert not ok and "02.png" in error
        self._page(root / "revisions" / "r001" / "pages" / "02.png", (1080, 1350))
        assert agent.verify_render(episode, "r001") == (True, "", 2)

    def test_blocked_note_is_the_reason(self, episode):
        _write(episode / "ig-carousel" / "editorial" / "r001" / "blocked.md", "逐字稿沒講來賓頭銜")
        ok, error, _ = agent.verify_render(episode, "r001")
        assert not ok and "逐字稿沒講來賓頭銜" in error
