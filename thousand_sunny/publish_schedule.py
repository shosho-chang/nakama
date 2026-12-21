"""發布排程：一集（或全部集數）會發出去的每一則，各在什麼時間、發到哪個平台。

修修 2026-12-21：「我可以一眼看出這集內容總共會有多少個 repurpose 的 social post
發出去，以及它們會分別在什麼時間發到什麼平台上面嗎？」以及「在 Publish 頁面可以選擇
某一個單集的 schedule，以及所有集數的 schedule，並且都可以挑選以條列式或者是月曆來呈現」。

**唯讀投影**（ADR-068：read 時即時算，不存快照）。每一格都對到一個既有來源，不另存一份：

==================  ====================================================================
有哪些內容、平台     ``episode_deliverables.collect()``——專案頁「產出」區同一份
時間                 ``shared.publish_calendar.build_publish_calendar()``：Release 的
                     Campaign Anchor（ADR-055 D4：一樣內容一個時間，各平台共用）、
                     IG 圖卡發布工作的 anchor 或實際發布時間；Spotify 與 FB 貼文沒有
                     API，用你在 Bridge 按「已發布」時記下的時間
還沒選段的精華       照「三長三短」（podcast-pipeline S8F 的派工數）各先列 3 支
哪些集數             有連到集數資料夾（``episode:``）、還沒封存的專案，資料夾要真的存在
==================  ====================================================================

這一版只讀：排時間與到點發布是下一步，這裡不寫入任何東西。
"""

from __future__ import annotations

import calendar as _calendar
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

from shared.export_paths import FULL_CUT_ID
from shared.log import get_logger
from thousand_sunny import episode_deliverables as ed

logger = get_logger("nakama.web.publish_schedule")

TAIPEI = ed.TAIPEI

#: 還沒選段時先列幾支（「三長三短」，podcast-pipeline 派工的支數）
PLANNED_CUTS = 3

#: 上面那一行「各平台幾則」的順序與分組
PLATFORM_GROUPS = ("YouTube", "YT Shorts", "IG", "FB", "YT 社群", "Spotify")

_DISPLAY = {"YouTube Shorts": "YT Shorts"}
_GROUP = {
    "YouTube": "YouTube",
    "YouTube Shorts": "YT Shorts",
    "IG Reels": "IG",
    "IG 輪播": "IG",
    "FB Reels": "FB",
    "FB 相簿": "FB",
    "FB 粉專": "FB",
    "YT 社群": "YT 社群",
    "Spotify": "Spotify",
}
#: 月曆格子太窄，平台用短名
_SHORT = {
    "YouTube Shorts": "Shorts",
    "IG Reels": "IG",
    "IG 輪播": "IG",
    "FB Reels": "FB",
    "FB 相簿": "FB",
}
#: 時間到了要靠桌機「到點發布」去發的平台（YouTube 與 FB Reels 是平台自己排程，
#: Spotify 與 YT 社群是手動）
_DUE_DISPATCH = frozenset({"IG Reels", "IG 輪播", "FB 相簿", "FB 粉專"})

_EP_PREFIX = re.compile(r"^EP[^｜|]*[｜|]\s*")


@dataclass(frozen=True)
class Platform:
    label: str  # deliverable 的平台名，例如「YouTube Shorts」
    text: str  # 「已上傳・私人」「—」
    tone: str  # episode_deliverables 的 WHO 值

    @property
    def name(self) -> str:
        return _DISPLAY.get(self.label, self.label)

    @property
    def short(self) -> str:
        return _SHORT.get(self.label, self.label)

    @property
    def group(self) -> str:
        return _GROUP.get(self.label, self.label)

    @property
    def published(self) -> bool:
        return self.tone == ed.DONE


@dataclass(frozen=True)
class Post:
    """一樣內容（一個 Release、一套圖卡、一篇貼文）。它的平台共用一個時間。"""

    episode: str
    episode_name: str
    key: str
    kicker: str
    title: str
    placeholder: bool  # title 是狀態（「還沒選段」），不是內容
    short_title: str  # 月曆格子用
    platforms: tuple[Platform, ...]
    who: str
    who_label: str
    action: str = ""
    href: Optional[str] = None
    at: Optional[datetime] = None  # 台北時間
    basis: Optional[str] = None  # "scheduled" | "published"

    @property
    def done(self) -> bool:
        return self.who == ed.DONE

    @property
    def platform_shorts(self) -> list[str]:
        out: list[str] = []
        for p in self.platforms:
            if p.short not in out:
                out.append(p.short)
        return out


