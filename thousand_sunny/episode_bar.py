"""集數列：每個審核頁頂端同一條——回到這一集，以及這一集還有什麼在等你。

修修 2026-12-21 兩次：
- 「這幾個頁面應該是要審核、要整合的才對啊」——選段、成品審核、圖卡這幾頁原本沒有回到
  這一集的連結，審完一樣東西也不知道下一樣在哪。
- 「你這一列到底要表達什麼？你到底要幫助我什麼？」——第一版是六格固定關卡（選段、成品、
  標題封面、IG 圖卡、FB 貼文、發布），照系統內部的階段排，內容和動作混在一起，一格底下
  好幾樣東西只能寫「輪到你」。改成只列輪到他的事，每一項是「哪一樣東西＋要做什麼」，
  字跟專案頁產出清單的「下一步」同一份（``episode_deliverables.collect``）。

你正在看的那一樣不列（你已經在那一頁上），回專案頁時落在它那一列。唯讀，不寫任何東西。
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

#: 專案頁把這幾種人列成「輪到你」（ed.FILTERS 的 you）
_YOURS = (ed.YOU,)
_NAMES = {
    "full-youtube": "完整節目",
    "podcast-audio": "MP3",
    "long-pick": "長精華",
    "short-pick": "短片",
    "carousel": "IG 圖卡",
    "fb-post": "FB 貼文",
}


@dataclass(frozen=True)
class Todo:
    key: str  # 產出的 key（專案頁那一列是 id="dl-<key>"）
    name: str  # 哪一樣東西：長精華、MP3、FB 貼文、短片 2…
    action: str  # 要做什麼：挑選段、上傳 Spotify…（專案頁的「下一步」）
    href: Optional[str]  # 沒有頁面可去（例如上傳 Spotify）就是 None


@dataclass(frozen=True)
class EpisodeBar:
    episode: str
    name: str
    home_href: Optional[str]
    todos: tuple[Todo, ...]


def here_of(request: Request) -> str:
    """目前這一頁的網址（路徑＋查詢字串），用來認出「你正在看的那一樣」。"""
    query = request.url.query
    return request.url.path + (f"?{query}" if query else "")


def _page(href: str) -> tuple[str, str]:
    """一個網址指的是哪一頁：路徑，加上選段頁的 format（沒寫就是長精華）。"""
    parts = urlsplit(href)
    fmt = (parse_qs(parts.query).get("format") or ["long"])[0]
    return unquote(parts.path).rstrip("/"), fmt


def is_here(href: Optional[str], here: Optional[str]) -> bool:
    return bool(href and here) and _page(href) == _page(here)


def _names(items: list[ed.Deliverable]) -> dict[str, str]:
    """每一樣東西的短名字；選好段的精華照順序編號（長精華 1、短片 2）。"""
    names: dict[str, str] = {}
    counts = {"long": 0, "short": 0}
    for d in items:
        if d.key in _NAMES:
            names[d.key] = _NAMES[d.key]
            continue
        fmt = d.key.split(":", 1)[0]
        if fmt in counts:
            counts[fmt] += 1
            names[d.key] = f"{'長精華' if fmt == 'long' else '短片'} {counts[fmt]}"
        else:
            names[d.key] = d.fmt or d.title
    return names


def waiting_on_you(items: list[ed.Deliverable], here: Optional[str]) -> list[Todo]:
    """輪到你的事，照專案頁的順序；你正在看的那一樣不列。"""
    names = _names(items)
    return [
        Todo(d.key, names[d.key], d.action, d.href)
        for d in items
        if d.who in _YOURS and not is_here(d.href, here)
    ]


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
        todos = waiting_on_you(items, here)
        project = project_for(vault, episode)
    except Exception:  # 集數列是導覽，不能讓審核頁因為它 500
        logger.exception("集數列算不出來：%s", episode)
        return None
    home = f"/bridge/projects/{quote(project, safe='')}" if project else None
    viewing = next((d for d in items if is_here(d.href, here)), None)
    if home and viewing:  # 回專案頁時落在你正在看的那一列
        home += f"#dl-{quote(viewing.key, safe=':')}"
    name = ed._DATE_PREFIX.sub("", episode).strip() or episode
    return EpisodeBar(episode, name, home, tuple(todos))
