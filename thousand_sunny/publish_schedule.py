"""發布排程：一集（或全部集數）會發出去的每一則，各在什麼時間、發到哪個平台。

修修 2026-12-21：「我可以一眼看出這集內容總共會有多少個 repurpose 的 social post
發出去，以及它們會分別在什麼時間發到什麼平台上面嗎？」以及「在 Publish 頁面可以選擇
某一個單集的 schedule，以及所有集數的 schedule，並且都可以挑選以條列式或者是月曆來呈現」。

**投影**（ADR-068：read 時即時算，不存快照）。每一格都對到一個既有來源，不另存一份：

==================  ====================================================================
有哪些內容、平台     ``episode_deliverables.collect()``——專案頁「產出」區同一份
時間                 ``shared.publish_calendar.build_publish_calendar()``：Release 的
                     Campaign Anchor（ADR-055 D4：一樣內容一個時間，各平台共用）、
                     IG 圖卡發布工作的 anchor 或實際發布時間；Spotify 與 FB 貼文沒有
                     API，用你在 Bridge 按「已發布」時記下的時間。這些都還沒有時，用
                     ``shared.publish_plan`` 的預定時間（還沒做出來的內容也能先排）
還沒選段的精華       照「三長三短」（podcast-pipeline S8F 的派工數）各先列 3 支
哪些集數             ``episode_list()``：沒封存的專案連到的集數（修修 2026-12-21：
                     「封存專案」就是這集做完了）。資料夾已經不在的只列資料庫裡的成品
==================  ====================================================================

排時間寫在哪裡：有 Release 而且還沒上傳的，寫 Release 的 Campaign Anchor；有 IG 圖卡
發布工作的，寫工作的 anchor；其他寫 ``shared.publish_plan``。已經上傳的只顯示。
"""

from __future__ import annotations

import calendar as _calendar
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

from shared import ig_stories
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
    "IG 限動": "IG",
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
#: 時間到了要靠桌機「到點發布」（due_publish.py）去發的平台：YouTube、FB Reels、FB 貼文是
#: 平台自己排程，Spotify 與 YT 社群是手動
_DUE_DISPATCH = frozenset({"IG Reels", "IG 輪播", "FB 相簿"})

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
class Edit:
    """這一列的時間寫到哪裡。"""

    #: "release"（成品的公開時間）| "carousel"、"fb-post"、"youtube"（已經排定，改了就真的
    #: 改）| "plan"（先記時間，還不會自己發）
    kind: str
    id: str  # cut_id／這一列的 key
    token: str = ""  # release 的 compare-and-set token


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
    detail: Optional[str] = None  # 有成品（Release）的：它的單支發布頁
    slot: Optional[str] = None  # 選了段的精華：選段前那一格（long-plan:<n>），沿用它的時間
    edit: Optional[Edit] = None  # 可以排時間的才有；已上傳、已發布的沒有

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


def project_episodes(vault: Optional[Path]) -> list[str]:
    """沒封存的專案連到的集數（``episode:``）。新的在前。"""
    if vault is None:
        return []
    from shared.project_index import list_projects

    try:
        entries = list_projects(vault)
    except Exception:  # vault 讀不到就是沒有，不讓整頁掛掉
        logger.exception("讀專案清單失敗")
        return []
    return sorted({e.episode for e in entries if e.episode and not e.archived}, reverse=True)


def linked_episodes(vault: Optional[Path], root: Optional[Path]) -> list[str]:
    """沒封存的專案連到的集數裡，資料夾真的存在的。新的在前。"""
    if root is None or not root.is_dir():
        return []
    return [ep for ep in project_episodes(vault) if ed.resolve_episode_dir(root, ep) is not None]


def _all_releases() -> list[dict[str, Any]]:
    from shared.release_store import list_releases

    try:
        return list_releases()
    except Exception:  # 資料庫讀不到就只列專案的集數，不讓整頁掛掉
        logger.exception("讀成品清單失敗")
        return []