@dataclass(frozen=True)
class EpisodeSchedule:
    episode: str
    name: str
    recorded: Optional[date]
    posts: tuple[Post, ...] = ()
    error: str = ""


@dataclass(frozen=True)
class Counts:
    total: int
    scheduled: int
    unscheduled: int
    published: int
    by_group: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class DayGroup:
    day: date
    posts: tuple[Post, ...]


@dataclass(frozen=True)
class MonthCell:
    day: date
    in_month: bool
    posts: tuple[Post, ...] = field(default_factory=tuple)


# ── 讀資料 ─────────────────────────────────────────────────────────────────


def recorded_date(episode: str) -> Optional[date]:
    m = re.match(r"^(\d{4})(\d{2})(\d{2})", episode)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def display_name(episode: str) -> str:
    return ed._DATE_PREFIX.sub("", episode).strip() or episode


def linked_episodes(vault: Optional[Path], root: Optional[Path]) -> list[str]:
    """有連到集數資料夾、還沒封存的專案；資料夾要真的存在。新的在前。"""
    if vault is None or root is None or not root.is_dir():
        return []
    from shared.project_index import list_projects

    try:
        entries = list_projects(vault)
    except Exception:  # vault 讀不到就是沒有，不讓整頁掛掉
        logger.exception("讀專案清單失敗")
        return []
    out: set[str] = set()
    for entry in entries:
        if entry.archived or not entry.episode:
            continue
        if ed.resolve_episode_dir(root, entry.episode) is not None:
            out.add(entry.episode)
    return sorted(out, reverse=True)


def _fb_first_line(episode_dir: Path) -> str:
    path = episode_dir / "repurpose" / "fb.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.replace("\u200b", "").splitlines():
        if line.strip():
            return _EP_PREFIX.sub("", line.strip())
    return ""


def _platforms(d: ed.Deliverable) -> tuple[Platform, ...]:
    return tuple(Platform(t.label, t.text, t.tone) for t in d.targets)


def _base(ep: str, d: ed.Deliverable) -> dict[str, Any]:
    return {
        "episode": ep,
        "episode_name": display_name(ep),
        "platforms": _platforms(d),
        "who": d.who,
        "who_label": d.who_label,
        "action": d.action,
        "href": d.href,
    }


def _posts_of(ep: str, episode_dir: Path, items: list[ed.Deliverable]) -> list[dict[str, Any]]:
    """把專案頁的產出列攤成一則一則；還沒選段的精華先列三支。"""
    out: list[dict[str, Any]] = []
    longs = [d for d in items if d.key.startswith("long:")]
    shorts = [d for d in items if d.key.startswith("short:")]
    for d in items:
        base = _base(ep, d)
        if d.key in ("long-pick", "short-pick"):
            long = d.key == "long-pick"
            for n in range(1, PLANNED_CUTS + 1):
                out.append(
                    {
                        **base,
                        "key": f"{'long' if long else 'short'}-plan:{n}",
                        "kicker": f"{'長精華' if long else '直式短片'} · {n}/{PLANNED_CUTS}",
                        "title": "還沒選段",
                        "placeholder": True,
                        "short_title": f"{'長精華' if long else '短片'} {n}/{PLANNED_CUTS}",
                    }
                )
            continue
        if d.key.startswith(("long:", "short:")):
            long = d.key.startswith("long:")
            group = longs if long else shorts
            n = group.index(d) + 1
            out.append(
                {
                    **base,
                    "key": d.key,
                    "kicker": f"{'長精華' if long else '直式短片'} · {n}/{len(group)}",
                    "title": d.title,
                    "placeholder": False,
                    "short_title": f"{'長精華' if long else '短片'} {n}/{len(group)}",
                }
            )
        elif d.key == "full-youtube":
            out.append(
                {
                    **base,
                    "key": d.key,
                    "kicker": "完整節目",
                    "title": d.title,
                    "placeholder": False,
                    "short_title": "完整節目",
                }
            )
        elif d.key == "podcast-audio":
            out.append(
                {
                    **base,
                    "key": d.key,
                    "kicker": "Podcast 音檔",
                    "title": "MP3＋節目敘述",
                    "placeholder": False,
                    "short_title": "MP3＋節目敘述",
                }
            )
        elif d.key == "carousel":
            started = d.at >= 2  # 文案寫好、開始渲染之後才算有東西
            out.append(
                {
                    **base,
                    "key": d.key,
                    "kicker": "IG 圖卡",
                    "title": "1080 方圖輪播" if started else "還沒開始做",
                    "placeholder": not started,
                    "short_title": "IG 圖卡",
                }
            )
        elif d.key == "fb-post":
            line = _fb_first_line(episode_dir)
            out.append(
                {
                    **base,
                    "key": d.key,
                    "kicker": "FB 宣傳貼文",
                    "title": line or "還沒寫",
                    "placeholder": not line,
                    "short_title": "FB 貼文",
                }
            )
        else:  # 之後新增的產出種類：照專案頁的寫法列出來，不吞掉
            out.append(
                {
                    **base,
                    "key": d.key,
                    "kicker": d.fmt,
                    "title": d.title,
                    "placeholder": False,
                    "short_title": d.title,
                }
            )
    return out


