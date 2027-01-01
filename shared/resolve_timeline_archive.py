"""精華的 timeline：「Highlights」bin 每支只留最新一條，其餘收進「舊版時間軸」。

修修（2027-01-01）：「你創了一堆 timeline，我要看哪一個才是目前的版本？」「我這樣每次要問很麻煩」。
同一支精華每過一步就多一條（原始段落 → （緊） → （緊·導播） → 物化前的備份），全部攤在
同一個 bin。這裡照 YouTube 線早就有的做法（`youtube_video/timeline.archive_old`，bin 名稱也是
修修定的）：做完新的，就把它取代掉的收走。

只搬、不刪、不改名：各支程式都用名字或 UID 找 timeline，不看 bin，所以搬了不影響重跑。
只收程式自己建的那幾種名稱；修修自己的 timeline 一律不動。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

CURRENT_BIN = "Highlights"
ARCHIVE_BIN = "舊版時間軸"

DIRECTED = "（緊·導播）"
TIGHT = "（緊）"
#: 由新到舊
STAGES = (DIRECTED, TIGHT, "")


def base_label(name: str) -> str:
    """`長1 - 標題（緊·導播）` → `長1 - 標題`。"""
    for suffix in (DIRECTED, TIGHT):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def is_superseded(name: str, *, current: str, cut_id: str) -> bool:
    """`name` 是不是同一支精華、已經被 `current` 取代的那幾條之一。"""
    if name == current:
        return False
    base = base_label(current)
    return name in {base + suffix for suffix in STAGES} or name.startswith(
        f"__fcp_backup__{cut_id}__"
    )


def _timelines(project: Any) -> list[Any]:
    rows = (project.GetTimelineByIndex(i) for i in range(1, int(project.GetTimelineCount()) + 1))
    return [timeline for timeline in rows if timeline is not None]


def latest_name(project: Any, base: str) -> str | None:
    """這支精華現有最新的那一條；一條都沒有回 None。"""
    names = {timeline.GetName() for timeline in _timelines(project)}
    return next((base + suffix for suffix in STAGES if base + suffix in names), None)


def _bin(pool: Any, name: str) -> Any:
    root = pool.GetRootFolder()
    folder = next(
        (f for f in root.GetSubFolderList() or [] if f.GetName() == name), None
    ) or pool.AddSubFolder(root, name)
    if folder is None:
        raise RuntimeError(f"建不起「{name}」bin")
    return folder


def _move(pool: Any, timeline: Any, folder: Any) -> bool:
    item = timeline.GetMediaPoolItem()
    if item is None:
        raise RuntimeError(f"「{timeline.GetName()}」在媒體池裡找不到")
    if item.GetUniqueId() in {clip.GetUniqueId() for clip in folder.GetClipList() or []}:
        return False
    if not pool.MoveClips([item], folder):
        raise RuntimeError(f"「{timeline.GetName()}」搬不進「{folder.GetName()}」")
    return True


def archive_superseded(project: Any, *, current: str, cut_id: str) -> list[str]:
    """`current` 放進 Highlights，它取代掉的收進「舊版時間軸」。回傳這次收走的名稱。

    `AddSubFolder` 會把目前的 bin 切走，所以做完還原。
    """
    pool = project.GetMediaPool()
    timelines = _timelines(project)
    if not any(timeline.GetName() == current for timeline in timelines):
        raise RuntimeError(f"「{current}」不存在，不收舊版")
    previous = pool.GetCurrentFolder()
    try:
        moved = []
        for timeline in timelines:
            name = timeline.GetName()
            if name == current:
                _move(pool, timeline, _bin(pool, CURRENT_BIN))
            elif is_superseded(name, current=current, cut_id=cut_id):
                if _move(pool, timeline, _bin(pool, ARCHIVE_BIN)):
                    moved.append(name)
        return moved
    finally:
        if previous is not None:
            pool.SetCurrentFolder(previous)


def tidy_after_build(manager: Any, project: Any, *, current: str, cut_id: str) -> list[str]:
    """給建 timeline 的程式收尾用。timeline 已經做好也存檔了，收不動只警告、不讓整步失敗。"""
    try:
        moved = archive_superseded(project, current=current, cut_id=cut_id)
        if not manager.SaveProject():
            raise RuntimeError("SaveProject 失敗")
        return moved
    except Exception as error:  # noqa: BLE001 — 整理媒體池不能毀掉已完成的製作
        logger.warning("「%s」的舊版沒有收乾淨：%s", current, error)
        return []
