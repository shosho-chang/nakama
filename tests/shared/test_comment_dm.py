"""留言轉私訊：完整節目公開之後自己設（修修 2026-12-24）。判斷該不該設、記有沒有設好。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from scripts import comment_dm as cli
from shared import comment_dm as dm

EP = "20261218 傑克飛"
VIDEO = "bwTXdVCqgCE"


def _post(
    episode: Path, keyword: str = "第二曲線", *, final: bool = True, ep: str = "EP137"
) -> None:
    path = episode / "repurpose" / (".final/fb.md" if final else "fb.md")
    path.parent.mkdir(parents=True, exist_ok=True)
    ask = f"在底下留言「{keyword}」，我把連結傳給你。" if keyword else "完整節目：【連結待補】"
    path.write_text(f"{ep}｜傑克飛：不敢裸辭？\n\n{ask}\n", encoding="utf-8")


@pytest.fixture
def episode(tmp_path: Path) -> Path:
    folder = tmp_path / EP
    folder.mkdir()
    return folder


def _due(episode: Path) -> list[dm.Setup]:
    return dm.due(episode.parent, {EP: VIDEO, "20990101 不存在": "x"})


def test_an_uploaded_episode_with_a_keyword_is_due_with_everything_to_fill_in(episode):
    _post(episode)
    (setup,) = _due(episode)
    assert (setup.name, setup.keyword, setup.replaces) == ("EP137 傑克飛", "第二曲線", "")
    assert setup.message == f"謝謝你的留言！這是我跟傑克飛的完整節目： {dm.link_of(VIDEO)}"


def test_nothing_to_do_until_there_is_a_video_and_a_keyword(episode):
    _post(episode)
    assert dm.due(episode.parent, {}) == []
    _post(episode, keyword="")
    assert _due(episode) == []


def test_a_video_uploaded_again_changes_the_link_of_the_same_one(episode):
    _post(episode)
    dm.record_on(episode, _due(episode)[0])
    (again,) = dm.due(episode.parent, {EP: "newVideo"})
    assert (again.link, again.replaces) == (dm.link_of("newVideo"), "EP137 傑克飛")


def test_draft_is_enough_and_a_changed_keyword_edits_the_same_one(episode):
    _post(episode, keyword="副業曲線", final=False, ep="EP??")
    (setup,) = _due(episode)
    assert (setup.name, setup.keyword) == ("傑克飛", "副業曲線")
    dm.record_on(episode, setup)
    assert _due(episode) == [] and dm.is_on(episode, "副業曲線")
    _post(episode)  # 定稿時換了關鍵字
    (again,) = _due(episode)
    assert (again.keyword, again.replaces) == ("第二曲線", "傑克飛")
    assert not dm.is_on(episode, "第二曲線")


def test_a_problem_stays_due_and_is_said_before_posting(episode):
    _post(episode)
    assert "收不到連結" in dm.note(episode, "第二曲線")["text"]
    dm.record_problem(episode, "Meta 的登入過期了")
    assert "Meta 的登入過期了" in dm.note(episode, "第二曲線")["text"]
    (setup,) = _due(episode)
    assert setup.replaces == ""  # 從來沒設成過
    dm.record_on(episode, setup)
    assert dm.note(episode, "第二曲線")["on"] is True
    dm.record_problem(episode, "改關鍵字時找不到那一組")
    assert _due(episode)[0].replaces == "EP137 傑克飛"
    assert dm.note(episode, "") == {"on": True, "text": ""}


def test_command_line_records_only_real_episodes(episode, monkeypatch, capsys):
    monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(episode.parent))
    monkeypatch.setattr(cli, "_videos", lambda: {EP: VIDEO})
    _post(episode)
    assert cli.main(["due"]) == 0 and '"EP137 傑克飛"' in capsys.readouterr().out
    assert cli.main(["done", "../別的"]) == 1
    assert cli.main(["done", EP]) == 0
    capsys.readouterr()
    assert cli.main(["due"]) == 0 and capsys.readouterr().out.strip() == "[]"
    assert cli.main(["done", EP]) == 1


def test_video_ids_come_from_the_full_cut_and_the_database_is_not_touched(tmp_path, monkeypatch):
    db = tmp_path / "state.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE releases (id INTEGER, episode TEXT, cut_id TEXT);"
        "CREATE TABLE release_targets (release_id INTEGER, platform TEXT, video_id TEXT);"
        f"INSERT INTO releases VALUES (1,'{EP}','full'),(2,'{EP}','short-1'),(3,'沒上傳','full');"
        f"INSERT INTO release_targets VALUES (1,'youtube','{VIDEO}'),(2,'youtube','x'),"
        "(3,'youtube',NULL),(1,'instagram','y');"
    )
    conn.close()
    before = db.read_bytes()
    monkeypatch.delenv("NAKAMA_DATA_DIR", raising=False)
    monkeypatch.setenv("DB_PATH", str(db))
    assert cli._videos() == {EP: VIDEO}
    assert db.read_bytes() == before


def test_the_page_shows_what_readers_type_and_what_they_get(episode):
    _post(episode)
    dm.record_on(episode, _due(episode)[0])
    seen = dm.view(episode, VIDEO)
    assert (seen.label, seen.keyword, seen.note) == ("已開啟", "第二曲線", "")
    assert (seen.message, seen.link) == (
        "謝謝你的留言！這是我跟傑克飛的完整節目：",
        dm.link_of(VIDEO),
    )
    assert seen.reply == dm.REPLY


def test_the_page_says_why_it_is_not_on_yet(episode):
    assert dm.view(episode).note == "貼文裡還沒有留言關鍵字"
    _post(episode)
    assert (dm.view(episode).label, dm.view(episode).keyword) == ("還沒設", "第二曲線")
    assert dm.view(episode).note == "完整節目傳上 YouTube 之後，會自動設好"
    assert dm.view(episode, VIDEO).note == "凌晨會自動設好"
    dm.record_problem(episode, "Meta 的登入過期了，要你登入一次")
    failed = dm.view(episode, VIDEO)
    assert (failed.label, failed.note) == ("沒設成", "Meta 的登入過期了，要你登入一次")


def test_an_outdated_one_is_not_shown_as_on(episode):
    """換了關鍵字、影片重新上傳：Meta 上開著的是舊的那一組，不能標成已開啟。"""
    _post(episode)
    dm.record_on(episode, _due(episode)[0])
    assert dm.view(episode, "newVideo").note.startswith("影片重新上傳過")
    _post(episode, keyword="副業曲線")
    assert (dm.view(episode, VIDEO).state, dm.view(episode, VIDEO).message) == (dm.OFF, "")
    assert "現在開著的還是「第二曲線」" in dm.view(episode, VIDEO).note
