"""每一集的「留言轉私訊」：哪一集該設了、設好了沒。

修修 2026-12-24：「YouTube 完整影片公開之後，你就要自動去做這件事情。」設定本身在 Meta 後台
（內建的 Comment to message），由 Claude 桌面版的排程任務進瀏覽器做，步驟在
``.claude/skills/podcast-pipeline/references/comment-dm.md``；這裡只判斷與記錄：

- 該設：完整節目傳到 YouTube 了（一傳完就有連結，不用等公開）、貼文有留言關鍵字、
  這個關鍵字配這支影片還沒設過
- 紀錄：``<集數>/repurpose/.comment-dm.json``；FB、IG 有關的每一頁都照它顯示開了沒、
  讀者留什麼、會收到什麼（``view``），發布前的確認視窗也讀它（``note``）
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Optional

from shared.comment_keyword import comment_ask, comment_keyword
from shared.episode_roots import resolve_episode_dir

RECEIPT = Path("repurpose") / ".comment-dm.json"
ON, PROBLEM, OFF = "on", "problem", "off"
_POSTS = (Path("repurpose") / ".final" / "fb.md", Path("repurpose") / "fb.md")
_EP = re.compile(r"\bEP\s?(\d{1,4})\b")
_FOLDER = re.compile(r"^\d{8} (.+)$")
REPLY = "謝謝你的留言，節目連結傳到你的私訊囉！"


@dataclass(frozen=True)
class Setup:
    """要填進 Meta 的一組。``replaces`` 有字：這一集設過，改掉原本那一組，不要再加一組。"""

    episode: str
    name: str
    keyword: str
    link: str
    message: str
    reply: str = REPLY
    replaces: str = ""


def link_of(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def receipt(episode_dir: Path) -> dict[str, Any]:
    try:
        value = json.loads((Path(episode_dir) / RECEIPT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def is_on(episode_dir: Path, keyword: str) -> bool:
    """這個關鍵字的自動私訊開著：貼文發出去之後，讀者留言收得到連結。"""
    saved = receipt(episode_dir)
    return bool(keyword) and saved.get("status") == ON and saved.get("keyword") == keyword


def _post(episode_dir: Path) -> str:
    """定稿了就照定稿，還沒定稿先照草稿。"""
    paths = (Path(episode_dir) / name for name in _POSTS)
    return next((p.read_text("utf-8") for p in paths if p.is_file()), "")


def ask(episode_dir: Path) -> str:
    """這一集貼文請讀者留言的那一句；Reels 的描述照抄這一句。"""
    return comment_ask(_post(episode_dir))


def plan(episode_dir: Path, video_id: str) -> Optional[Setup]:
    """這一集要設成什麼；貼文還沒有留言關鍵字，或已經照這樣設好了，回 None。

    還沒定稿先照草稿設，之後他換了關鍵字會再改一次。
    """
    episode_dir = Path(episode_dir)
    folder = _FOLDER.match(episode_dir.name)
    post = _post(episode_dir)
    keyword, link = comment_keyword(post), link_of(video_id)
    if not folder or not keyword or not video_id:
        return None
    saved = receipt(episode_dir)
    if is_on(episode_dir, keyword) and saved.get("link") == link:
        return None
    guest, number = folder.group(1).strip(), _EP.search(post)
    return Setup(
        episode=episode_dir.name,
        name=f"EP{number.group(1)} {guest}" if number else guest,
        keyword=keyword,
        link=link,
        message=f"謝謝你的留言！這是我跟{guest}的完整節目： {link}",
        replaces=str(saved.get("name") or "") if saved.get("set_at") else "",
    )


def due(root: Path, videos: dict[str, str]) -> list[Setup]:
    """現在該設的，舊到新。``videos``：集數資料夾名 → 完整節目的 YouTube 影片編號。"""
    found = []
    for name in sorted(videos):
        folder = resolve_episode_dir(Path(root), name)
        if folder and (setup := plan(folder, videos[name])):
            found.append(setup)
    return found


def _save(episode_dir: Path, value: dict[str, Any]) -> None:
    path = Path(episode_dir) / RECEIPT
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {**value, "updated_at": datetime.now(UTC).isoformat()}
    path.write_text(
        json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )


def record_on(episode_dir: Path, setup: Setup) -> None:
    """在 Meta 後台重新載入、親眼看到這一組是開的，才記。"""
    _save(
        episode_dir,
        {"status": ON, **asdict(setup), "set_at": datetime.now(UTC).isoformat()},
    )


def record_problem(episode_dir: Path, why: str) -> None:
    """沒設成的原因；原本設好的那一組資料留著，下次才知道要改哪一組。"""
    _save(episode_dir, {**receipt(episode_dir), "status": PROBLEM, "why": why.strip()[:300]})


@dataclass(frozen=True)
class View:
    """頁面上「自動私訊」那一塊：開了沒、讀者留什麼、會收到什麼。"""

    state: str  # on | off | problem
    keyword: str = ""
    message: str = ""  # 私訊的字，不含最後的連結
    link: str = ""
    reply: str = ""
    note: str = ""  # 還沒開：為什麼、什麼時候會開

    @property
    def label(self) -> str:
        return {ON: "已開啟", PROBLEM: "沒設成"}.get(self.state, "還沒設")


def view(episode_dir: Path, video_id: str = "") -> View:
    """已開啟 = Meta 上開著的那一組，就是這一集現在的關鍵字和影片。"""
    saved, keyword = receipt(episode_dir), comment_keyword(_post(episode_dir)) or ""
    link = str(saved.get("link") or "")
    if is_on(episode_dir, keyword) and (not video_id or link == link_of(video_id)):
        message = str(saved.get("message") or "").removesuffix(link).rstrip()
        return View(ON, keyword, message, link, str(saved.get("reply") or ""))
    if saved.get("status") == PROBLEM:
        return View(PROBLEM, keyword, note=str(saved.get("why") or ""))
    if not keyword:
        return View(OFF, note="貼文裡還沒有留言關鍵字")
    if not saved.get("set_at"):
        when = "凌晨會自動設好" if video_id else "完整節目傳上 YouTube 之後，會自動設好"
        return View(OFF, keyword, note=when)
    if saved.get("keyword") != keyword:
        return View(OFF, keyword, note=f"現在開著的還是「{saved.get('keyword')}」，凌晨會自動換")
    return View(OFF, keyword, note="影片重新上傳過，私訊裡還是舊連結，凌晨會自動換")


def note(episode_dir: Path, keyword: str) -> dict[str, Any]:
    """發布前的確認視窗要說的那一句。"""
    if not keyword:
        return {"on": True, "text": ""}
    if is_on(episode_dir, keyword):
        return {"on": True, "text": f"讀者留言「{keyword}」，就會收到完整節目的連結"}
    saved = receipt(episode_dir)
    why = f"：{saved['why']}" if saved.get("status") == PROBLEM and saved.get("why") else ""
    return {
        "on": False,
        "text": f"「{keyword}」的自動私訊還沒設好{why}。設好之前，讀者留言收不到連結",
    }
