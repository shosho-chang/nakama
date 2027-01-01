"""貼文請讀者留言的關鍵字：讀者留這個詞，Meta 內建的「留言轉私訊」就把節目連結傳給他。

修修 2026-12-24 定了每一集的貼文都這樣結尾。關鍵字只寫在貼文裡一個地方，圖卡最後一張、
發到粉專的確認視窗、貼文的檢查腳本、Reels 的描述都從這裡讀。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from shared.episode_roots import episode_dirs, extra_roots, primary_root

_COMMENT = re.compile(r"留言[^「」\n]{0,4}「([^「」\n]{1,12})」")
_ASK = re.compile(rf"[^。！？\n]*{_COMMENT.pattern}[^。！？\n]*[。！？]?")
_FOOTER = re.compile(r"https?://|^#\S")  # 描述後半：節目連結、社群帳號、hashtag
_POST = Path("repurpose") / "fb.md"
_FINAL = Path("repurpose") / ".final" / "fb.md"


def comment_keyword(post: str) -> Optional[str]:
    """「在底下留言「第二曲線」，我把連結傳給你」→「第二曲線」；沒有就 None。"""
    match = _COMMENT.search(post)
    return match.group(1).strip() if match else None


def comment_ask(post: str) -> str:
    """貼文裡請讀者留言的那一整句，照抄；沒有就空字串。"""
    match = _ASK.search(post.replace("\u200b", ""))
    return match.group(0).strip() if match else ""


def with_ask(description: str, ask: str) -> str:
    """Reels 的描述加上請人留言那一句：放在介紹後面、連結和 hashtag 前面，滑到就看得到。

    只給 IG、FB——「留言轉私訊」是 Meta 的功能，YouTube 沒有。描述裡已經有請人留言就不動。
    """
    if not ask or comment_keyword(description):
        return description
    parts = re.split(r"\n\s*\n", description.strip())
    at = next((i for i, part in enumerate(parts) if _FOOTER.search(part)), len(parts))
    return "\n\n".join([*parts[:at], ask, *parts[at:]])


def clashing_episode(keyword: str, episode_dir: Path) -> Optional[tuple[str, str]]:
    """跟哪一集的關鍵字撞到，回 (集數, 那一集的關鍵字)；沒撞就 None。

    Meta 看的是「留言裡有沒有這個詞」，而且每一則貼文都算，所以一個詞包含另一個也算撞。
    """
    episode_dir = Path(episode_dir)
    mine = keyword.casefold()
    # 集數分在不只一個磁碟時，另外那些磁碟上的貼文也算
    root = (primary_root() if extra_roots() else None) or episode_dir.parent
    for other in episode_dirs(root):
        if other.name == episode_dir.name:
            continue
        for path in (other / _FINAL, other / _POST):
            if not path.is_file():
                continue
            theirs = comment_keyword(path.read_text(encoding="utf-8"))
            if theirs and (mine in theirs.casefold() or theirs.casefold() in mine):
                return other.name, theirs
    return None