def episode_list(
    vault: Optional[Path],
    root: Optional[Path],
    releases: Optional[list[dict[str, Any]]] = None,
) -> list[str]:
    """一份集數名單：沒封存的專案連到的集數。新的在前。

    修修 2026-12-21：上面那一排要有辦法消失——「封存專案」就是這集做完了。資料夾在、
    或資料庫裡有它的成品，才列得出東西；沒有專案的舊集數不列。
    """
    if releases is None:
        releases = _all_releases()
    with_release = {str(r["episode"]) for r in releases if r.get("episode")}
    has_root = root is not None and root.is_dir()
    return [
        ep
        for ep in project_episodes(vault)
        if ep in with_release or (has_root and ed.resolve_episode_dir(root, ep) is not None)
    ]


def _release_posts(
    ep: str,
    releases: list[dict[str, Any]],
    *,
    now: datetime,
    release_lookup: Callable[[str, str], Optional[dict]],
    anchor_lookup: Callable[[str, str], Optional[datetime]],
    numbered: bool = True,
) -> list[dict[str, Any]]:
    """資料夾已經不在的舊集數：只剩資料庫裡的成品，一支一則。

    ``numbered=False``：資料夾還在、但產出清單沒列到的成品（不在選段結果裡），
    只是補上，不編「第幾支／共幾支」。
    """
    full = [r for r in releases if r.get("cut_id") == FULL_CUT_ID]
    longs = [r for r in releases if r.get("format") == "long" and r.get("cut_id") != FULL_CUT_ID]
    shorts = [r for r in releases if r.get("format") == "short"]
    out: list[dict[str, Any]] = []
    for kind, group in (("full", full), ("long", longs), ("short", shorts)):
        for n, summary in enumerate(group, start=1):
            cut_id = str(summary["cut_id"])
            release = release_lookup(ep, cut_id)
            if release is None:
                continue
            youtube = ed._youtube_target(release)
            title = str((youtube or {}).get("title") or release.get("work_title") or cut_id)
            if kind == "short":
                state = ed.short_release_state(
                    release, now, lambda cut=cut_id: anchor_lookup(ep, cut)
                )
                targets, who, action = state.targets, state.who, state.action
            else:
                targets = (ed._youtube_text(youtube, now),)
                _, _, who, action = ed._youtube_stage(youtube, now)
            if kind == "full":
                kicker = short = "完整節目"
                key = "full-youtube"
            else:
                name = "長精華" if kind == "long" else "直式短片"
                short = "長精華" if kind == "long" else "短片"
                if numbered:
                    kicker = f"{name} · {n}/{len(group)}"
                    short = f"{short} {n}/{len(group)}"
                else:
                    kicker = f"{name} · {cut_id}"
                key = f"{kind}:{cut_id}"
            out.append(
                {
                    "episode": ep,
                    "episode_name": display_name(ep),
                    "platforms": tuple(Platform(t.label, t.text, t.tone) for t in targets),
                    "who": who,
                    "who_label": ed.WHO_LABEL[who],
                    "action": action,
                    "href": ed._publish_href(ep, cut_id),
                    "key": key,
                    "kicker": kicker,
                    "title": title,
                    "placeholder": False,
                    "short_title": short,
                }
            )
    return out


_APPROVE = ("核准上傳", "核准發布")


def missing_for_upload(release: dict[str, Any], vault: Optional[Path]) -> list[str]:
    """這支成品還缺什麼才能核准上傳（原本「一集之內有哪些成品」那一頁的「還缺：…」，
    修修 2026-09-16 要的：「為什麼這支還不能發」）。

    跟單支發布頁的按鈕同一組條件：成品檔要在、標題與描述要填；長片另外要封面
    （短片沒有封面是正常的）。
    """
    youtube = ed._youtube_target(release) or {}
    missing: list[str] = []
    file_path = release.get("file_path")
    if not file_path or not Path(str(file_path)).exists():
        missing.append("成品檔")
    if not youtube.get("title"):
        missing.append("標題")
    if not youtube.get("description"):
        missing.append("描述")
    if release.get("format") == "long":
        thumb = youtube.get("thumbnail_path")
        if not thumb or vault is None or not (vault / str(thumb)).exists():
            missing.append("封面")
    return missing


