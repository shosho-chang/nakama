"""集數列：每個審核頁頂端同一條「← 這一集」，回到這一集的專案頁。

修修 2026-12-21：
- 「這幾個頁面應該是要審核、要整合的才對啊」——選段、成品審核、圖卡這幾頁原本沒有回到
  這一集的連結。
- 第一版右邊放六格固定關卡，第二版改成「等你」清單；兩版他都看不懂、嫌雜亂：
  「上面那一列等待我做的動作全部取消好了，很雜亂」。所以只剩回去的那一個連結，
  這一集還有什麼要做，看專案頁的產出清單。

回專案頁時落在你正在看的那一列。唯讀，不寫任何東西。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

from starlette.requests import Request

from shared.log import get_logger
from thousand_sunny import episode_deliverables as ed

logger = get_logger("nakama.web.episode_bar")


@dataclass(frozen=True)
class EpisodeBar:
    episode: str
    name: str
    home_href: Optional[str]


def here_of(request: Request) -> str:
    """目前這一頁的網址（路徑＋查詢字串），用來認出你正在看專案頁的哪一列。"""
    query = request.url.query
    return request.url.path + (f"?{query}" if query else "")


def _page(href: str) -> tuple[str, str]:
    """一個網址指的是哪一頁：路徑，加上選段頁的 format（沒寫就是長精華）。"""
    parts = urlsplit(href)
    fmt = (parse_qs(parts.query).get("format") or ["long"])[0]
    return unquote(parts.path).rstrip("/"), fmt


def is_here(href: Optional[str], here: Optional[str]) -> bool:
    return bool(href and here) and _page(href) == _page(here)


def project_for(vault: Optional[Path], episode: str) -> Optional[str]:
    """連到這個集數資料夾的專案名（沒封存的優先）。"""
    if vault is None:
        return None
    from shared.project_index import list_projects

    try:
        entries = [e for e in list_projects(vault) if e.episode == episode]
    except Exception:  # vault 讀不到就是沒有，不讓審核頁掛掉
        logger.exception("讀專案清單失敗")
        return None
    entries.sort(key=lambda e: e.archived)
    return entries[0].name if entries else None


def schedule_href(episode: str) -> str:
    return "/bridge/publish?" + urlencode({"ep": episode})


def build(
    episode: str,
    here: Optional[str],
    *,
    root: Optional[Path] = None,
    vault: Optional[Path] = None,
    now: Optional[datetime] = None,
    items: Optional[list[ed.Deliverable]] = None,
) -> Optional[EpisodeBar]:
    """``here`` 是目前這一頁的網址（``here_of(request)``）。讀不到時回 None，頁面照常。"""
    if not episode:
        return None
    try:
        if vault is None:
            from shared.config import get_vault_path

            vault = get_vault_path()
        root = root if root is not None else ed.episodes_root()
        if items is None:
            items = []
            episode_dir = ed.resolve_episode_dir(root, episode)
            if episode_dir is not None:
                items = ed.collect(episode_dir, vault=vault, now=now).items
        project = project_for(vault, episode)
    except Exception:  # 集數列是導覽，不能讓審核頁因為它 500
        logger.exception("集數列算不出來：%s", episode)
        return None
    home = f"/bridge/projects/{quote(project, safe='')}" if project else None
    viewing = next((d for d in items if is_here(d.href, here)), None)
    if home and viewing:  # 回專案頁時落在你正在看的那一列
        home += f"#dl-{quote(viewing.key, safe=':')}"
    name = ed._DATE_PREFIX.sub("", episode).strip() or episode
    return EpisodeBar(episode, name, home)
