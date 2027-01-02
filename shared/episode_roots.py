"""集數資料夾放在哪幾個磁碟：主要的一個，加上另外掛的（NAS）。

- ``PODCAST_EPISODES_ROOT``：主要的根目錄（桌機 ``G:/Footages``），行為跟以前一樣。
- ``EXTRA_ROOTS``：另外的根目錄，直接寫在這裡，要多一個磁碟就加一項（修修 2027-01-01：不要
  為了多讀一個磁碟去改設定檔）。沒有這些磁碟的機器會自動略過。環境變數
  ``PODCAST_EPISODES_EXTRA_ROOTS`` 只給測試與預覽覆寫用，空字串＝都不看。

找一集時先看主要的，沒有才看另外的；兩邊同名以主要的為準。另外的根目錄底下可能還有跟節目
無關的東西，所以只認 ``YYYYMMDD 名字`` 的資料夾。NAS 連不上時當作沒有那些集數，主要磁碟照常用。

回傳的路徑保留磁碟代號（``Z:/…``），不 ``resolve()``：Windows 會把網路磁碟解成
``\\\\NAS\\…``，跟 Resolve 與各種紀錄檔裡寫的路徑就對不起來。
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Optional

from shared.log import get_logger

logger = get_logger("nakama.shared.episode_roots")

ROOT_ENV = "PODCAST_EPISODES_ROOT"
EXTRA_ENV = "PODCAST_EPISODES_EXTRA_ROOTS"
EXTRA_ROOTS = ("Z:/",)  # NAS 上的網路磁碟
DATE_PREFIX = re.compile(r"^\d{8}[\s_-]+")  # 集數資料夾「20261128 毛巾」

#: 連不上的網路磁碟每問一次可能卡好幾秒，問過一次就先記著，別讓一頁問幾十次。
OFFLINE_RETRY_SEC = 60.0
_offline_until: dict[Path, float] = {}


def primary_root() -> Optional[Path]:
    value = os.environ.get(ROOT_ENV, "").strip()
    return Path(value) if value else None


def extra_roots() -> tuple[Path, ...]:
    """主要磁碟以外的根目錄（不管連不連得上）。"""
    override = os.environ.get(EXTRA_ENV)
    parts = EXTRA_ROOTS if override is None else (part.strip() for part in override.split(";"))
    return tuple(dict.fromkeys(Path(part) for part in parts if part))


def online(root: Path) -> bool:
    """這個另外的根目錄現在讀得到嗎。"""
    if time.monotonic() < _offline_until.get(root, 0.0):
        return False
    if root.is_dir():
        _offline_until.pop(root, None)
        return True
    logger.warning("集數磁碟連不上：%s（%d 秒後再試）", root, OFFLINE_RETRY_SEC)
    _offline_until[root] = time.monotonic() + OFFLINE_RETRY_SEC
    return False


def offline_roots() -> tuple[Path, ...]:
    return tuple(root for root in extra_roots() if not online(root))


def _others(root: Optional[Path]) -> Iterable[Path]:
    return (extra for extra in extra_roots() if extra != root and online(extra))


def _folders(root: Path) -> list[Path]:
    return [path for path in root.iterdir() if path.is_dir()]


def _extra_folders(root: Path) -> list[Path]:
    try:
        return [path for path in _folders(root) if DATE_PREFIX.match(path.name)]
    except OSError as error:  # NAS 剛好在這時斷線
        logger.warning("讀不到集數磁碟 %s：%s", root, error)
        return []


def episode_dirs(root: Optional[Path]) -> list[Path]:
    """``root`` 底下的所有資料夾，加上另外的根目錄裡的集數；照名字排，同名只留 ``root`` 那個。"""
    found = {path.name: path for path in _folders(root)} if root and root.is_dir() else {}
    for extra in _others(root):
        for path in _extra_folders(extra):
            found.setdefault(path.name, path)
    return [found[name] for name in sorted(found)]


def resolve_episode_dir(root: Optional[Path], episode: str) -> Optional[Path]:
    """``root/episode``，沒有就找另外的根目錄。只接受單一層資料夾名，連結指到外面的不算。"""
    if root is None or not episode or episode in {".", ".."}:
        return None
    if any(ch in episode for ch in ("/", "\\", ":", "\x00")) or len(episode) > 120:
        return None
    candidate = _inside(root, episode)
    if candidate is None and DATE_PREFIX.match(episode):
        candidate = next(filter(None, (_inside(extra, episode) for extra in _others(root))), None)
    return candidate


def _inside(root: Path, episode: str) -> Optional[Path]:
    candidate = root / episode
    try:
        candidate.resolve().relative_to(root.resolve())
        return candidate if candidate.is_dir() else None
    except (OSError, ValueError):
        return None