def _release_cut(key: str) -> Optional[str]:
    if key == "full-youtube":
        return FULL_CUT_ID
    if key.startswith(("long:", "short:")):
        return key.split(":", 1)[1]
    return None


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
        # 限動圖還沒做、或他說不發的，不是會發出去的一則
        if d.key == "stories" or (d.key.startswith("story:") and d.who == ed.IDLE):
            continue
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
                    "slot": f"{'long' if long else 'short'}-plan:{n}",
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
                    "title": "圖卡輪播" if started else "還沒開始做",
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


Moment = tuple[Optional[datetime], Optional[str], Optional[Edit]]


def social_times(episode_dir: Path, now: datetime) -> dict[str, Moment]:
    """FB 貼文、IG 圖卡、IG 限動已經排定、正在發或發出去的時間；還沒排的不在裡面（看預定時間）。

    跟它們自己的發布頁讀同一份紀錄，所以在哪一頁改，另一頁都一樣。
    """
    from thousand_sunny import fb_post_publish as fbp
    from thousand_sunny import ig_cards_publish as igp

    out: dict[str, Moment] = {}
    job = fbp.state(episode_dir) or {}
    at = fbp.scheduled_at(job)
    if at is not None and job.get("status") in {fbp.SCHEDULED, fbp.RUNNING, fbp.UNKNOWN}:
        movable = job["status"] == fbp.SCHEDULED and at > now
        edit = Edit("fb-post", "fb-post") if movable else None
        out["fb-post"] = (at.astimezone(TAIPEI), "scheduled", edit)
    for kind, (when, posted) in ig_stories.handed_over(episode_dir).items():
        out[ig_stories.piece(kind)] = (
            when.astimezone(TAIPEI),
            "published" if posted else "scheduled",
            None,
        )
    package = episode_dir / "ig-carousel"
    if not (package / "publish_jobs").is_dir():
        return out
    try:
        cards = igp.episode_view(package, now)
    except (OSError, ValueError):
        logger.exception("讀不到圖卡的發布紀錄：%s", episode_dir.name)
        return out
    if igp.went_out(cards):
        sent = [r.completed_at for r in cards.published.values()]
        out["carousel"] = (max(sent).astimezone(TAIPEI) if sent else None, "published", None)
    elif cards.state in {igp.SCHEDULED, igp.RUNNING, igp.UNSURE}:
        when = cards.at.astimezone(TAIPEI) if cards.at else None
        edit = Edit("carousel", "carousel") if cards.state == igp.SCHEDULED else None
        out["carousel"] = (when, "scheduled" if when else None, edit)
    return out


def _item_of(key: str, ep: str, releases: dict[tuple[str, str], Any]) -> Any:
    if key == "full-youtube":
        return releases.get((ep, FULL_CUT_ID))
    if key.startswith(("long:", "short:")):
        return releases.get((ep, key.split(":", 1)[1]))
    return None


def _planned(post: dict[str, Any], plans: dict[tuple[str, str], datetime]) -> Optional[datetime]:
    for piece in (post["key"], post.get("slot")):
        if piece and (post["episode"], piece) in plans:
            return plans[(post["episode"], piece)].astimezone(TAIPEI)
    return None


def _on_youtube(item: Any, at: Optional[datetime], basis: Optional[str]) -> Optional[Edit]:
    """傳到 YouTube、還沒公開的長片：時間還改得動。短片一次發三個平台，傳出去就不能一起改。"""
    if item.content_type != "long" or basis != "scheduled" or at is None:
        return None
    if at <= datetime.now(TAIPEI) or [t.status for t in item.targets] != ["uploaded"]:
        return None
    return Edit("youtube", item.schedule_id)


