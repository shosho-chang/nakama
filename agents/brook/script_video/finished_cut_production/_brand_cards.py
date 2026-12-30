"""「張修修的不正常宇宙」品牌卡：把 `video/compositions/` 的元件檔接進長精華渲染器。

章節卡與名牌以前各有兩份實作（這裡的內嵌 HTML 與 `video/compositions/*_wide.html`），
改一份忘了另一份的事故發生過不只一次。這裡**只讀元件檔**，不抄第二份：章節卡用的就是
YouTube 照稿影片那一張，設計改了兩條線一起更新。

元件的變數寫進 HTML 的 `data-composition-variables` 預設值，所以渲染指令不必多帶參數，
「這份 HTML＋素材檔」就完整決定畫面，配方摘要（`document_digest`）才不會說謊。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from html import escape
from pathlib import Path

from agents.brook.youtube_video.visuals import concept_title as youtube_concept_title
from agents.brook.youtube_video.visuals import quote_card as youtube_quote_card
from agents.brook.youtube_video.visuals.delivery import DeliveryError

from ._digest import file_digest

_COMPOSITIONS_ROOT = Path(__file__).resolve().parents[4] / "video" / "compositions"
_CANVAS = (1920, 1080)
_VARIABLES = re.compile(r"data-composition-variables='(.*?)'", re.DOTALL)
_DURATION = re.compile(r'data-duration="[^"]*"')

#: 章節卡字級是定值，不照字數縮放。YouTube 線是 88–136px 依字數算；長精華不跟，因為
#: 修修 2026-09-16 打回過「同一支影片裡的章節卡大小不一」。88px 是 14 個全形字放得進
#: 框內 1240px 的字級，所以 14 字以內每一張都一樣大。
CHAPTER_TITLE_FONT_PX = 88
_CHAPTER_TITLE_MAX_WIDTH_PX = 1240
MAX_CHAPTER_TITLE_UNITS = _CHAPTER_TITLE_MAX_WIDTH_PX // CHAPTER_TITLE_FONT_PX

NAME_FONT_PX = 72
_NAME_TITLE_FONT_PX = 36
_NAME_TITLE_MIN_FONT_PX = 26
#: 頭銜太長就縮字級，讓橘條盡量留在來賓左側的空位。
_NAME_TITLE_MAX_WIDTH_PX = 800
_NAMECARD_SEPARATORS = "／｜/|"

#: 金句卡的 `display`：金句（可用換行分行）與出處之間的分隔號。
QUOTE_SEPARATOR = "｜"
QUOTE_FONT_PX = 96
CONCEPT_FONT_PX = 96


class BrandCardError(ValueError):
    """A brand component file or its text cannot produce a valid card."""


@dataclass(frozen=True, slots=True)
class BrandCardDocument:
    html: str
    #: （工作區相對路徑, 來源檔）；渲染前要放到 HTML 旁邊。
    asset_files: tuple[tuple[str, Path], ...]


def text_width_units(text: str) -> float:
    """全形字算 1、半形算 0.55（與 YouTube 章節卡同一把尺，測試鎖住兩邊一致）。"""
    return sum(1.0 if unicodedata.east_asian_width(ch) in ("W", "F") else 0.55 for ch in text)


def chapter_title_fits(title: str) -> bool:
    return text_width_units(title.strip()) <= MAX_CHAPTER_TITLE_UNITS


def chapter_card_document(
    *, display: str, canvas_width: int, canvas_height: int, duration_sec: float
) -> BrandCardDocument:
    return _document(
        "chapter_card",
        {"title": display.strip(), "font_px": CHAPTER_TITLE_FONT_PX},
        canvas=(canvas_width, canvas_height),
        duration_sec=duration_sec,
    )


def name_card_document(
    *, display: str, canvas_width: int, canvas_height: int, duration_sec: float
) -> BrandCardDocument:
    """`display` 形如「蘇予昕／諮商心理師」，以分隔號拆成姓名與頭銜。"""
    name, title = display.strip(), ""
    for separator in _NAMECARD_SEPARATORS:
        if separator in name:
            head, _, tail = name.partition(separator)
            name, title = head.strip(), tail.strip()
            break
    fitted = math.floor(_NAME_TITLE_MAX_WIDTH_PX / max(text_width_units(title), 1.0))
    return _document(
        "name_card",
        {
            "name": name,
            "title": title,
            "title_px": max(_NAME_TITLE_MIN_FONT_PX, min(_NAME_TITLE_FONT_PX, fitted)),
            "show_sec": round(duration_sec, 6),
        },
        canvas=(canvas_width, canvas_height),
        duration_sec=duration_sec,
    )


def quote_card_text(display: str) -> tuple[tuple[str, ...], str]:
    """`display` 形如「金句第一行\\n第二行｜出處」；回傳（排好的行, 出處）。

    斷行與長度規則直接用 YouTube 金句卡那一份。出處在這條線是必填：沒有出處的
    「金句」就是把來賓的字幕放大，那正是退役的 Hero 卡被打掉的原因。
    """
    quote, separator, who = display.rpartition(QUOTE_SEPARATOR)
    if not separator or not quote.strip() or not who.strip():
        raise BrandCardError("quote card display must be 金句｜出處")
    row = {"id": "quote_card", "onscreen_text": quote, "source": who}
    try:
        lines = youtube_quote_card.quote_lines(row)
        return tuple(lines), youtube_quote_card.attribution(row)
    except DeliveryError as exc:
        raise BrandCardError(str(exc)) from exc


def quote_card_document(
    *, display: str, canvas_width: int, canvas_height: int, duration_sec: float
) -> BrandCardDocument:
    lines, who = quote_card_text(display)
    return _document(
        "quote_dim",
        {"lines": "\n".join(lines), "who": who, "show_sec": round(duration_sec, 6)},
        canvas=(canvas_width, canvas_height),
        duration_sec=duration_sec,
    )


def concept_title_text(display: str) -> str:
    """一行、最多 12 個全形字，規則直接用 YouTube 那一份。"""
    try:
        return youtube_concept_title.card_text({"id": "concept_title", "onscreen_text": display})
    except DeliveryError as exc:
        raise BrandCardError(str(exc)) from exc


def concept_title_document(
    *, display: str, canvas_width: int, canvas_height: int, duration_sec: float
) -> BrandCardDocument:
    text = concept_title_text(display)
    return _document(
        "concept_title",
        {
            "text": text,
            # 四種碎片條形狀由文字決定，同一張卡重渲永遠同一種。
            "shape": youtube_concept_title.shape_for(text),
            "show_sec": round(duration_sec, 6),
        },
        canvas=(canvas_width, canvas_height),
        duration_sec=duration_sec,
    )


def document_digest(html: str, asset_files: tuple[tuple[str, Path], ...]) -> str:
    """HTML 與它吃的素材檔一起雜湊：換字型、換碎片圖也要重渲。"""
    digest = hashlib.sha256(html.encode("utf-8"))
    for relative, source in asset_files:
        digest.update(f"\n{relative}\0{file_digest(source)}".encode("utf-8"))
    return digest.hexdigest()


def _document(
    component: str,
    values: Mapping[str, str | int | float],
    *,
    canvas: tuple[int, int],
    duration_sec: float,
) -> BrandCardDocument:
    if canvas != _CANVAS:
        raise BrandCardError(f"{component} only renders at 1920x1080")
    root = _COMPOSITIONS_ROOT / component
    source = (root / "compositions" / f"{component}.html").read_text(encoding="utf-8")
    match = _VARIABLES.search(source)
    if match is None or len(_DURATION.findall(source)) != 1:
        raise BrandCardError(f"{component} composition contract is invalid")
    variables = json.loads(match.group(1))
    if not set(values) <= {item["id"] for item in variables}:
        raise BrandCardError(f"{component} composition does not declare its variables")
    for item in variables:
        if item["id"] in values:
            item["default"] = values[item["id"]]
    encoded = escape(json.dumps(variables, ensure_ascii=False), quote=True)
    html = f"{source[: match.start(1)]}{encoded}{source[match.end(1) :]}"
    html = _DURATION.sub(f'data-duration="{duration_sec:.6f}"', html)
    assets = root / "assets"
    files = tuple(
        (path.relative_to(root).as_posix(), path)
        for path in sorted(assets.rglob("*"), key=lambda item: item.as_posix())
        if path.is_file() and path.suffix.lower() not in {".txt", ".md"}
    )
    return BrandCardDocument(html=html, asset_files=files)