def _calendar_times(items: tuple[Any, ...]) -> tuple[dict[tuple[str, str], Any], dict[str, Any]]:
    releases: dict[tuple[str, str], Any] = {}
    carousels: dict[str, Any] = {}
    for item in items:
        if item.content_type == "carousel":
            carousels[item.episode] = item  # 同一集有好幾個時，留最後一個（同專案頁）
        else:
            releases[(item.episode, item.content_id)] = item
    return releases, carousels


def _time_of(
    post: dict[str, Any],
    marks: dict[str, str],
    releases: dict[tuple[str, str], Any],
    carousels: dict[str, Any],
) -> tuple[Optional[datetime], Optional[str]]:
    key, ep = post["key"], post["episode"]
    item = None
    if key == "full-youtube":
        item = releases.get((ep, FULL_CUT_ID))
    elif key.startswith(("long:", "short:")):
        item = releases.get((ep, key.split(":", 1)[1]))
    elif key == "carousel":
        item = carousels.get(ep)
    elif key in ("podcast-audio", "fb-post"):
        moment = ed._taipei(marks.get("spotify" if key == "podcast-audio" else "fb_post"))
        return (moment, "published") if moment else (None, None)
    if item is None or item.calendar_at is None:
        return None, None
    return item.calendar_at.astimezone(TAIPEI), item.date_basis


def build(
    root: Optional[Path],
    vault: Optional[Path],
    *,
    now: Optional[datetime] = None,
    episodes: Optional[list[str]] = None,
    calendar_items: Optional[tuple[Any, ...]] = None,
    release_lookup: Optional[Callable[[str, str], Optional[dict]]] = None,
    anchor_lookup: Optional[Callable[[str, str], Optional[datetime]]] = None,
) -> tuple[EpisodeSchedule, ...]:
    """每一集的發布排程。``episodes``／``calendar_items``／``*_lookup`` 給測試用。"""
    if root is None or not root.is_dir():
        return ()
    now = (now or datetime.now(UTC)).astimezone(TAIPEI)
    if episodes is None:
        episodes = linked_episodes(vault, root)
    if calendar_items is None:
        from shared.publish_calendar import build_publish_calendar

        calendar_items = build_publish_calendar(root, now=now).items
    releases, carousels = _calendar_times(calendar_items)
    out: list[EpisodeSchedule] = []
    for ep in episodes:
        episode_dir = ed.resolve_episode_dir(root, ep)
        if episode_dir is None:
            continue
        try:
            result = ed.collect(
                episode_dir,
                vault=vault,
                now=now,
                release_lookup=release_lookup,
                anchor_lookup=anchor_lookup,
                carousel_lookup=lambda e: carousels.get(e),
            )
        except Exception as exc:  # 一集讀壞不拖垮整頁，照實寫出來
            logger.exception("整理 %s 的產出失敗", ep)
            out.append(
                EpisodeSchedule(
                    ep, display_name(ep), recorded_date(ep), error=f"讀不到這集的產出：{exc}"
                )
            )
            continue
        marks = ed.read_marks(episode_dir)
        posts = []
        for raw in _posts_of(ep, episode_dir, result.items):
            at, basis = _time_of(raw, marks, releases, carousels)
            posts.append(Post(**raw, at=at, basis=basis))
        out.append(
            EpisodeSchedule(ep, display_name(ep), recorded_date(ep), tuple(posts), result.error)
        )
    return tuple(out)