def _time_of(
    post: dict[str, Any],
    marks: dict[str, str],
    releases: dict[tuple[str, str], Any],
    social: dict[str, Moment],
    plans: Optional[dict[tuple[str, str], datetime]] = None,
) -> Moment:
    """這一列的時間、時間的性質（排程／實際發布），以及能不能排、排了寫到哪裡。"""
    key, ep = post["key"], post["episode"]
    plans = plans or {}
    if key in ("podcast-audio", "fb-post"):
        moment = ed._taipei(marks.get("spotify" if key == "podcast-audio" else "fb_post"))
        if moment:
            return moment, "published", None
    if key in social:
        return social[key]
    item = _item_of(key, ep, releases)
    if item is not None:
        at = item.calendar_at.astimezone(TAIPEI) if item.calendar_at else None
        basis = item.date_basis if at else None
        if not item.schedule_editable:  # 已經上傳或發布：時間交給平台了
            return at, basis, _on_youtube(item, at, basis)
        edit = Edit(item.schedule_kind, item.schedule_id, item.expected_anchor_token)
        if at is None and (planned := _planned(post, plans)) is not None:
            return planned, "scheduled", edit
        return at, basis, edit
    if post.get("who") == ed.DONE:
        return None, None, None
    planned = _planned(post, plans)
    return planned, ("scheduled" if planned else None), Edit("plan", key)


def _with_release(
    post: Post,
    releases: dict[tuple[str, str], Any],
    lookup: Callable[[str, str], Optional[dict]],
    vault: Optional[Path],
) -> Post:
    """有成品的那幾則：標題連到單支發布頁；還不能核准的，下一步寫出還缺什麼。"""
    cut_id = _release_cut(post.key)
    if cut_id is None and post.at and post.edit and (post.who, post.action) == (ed.YOU, "發布"):
        return replace(post, action="排定發布")  # 這裡只是先記時間；到發布頁排定才會自己發
    if cut_id is None or (post.episode, cut_id) not in releases:
        return post
    changes: dict[str, Any] = {"detail": ed._publish_href(post.episode, cut_id)}
    if post.who == ed.YOU and post.action in _APPROVE:
        release = lookup(post.episode, cut_id)
        missing = missing_for_upload(release, vault) if release else []
        if missing:
            changes["action"] = "還缺：" + "、".join(missing)
    return replace(post, **changes)


