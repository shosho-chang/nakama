"""貼文請讀者留言的關鍵字：讀者留這個詞，Meta 內建的「留言轉私訊」就把節目連結傳給他。

修修 2026-12-24 定了每一集的貼文都這樣結尾。關鍵字只寫在貼文裡一個地方，圖卡最後一張、
發到粉專的確認視窗、貼文的檢查腳本都從這裡讀。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

_COMMENT = re.compile(r"留言[^「」\n]{0,4}「([^「」\n]{1,12})」")
_POST = Path("repurpose") / "fb.md"
_FINAL = Path("repurpose") / ".final" / "fb.md"


def comment_keyword(post: str) -> Optional[str]:
    """「在底下留言「第二曲線」，我把連結傳給你」→「第二曲線」；沒有就 None。"""
    match = _COMMENT.search(post)
    return match.group(1).strip() if match else None


def clashing_episode(keyword: str, episode_dir: Path) -> Optional[tuple[str, str]]:
    """跟哪一集的關鍵字撞到，回 (集數, 那一集的關鍵字)；沒撞就 None。

    Meta 看的是「留言裡有沒有這個詞」，而且每一則貼文都算，所以一個詞包含另一個也算撞。
    """
    episode_dir = Path(episode_dir)
    mine = keyword.casefold()
    for other in sorted(episode_dir.parent.iterdir()):
        if other.name == episode_dir.name or not other.is_dir():
            continue
        for path in (other / _FINAL, other / _POST):
            if not path.is_file():
                continue
            theirs = comment_keyword(path.read_text(encoding="utf-8"))
            if theirs and (mine in theirs.casefold() or theirs.casefold() in mine):
                return other.name, theirs
    return None
