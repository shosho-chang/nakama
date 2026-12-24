"""社群貼文封面（1080×1080）調整頁的資料層：預設配方、存配方、出圖狀態、本集素材。

不碰 FastAPI。檔案都在集數資料夾（桌機 G 槽），規格見 ``shared/schemas/social_cover.py``。

預設配方只放「不用判斷」的東西：版面座標是修修選定那一版的數字；文字來自他定案過的檔
（``final/title-full.txt`` 的標題、``final/description-full.txt`` 的章節表）。
要挑的東西（哪三個重點、哪個表情、EP 編號）留給他在頁面上決定，不替他選。
"""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Optional

from shared.schemas.social_cover import (
    COVER_DIR,
    COVER_FILE,
    COVER_PNG,
    COVER_SMALL_PNG,
    SocialCoverFileV1,
    SocialCoverRecipeV1,
)

CUTOUT_DIR = Path("packaging") / "cutouts"
TITLE_FILE = Path("final") / "title-full.txt"
DESCRIPTION_FILE = Path("final") / "description-full.txt"

_FT = re.compile(r"\s+(ft\.\s*.+)$", re.I)
_CHAPTER = re.compile(r"^\s*(?:\d{1,2}:)?\d{1,2}:\d{2}\s+(.+?)\s*$")
_QUOTED = re.compile(r"「[^」]{1,20}」")
_LINE_MAX = 9.5  # 一行大約放得下幾個全形字（標題字級 58、黑色斜塊的寬度）


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _width(text: str) -> float:
    """粗估顯示寬度：全形字算 1，半形算 0.55。只用來決定預設斷行。"""
    return sum(1.0 if ord(ch) > 0x2E7F else 0.55 for ch in text)


def split_title(title: str) -> tuple[list[str], str, str]:
    """上架標題 → (標題各行, 橘字詞, 來賓標)。

    只是給編輯頁一個起點，修修在頁面上一行一行改：
    - 結尾的「ft. 來賓」拆出去當來賓標
    - 在逗號後斷行；還是太長的行，如果中間有「」就在「前面再斷一次
    - 橘字詞預設是第一個「」裡的詞（含括號）
    """
    title = " ".join((title or "").split())
    guest = ""
    m = _FT.search(title)
    if m:
        guest, title = m.group(1).strip(), title[: m.start()].strip()
    lines: list[str] = []
    for part in re.findall(r"[^，]+，?", title):
        part = part.strip()
        cut = part.find("「")
        if _width(part) > _LINE_MAX and cut > 0:
            lines.extend([part[:cut].strip(), part[cut:].strip()])
        elif part:
            lines.append(part)
    quoted = _QUOTED.search(title)
    return lines[:6], quoted.group(0) if quoted else "", guest


def chapters(description: str) -> list[str]:
    """描述裡的章節表（``00:00 標題``）→ 章節標題，原文照抄。給「重點」當候選。"""
    out = []
    for raw in (description or "").splitlines():
        m = _CHAPTER.match(raw)
        if m:
            out.append(m.group(1))
    return out


def chapter_candidates(episode_dir: Path) -> list[str]:
    return chapters(_read(episode_dir / DESCRIPTION_FILE))


def cutouts(episode_dir: Path) -> list[str]:
    """本集的去背檔名：來賓的排前面（封面放的是來賓），主持人的排後面。"""
    d = episode_dir / CUTOUT_DIR
    if not d.is_dir():
        return []
    names = sorted(p.name for p in d.iterdir() if p.is_file() and p.suffix.lower() == ".png")
    return [n for n in names if n.startswith("guest")] + [
        n for n in names if not n.startswith("guest")
    ]


def cutout_path(episode_dir: Path, name: str) -> Optional[Path]:
    """檔名 → 實際路徑；不是本集 cutouts 資料夾裡的檔就回 None。"""
    if not name or name != Path(name).name:
        return None
    path = episode_dir / CUTOUT_DIR / name
    return path if path.is_file() and path.suffix.lower() == ".png" else None


def default_recipe(episode_dir: Path) -> SocialCoverRecipeV1:
    lines, hl, guest = split_title(_read(episode_dir / TITLE_FILE).strip())
    names = cutouts(episode_dir)
    recipe = SocialCoverRecipeV1()
    recipe.title.lines, recipe.title.hl = lines, hl
    recipe.guest.text = guest
    recipe.person.src = names[0] if names else ""
    return recipe


def cover_path(episode_dir: Path, name: str = COVER_FILE) -> Path:
    return episode_dir / COVER_DIR / name


def load_file(episode_dir: Path) -> Optional[SocialCoverFileV1]:
    path = cover_path(episode_dir)
    if not path.is_file():
        return None
    return SocialCoverFileV1.model_validate(json.loads(path.read_text(encoding="utf-8")))


def atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def save_recipe(
    episode_dir: Path, recipe: SocialCoverRecipeV1, *, now: Optional[datetime] = None
) -> SocialCoverFileV1:
    """存配方並把 ``requested_at`` 推到現在（＝要求重新出圖）；出圖欄位沿用舊的。"""
    prev = load_file(episode_dir)
    doc = SocialCoverFileV1(
        episode=episode_dir.name,
        recipe=recipe,
        requested_at=(now or datetime.now(UTC)).astimezone(UTC),
        rendered_at=prev.rendered_at if prev else None,
        render_error=None,  # 上一次的失敗原因不帶到新的出圖要求
    )
    atomic_write(cover_path(episode_dir), doc.model_dump(mode="json", by_alias=True))
    return doc


def status(episode_dir: Path) -> dict:
    doc = load_file(episode_dir)
    if doc is None:
        return {"has_recipe": False}
    png = cover_path(episode_dir, COVER_PNG)
    return {
        "has_recipe": True,
        "requested_at": doc.requested_at.isoformat() if doc.requested_at else None,
        "rendered_at": doc.rendered_at.isoformat() if doc.rendered_at else None,
        "render_error": doc.render_error,
        "needs_render": doc.needs_render(),
        "png_version": int(png.stat().st_mtime) if png.is_file() else None,
    }


def rendered_png(episode_dir: Path, *, small: bool = False) -> Optional[Path]:
    path = cover_path(episode_dir, COVER_SMALL_PNG if small else COVER_PNG)
    return path if path.is_file() else None
