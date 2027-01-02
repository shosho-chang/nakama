"""集數資料夾分在兩個磁碟（G 槽＋NAS）時怎麼找。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from shared import comment_keyword, episode_roots
from shared.episode_roots import episode_dirs, resolve_episode_dir
from thousand_sunny import episode_deliverables as ed

ON_G, ON_NAS = "20261128 毛巾", "20261222 洪元建"


@pytest.fixture
def roots(tmp_path, monkeypatch) -> tuple[Path, Path]:
    main, nas = tmp_path / "Footages", tmp_path / "nas"
    (main / ON_G).mkdir(parents=True)
    (nas / ON_NAS).mkdir(parents=True)
    monkeypatch.setenv("PODCAST_EPISODES_ROOT", str(main))
    monkeypatch.setenv("PODCAST_EPISODES_EXTRA_ROOTS", str(nas))
    monkeypatch.setattr(episode_roots, "_offline_until", {})
    return main, nas


def test_finds_episodes_on_both_disks(roots):
    main, nas = roots
    assert resolve_episode_dir(main, ON_G) == main / ON_G
    assert resolve_episode_dir(main, ON_NAS) == nas / ON_NAS
    assert ed.list_episode_folders(main) == [ON_NAS, ON_G]


def test_same_name_prefers_the_main_disk(roots):
    main, nas = roots
    (nas / ON_G).mkdir()
    assert resolve_episode_dir(main, ON_G) == main / ON_G
    assert episode_dirs(main) == [main / ON_G, nas / ON_NAS]


def test_unrelated_nas_folders_stay_hidden(roots):
    main, nas = roots
    (nas / "家庭照片").mkdir()
    (main / "直播錄影").mkdir()
    assert resolve_episode_dir(main, "家庭照片") is None
    assert resolve_episode_dir(main, "直播錄影") == main / "直播錄影"
    assert "家庭照片" not in ed.list_episode_folders(main)


@pytest.mark.parametrize("bad", ["", "..", f"../{ON_NAS}", f"{ON_NAS}/x", f"Z:{ON_NAS}"])
def test_rejects_path_syntax(roots, bad):
    assert resolve_episode_dir(roots[0], bad) is None


def test_link_pointing_outside_the_nas_is_refused(roots, tmp_path):
    main, nas = roots
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (nas / "20270101 外面").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("這台不能建連結")
    assert resolve_episode_dir(main, "20270101 外面") is None


def test_offline_nas_keeps_the_main_disk_working(roots, monkeypatch, tmp_path):
    main, _ = roots
    gone = tmp_path / "gone"
    monkeypatch.setenv("PODCAST_EPISODES_EXTRA_ROOTS", str(gone))
    assert resolve_episode_dir(main, ON_G) == main / ON_G
    assert resolve_episode_dir(main, ON_NAS) is None
    assert ed.list_episode_folders(main) == [ON_G]
    assert str(gone) in ed.for_project(ON_NAS, vault=None).error
    # 一分鐘內不再問同一個連不上的磁碟，之後自己接回來
    (gone / ON_NAS).mkdir(parents=True)
    assert resolve_episode_dir(main, ON_NAS) is None
    monkeypatch.setattr(episode_roots, "_offline_until", {gone: 0.0})
    assert resolve_episode_dir(main, ON_NAS) == gone / ON_NAS


def test_keyword_clash_looks_across_disks(roots):
    main, nas = roots
    for folder in (main / ON_G, nas / ON_NAS):
        post = folder / comment_keyword._POST
        post.parent.mkdir(parents=True, exist_ok=True)
        post.write_text("在底下留言「曲線」，我把連結傳給你。", encoding="utf-8")
    assert comment_keyword.clashing_episode("曲線", nas / ON_NAS) == (ON_G, "曲線")
    assert comment_keyword.clashing_episode("曲線", main / ON_G) == (ON_NAS, "曲線")


def test_bridge_routes_open_an_episode_on_the_nas(roots):
    from thousand_sunny.routers import carousel_review, highlight_review, packaging, video_plan

    nas_episode = roots[1] / ON_NAS
    for router in (carousel_review, highlight_review, packaging, video_plan):
        assert router._episode_dir(ON_NAS) == nas_episode


def test_render_watcher_finds_the_packaging_folder_on_the_nas(roots):
    from scripts.render_watcher import find_packaging_dir

    packaging = roots[1] / ON_NAS / "packaging"
    packaging.mkdir()
    (packaging / "packages.json").write_text(json.dumps({"episode": ON_NAS}), encoding="utf-8")
    assert find_packaging_dir("20261222-hong", episode_name=ON_NAS) == packaging


def test_finished_review_watcher_survives_a_nas_drop(roots, capsys):
    from scripts.finished_review_watcher import _each_root

    main, nas = roots
    seen = []

    def work(root):
        seen.append(root)
        if root == nas:
            raise OSError("network path gone")

    _each_root(None, work)
    assert seen == [main, nas]
    assert "network path gone" in capsys.readouterr().err
    seen.clear()
    _each_root(main, work)
    assert seen == [main]


def test_nas_is_built_in_without_any_setting(monkeypatch):
    monkeypatch.delenv("PODCAST_EPISODES_EXTRA_ROOTS")
    assert episode_roots.extra_roots() == (Path("Z:/"),)


def test_machine_without_the_nas_just_skips_it(roots, monkeypatch):
    """VPS 與沒接 NAS 的電腦：沒有 Z 槽，主要磁碟照常。"""
    main, _ = roots
    monkeypatch.delenv("PODCAST_EPISODES_EXTRA_ROOTS")
    monkeypatch.setattr(episode_roots, "EXTRA_ROOTS", (str(main.parent / "沒有這個磁碟"),))
    assert resolve_episode_dir(main, ON_G) == main / ON_G
    assert ed.list_episode_folders(main) == [ON_G]