# ── 給頁面用的整理 ───────────────────────────────────────────────────────────


def counts(posts: list[Post]) -> Counts:
    """一個平台算一則。已發布、排好時間、還沒排三者加起來就是全部。"""
    total = scheduled = unscheduled = published = 0
    groups: dict[str, int] = {}
    for post in posts:
        for p in post.platforms:
            total += 1
            groups[p.group] = groups.get(p.group, 0) + 1
            if p.published:
                published += 1
            elif post.at is not None:
                scheduled += 1
            else:
                unscheduled += 1
    order = [g for g in PLATFORM_GROUPS if g in groups] + sorted(
        g for g in groups if g not in PLATFORM_GROUPS
    )
    return Counts(total, scheduled, unscheduled, published, tuple((g, groups[g]) for g in order))


def _sorted(posts: list[Post]) -> list[Post]:
    return sorted(posts, key=lambda p: p.at)  # type: ignore[arg-type,return-value]


def _by_day(posts: list[Post]) -> list[DayGroup]:
    groups: dict[date, list[Post]] = {}
    for post in _sorted(posts):
        groups.setdefault(post.at.date(), []).append(post)  # type: ignore[union-attr]
    return [DayGroup(day, tuple(items)) for day, items in groups.items()]


def upcoming(posts: list[Post], today: date) -> list[DayGroup]:
    """條列：今天起排了時間的，照日期分組。"""
    return _by_day([p for p in posts if p.at is not None and p.at.date() >= today])


def overdue(posts: list[Post], today: date) -> list[Post]:
    """時間已經過了、卻還沒發完的。"""
    return _sorted([p for p in posts if p.at is not None and p.at.date() < today and not p.done])


def unscheduled(posts: list[Post]) -> list[Post]:
    """還沒排時間的；已經發完的不算（它不用再排）。"""
    return [p for p in posts if p.at is None and not p.done]


def month_grid(posts: list[Post], month_start: date) -> list[list[MonthCell]]:
    """週一開頭的月曆，前後補滿整週。"""
    by_day: dict[date, list[Post]] = {}
    for post in _sorted([p for p in posts if p.at is not None]):
        by_day.setdefault(post.at.date(), []).append(post)  # type: ignore[union-attr]
    last = month_start.replace(day=_calendar.monthrange(month_start.year, month_start.month)[1])
    start = month_start - timedelta(days=month_start.weekday())
    end = last + timedelta(days=6 - last.weekday())
    weeks: list[list[MonthCell]] = []
    day = start
    while day <= end:
        week = []
        for _ in range(7):
            week.append(MonthCell(day, day.month == month_start.month, tuple(by_day.get(day, ()))))
            day += timedelta(days=1)
        weeks.append(week)
    return weeks


def in_month(posts: list[Post], month_start: date) -> list[DayGroup]:
    """手機版月曆底下的清單：這個月排了時間的。"""
    return _by_day(
        [
            p
            for p in posts
            if p.at is not None
            and p.at.year == month_start.year
            and p.at.month == month_start.month
        ]
    )


def needs_due_dispatcher(posts: list[Post], now: datetime) -> bool:
    """有沒有未來排好的內容，要靠桌機到點發布才發得出去。"""
    return any(
        post.at is not None
        and post.at > now
        and any(p.label in _DUE_DISPATCH and not p.published for p in post.platforms)
        for post in posts
    )


def summary(posts: list[Post]) -> str:
    """「還沒排」在全部集數裡的一行：完整節目、MP3、長精華 ×3…"""
    parts: list[str] = []
    n_long = sum(1 for p in posts if p.key.startswith(("long:", "long-plan:")))
    n_short = sum(1 for p in posts if p.key.startswith(("short:", "short-plan:")))
    for post in posts:
        k = post.key
        if k.startswith(("long:", "long-plan:")):
            label = f"長精華 ×{n_long}"
        elif k.startswith(("short:", "short-plan:")):
            label = f"短片 ×{n_short}"
        else:
            label = {
                "full-youtube": "完整節目",
                "podcast-audio": "MP3",
                "carousel": "IG 圖卡",
                "fb-post": "FB 貼文",
            }.get(k, post.short_title)
        if label not in parts:
            parts.append(label)
    return "、".join(parts)