def build(
    root: Optional[Path],
    vault: Optional[Path],
    *,
    now: Optional[datetime] = None,
    episodes: Optional[list[str]] = None,
    calendar_items: Optional[tuple[Any, ...]] = None,
    release_lookup: Optional[Callable[[str, str], Optional[dict]]] = None,
    anchor_lookup: Optional[Callable[[str, str], Optional[datetime]]] = None,
    release_rows: Optional[list[dict[str, Any]]] = None,
    plans: Optional[dict[tuple[str, str], datetime]] = None,
) -> tuple[EpisodeSchedule, ...]:
    """每一集的發布排程。``episodes``／``calendar_items``／``*_lookup``／``release_rows``／
    ``plans`` 給測試用。"""
    # 讀不到集數資料夾（沒設 PODCAST_EPISODES_ROOT、G 槽沒接）時照樣列資料庫裡的成品——
    # 舊的發布審核清單只靠資料庫也看得到
    if root is not None and not root.is_dir():
        root = None
    now = (now or datetime.now(UTC)).astimezone(TAIPEI)
    if release_rows is None:
        release_rows = _all_releases()
    if episodes is None:
        episodes = episode_list(vault, root, release_rows)
    if calendar_items is None:
        from shared.publish_calendar import build_publish_calendar

        # 只要影片；圖卡與貼文看 social_times
        calendar_items = build_publish_calendar(None, now=now).items
    releases = {
        (item.episode, item.content_id): item
        for item in calendar_items
        if item.content_type != "carousel"
    }
    if plans is None:
        from shared.publish_plan import get_plans

        plans = get_plans()
    lookup = release_lookup or ed._default_release
    out: list[EpisodeSchedule] = []
    for ep in episodes:
        episode_dir = ed.resolve_episode_dir(root, ep) if root is not None else None
        if episode_dir is None:
            rows = [r for r in release_rows if r.get("episode") == ep]
            if not rows:
                continue
            raws = _release_posts(
                ep,
                rows,
                now=now,
                release_lookup=lookup,
                anchor_lookup=anchor_lookup or ed._default_anchor,
            )
            posts = []
            for raw in raws:
                at, basis, edit = _time_of(raw, {}, releases, {}, plans)
                posts.append(
                    _with_release(
                        Post(**raw, at=at, basis=basis, edit=edit), releases, lookup, vault
                    )
                )
            out.append(EpisodeSchedule(ep, display_name(ep), recorded_date(ep), tuple(posts)))
            continue
        try:
            result = ed.collect(
                episode_dir,
                vault=vault,
                now=now,
                release_lookup=release_lookup,
                anchor_lookup=anchor_lookup,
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
        raws = _posts_of(ep, episode_dir, result.items)
        # 資料庫裡有、產出清單卻沒列到的成品（不在選段結果裡）也要列——舊的發布審核清單
        # 列得到它們，合併成一頁之後不能少
        listed = {raw["key"] for raw in raws}
        extra = [
            r
            for r in release_rows
            if r.get("episode") == ep
            and (
                "full-youtube"
                if r.get("cut_id") == FULL_CUT_ID
                else f"{r.get('format')}:{r.get('cut_id')}"
            )
            not in listed
        ]
        if extra:
            raws += _release_posts(
                ep,
                extra,
                now=now,
                release_lookup=lookup,
                anchor_lookup=anchor_lookup or ed._default_anchor,
                numbered=False,
            )
        posts = []
        social = social_times(episode_dir, now)
        for raw in raws:
            at, basis, edit = _time_of(raw, marks, releases, social, plans)
            posts.append(
                _with_release(Post(**raw, at=at, basis=basis, edit=edit), releases, lookup, vault)
            )
        out.append(
            EpisodeSchedule(ep, display_name(ep), recorded_date(ep), tuple(posts), result.error)
        )
    return tuple(out)


def planned_for_cut(
    episode: str,
    key: str,
    *,
    root: Optional[Path] = None,
    vault: Optional[Path] = None,
    plans: Optional[dict[tuple[str, str], datetime]] = None,
) -> Optional[datetime]:
    """單支發布頁的「公開時間」還空著時，帶入排程頁排的時間（台北時間）。

    ``key`` 是 ``full-youtube`` 或 ``long:<cut>``／``short:<cut>``。選段前排在「第 n 支」的
    時間，選了段之後給第 n 支——順序跟排程頁、專案頁同一份（``collect()``）。
    """
    if plans is None:
        from shared.publish_plan import get_plans

        plans = get_plans(episode)
    if (episode, key) in plans:
        return plans[(episode, key)].astimezone(TAIPEI)
    fmt = key.split(":", 1)[0]
    if fmt not in ("long", "short") or not any(
        ep == episode and piece.startswith(f"{fmt}-plan:") for ep, piece in plans
    ):
        return None
    root = root if root is not None else ed.episodes_root()
    episode_dir = ed.resolve_episode_dir(root, episode) if root is not None else None
    if episode_dir is None:
        return None
    try:
        items = ed.collect(episode_dir, vault=vault).items
    except Exception:  # 帶不出來就是留空，讓修修自己填
        logger.exception("整理 %s 的產出失敗", episode)
        return None
    cuts = [d.key for d in items if d.key.startswith(f"{fmt}:")]
    if key not in cuts:
        return None
    slot = (episode, f"{fmt}-plan:{cuts.index(key) + 1}")
    return plans[slot].astimezone(TAIPEI) if slot in plans else None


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
