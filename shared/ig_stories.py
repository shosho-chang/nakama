"""每一集的 IG 限時動態：四張圖、各自的連結貼紙、什麼時候發、排進 Meta 了沒。

修修 2026-12-29：每集要有節目版、YouTube、Spotify、Apple Podcasts 四張，專案頁也要有限動的
區塊。版型是他選的 A2：平台單集頁的樣子，加上來賓原話的對話框、圈起來的詞、站在連結旁邊的
節目的臉。官方 API 發的限動不能放連結貼紙，所以是到 Meta Business Suite 排（那裡可以加連結、
選時間，到點由 Meta 發）；這裡只管圖、連結、時間與紀錄。

- 圖     ``<集數>/ig-stories/<kind>.png``（1080×1920），出圖在 ``scripts/render_ig_stories.py``
- 台詞   ``agents/brook/ig_story_picks.py`` 挑好幾句存在紀錄的 ``picks``，畫面在
         ``<集數>/ig-stories/frames/``；他在頁面上可以換一句
- 紀錄   ``<集數>/ig-stories/stories.v1.json``
- 時間   ``shared.publish_plan``，piece 是 ``story:<kind>``——排程頁看到、改的是同一個時間
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Optional

STORIES_DIR = Path("ig-stories")
RECORD = STORIES_DIR / "stories.v1.json"
FRAMES = STORIES_DIR / "frames"
SCHEMA = "nakama.ig_stories.v1"
STICKER_MAX = 25  # Meta 後台的連結貼紙文字上限


@dataclass(frozen=True)
class Kind:
    key: str
    label: str
    platform: str  # 連結要連到哪：youtube | spotify | apple
    sticker: str  # 貼紙文字的預設值
    #: 貼紙**左緣**中點放哪裡（畫面寬高的百分比）；預覽與 Meta 後台都照這個放。
    #: 對齊左緣是因為節目的臉畫在貼紙左邊，字改長改短臉都不用動
    at: tuple[float, float]
    quote: bool = False  # 圖上有來賓的對話框


KINDS = (
    Kind("show", "節目", "youtube", "YouTube 看完整節目", (21.9, 79.4)),
    Kind("youtube", "YouTube", "youtube", "YouTube 看完整節目", (16.4, 64.9), quote=True),
    Kind("spotify", "Spotify", "spotify", "Spotify 收聽", (36.5, 74.2)),
    Kind("apple", "Apple Podcasts", "apple", "Apple Podcasts 收聽", (27.6, 58.5), quote=True),
)
BY_KEY = {k.key: k for k in KINDS}
PLATFORM_LABEL = {"youtube": "YouTube", "spotify": "Spotify", "apple": "Apple Podcasts"}


def piece(kind: str) -> str:
    return f"story:{kind}"


def _json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


# ── 圖上的字 ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Source:
    """出圖要用的字與素材，全部是這一集已經定好的，不另外寫。"""

    revision: str  # IG 圖卡的版本：節目版標題上標的詞、來賓頭銜從那裡來
    number: int
    full_title: str  # 修修定的標題，含「ft. 來賓」
    title: str  # 不含「ft. 來賓」
    title_emphasis: str
    description: str  # YouTube 說明欄，從介紹來賓那一段開始
    guest_name: str
    guest_title: str
    cover: Path
    assets: Path  # 圖卡版型的 logo 那個資料夾


class NotReady(Exception):
    """還不能出圖；``str(error)`` 是給修修看的話。"""


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""


def opening(description: str) -> str:
    """說明欄開頭如果先放課程連結，跳到第一段沒有網址的（介紹來賓那一段）；後面照抄。"""
    paragraphs = re.split(r"\n\s*\n", description.replace("\r\n", "\n").strip())
    at = next((i for i, p in enumerate(paragraphs) if "http" not in p), 0)
    return "\n\n".join(p.strip() for p in paragraphs[at:])


def source(episode_dir: Path) -> Source:
    episode_dir = Path(episode_dir)
    root = episode_dir / "ig-carousel"
    revision = str(_json(root / "current.json").get("revision") or "")
    spec = _json(root / "revisions" / revision / "copy_spec.v1.json") if revision else {}
    pages = {p.get("role"): p for p in spec.get("pages") or [] if isinstance(p, dict)}
    if "cta" not in pages:
        raise NotReady("等 IG 圖卡做好")
    final = episode_dir / "final"
    cover, full_title = final / "cover-full.png", " ".join(_text(final / "title-full.txt").split())
    if not cover.is_file() or not full_title:
        raise NotReady("等完整節目的標題和封面")
    description = opening(_text(final / "description-full.txt"))
    if not description:
        raise NotReady("等完整節目的說明欄")
    logos = sorted(root.glob("templates/*/assets/logo/face-mark-black.png"))
    if not logos:
        raise NotReady("找不到圖卡版型的 logo")
    episode = spec.get("episode") or {}
    emphasis = str(pages["cta"].get("emphasis") or "")
    title = full_title.partition(" ft. ")[0].strip()
    return Source(
        revision=revision,
        number=int(episode.get("number") or 0),
        full_title=full_title,
        title=title,
        title_emphasis=emphasis if emphasis in title else "",
        description=description,
        guest_name=str(episode.get("guest_name") or ""),
        guest_title=str(episode.get("guest_title") or ""),
        cover=cover,
        assets=logos[-1].parent,
    )


# ── 對話框的台詞 ─────────────────────────────────────────────────────────────


def lines(episode_dir: Path) -> list[dict[str, Any]]:
    """挑好、畫面也還在的台詞：``{"id", "text": [...], "at", "face", "mouth"}``。"""
    frames = Path(episode_dir) / FRAMES
    found = (record(episode_dir).get("picks") or {}).get("lines") or []
    return [x for x in found if isinstance(x, dict) and (frames / f"{x.get('id')}.jpg").is_file()]


def line_of(episode_dir: Path, kind: Kind) -> Optional[dict[str, Any]]:
    """這一張用哪一句：他選的；沒選過就照排序，YouTube 用第一句、Apple 用第二句。"""
    if not kind.quote:
        return None
    found = lines(episode_dir)
    item = (record(episode_dir).get("items") or {}).get(kind.key) or {}
    chosen = next((x for x in found if x["id"] == item.get("line")), None)
    order = [k.key for k in KINDS if k.quote].index(kind.key)
    return chosen or (found[order] if order < len(found) else None)


# ── 紀錄 ─────────────────────────────────────────────────────────────────────


def record(episode_dir: Path) -> dict[str, Any]:
    value = _json(Path(episode_dir) / RECORD)
    return value if value.get("schema") == SCHEMA else {}


def fingerprint(src: Source) -> str:
    """圖上會出現的字和封面；變了就是圖舊了。"""
    parts = (src.full_title, src.title_emphasis, src.description, src.guest_name, src.guest_title)
    digest = hashlib.sha256("\0".join((*parts, str(src.number))).encode())
    digest.update(src.cover.read_bytes())
    return digest.hexdigest()


def update(episode_dir: Path, change: dict[str, Any]) -> dict[str, Any]:
    """併進紀錄再寫回去。``items`` 逐張合併；值給 None 就是拿掉那一欄。"""
    path = Path(episode_dir) / RECORD
    value = {"schema": SCHEMA, **record(episode_dir)}
    items = {k: dict(v) for k, v in (value.get("items") or {}).items()}
    for kind, fields in (change.get("items") or {}).items():
        if kind not in BY_KEY:
            raise ValueError(f"不認得的限動：{kind!r}")
        merged = {**items.get(kind, {}), **fields}
        items[kind] = {k: v for k, v in merged.items() if v is not None}
    rest = {**value, **{k: v for k, v in change.items() if k != "items"}}
    value = {k: v for k, v in {**rest, "items": items}.items() if v is not None}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return value


def clean_sticker(text: str, kind: Kind) -> str:
    text = " ".join((text or "").split()) or kind.sticker
    if len(text) > STICKER_MAX:
        raise ValueError(f"{kind.label} 的貼紙文字超過 {STICKER_MAX} 個字。")
    return text


# ── 每一張現在怎樣 ───────────────────────────────────────────────────────────

NO_IMAGE, NO_LINK, NO_TIME = "no_image", "no_link", "no_time"
READY, IN_META, MISSED, CANCEL, CHECK, POSTED, SKIPPED = (
    "ready",  # 時間選好了，等排進 Meta
    "in_meta",
    "missed",  # 時間過了，還沒排進 Meta
    "cancel",  # 他改成不發，但 Meta 上還排著
    "check",  # Meta 該發了，還沒確認
    "posted",
    "skipped",
)


@dataclass(frozen=True)
class Story:
    kind: Kind
    state: str
    image: Optional[Path]
    sticker: str
    link: str
    at: Optional[datetime]  # 他選的時間
    meta_at: Optional[datetime]  # Meta 上排的時間

    @property
    def locked(self) -> bool:
        """圖和貼紙已經交給 Meta（或發出去了），這裡改了也不會變。"""
        return self.state == POSTED or self.meta_at is not None

    @property
    def moved(self) -> bool:
        """已經排進 Meta，但他後來又改了時間。"""
        return self.meta_at is not None and self.at is not None and self.meta_at != self.at


def _moment(value: object) -> Optional[datetime]:
    try:
        moment = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.astimezone(UTC) if moment.tzinfo is not None else None


def youtube_link(video_id: Optional[str]) -> str:
    return f"https://www.youtube.com/watch?v={video_id}" if video_id else ""


def _state(item: dict, image, link: str, at, meta_at, now: datetime) -> str:
    if item.get("posted_at"):
        return POSTED
    if meta_at is not None and meta_at <= now:
        return CHECK  # 後來改了時間或改成不發，但 Meta 那邊沒動：很可能已經發了
    if item.get("skip"):
        return CANCEL if meta_at is not None else SKIPPED
    if meta_at is not None and (at is None or meta_at == at):
        return IN_META
    if image is None:
        return NO_IMAGE
    if at is not None and at <= now:
        return MISSED
    if not link:
        return NO_LINK
    return NO_TIME if at is None else READY


def stories(
    episode_dir: Path,
    *,
    times: dict[str, datetime],
    video_id: Optional[str] = None,
    now: Optional[datetime] = None,
) -> tuple[Story, ...]:
    """``times``：kind → 他選的時間（UTC）。"""
    episode_dir, now = Path(episode_dir), now or datetime.now(UTC)
    saved = record(episode_dir)
    links = {**(saved.get("links") or {})}
    if video_id:
        links["youtube"] = youtube_link(video_id)
    out = []
    for kind in KINDS:
        item = (saved.get("items") or {}).get(kind.key) or {}
        path = episode_dir / STORIES_DIR / f"{kind.key}.png"
        image = path if path.is_file() else None
        link = str(links.get(kind.platform) or "")
        at, meta_at = times.get(kind.key), _moment(item.get("meta_at"))
        out.append(
            Story(
                kind=kind,
                state=_state(item, image, link, at, meta_at, now),
                image=image,
                sticker=str(item.get("sticker") or kind.sticker),
                link=link,
                at=at,
                meta_at=meta_at,
            )
        )
    return tuple(out)


def handed_over(episode_dir: Path) -> dict[str, tuple[datetime, bool]]:
    """已經交給 Meta 的那幾張：kind →（時間, 發出去了沒）。不發的不算。"""
    out = {}
    for key, item in (record(episode_dir).get("items") or {}).items():
        posted, meta_at = _moment(item.get("posted_at")), _moment(item.get("meta_at"))
        if key in BY_KEY and not item.get("skip") and (posted or meta_at):
            out[key] = (posted or meta_at, posted is not None)
    return out


def outdated(episode_dir: Path) -> bool:
    """圖做好之後，標題、說明欄、封面或圖卡上來賓的稱呼又改過。"""
    made = record(episode_dir).get("source")
    try:
        return bool(made) and made != fingerprint(source(episode_dir))
    except (NotReady, OSError):
        return False


def record_scheduled(episode_dir: Path, kind: str, at: datetime) -> None:
    """在 Meta 後台排好之後才記；``at`` 是 Meta 上顯示的時間。"""
    if at.tzinfo is None:
        raise ValueError("時間要帶時區")
    update(episode_dir, {"items": {kind: {"meta_at": at.astimezone(UTC).isoformat()}}})


def record_posted(episode_dir: Path, kind: str, at: datetime) -> None:
    """看到 IG 上真的有這一則才記。"""
    if at.tzinfo is None:
        raise ValueError("時間要帶時區")
    update(episode_dir, {"items": {kind: {"posted_at": at.astimezone(UTC).isoformat()}}})


# ── Spotify／Apple Podcasts 的單集連結 ───────────────────────────────────────

SPOTIFY_SHOW = "2RKJIS9zmWsxI0uEcoSKaU"
APPLE_SHOW = "1496354494"
_EP = re.compile(r"^EP\s?(\d{1,4})\b")


def _number_of(name: object) -> Optional[int]:
    found = _EP.match(str(name or ""))
    return int(found.group(1)) if found else None


def spotify_link(page_html: str, number: int) -> str:
    """節目頁裡最近幾集的清單（``initialState``）→ 這一集的網址；沒有就空字串。"""
    found = re.search(r'<script id="initialState"[^>]*>([^<]+)<', page_html)
    if not found:
        return ""
    try:
        state = json.loads(base64.b64decode(found.group(1)))
    except ValueError:
        return ""
    show = ((state.get("entities") or {}).get("items") or {}).get(f"spotify:show:{SPOTIFY_SHOW}")
    for item in ((show or {}).get("pages") or {}).get("items") or []:
        data = ((item or {}).get("entity") or {}).get("data") or {}
        if _number_of(data.get("name")) == number and data.get("id"):
            return f"https://open.spotify.com/episode/{data['id']}"
    return ""


def apple_link(lookup: dict[str, Any], number: int) -> str:
    for row in lookup.get("results") or []:
        if row.get("kind") == "podcast-episode" and _number_of(row.get("trackName")) == number:
            url = str(row.get("trackViewUrl") or "")
            track = re.search(r"[?&]i=(\d+)", url)
            if track:
                return f"https://podcasts.apple.com/tw/podcast/id{APPLE_SHOW}?i={track.group(1)}"
    return ""


def find_links(number: int, *, get=None) -> dict[str, str]:
    """照 EP 編號到兩個平台的公開頁面找這一集。還沒上架、或連不上，就沒有那一個。"""
    import httpx

    get = get or (lambda url: httpx.get(url, timeout=20, follow_redirects=True))
    found: dict[str, str] = {}
    if number <= 0:
        return found
    try:
        page = get(f"https://open.spotify.com/show/{SPOTIFY_SHOW}")
        found["spotify"] = spotify_link(page.text, number)
    except (httpx.HTTPError, ValueError):
        pass
    try:
        page = get(
            f"https://itunes.apple.com/lookup?id={APPLE_SHOW}&country=TW"
            "&media=podcast&entity=podcastEpisode&limit=20"
        )
        found["apple"] = apple_link(page.json(), number)
    except (httpx.HTTPError, ValueError):
        pass
    return {k: v for k, v in found.items() if v}


def refresh_links(episode_dir: Path, *, get=None) -> dict[str, str]:
    """抓得到的就記下來；已經有的不會因為這次沒抓到而被拿掉。"""
    links = {**(record(episode_dir).get("links") or {})}
    links.update(find_links(source(episode_dir).number, get=get))
    update(episode_dir, {"links": links})
    return links
