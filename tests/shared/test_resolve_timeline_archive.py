"""Highlights 每支精華只留最新一條 timeline，其餘收進「舊版時間軸」。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from archive_highlight_timelines import tidy_episode  # noqa: E402

from shared.resolve_timeline_archive import (  # noqa: E402
    ARCHIVE_BIN,
    CURRENT_BIN,
    archive_superseded,
    tidy_after_build,
)

BASE = "長1 - 從『畫漫畫會餓死』到接下週更電話"
DIRECTED = f"{BASE}（緊·導播）"
TIGHT = f"{BASE}（緊）"
BACKUP = "__fcp_backup__story-L01__resolve-69c8"


class _Clip:
    def __init__(self, name):
        self.name = name

    def GetUniqueId(self):  # noqa: N802
        return self.name


class _Folder:
    def __init__(self, name, clips=()):
        self.name, self.clips, self.subs = name, list(clips), []

    def GetName(self):  # noqa: N802
        return self.name

    def GetClipList(self):  # noqa: N802
        return self.clips

    def GetSubFolderList(self):  # noqa: N802
        return self.subs


class _Pool:
    def __init__(self, names):
        self.root = _Folder("Master")
        self.highlights = _Folder(CURRENT_BIN, [_Clip(n) for n in names])
        self.root.subs.append(self.highlights)
        self.current = self.root
        self.refuse = False

    def GetRootFolder(self):  # noqa: N802
        return self.root

    def GetCurrentFolder(self):  # noqa: N802
        return self.current

    def SetCurrentFolder(self, folder):  # noqa: N802
        self.current = folder
        return True

    def AddSubFolder(self, parent, name):  # noqa: N802
        folder = _Folder(name)
        parent.subs.append(folder)
        self.current = folder  # 真的 Resolve 會切過去
        return folder

    def MoveClips(self, clips, target):  # noqa: N802
        if self.refuse:
            return False
        for folder in self.root.subs:
            folder.clips = [c for c in folder.clips if c.name not in {x.name for x in clips}]
        target.clips += clips
        return True

    def names(self, folder_name):
        folder = next((f for f in self.root.subs if f.name == folder_name), None)
        return [c.name for c in folder.clips] if folder else []


class _Timeline:
    def __init__(self, name):
        self.name = name

    def GetName(self):  # noqa: N802
        return self.name

    def GetMediaPoolItem(self):  # noqa: N802
        return _Clip(self.name)


class _Project:
    def __init__(self, names):
        self.pool = _Pool(names)
        self.timelines = [_Timeline(n) for n in names]

    def GetMediaPool(self):  # noqa: N802
        return self.pool

    def GetTimelineCount(self):  # noqa: N802
        return len(self.timelines)

    def GetTimelineByIndex(self, i):  # noqa: N802
        return self.timelines[i - 1]


class _Manager:
    def SaveProject(self):  # noqa: N802
        return True


def test_only_the_latest_stays_in_highlights():
    mine, other = "修修自己的", "長2 - 別支（緊）"
    other_backup = "__fcp_backup__story-L010__resolve-1"
    project = _Project([BASE, TIGHT, BACKUP, mine, other, other_backup, DIRECTED])

    moved = archive_superseded(project, current=DIRECTED, cut_id="story-L01")

    assert moved == [BASE, TIGHT, BACKUP]
    assert project.pool.names(CURRENT_BIN) == [mine, other, other_backup, DIRECTED]
    assert project.pool.names(ARCHIVE_BIN) == [BASE, TIGHT, BACKUP]
    assert project.pool.current is project.pool.root
    # 重跑不再搬
    assert archive_superseded(project, current=DIRECTED, cut_id="story-L01") == []


def test_going_back_a_step_makes_the_rebuilt_one_current():
    project = _Project([DIRECTED, TIGHT])
    archive_superseded(project, current=DIRECTED, cut_id="story-L01")
    assert archive_superseded(project, current=TIGHT, cut_id="story-L01") == [DIRECTED]
    assert project.pool.names(CURRENT_BIN) == [TIGHT]


def test_failure_to_tidy_does_not_fail_the_build(caplog):
    project = _Project([TIGHT, DIRECTED])
    project.pool.refuse = True
    assert tidy_after_build(_Manager(), project, current=DIRECTED, cut_id="story-L01") == []
    assert "沒有收乾淨" in caplog.text


def test_tidy_existing_episode_covers_long_and_short(tmp_path):
    highlights = tmp_path / "highlights"
    highlights.mkdir()
    rows = [
        {"id": "story-L01", "format": "long", "title": BASE.split(" - ")[1]},
        {"id": "value-S01", "format": "short", "title": "第一課"},
        {"id": "punch-S02", "format": "short", "title": "還沒做"},
    ]
    (highlights / "candidates.json").write_text(json.dumps({"candidates": rows}), encoding="utf-8")
    for name, winners in (
        ("winners.json", [("story-L01", 1)]),
        ("winners.short.json", [("value-S01", 1), ("punch-S02", 2)]),
    ):
        doc = {"winners": [{"id": i, "rank": r} for i, r in winners]}
        (highlights / name).write_text(json.dumps(doc), encoding="utf-8")
    project = _Project([BASE, TIGHT, DIRECTED, BACKUP, "短1 - 第一課", "短1 - 第一課（緊）"])

    assert tidy_episode(project, tmp_path) == {
        DIRECTED: [BASE, TIGHT, BACKUP],
        "短1 - 第一課（緊）": ["短1 - 第一課"],
    }
    assert project.pool.names(CURRENT_BIN) == [DIRECTED, "短1 - 第一課（緊）"]
