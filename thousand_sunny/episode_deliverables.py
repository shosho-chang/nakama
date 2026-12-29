"""Project 頁的「產出」區：一集 podcast 會發出去的每一樣東西，走到哪、輪到誰、點下去去哪。

修修 2026-12-05：「Project 頁點進去之後，不只會顯示 Task，這裡會列出所有的 Deliverable
（也就是會發出去的內容），並且標註它們的狀況，點下去之後就會到相應的審核頁面。」

**唯讀投影**（ADR-068：read 時即時算，不存快照）。每一格進度都對到一個既有的檔或 DB 欄位：

======================  =====================================================================
完整節目 YouTube         Editorial Master（``editorial-master/*/EDITORIAL-MASTER.json``）→
                         packaging 核准（vault ``Attachments/packaging/<slug>/approval.json``）→
                         Release Target（state.db）的上傳狀態 → 公開／排程
Podcast 音檔             ``final/<集數>.mp3`` → ``final/description-full.txt`` → 手動標記
                         （Spotify 沒有上傳 API，修修 2026-12-05 決定維持手動上傳）
長精華／短片             ``highlights/candidates.json`` → 盲審（``highlight_shortlist.collect``）→
                         winners → 匯出（``export_paths.is_exported``，第二次「定稿」後才會有）→
                         packages.json／approval.json → Release Target
IG 圖卡                  ``transcript_prose.md`` → ``ig-carousel/editorial/*/copy_spec.v1.json`` →
                         ``ig-carousel/current.json`` → ``review_feedback.v1.json`` →
                         發布工作（``shared.publish_calendar``）
FB 宣傳貼文              ``transcript_prose.md`` → ``social_brief.md`` → ``repurpose/fb.md`` →
                         發布標記（審核頁 ``/bridge/social-post/<集數>`` 的「發到粉專」發完自動
                         標記並記下網址，進度在 ``fb_post_publish``；自己手貼的手動標記）
IG 限時動態              ``ig-stories/*.png`` → 連結（完整節目的影片編號、
                         ``ig-stories/stories.v1.json``）→ 時間（``publish_plans`` 的
                         ``story:*``）→ 排進 Meta 後台與發出去的紀錄（同一個 json）
======================  =====================================================================

讀不到的東西就照實說讀不到，不猜。集數資料夾在桌機的 G 槽（``PODCAST_EPISODES_ROOT``），
所以這一區只有本機 Bridge 算得出來。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import quote
from zoneinfo import ZoneInfo

from shared import ig_stories
from shared.export_paths import FULL_CUT_ID, export_audio_path, is_exported
from shared.log import get_logger
from thousand_sunny import publish_time
from thousand_sunny import social_post_review as spr

logger = get_logger("nakama.web.episode_deliverables")

TAIPEI = ZoneInfo("Asia/Taipei")

_DATE_PREFIX = re.compile(r"^\d{8}[\s_-]+")  # 集數資料夾「20261128 毛巾」
_BRACKET_PREFIX = re.compile(r"^【[^】]*】")  # 專案名「【Pod】毛巾」

# 誰要動手。顏色只上在標籤文字上（bridge-projects.css 的 .pjd-who--*）。
YOU, ME, WAIT, STUCK, DONE, IDLE = "you", "me", "wait", "stuck", "done", "idle"
WHO_LABEL = {
    YOU: "輪到你",
    ME: "我在做",
    WAIT: "等待中",
    STUCK: "卡住",
    DONE: "已發布",
    IDLE: "未開始",
}
# 篩選分頁：我在做與等待中都是「不是你、也還沒好」，合成一頁。
FILTERS = (
    ("all", "全部", ()),
    ("you", "輪到你", (YOU,)),
    ("doing", "進行中", (ME, WAIT)),
    ("stuck", "卡住", (STUCK,)),
    ("done", "已發布", (DONE,)),
)

MARKS_PATH = Path("publish") / "manual-marks.v1.json"
MARKS_SCHEMA = "nakama.manual_publish_marks.v1"
#: 記成「已發布」的產出，key 寫進 ``MARKS_PATH``。Spotify 沒有 API，只能手動標記。
MARK_KEYS = {"spotify": "Spotify", "fb_post": "FB 宣傳貼文"}

NOTE_SEP = "　"  # 一列有好幾句備註時用全形空白隔開
# VPS 沒有 G 槽：Project 頁與專案總覽都照這句說，不各寫一份
NO_ROOT_ERROR = "這台 Bridge 讀不到集數資料夾（PODCAST_EPISODES_ROOT），產出狀態只在本機算得出來。"

_PRIVACY = {"private": "私人", "unlisted": "不公開", "public": "公開"}
_SHORT_PLATFORMS = (
    ("youtube", "YouTube Shorts"),
    ("instagram_reels", "IG Reels"),
    ("facebook_reels", "FB Reels"),
)
_CAROUSEL_PLATFORMS = (
    ("instagram", "IG 輪播"),
    ("facebook_page", "FB 相簿"),
    ("youtube_community", "YT 社群"),
)
_FB_REELS_MAX_SEC = 60  # 同 thousand_sunny/routers/publish_review.py 的 Facebook Page Reels 限制


@dataclass(frozen=True)
class Target:
    """一個平台的狀態，例如「YouTube · 已上傳・私人」。tone 決定文字顏色。"""

    label: str
    text: str
    tone: str = IDLE


@dataclass(frozen=True)
class Deliverable:
    key: str
    group: str  # 完整節目 | 精華 | 社群 | 限時動態
    shape: str  # r169 | r916 | r11 —— 縮圖框的比例就是格式
    icon: str  # play | mic | cards | text
    fmt: str
    title: str
    stages: tuple[str, ...]
    at: int  # 目前在第幾段；== len(stages) 表示全部做完
    who: str
    action: str = ""
    href: Optional[str] = None
    meta: str = ""
    note: str = ""
    targets: tuple[Target, ...] = ()
    thumb_url: Optional[str] = None
    mark: Optional[str] = None  # MARK_KEYS 的 key：列上給一顆手動標記按鈕
    marked: bool = False
    export: bool = False  # 列上給「用 Resolve 輸出完整版」按鈕（按了先確認）
    check: Optional[str] = None  # cut_id：列上給「現在確認」——去 YouTube 問公開了沒
    start: Optional[str] = None  # IG 圖卡：列上給「開始做圖卡／再試一次」這顆按鈕的字
    make: Optional[str] = None  # IG 限動：列上給「做限動圖／再試一次」這顆按鈕的字
    sticker: str = ""  # IG 限動：連結貼紙的字，疊在縮圖上
    sticker_at: tuple[float, float] = (0, 0)  # 貼紙左緣中點，畫面寬高的百分比

    @property
    def who_label(self) -> str:
        return WHO_LABEL[self.who]

    @property
    def stage_rows(self) -> list[dict[str, str]]:
        rows = []
        for i, name in enumerate(self.stages):
            state = "done" if i < self.at else ("cur" if i == self.at else "todo")
            rows.append({"name": name, "state": state})
        return rows


@dataclass(frozen=True)
class DeliverableGroup:
    name: str
    items: tuple[Deliverable, ...]


@dataclass(frozen=True)
class EpisodeDeliverables:
    episode: str
    groups: tuple[DeliverableGroup, ...] = ()
    error: str = ""  # 讀不到集數時的原因（照實顯示，不吞）
    warnings: tuple[str, ...] = field(default_factory=tuple)
    running: str = ""  # 「機器正在做」那一行；沒有在跑就是空字串

    @property
    def items(self) -> list[Deliverable]:
        return [d for g in self.groups for d in g.items]

    @property
    def filters(self) -> list[dict[str, Any]]:
        items = self.items
        out = []
        for key, label, whos in FILTERS:
            n = len(items) if not whos else sum(d.who in whos for d in items)
            out.append({"key": key, "label": label, "count": n, "whos": " ".join(whos)})
        return out


# ── 小工具 ──────────────────────────────────────────────────────────────────


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _ep(episode: str) -> str:
    return quote(episode, safe="")


def _taipei(value: object) -> Optional[datetime]:
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value.strip():
        try:
            moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if moment.tzinfo is None:
        return None  # 沒時區的時間不知道是哪裡的幾點，不顯示比顯示錯好
    return moment.astimezone(TAIPEI)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%m/%d %H:%M")


def _at(done: list[bool]) -> int:
    """目前在第幾段。後面的證據蓋過前面的缺口：已經上傳的影片，就算 packaging 核准
    沒留紀錄（舊集數），也不會被說成還卡在「標題封面」。"""
    return max((i + 1 for i, ok in enumerate(done) if ok), default=0)


def episodes_root() -> Optional[Path]:
    value = os.environ.get("PODCAST_EPISODES_ROOT", "").strip()
    return Path(value) if value else None


def list_episode_folders(root: Optional[Path], limit: int = 60) -> list[str]:
    """給 Project 頁連結集數用：日期開頭的資料夾（``YYYYMMDD 名字``，同
    ``shared.vault_interviews`` 的規則）新的在前；其他資料夾（直播錄影、工具輸出、
    素材庫）不是集數，排到最後，不拿掉——萬一真有一集沒照命名也還選得到。"""
    if root is None or not root.is_dir():
        return []
    names = [p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))]
    dated = sorted((n for n in names if _DATE_PREFIX.match(n)), reverse=True)
    other = sorted(n for n in names if not _DATE_PREFIX.match(n))
    return (dated + other)[:limit]


def suggest_episode(project_name: str, folders: list[str]) -> str:
    """專案名去掉開頭的【Pod】這類標記後，剛好只有一個日期資料夾的名字部分跟它一樣
    → 回傳那個資料夾（Project 頁預選用）。對不到或不只一個就回空字串，不猜。"""
    bare = _BRACKET_PREFIX.sub("", project_name or "").strip()
    if not bare:
        return ""
    hits = [f for f in folders if _DATE_PREFIX.match(f) and _DATE_PREFIX.sub("", f).strip() == bare]
    return hits[0] if len(hits) == 1 else ""


def resolve_episode_dir(root: Optional[Path], episode: str) -> Optional[Path]:
    """``root/episode``，只接受單一層資料夾名（同 highlight_review 的規則）。"""
    if root is None or not episode or episode in {".", ".."}:
        return None
    if any(ch in episode for ch in ("/", "\\", ":", "\x00")) or len(episode) > 120:
        return None
    candidate = root / episode
    try:
        candidate.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return candidate if candidate.is_dir() else None


# ── 手動標記（Spotify、FB 貼文：沒有 API，修修發完按一下） ───────────────────


def _marks_section(episode_dir: Path, section: str) -> dict[str, str]:
    doc = _load_json(episode_dir / MARKS_PATH)
    if not isinstance(doc, dict) or doc.get("schema") != MARKS_SCHEMA:
        return {}
    values = doc.get(section)
    if not isinstance(values, dict):
        return {}
    return {str(k): str(v) for k, v in values.items() if k in MARK_KEYS and v}


def read_marks(episode_dir: Path) -> dict[str, str]:
    return _marks_section(episode_dir, "marks")


def read_mark_links(episode_dir: Path) -> dict[str, str]:
    """標記時一起記下的網址（FB 貼文的貼文連結）。只留還標記著的那幾個。"""
    marks = read_marks(episode_dir)
    return {k: v for k, v in _marks_section(episode_dir, "links").items() if k in marks}


def clean_link(url: str) -> str:
    """只收 http(s) 網址；空白回空字串，其他丟 ValueError（不把亂填的東西存成連結）。"""
    url = (url or "").strip()
    if not url:
        return ""
    if len(url) > 500 or not re.match(r"^https?://\S+$", url):
        raise ValueError("not an http(s) url")
    return url


def write_mark(
    episode_dir: Path,
    key: str,
    done: bool,
    *,
    now: Optional[datetime] = None,
    url: Optional[str] = None,
) -> None:
    """``url`` 只在標記時有意義：給了就記下，沒給就保留原本的；取消標記時一併拿掉。

    FB 貼文標記已發布時，順手把現在的草稿存成定稿：發出去的就是定稿（修修 2026-12-20），
    Carousel 讀的是定稿那一版。審核頁與專案頁的標記都走這裡，所以只寫一次。
    """
    if key not in MARK_KEYS:
        raise ValueError(f"unknown mark: {key!r}")
    link = clean_link(url or "")
    if key == "fb_post" and done:
        try:
            spr.finalize(episode_dir)
        except spr.SaveError:
            pass  # 沒有草稿就沒有東西可定稿；標記照記
    marks = read_marks(episode_dir)
    links = _marks_section(episode_dir, "links")
    if done:
        moment = (now or datetime.now(UTC)).astimezone(UTC).replace(microsecond=0)
        marks[key] = moment.isoformat().replace("+00:00", "Z")
        if link:
            links[key] = link
    else:
        marks.pop(key, None)
        links.pop(key, None)
    links = {k: v for k, v in links.items() if k in marks}
    path = episode_dir / MARKS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {"schema": MARKS_SCHEMA, "marks": marks}
    if links:
        payload["links"] = links
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _mark_text(marks: dict[str, str], key: str) -> str:
    moment = _taipei(marks.get(key))
    return f"已上傳（{moment.strftime('%m/%d')} 你標記）" if moment else "已上傳（你標記）"


# ── packaging（vault 那份才是 gate 在讀的） ──────────────────────────────────


@dataclass(frozen=True)
class _Packaging:
    slug: Optional[str]
    cuts: dict[str, dict]
    approved: set[str]


def _packaging(vault: Optional[Path], episode_dir: Path) -> _Packaging:
    episode = episode_dir.name
    root = vault / "Attachments" / "packaging" if vault else None
    if root is not None and root.is_dir():
        for slug_dir in sorted(p for p in root.iterdir() if p.is_dir()):
            doc = _load_json(slug_dir / "packages.json")
            if not isinstance(doc, dict) or doc.get("episode") != episode:
                continue
            approvals = _load_json(slug_dir / "approval.json") or {}
            approved = {
                str(a.get("cut_id"))
                for a in (approvals.get("approvals") or [] if isinstance(approvals, dict) else [])
                if isinstance(a, dict) and a.get("approved") is True
            }
            return _Packaging(slug_dir.name, _cuts_of(doc), approved)
    # 還沒進 gate：只看集數資料夾裡那份（gate 沒有就沒有核准）
    local = _load_json(episode_dir / "packaging" / "packages.json")
    return _Packaging(None, _cuts_of(local), set())


def _cuts_of(doc: Any) -> dict[str, dict]:
    if not isinstance(doc, dict):
        return {}
    return {
        str(c.get("cut_id")): c
        for c in doc.get("cuts") or []
        if isinstance(c, dict) and c.get("cut_id")
    }


def _packaging_href(pkg: _Packaging, cut_id: str) -> Optional[str]:
    if not pkg.slug:
        return None
    return f"/bridge/packaging/{quote(pkg.slug, safe='')}?cut={quote(cut_id, safe='')}"


# ── Release Target → 上傳／公開 ──────────────────────────────────────────────


def _youtube_target(release: Optional[dict]) -> Optional[dict]:
    if not release:
        return None
    return next((t for t in release.get("targets") or [] if t.get("platform") == "youtube"), None)


def _schedule_of(target: dict, now: datetime) -> Optional[datetime]:
    """未來的公開時間（YouTube 端回報的優先，其次是我們送出的）。"""
    for key in ("platform_publish_at", "publish_at"):
        moment = _taipei(target.get(key))
        if moment is not None and moment > now:
            return moment
    return None


def _youtube_text(target: Optional[dict], now: datetime) -> Target:
    if target is None:
        return Target("YouTube", "—")
    status = str(target.get("status") or "draft")
    privacy = target.get("platform_privacy_status")
    if status == "published" or privacy == "public":
        return Target("YouTube", "已發布", DONE)
    if status in {"failed", "needs_restart"}:
        return Target("YouTube", "上傳失敗", STUCK)
    if status == "uploading":
        return Target("YouTube", "上傳中", ME)
    if status == "approved":
        return Target("YouTube", "等上傳", ME)
    if status == "uploaded":
        bits = ["已上傳"]
        if privacy in _PRIVACY:
            bits.append(_PRIVACY[privacy])
        if target.get("video_processing_status") == "processing":
            bits.append("處理中")
        scheduled = _schedule_of(target, now)
        if scheduled is not None:
            bits.append(f"{_stamp(scheduled)} 公開")
        return Target("YouTube", "・".join(bits), "plain")
    if status == "ineligible":
        return Target("YouTube", "不發", IDLE)
    return Target("YouTube", "還沒上傳", IDLE)


def _youtube_stage(target: Optional[dict], now: datetime) -> tuple[bool, bool, str, str]:
    """(上傳完成, 公開完成, who, action) —— 給完整節目與長精華共用。"""
    if target is None:
        return False, False, ME, "匯出上傳檔"
    status = str(target.get("status") or "draft")
    if status == "published" or target.get("platform_privacy_status") == "public":
        return True, True, DONE, ""
    if status in {"failed", "needs_restart"}:
        return False, False, STUCK, "上傳失敗"
    if status in {"uploading", "approved"}:
        return False, False, ME, "上傳中"
    if status == "uploaded":
        scheduled = _schedule_of(target, now)
        if scheduled is not None:
            return True, False, WAIT, f"{_stamp(scheduled)} 公開"
        # 上傳時沒排公開時間＝先私人；在發布頁排時間或現在公開（2026-12-24 起不用去 Studio）
        return True, False, YOU, "設公開時間"
    if status == "ineligible":
        return False, False, IDLE, "不發"
    return False, False, YOU, "核准上傳"


def _youtube_extras(target: Optional[dict], cut_id: str, public: bool, now: datetime) -> dict:
    """已上傳、還沒公開：給「現在確認」。

    公開了沒是 Bridge 自己問 YouTube（每 30 分鐘一次，見 `youtube_status`），不是修修標記；
    剛在 Studio 設完不想等，就按「現在確認」。"""
    if not target or not target.get("video_id") or public or target.get("status") != "uploaded":
        return {}
    return {"check": cut_id}


def _publish_href(episode: str, cut_id: str) -> str:
    return f"/bridge/publish/{_ep(episode)}/{quote(cut_id, safe='')}"


def _thumb_href(episode: str, cut_id: str, target: Optional[dict]) -> Optional[str]:
    if target and target.get("thumbnail_path"):
        return f"/bridge/publish/thumb/{_ep(episode)}/{quote(cut_id, safe='')}"
    return None


# ── 各產出 ───────────────────────────────────────────────────────────────────


def _master_sealed(episode_dir: Path) -> bool:
    return any((episode_dir / "editorial-master").glob("*/EDITORIAL-MASTER.json"))


def _full_youtube(ctx: "_Ctx") -> Deliverable:
    ep = ctx.episode
    release = ctx.release(ep, FULL_CUT_ID)
    target = _youtube_target(release)
    sealed = _master_sealed(ctx.dir)
    approved = FULL_CUT_ID in ctx.pkg.approved
    uploaded, public, up_who, up_action = _youtube_stage(target, ctx.now)

    title_file = ctx.dir / "final" / "title-full.txt"
    title = ""
    if target and target.get("title"):
        title = str(target["title"])
    elif title_file.is_file():
        title = title_file.read_text(encoding="utf-8").strip()
    meta = []
    if release and release.get("duration_sec"):
        meta.append(f"{float(release['duration_sec']) / 60:.1f} 分")
    if target and target.get("caption_status") == "serving":
        meta.append("字幕 CC 已上")
    if target and target.get("thumbnail_status") == "set":
        meta.append("封面已設")

    # 剪正片、片頭片尾、定稿是修修在 Resolve 與對話裡做的事，讀檔案就知道到哪：
    # 「剪好了」之後我才開始做 intro-outro/，片頭片尾字幕上軌會留下 cues，定稿＝seal。
    io_dir = ctx.dir / "intro-outro"
    cut_done = sealed or (io_dir.is_dir() and any(io_dir.iterdir()))
    io_done = sealed or (io_dir / "intro-outro.cues.json").is_file()
    # 定稿之後 session 會自己跑 publish_prep --cut full（沒有 receipt，成品檔一邊輸出一邊
    # 長出來）。成品檔已經在、或 receipt 寫著 rendering，就是正在輸出；兩樣都沒有才給按鈕，
    # 免得跟 session 同時開兩個 Resolve 輸出。
    rendering = release is None and (
        _rendering(ctx.dir, FULL_CUT_ID) or is_exported(ctx.dir, FULL_CUT_ID)
    )
    # 階段名兩個字：工作台那一條進度軌一格只有三十幾 px，四個字會被切成「標⋯」
    stages = ("剪輯", "片頭", "定稿", "輸出", "封面", "上傳", "公開")
    at = _at([cut_done, io_done, sealed, release is not None, approved, uploaded, public])
    href = _publish_href(ep, FULL_CUT_ID) if release else _packaging_href(ctx.pkg, FULL_CUT_ID)
    export = False
    if at == 0:
        who, action, href = YOU, "剪正片", None
    elif at == 1:
        who, action, href = ME, "剪片頭片尾", None
    elif at == 2:
        who, action, href = YOU, "看完整版、定稿", None
    elif at == 3 and rendering:
        who, action, href = ME, "Resolve 輸出中", None
    elif at == 3:
        who, action, href, export = YOU, "輸出完整版", None, True
    elif at == 4:
        cut = ctx.pkg.cuts.get(FULL_CUT_ID) or {}
        ready = len(cut.get("titles") or []) >= 5 and len(cut.get("packages") or []) >= 3
        who, action = (YOU, "挑標題封面") if ready else (ME, "做標題封面")
        href = _packaging_href(ctx.pkg, FULL_CUT_ID) or href
    else:
        who, action = up_who, up_action
    return Deliverable(
        key="full-youtube",
        group="完整節目",
        shape="r169",
        icon="play",
        fmt="YouTube · 橫式",
        title=title or "完整節目",
        stages=stages,
        at=at,
        who=who,
        action=action,
        href=href,
        meta=" · ".join(meta),
        targets=(_youtube_text(target, ctx.now),),
        thumb_url=_thumb_href(ep, FULL_CUT_ID, target),
        export=export,
        **(_youtube_extras(target, FULL_CUT_ID, public, ctx.now) if at >= 5 else {}),
    )


def _podcast_audio(ctx: "_Ctx") -> Deliverable:
    audio = export_audio_path(ctx.dir).is_file()
    description = (ctx.dir / "final" / "description-full.txt").is_file()
    marked = "spotify" in ctx.marks
    stages = ("音檔", "節目敘述", "上傳")
    at = _at([audio, description, marked])
    if at == 3:
        who, action = DONE, ""
    elif at == 2:
        who, action = YOU, "上傳 Spotify"
    elif at == 0 and not _master_sealed(ctx.dir):
        who, action = WAIT, "等完整版定稿"
    else:
        who, action = ME, ("抽音檔" if at == 0 else "寫節目敘述")
    meta = [
        "音檔已匯出" if audio else "還沒有音檔",
        "節目敘述已寫好" if description else "還沒有節目敘述",
    ]
    spotify = (
        Target("Spotify", _mark_text(ctx.marks, "spotify"), DONE)
        if marked
        else Target("Spotify", "沒有上傳紀錄")
    )
    return Deliverable(
        key="podcast-audio",
        group="完整節目",
        shape="r11",
        icon="mic",
        fmt="Podcast · 音檔",
        title="MP3＋節目敘述",
        stages=stages,
        at=at,
        who=who,
        action=action,
        meta=" · ".join(meta),
        targets=(spotify,),
        mark="spotify" if at >= 2 else None,
        marked=marked,
    )


def _candidate_counts(hl: Path) -> dict[str, int]:
    doc = _load_json(hl / "candidates.json") or {}
    counts: dict[str, int] = {}
    for row in doc.get("candidates") or [] if isinstance(doc, dict) else []:
        if isinstance(row, dict):
            fmt = str(row.get("format"))
            counts[fmt] = counts.get(fmt, 0) + 1
    return counts


def _winners(hl: Path, fmt: str) -> list[dict]:
    from shared.highlight_shortlist import winners_path

    doc = _load_json(winners_path(hl, fmt)) or {}
    rows = doc.get("winners") if isinstance(doc, dict) else None
    return [w for w in rows or [] if isinstance(w, dict) and w.get("id")]


def _panel_ready(hl: Path, fmt: str) -> bool:
    from shared.highlight_shortlist import HighlightDataError, collect

    try:
        return bool(collect(hl, fmt))
    except HighlightDataError:
        return False
    except Exception:  # noqa: BLE001 — 壞檔不該讓整頁 500；記下來、當成還沒好
        logger.exception("highlight shortlist unreadable: %s %s", hl, fmt)
        return False


_FMT = {
    "long": ("長精華", "r169", "YouTube · 橫式"),
    "short": ("短片", "r916", "直式短片"),
}


def _highlight_pick(ctx: "_Ctx", fmt: str, counts: dict[str, int]) -> Deliverable:
    """還沒挑段：一種格式一列。"""
    name, shape, fmt_label = _FMT[fmt]
    n = counts.get(fmt, 0)
    hl = ctx.dir / "highlights"
    stages = (
        ("選段", "剪輯", "看片", "輸出", "封面", "上傳", "公開")
        if fmt == "long"
        else ("選段", "剪輯", "看片", "輸出", "標題", "發布")
    )
    href = None
    meta = ""
    if n and _panel_ready(hl, fmt):
        who, action = YOU, "挑選段"
        meta = f"{n} 個候選已排名"
        href = f"/bridge/highlights/{_ep(ctx.episode)}?format={fmt}"
    elif n:
        who, action = ME, "盲審中"
        meta = f"{n} 個候選"
    elif not _master_sealed(ctx.dir):
        who, action = WAIT, "等完整版定稿"
    else:
        who, action = IDLE, ""
    if fmt == "long":
        targets: tuple[Target, ...] = (Target("YouTube", "—"),)
    else:
        targets = tuple(Target(label, "—") for _, label in _SHORT_PLATFORMS)
    return Deliverable(
        key=f"{fmt}-pick",
        group="精華",
        shape=shape,
        icon="play",
        fmt=fmt_label,
        title=name,
        stages=stages,
        at=0,
        who=who,
        action=action,
        href=href,
        meta=meta,
        targets=targets,
    )


def _long_cut(ctx: "_Ctx", winner: dict, rank: int) -> Deliverable:
    ep = ctx.episode
    cut_id = str(winner["id"])
    release = ctx.release(ep, cut_id)
    target = _youtube_target(release)
    exported = is_exported(ctx.dir, cut_id) or release is not None
    approved = cut_id in ctx.pkg.approved
    uploaded, public, up_who, up_action = _youtube_stage(target, ctx.now)
    watch = ctx.finished().get("long", {}).get(cut_id)  # None＝還沒有成片可看
    stages = ("選段", "剪輯", "看片", "輸出", "封面", "上傳", "公開")
    at = _at(
        [True, exported or watch is not None, exported or watch == "approved", exported]
        + [approved, uploaded, public]
    )
    href = _publish_href(ep, cut_id) if release else None
    watch_href = f"/bridge/highlights/{_ep(ep)}/finished"
    if at == 1:
        who, action = ME, "剪成片"
    elif at == 2 and watch == "needs_changes":
        who, action, href = ME, "照你的意見改", watch_href
    elif at == 2:
        who, action, href = YOU, "看成片", watch_href
    elif at == 3 and _rendering(ctx.dir, cut_id):
        who, action, href = ME, "Resolve 輸出中", watch_href
    elif at == 3:
        who, action, href = YOU, "輸出成品", watch_href
    elif at == 4:
        cut = ctx.pkg.cuts.get(cut_id) or {}
        ready = len(cut.get("titles") or []) >= 5 and len(cut.get("packages") or []) >= 3
        who, action = (YOU, "挑標題封面") if ready else (ME, "做標題封面")
        href = _packaging_href(ctx.pkg, cut_id) or href
    else:
        who, action = up_who, up_action
    return Deliverable(
        key=f"long:{cut_id}",
        group="精華",
        shape="r169",
        icon="play",
        fmt=f"長精華 #{rank} · YouTube 橫式",
        title=str(winner.get("title") or cut_id),
        stages=stages,
        at=at,
        who=who,
        action=action,
        href=href,
        meta=cut_id,
        targets=(_youtube_text(target, ctx.now),),
        thumb_url=_thumb_href(ep, cut_id, target),
        **(_youtube_extras(target, cut_id, public, ctx.now) if at >= 5 else {}),
    )


def _short_target_text(status: str, platform: str, duration: float) -> Target:
    label = dict(_SHORT_PLATFORMS)[platform]
    if platform == "facebook_reels" and duration > _FB_REELS_MAX_SEC:
        return Target(label, f"超過 {_FB_REELS_MAX_SEC} 秒・不發")
    return {
        "published": Target(label, "已發布", DONE),
        "failed": Target(label, "失敗", STUCK),
        "needs_restart": Target(label, "要重來", STUCK),
        "uploading": Target(label, "上傳中", ME),
        "uploaded": Target(label, "已上傳", "plain"),
        "approved": Target(label, "已核准", "plain"),
        "ineligible": Target(label, "不發"),
    }.get(status, Target(label, "—"))


@dataclass(frozen=True)
class ShortRelease:
    """一支短片 Release 在三個平台的狀態，與下一步。"""

    targets: tuple[Target, ...]
    published: bool
    who: str
    action: str


def short_release_state(
    release: dict, now: datetime, anchor: Callable[[], Optional[datetime]]
) -> ShortRelease:
    """``anchor`` 只在還沒發完時才讀（排了時間就是在等那個時間）。"""
    duration = float(release.get("duration_sec") or 0)
    by_platform = {t.get("platform"): t for t in release.get("targets") or []}
    statuses = {
        p: str((by_platform.get(p) or {}).get("status") or "draft") for p, _ in _SHORT_PLATFORMS
    }
    eligible = {
        p: s
        for p, s in statuses.items()
        if s != "ineligible" and not (p == "facebook_reels" and duration > _FB_REELS_MAX_SEC)
    }
    published = bool(eligible) and all(s == "published" for s in eligible.values())
    targets = tuple(_short_target_text(statuses[p], p, duration) for p, _ in _SHORT_PLATFORMS)
    values = set(eligible.values())
    if published:
        who, action = DONE, ""
    elif values & {"failed", "needs_restart"}:
        who, action = STUCK, "發布失敗"
    elif "draft" in values:
        who, action = YOU, "核准發布"
    else:
        moment = anchor()
        waiting = statuses["instagram_reels"] == "approved"
        if moment is not None and moment > now:
            who, action = WAIT, f"{_stamp(moment)} 發布"
        elif waiting and moment is not None and publish_time.is_late(moment, now):
            who, action = STUCK, "IG 過了時間沒發"  # 電腦沒開；到發布頁按現在發布
        else:
            who, action = ME, "發布中"
    return ShortRelease(targets, published, who, action)


def _short_cut(ctx: "_Ctx", winner: dict, rank: int) -> Deliverable:
    ep = ctx.episode
    cut_id = str(winner["id"])
    release = ctx.release(ep, cut_id)
    exported = is_exported(ctx.dir, cut_id) or release is not None
    titled = bool((ctx.pkg.cuts.get(cut_id) or {}).get("titles"))
    duration = float(release.get("duration_sec") or 0) if release else 0.0
    state = (
        short_release_state(release, ctx.now, lambda: ctx.anchor(ep, cut_id)) if release else None
    )
    published = state is not None and state.published
    watch = ctx.finished().get("short", {}).get(cut_id)
    stages = ("選段", "剪輯", "看片", "輸出", "標題", "發布")
    at = _at(
        [True, exported or watch is not None, exported or watch == "approved", exported]
        + [titled, published]
    )
    href = _publish_href(ep, cut_id) if release else None
    watch_href = f"/bridge/highlights/{_ep(ep)}/finished?format=short"
    if at == 1:
        who, action = ME, "剪成片"
    elif at == 2 and watch == "needs_changes":
        who, action, href = ME, "照你的意見改", watch_href
    elif at == 2:
        who, action, href = YOU, "看成片", watch_href
    elif at == 3 and _rendering(ctx.dir, cut_id):
        who, action, href = ME, "Resolve 輸出中", watch_href
    elif at == 3:
        who, action, href = YOU, "輸出成品", watch_href
    elif at == 4:
        who, action = ME, "想標題"
    elif at == 5 and state is None:
        who, action = ME, "匯出上傳檔"
    elif at == 5:
        who, action = state.who, state.action
    else:
        who, action = DONE, ""
    meta = cut_id + (f" · {int(duration // 60)}:{int(duration % 60):02d}" if duration else "")
    return Deliverable(
        key=f"short:{cut_id}",
        group="精華",
        shape="r916",
        icon="play",
        fmt=f"短片 #{rank} · 直式",
        title=str(winner.get("title") or cut_id),
        stages=stages,
        at=at,
        who=who,
        action=action,
        href=href,
        meta=meta,
        targets=state.targets
        if state is not None
        else tuple(Target(label, "—") for _, label in _SHORT_PLATFORMS),
    )


def _highlights(ctx: "_Ctx") -> list[Deliverable]:
    hl = ctx.dir / "highlights"
    counts = _candidate_counts(hl)
    rows: list[Deliverable] = []
    for fmt in ("long", "short"):
        winners = _winners(hl, fmt)
        if not winners:
            rows.append(_highlight_pick(ctx, fmt, counts))
            continue
        make = _long_cut if fmt == "long" else _short_cut
        rows.extend(make(ctx, w, i) for i, w in enumerate(winners, start=1))
    return rows


def _carousel_review(package_root: Path) -> Optional[str]:
    """目前這一版的審核結果：approved | draft（送了修改）| None（還沒審）。"""
    current = _load_json(package_root / "current.json")
    feedback = _load_json(package_root / "review_feedback.v1.json")
    if not isinstance(current, dict) or not isinstance(feedback, dict):
        return None
    matching = [
        r
        for r in feedback.get("revisions") or []
        if isinstance(r, dict)
        and r.get("carousel_revision") == current.get("revision")
        and r.get("manifest_sha256") == current.get("manifest_sha256")
    ]
    return str(matching[-1].get("decision")) if matching else None


def _carousel_publishing(ctx: "_Ctx", root: Path) -> Any:
    from thousand_sunny import ig_cards_publish as igp

    try:
        return igp.episode_view(root, ctx.now)
    except (OSError, ValueError) as error:
        return igp.View(state=igp.FAILED, message=f"讀不到發布紀錄：{str(error)[:120]}")


def _carousel_step(cards: Any) -> tuple[str, str, str]:
    """核准之後、還沒發出去：（誰、動作、備註）。"""
    from thousand_sunny import ig_cards_publish as igp

    if cards.state == igp.SCHEDULED:
        return WAIT, f"{_stamp(cards.at.astimezone(TAIPEI))} 發布", ""
    if cards.state == igp.RUNNING:
        return ME, "發布中", cards.step
    if cards.state == igp.FAILED:
        return STUCK, "沒有發出去", cards.message
    if cards.state == igp.UNSURE:
        return STUCK, "到平台確認", cards.message
    if cards.message:
        return STUCK, "過了時間沒發", cards.message
    return YOU, "發布", ""


def _carousel_targets(cards: Any) -> tuple[Target, ...]:
    """圖卡要發到哪、各自怎樣。FB 粉專有自己的貼文，他勾了才列。"""
    from thousand_sunny import ig_cards_publish as igp

    chosen = {target.platform for target in cards.job.targets} if cards.job else set()
    waiting = {
        igp.SCHEDULED: Target("", "等發布", "plain"),
        igp.RUNNING: Target("", "發布中", ME),
        igp.FAILED: Target("", "失敗", STUCK),
        igp.UNSURE: Target("", "要確認", STUCK),
    }.get(cards.state, Target("", "—"))
    out = []
    for platform, label in _CAROUSEL_PLATFORMS:
        if platform in cards.published:
            out.append(Target(label, "已發布", DONE))
        elif platform == "youtube_community":
            out.append(Target(label, "手動"))
        elif platform in chosen:
            out.append(replace(waiting, label=label))
        elif platform == "instagram":
            out.append(Target(label, "—"))
    return tuple(out)


def _carousel(ctx: "_Ctx") -> Deliverable:
    from thousand_sunny import ig_cards_publish as igp

    ep = ctx.episode
    root = ctx.dir / "ig-carousel"
    prose = (ctx.dir / "transcript_prose.md").is_file()
    copy = any(root.glob("editorial/*/copy_spec.v1.json"))
    rendered = (root / "current.json").is_file()
    review = _carousel_review(root) if rendered else None
    # 要先核准才發得出去；沒核准就不用去讀發布紀錄
    cards = _carousel_publishing(ctx, root) if review == "approved" else igp.View()
    published = igp.went_out(cards)
    stages = ("逐字稿", "文案", "渲染", "審核", "發布")
    at = _at([prose, copy, rendered, review == "approved", published])
    review_href = f"/bridge/ig-cards/{_ep(ep)}"
    href: Optional[str] = review_href if rendered else None
    note = ""
    start: Optional[str] = None
    if at == 0:
        who, action = IDLE, ""
        note = "缺 transcript_prose.md"
    elif at in (1, 2) and not post_final(ctx.dir, ctx.marks):
        # 文案從他定稿的 FB 貼文做（skills/ig-cards）：貼文還沒定稿就先等
        who, action = WAIT, "等貼文定稿"
    elif at in (1, 2):
        # 貼文定稿，Bridge 就在背景開工（ig_cards_autostart，修修 2026-12-22）
        who, action, note, start = _carousel_job(ctx.dir)
    elif at == 3:
        who, action = (ME, "依修改重做") if review == "draft" else (YOU, "審圖卡")
    elif at == 4:
        who, action, note = _carousel_step(cards)
        href = f"{review_href}/publish"
    else:
        who, action = DONE, ""
        href = f"{review_href}/publish"
    return Deliverable(
        key="carousel",
        group="社群",
        shape="r11",
        icon="cards",
        fmt="圖卡輪播",
        title="IG 圖卡",
        stages=stages,
        at=at,
        who=who,
        action=action,
        href=href,
        note=note,
        targets=_carousel_targets(cards),
        start=start,
    )


def _carousel_job(episode_dir: Path) -> tuple[str, str, str, Optional[str]]:
    """貼文定稿之後、圖還沒出來：背景那一次做到哪 → (who, action, note, 按鈕字)。"""
    from thousand_sunny import ig_cards_autostart

    job = ig_cards_autostart.state(episode_dir)
    status = (job or {}).get("status")
    if status == "running":
        started = _taipei(job.get("started_at"))
        step = str(job.get("step") or "")
        when = f"{started:%H:%M} 開始" if started else ""
        return ME, "做圖卡", "・".join(x for x in (step, when) if x), None
    if status == "failed":
        return STUCK, "圖卡沒做成", str(job.get("error") or ""), "再試一次"
    return YOU, "開始做圖卡", "", "開始做圖卡"


def post_final(episode_dir: Path, marks: Optional[dict[str, str]] = None) -> bool:
    """FB 貼文定稿了沒：他在審核頁按了定稿、之後沒再改，或已經標記發布。

    IG Carousel 等的就是這個（修修 2026-12-20：「Carousel 就等我看過貼文再做」）。
    總覽的圖卡那一格與 ``scripts/episode_fanout_status.py`` 都問這裡。
    """
    episode_dir = Path(episode_dir)
    marks = read_marks(episode_dir) if marks is None else marks
    return "fb_post" in marks or spr.final_state(episode_dir) == spr.FINAL


def _fb_post_job(episode_dir: Path) -> tuple[str, str, str]:
    """定稿了、還沒發出去的貼文：（誰、動作、備註）。Bridge 正在發或沒發成時照實說。"""
    from thousand_sunny import fb_post_publish as fbp

    job = fbp.state(episode_dir) or {}
    status = job.get("status")
    at = fbp.scheduled_at(job)
    if status == fbp.RUNNING:
        return ME, "排定發布" if at else "發到粉專", str(job.get("step") or "")
    if status == fbp.SCHEDULED and at:
        late = at <= datetime.now(UTC)
        return WAIT, f"{_stamp(at.astimezone(TAIPEI))} 發布", "正在跟 FB 確認" if late else ""
    if status == fbp.FAILED:
        return STUCK, "沒有發出去", str(job.get("error") or "")
    if status == fbp.UNKNOWN:
        return STUCK, "到粉專確認", str(job.get("error") or "")
    return YOU, "發布", ""


def _fb_post_text(episode_dir: Path, marks: dict[str, str]) -> str:
    """已發布的那句話。Bridge 發的寫時間；他自己貼完按標記的，才寫「你標記」。"""
    from thousand_sunny import fb_post_publish as fbp

    job = fbp.state(episode_dir) or {}
    link = read_mark_links(episode_dir).get("fb_post", "")
    moment = _taipei(marks.get("fb_post"))
    if moment and link and job.get("status") == fbp.DONE and job.get("url") == link:
        return f"已發布（{moment:%m/%d %H:%M}）"
    return _mark_text(marks, "fb_post").replace("已上傳", "已發布")


def fb_post(episode_dir: Path, marks: Optional[dict[str, str]] = None) -> Deliverable:
    """FB 宣傳貼文這一列。審核頁（routers/social_post_review.py）也直接用它，
    所以只看集數資料夾裡的檔，不碰 DB、不掃 packaging。"""
    episode_dir = Path(episode_dir)
    marks = read_marks(episode_dir) if marks is None else marks
    prose = (episode_dir / "transcript_prose.md").is_file()
    brief = (episode_dir / "social_brief.md").is_file()
    draft = (episode_dir / "repurpose" / "fb.md").is_file()
    marked = "fb_post" in marks
    state = spr.final_state(episode_dir)
    stages = ("逐字稿", "企劃", "草稿", "定稿", "發布")
    at = _at([prose, brief, draft, marked or state == spr.FINAL, marked])
    note = ""
    if at == 0:
        who, action, note = IDLE, "", "缺 transcript_prose.md"
    elif at in (1, 2):
        who, action = IDLE, ""
    elif at == 3:
        who, action = YOU, "看草稿、定稿"
        if state == spr.CHANGED:
            note = "定稿後改過"
    elif at == 4:
        who, action, note = _fb_post_job(episode_dir)
    else:
        who, action = DONE, ""
    fb = (
        Target("FB 粉專", _fb_post_text(episode_dir, marks), DONE)
        if marked
        else Target("FB 粉專", "—")
    )
    return Deliverable(
        key="fb-post",
        group="社群",
        shape="r11",
        icon="text",
        fmt="FB 粉專 · 文字",
        title="FB 宣傳貼文",
        stages=stages,
        at=at,
        who=who,
        action=action,
        # 有方向或草稿可以看了才給連結；只有逐字稿時審核頁是空的，不讓人白點一次
        href=f"/bridge/social-post/{_ep(episode_dir.name)}" if brief or draft else None,
        note=note,
        targets=(fb,),
        mark="fb_post" if at >= 3 else None,
        marked=marked,
    )


def _fb_post(ctx: "_Ctx") -> Deliverable:
    return fb_post(ctx.dir, ctx.marks)


# ── IG 限時動態（修修 2026-12-29） ──────────────────────────────────────────

_STORY_STAGES = ("圖", "連結", "時間", "排程", "發布")
_STORY_AT = {
    ig_stories.NO_LINK: 1,
    ig_stories.NO_TIME: 2,
    ig_stories.READY: 3,
    ig_stories.MISSED: 3,
    ig_stories.CANCEL: 3,
    ig_stories.IN_META: 4,
    ig_stories.CHECK: 4,
    ig_stories.POSTED: 5,
}


def _story_step(story: ig_stories.Story) -> tuple[str, str]:
    """（誰、下一步）。"""
    if story.state == ig_stories.NO_LINK:
        return WAIT, "等完整節目上傳" if story.kind.platform == "youtube" else "等節目上架"
    if story.state == ig_stories.READY:  # 還沒有自動化：不寫「我在做」
        return WAIT, "等改 Meta 的時間" if story.moved else "等排進 Meta"
    if story.state == ig_stories.IN_META:
        return WAIT, f"{_stamp(story.meta_at.astimezone(TAIPEI))} 發布"
    return {
        ig_stories.NO_TIME: (YOU, "選時間"),
        ig_stories.MISSED: (STUCK, "過了時間沒排進去"),
        ig_stories.CANCEL: (WAIT, "等從 Meta 取消"),
        ig_stories.CHECK: (WAIT, "等確認有沒有發出去"),
        ig_stories.POSTED: (DONE, ""),
        ig_stories.SKIPPED: (IDLE, "不發"),
    }.get(story.state, (IDLE, ""))


def ig_story_rows(
    episode_dir: Path, times: dict[str, datetime], video_id: Optional[str], now: datetime
) -> list[Deliverable]:
    """圖還沒做（或正在做）：一列。做好之後：四張各一格，圖就是縮圖。"""
    from thousand_sunny import ig_stories_make

    base = f"/bridge/ig-stories/{_ep(episode_dir.name)}"
    stories = ig_stories.stories(episode_dir, times=times, video_id=video_id, now=now)
    step = ig_stories_make.running(episode_dir)
    if step or any(s.image is None for s in stories):
        error = "" if step else ig_stories_make.failure(episode_dir)
        try:
            ig_stories.source(episode_dir)
            make, note = "再試一次" if error else "做限動圖", error
        except ig_stories.NotReady as reason:
            make, note = None, str(reason)
        if step:
            make, note = None, ""
        return [
            Deliverable(
                key="stories",
                group="限時動態",
                shape="r916",
                icon="cards",
                fmt="IG 限時動態",
                title="節目・YouTube・Spotify・Apple Podcasts",
                stages=_STORY_STAGES,
                at=0,
                who=ME if step else STUCK if error and make else IDLE,
                action=f"做圖中 · {step}" if step else "",
                note=note,
                make=make,
                href=base if step else None,
            )
        ]
    out = []
    for story in stories:
        who, action = _story_step(story)
        out.append(
            Deliverable(
                key=ig_stories.piece(story.kind.key),
                group="限時動態",
                shape="r916",
                icon="cards",
                fmt="IG 限時動態",
                title=f"限動 · {story.kind.label}",
                stages=_STORY_STAGES,
                at=_STORY_AT.get(story.state, 0),
                who=who,
                action=action,
                href=f"{base}#{story.kind.key}",
                targets=(Target("IG 限動", action or "已發布", who),),
                thumb_url=f"{base}/{story.kind.key}.png?small=1",
                sticker=story.sticker,
                sticker_at=story.kind.at,
            )
        )
    return out


def story_times(episode: str) -> dict[str, datetime]:
    """這一集各張限動選的時間（UTC）：kind → 時間。"""
    from shared.publish_plan import get_plans

    plans = get_plans(episode)
    pieces = {ig_stories.piece(k.key): k.key for k in ig_stories.KINDS}
    return {pieces[p]: at for (_ep_name, p), at in plans.items() if p in pieces}


def _ig_stories(ctx: "_Ctx") -> list[Deliverable]:
    target = _youtube_target(ctx.release(ctx.episode, FULL_CUT_ID)) or {}
    return ig_story_rows(ctx.dir, ctx.story_times(ctx.episode), target.get("video_id"), ctx.now)


# ── 組起來 ───────────────────────────────────────────────────────────────────


@dataclass
class _Ctx:
    episode: str
    dir: Path
    now: datetime
    pkg: _Packaging
    marks: dict[str, str]
    release: Callable[[str, str], Optional[dict]]
    anchor: Callable[[str, str], Optional[datetime]]
    finished_lookup: Callable[[Path], dict[str, dict[str, str]]] = lambda _dir: {}
    story_times: Callable[[str], dict[str, datetime]] = lambda _episode: {}
    _finished: Optional[dict[str, dict[str, str]]] = None

    def finished(self) -> dict[str, dict[str, str]]:
        """看成片的狀態，只算一次：{"long"|"short": {winner cut id: 狀態}}。"""
        if self._finished is None:
            self._finished = self.finished_lookup(self.dir)
        return self._finished


def _rendering(episode_dir: Path, cut_id: str) -> bool:
    """這一支是不是正在用 Resolve 輸出（publish_prep 的 receipt 寫著 rendering、還沒逾時）。"""
    from shared.background_job import job_expired, load_job

    job = load_job(episode_dir / "highlights" / "exports" / f".publish_prep_{cut_id}.json")
    return bool(job and job.get("status") == "rendering" and not job_expired(job))


def _default_finished(episode_dir: Path) -> dict[str, dict[str, str]]:
    """看成片頁存的審核紀錄 → 每一支是可以／要改／還沒看。只讀，不算檔案雜湊。

    成片清單講 Release 的 cut id，工作台講 winners 的 id，用 packaging_cut_id 對回來。
    讀不到（還沒有成片、清單壞掉）就當作還沒有成片可看——工作台只是顯示，不擋任何事。
    """
    from agents.usopp.publish_timeline import packaging_cut_id
    from thousand_sunny.routers import highlight_review as hr

    out: dict[str, dict[str, str]] = {}
    for fmt in ("long", "short"):
        try:
            manifest = hr._load_review_manifest(episode_dir.name, fmt, fingerprint_files=False)
            statuses = hr._latest_cut_statuses(manifest)
            out[fmt] = {
                packaging_cut_id(episode_dir, cut["cut_id"]): str(
                    statuses.get(cut["cut_id"], "pending")
                )
                for cut in manifest["cuts"]
            }
        except Exception:  # noqa: BLE001 — 顯示用，讀不到就是還沒有成片
            out[fmt] = {}
    return out


def _running_line(result_items: list[Deliverable], episode_dir: Path) -> str:
    """「機器正在做」：Resolve 在輸出哪一支、Claude 在不在做 IG 圖卡，幾點開始。只讀 receipt。"""
    from shared.background_job import job_expired, load_job
    from thousand_sunny import ig_cards_autostart

    lines = []
    cards = ig_cards_autostart.state(episode_dir)
    if cards and cards.get("status") == "running":
        started = _taipei(cards.get("started_at"))
        when = f"，{started:%H:%M} 開始" if started else ""
        lines.append(f"Claude：做 IG 圖卡{when}")
    exports = episode_dir / "highlights" / "exports"
    if not exports.is_dir():
        return "；".join(lines)
    names = {FULL_CUT_ID: "完整節目"}
    for d in result_items:
        if ":" in d.key:
            _kind, cut_id = d.key.split(":", 1)
            names[cut_id] = d.fmt.split(" · ")[0]
    for receipt in sorted(exports.glob(".publish_prep_*.json")):
        job = load_job(receipt)
        if not job or job.get("status") != "rendering" or job_expired(job):
            continue
        cut_id = receipt.stem.removeprefix(".publish_prep_")
        started = _taipei(job.get("started_at"))
        when = f"，{started:%H:%M} 開始" if started else ""
        lines.append(f"Resolve：輸出{names.get(cut_id, cut_id)}{when}")
    return "；".join(lines)


def _default_release(episode: str, cut_id: str) -> Optional[dict]:
    from shared.release_store import get_release

    return get_release(episode, cut_id)


def _default_anchor(episode: str, cut_id: str) -> Optional[datetime]:
    from shared.release_store import get_release_campaign_anchor

    anchor = get_release_campaign_anchor(episode, cut_id)
    if anchor.state != "shared" or anchor.anchor_at is None:
        return None
    return anchor.anchor_at.astimezone(TAIPEI)


def collect(
    episode_dir: Path,
    *,
    vault: Optional[Path] = None,
    now: Optional[datetime] = None,
    release_lookup: Optional[Callable[[str, str], Optional[dict]]] = None,
    anchor_lookup: Optional[Callable[[str, str], Optional[datetime]]] = None,
    finished_lookup: Optional[Callable[[Path], dict[str, dict[str, str]]]] = None,
    story_lookup: Optional[Callable[[str], dict[str, datetime]]] = None,
) -> EpisodeDeliverables:
    """一集的全部產出。``*_lookup`` 讓測試不用真的 DB；正式呼叫時全部留空。"""
    episode_dir = Path(episode_dir)
    ctx = _Ctx(
        episode=episode_dir.name,
        dir=episode_dir,
        now=(now or datetime.now(UTC)).astimezone(TAIPEI),
        pkg=_packaging(vault, episode_dir),
        marks=read_marks(episode_dir),
        release=release_lookup or _default_release,
        anchor=anchor_lookup or _default_anchor,
        finished_lookup=finished_lookup or _default_finished,
        story_times=story_lookup or story_times,
    )
    groups: dict[str, list[Deliverable]] = {"完整節目": [], "精華": [], "社群": [], "限時動態": []}
    for build in (_full_youtube, _podcast_audio):
        groups["完整節目"].append(build(ctx))
    groups["精華"].extend(_highlights(ctx))
    # FB 貼文在上：IG 圖卡是從定稿的貼文做的（修修 2026-12-22）
    for build in (_fb_post, _carousel):
        groups["社群"].append(build(ctx))
    groups["限時動態"].extend(_ig_stories(ctx))
    items = [d for g in groups.values() for d in g]
    return EpisodeDeliverables(
        episode=ctx.episode,
        groups=tuple(DeliverableGroup(name, tuple(items)) for name, items in groups.items()),
        running=_running_line(items, episode_dir),
    )


def for_project(episode: str, *, vault: Optional[Path]) -> Optional[EpisodeDeliverables]:
    """Project 頁用：找不到集數時回一個帶原因的空結果，不丟例外讓整頁 500。"""
    if not episode:
        return None
    root = episodes_root()
    if root is None or not root.is_dir():
        return EpisodeDeliverables(episode=episode, error=NO_ROOT_ERROR)
    episode_dir = resolve_episode_dir(root, episode)
    if episode_dir is None:
        return EpisodeDeliverables(episode=episode, error=f"找不到集數資料夾「{episode}」。")
    try:
        return collect(episode_dir, vault=vault)
    except Exception as error:  # noqa: BLE001 — 讀狀態失敗要照實顯示，不能讓任務區一起消失
        logger.exception("episode deliverables failed: %s", episode_dir)
        return EpisodeDeliverables(
            episode=episode, error=f"產出狀態讀取失敗：{type(error).__name__}: {error}"
        )


# ── 專案總覽：一列一集、一欄一種產出（修修 2026-12-05） ─────────────────────
#
# 欄位照修修列的產出清單：完整影片（YouTube）＋Podcast 平台、知識型圖卡、社群貼文、
# 精華影片、短影片。長片／短片一集有好幾支，一格只放「最需要人的那一支」當代表。

OVERVIEW_COLUMNS = (
    ("full", "完整影片", "YouTube"),
    ("pod", "Podcast", "Spotify"),
    ("card", "知識型圖卡", "IG・FB・YT 社群"),
    ("post", "社群貼文", "FB 粉專"),
    ("long", "精華影片", "YouTube 橫式"),
    ("short", "短影片", "Shorts・Reels"),
)
# 一格裡有好幾支時，誰當代表：先看要不要你動手，再看卡住，最後才是做完。
_URGENCY = (YOU, STUCK, ME, WAIT, IDLE, DONE)


def overview_column(key: str) -> Optional[str]:
    """Deliverable.key → 總覽的欄位 key；認不得的回 None（不硬塞進某一欄）。"""
    if key == "full-youtube":
        return "full"
    if key == "podcast-audio":
        return "pod"
    if key == "carousel":
        return "card"
    if key == "fb-post":
        return "post"
    if key == "long-pick" or key.startswith("long:"):
        return "long"
    if key == "short-pick" or key.startswith("short:"):
        return "short"
    return None


@dataclass(frozen=True)
class OverviewCell:
    who: str
    text: str  # 下一步；沒有下一步時是備註或目前那一段的名字
    stages: tuple[str, ...]
    at: int
    href: str  # 審核頁；還沒有東西可審就回專案頁的那一列
    cuts: int = 0  # 長片／短片已經選出幾支（0 = 還在選段，或不是長短片）

    @property
    def who_label(self) -> str:
        return WHO_LABEL[self.who]

    @property
    def stage_rows(self) -> list[dict[str, str]]:
        return [
            {"name": n, "state": "done" if i < self.at else ("cur" if i == self.at else "todo")}
            for i, n in enumerate(self.stages)
        ]


def overview_cells(result: EpisodeDeliverables, project_href: str) -> dict[str, OverviewCell]:
    """一集的產出收成總覽的一列。``project_href`` 是專案頁網址，給沒有審核頁的格子用。"""
    by_col: dict[str, list[Deliverable]] = {}
    for d in result.items:
        col = overview_column(d.key)
        if col:
            by_col.setdefault(col, []).append(d)
    cells: dict[str, OverviewCell] = {}
    for col, items in by_col.items():
        items = sorted(items, key=lambda d: _URGENCY.index(d.who))
        top = items[0]
        who = DONE if all(d.who == DONE for d in items) else top.who
        note = " ".join(x for x in top.note.split(NOTE_SEP) if x)
        stage = top.stages[top.at] if top.at < len(top.stages) else ""
        text = top.action or note or ("" if who == DONE else stage)
        cuts = sum(1 for d in items if ":" in d.key)
        if cuts:
            text = f"{cuts} 支 · {text}" if text else f"{cuts} 支"
        href = top.href or f"{project_href}#dl-{quote(top.key, safe='')}"
        cells[col] = OverviewCell(
            who=who, text=text, stages=top.stages, at=top.at, href=href, cuts=cuts
        )
    return cells
