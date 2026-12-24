"""IG 圖卡的文案：做圖卡時一起寫好，放在 ``<集數>/ig-carousel/caption.txt``。

修修 2026-12-24：「每集都寫」。怎麼寫在 ``skills/ig-cards/references/caption.md``；這裡只有兩件事：

- 哪一份是最新的：做圖卡的 Claude 寫的草稿，或他在發布頁改過、送出的那一份，誰新用誰
- 放上去之前程式判斷得了的檢查：連結、章節時間、佔位字、長度、留言關鍵字
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from shared.comment_keyword import comment_keyword

CAPTION_FILE = "caption.txt"
INSTAGRAM_MAX = 2200
MAX_HASHTAGS = 5

_LINK = re.compile(r"https?://|www\.", re.I)
_CHAPTER = re.compile(r"^\s*(?:\d{1,2}:)?\d{2}:\d{2}\s", re.M)
_PLACEHOLDER = re.compile(r"【[^】]*待補】|EP\?\?")
_HASHTAG = re.compile(r"(?<!\S)#\S+")
_SENTENCE = re.compile(r"[^。！？\n]+[。！？]?")
_NOISE = re.compile(r"[\s\u200b，。！？、；：「」『』（）()!?,.:;📣👉]+")


def tidy(text: object) -> str:
    """表單送來的換行是 CRLF；存成一般換行，字數才跟畫面上數的一樣。"""
    return "\n".join(str(text or "").splitlines()).strip()


def latest_caption(package_root: Path) -> str:
    """這一集目前的文案：草稿與他送出過的發布工作，誰新用誰；都沒有就空字串。

    他在發布頁改過、排定之後又去改圖卡，出來的是新的一版、還沒有發布工作；只看草稿，
    他改的字就不見了。
    """
    found: list[tuple[float, str]] = []
    draft = Path(package_root) / CAPTION_FILE
    try:
        found.append((draft.stat().st_mtime, tidy(draft.read_text(encoding="utf-8"))))
    except OSError:
        pass
    for path in (Path(package_root) / "publish_jobs").glob("pj-*.json"):
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
            created = datetime.fromisoformat(str(job["created_at"]).replace("Z", "+00:00"))
            found.append((created.timestamp(), tidy(job["caption"])))
        except (OSError, ValueError, KeyError):
            continue
    return max(((at, text) for at, text in found if text), default=(0.0, ""))[1]


def problems(caption: str, post: str) -> list[str]:
    """不能就這樣放上去的理由；空的就是可以。"""
    out: list[str] = []
    if not caption:
        return ["文案是空的"]
    if len(caption) > INSTAGRAM_MAX:
        out.append(f"{len(caption):,} 字，Instagram 最多 {INSTAGRAM_MAX:,} 字")
    if _LINK.search(caption):
        out.append("有連結：IG 文案裡的連結點不開，整行拿掉")
    if _CHAPTER.search(caption):
        out.append("有章節時間，整段拿掉")
    if _PLACEHOLDER.search(caption):
        out.append("有還沒填的佔位字")
    if len(_HASHTAG.findall(caption)) > MAX_HASHTAGS:
        out.append(f"hashtag 最多 {MAX_HASHTAGS} 個")
    wanted = comment_keyword(post)
    if wanted and comment_keyword(caption) != wanted:
        out.append(f"要有貼文請讀者留言「{wanted}」的那一句，照抄")
    return out


def _key(text: str) -> str:
    return _NOISE.sub("", text)


def own_sentences(caption: str, sources: Iterable[str]) -> list[str]:
    """講稿和貼文裡都找不到的句子，給寫的人自己對一次：改短了，還是本來就該自己寫。"""
    source = _key("\n".join(sources))
    lines = [line for line in caption.splitlines() if not line.lstrip().startswith("#")]
    return [
        sentence.strip()
        for line in lines
        for sentence in _SENTENCE.findall(line)
        if _key(sentence) and _key(sentence) not in source
    ]
