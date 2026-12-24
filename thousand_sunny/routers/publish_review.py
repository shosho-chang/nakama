"""Publish review — `/bridge/publish`（ADR-055 slice 4，發布審核頁）。

修修對單支影片做**最後確認**的地方：影片 preview、Title（顯示已決定 + 改寫）、
Thumbnail 預覽、Description 編輯、排程時間 → 「核准並上傳」。

資料面 SoT = state.db `releases` / `release_targets`（ADR-055 D3；本 router
經 shared.release_store 讀寫，不碰 SQL）。上傳執行 = subprocess 跑
`scripts/publish_upload.py --run`（與 CLI 同一條路，頁面只是駕駛艙）——
頁面 poll `/status` 看狀態轉移（uploading → uploaded / failed）。

**桌機 only**：影片檔與 uploader 都在桌機（Q2），本頁跑本機 dev server；
VPS 控制面版等 HTTP claim/report 契約（v2）。
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Sequence
from urllib.parse import quote, unquote, urlencode, urlsplit

from fastapi import APIRouter, Cookie, Form, HTTPException, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.requests import Request

from agents.usopp.publish_timeline import PublishTimelineError, plan_subtitle
from shared import comment_dm
from shared.comment_keyword import comment_keyword, with_ask
from shared.config import get_runtime_data_dir, get_vault_path
from shared.export_paths import FULL_CUT_ID, episode_dir_of_export
from shared.log import get_logger
from shared.publish_calendar import short_execution_readiness
from shared.publish_plan import set_plan
from shared.release_store import (
    get_release,
    get_release_campaign_anchor,
    set_release_campaign_anchor,
    update_target,
)
from shared.tight_srt import latest_tight_srt, srt_to_vtt
from thousand_sunny import acceptance, comment_dm_view, publish_time, youtube_status
from thousand_sunny import fb_post_publish as fbp
from thousand_sunny.auth import check_auth
from thousand_sunny.episode_bar import build as build_episode_bar
from thousand_sunny.episode_bar import here_of
from thousand_sunny.publish_schedule import TAIPEI as _TAIPEI
from thousand_sunny.publish_schedule import planned_for_cut

logger = get_logger("nakama.web.publish_review")

page_router = APIRouter(prefix="/bridge/publish", tags=["bridge-publish"])
_templates = Jinja2Templates(
    directory=str(Path(__file__).resolve().parent.parent / "templates" / "bridge")
)

_SHORT_PLATFORMS = ("youtube", "instagram_reels", "facebook_reels")
_PLATFORM_LABELS = {
    "youtube": "YouTube Shorts",
    "instagram_reels": "Instagram Reels",
    "facebook_reels": "Facebook Page Reels",
}
_META_SETTINGS = (
    "META_GRAPH_API_VERSION",
    "META_PAGE_ID",
    "META_IG_USER_ID",
    "META_PAGE_ACCESS_TOKEN",
)
_META_STAGING_SETTINGS = (
    "META_MEDIA_R2_ACCOUNT_ID",
    "META_MEDIA_R2_ACCESS_KEY_ID",
    "META_MEDIA_R2_SECRET_ACCESS_KEY",
    "META_MEDIA_R2_BUCKET",
)


def _upload_progress_dir() -> Path:
    return _upload_data_dir() / "upload_progress"


def _upload_progress_file(episode: str, cut_id: str) -> Path:
    safe = f"{episode}_{cut_id}".replace("/", "_").replace("\\", "_")
    return _upload_progress_dir() / f"{safe}.json"


def _asset_version() -> str:
    static_dir = Path(__file__).resolve().parent.parent / "static" / "shosho"
    h = hashlib.sha1()
    for name in (
        "tokens.css",
        "bridge.css",
        "bridge-pages.css",
        "publish-time.css",
        "comment-dm.css",
    ):
        p = static_dir / name
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()[:10]


def _require_auth(auth_cookie: str | None) -> None:
    """子資源（media / thumb / status / POST）用：未登入回 401 JSON。

    ⚠️ 參數名必須叫 `nakama_auth` — FastAPI 的 `Cookie()` 以**參數名**當 cookie 名，
    而 `/login` 發的是 `nakama_auth`（thousand_sunny/auth.py::set_auth_cookie）。
    本 router 原本宣告成 `auth`，等於讀一個沒人會設的 cookie → 登入後照樣 401，
    審核頁在瀏覽器裡從來打不開（2026-08-11 修修實際撞到）。
    """
    if not check_auth(auth_cookie):
        raise HTTPException(status_code=401, detail="unauthorized")


def _login_redirect(request: Request) -> RedirectResponse:
    """**頁面**請求未登入時導去 /login，不要回 401 JSON——瀏覽器看到的是死路。

    與 bridge 其餘頁面（bridge_index 等）同一個慣例。"""
    return RedirectResponse(f"/login?next={quote(request.url.path, safe='/')}", status_code=302)


def _mutation_return_url(return_to: str, *, episode: str, cut_id: str) -> str:
    """Allow only an exact relative Calendar path; otherwise return to review."""

    fallback = f"/bridge/publish/{quote(episode, safe='')}/{quote(cut_id, safe='')}"
    decoded = unquote(return_to)
    if (
        not return_to
        or "\\" in decoded
        or any(ord(character) < 32 or ord(character) == 127 for character in decoded)
    ):
        return fallback
    parsed = urlsplit(decoded)
    if (
        parsed.scheme
        or parsed.netloc
        or parsed.fragment
        or parsed.path != "/bridge/publish/calendar"
    ):
        return fallback
    return return_to


def _yt_target(episode: str, cut_id: str) -> tuple[dict, dict]:
    rel = get_release(episode, cut_id)
    if rel is None:
        raise HTTPException(status_code=404, detail=f"{cut_id} 未登錄——先跑 publish_prep")
    t = next((x for x in rel["targets"] if x["platform"] == "youtube"), None)
    if t is None:
        raise HTTPException(status_code=404, detail="youtube target 不存在")
    return rel, t


def _episode_dir(rel: dict) -> Path:
    """由成品路徑反推 episode 目錄：完整版在 `<episode>/final/`、精華在
    `<episode>/highlights/exports/`（與 publish_upload 同一個函式，不硬編磁碟位置）。"""
    return episode_dir_of_export(Path(rel["file_path"]))


def _platform_targets(rel: dict) -> list[dict]:
    """Stable Bridge projection; missing Short targets remain virtual until approval."""
    by_platform = {target["platform"]: target for target in rel["targets"]}
    platforms = _SHORT_PLATFORMS if rel["format"] == "short" else ("youtube",)
    rows: list[dict] = []
    for platform in platforms:
        target = dict(by_platform.get(platform) or {})
        target.setdefault("platform", platform)
        target.setdefault("status", "draft")
        target["label"] = _PLATFORM_LABELS.get(platform, platform)
        target["missed"] = _missed(target)
        at = publish_time.from_iso(target.get("publish_at"))
        waits = platform == "instagram_reels" and target["status"] == "approved"
        target["when"] = publish_time.stamp(at) if waits else ""
        target["retryable"] = target["status"] == "failed" or target["missed"]
        required = ()
        if platform == "instagram_reels":
            required = (*_META_SETTINGS, *_META_STAGING_SETTINGS)
        elif platform == "facebook_reels":
            required = _META_SETTINGS
        missing = [name for name in required if not os.environ.get(name, "").strip()]
        target["connection_state"] = "not_executable" if missing else "ready"
        target["connection_note"] = "這台還不能發，缺設定：" + "、".join(missing) if missing else ""
        if platform == "facebook_reels" and rel["duration_sec"] > 60:
            target["status"] = "ineligible"
            target["error"] = "FB Reels 最長 60 秒，這支超過，不發。"
            target["retryable"] = False
        rows.append(target)
    return rows


def _reels_ask(rel: dict, target: dict) -> dict:
    """短片頁：IG、FB 的描述會多哪一句、自動私訊開了沒。"""
    episode_dir = _episode_dir(rel)
    description, ask = str(target.get("description") or ""), comment_dm.ask(episode_dir)
    return {
        "comment_dm": comment_dm_view.for_episode(episode_dir),
        "ask": ask if with_ask(description, ask) != description else "",
        "dm": comment_dm.note(episode_dir, comment_keyword(with_ask(description, ask)) or ""),
    }


def _sending(target: dict, now: datetime) -> bool:
    """正在上傳，或剛按下去、背景程式還沒接手（兩分鐘還沒接手就是沒跑起來，按鈕放回來）。"""
    if target["status"] == "uploading":
        return True
    pressed = publish_time.from_iso(target.get("updated_at"))
    fresh = pressed is not None and now - pressed < timedelta(minutes=2)
    return target["status"] == "approved" and fresh


def _missed(target: dict) -> bool:
    """排好的時間到了、電腦沒開，過了一小時還沒發：不自己補發，等他按（只有 IG 會這樣，
    YouTube 與 FB 的時間在它們自己那裡）。"""
    at = publish_time.from_iso(target.get("publish_at"))
    return (
        target["platform"] == "instagram_reels"
        and target["status"] == "approved"
        and at is not None
        and publish_time.is_late(at, _utc_now())
    )


def _spawn_publish_worker(
    episode: str,
    cut_id: str,
    *,
    platform: str | None = None,
    platforms: Sequence[str] | None = None,
) -> None:
    """Start the desktop dispatcher and keep its output in the existing progress log."""
    if platform and platforms:
        raise ValueError("choose platform or platforms, not both")
    acceptance.refuse("上傳或發布")
    selected = tuple(platforms or ((platform,) if platform else ()))
    root = Path(__file__).resolve().parent.parent.parent
    script = root / "scripts" / "publish_dispatch.py"
    log_dir = _upload_progress_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    safe = f"{episode}_{cut_id}".replace("/", "_").replace("\\", "_")
    suffix = "_" + "_".join(selected) if selected else ""
    log_f = open(  # noqa: SIM115 — child process owns this handle
        log_dir / f"{safe}{suffix}.log", "a", encoding="utf-8"
    )
    command = [
        sys.executable,
        str(script),
        "--release",
        "--episode",
        episode,
        "--cut",
        cut_id,
        "--execute",
    ]
    for selected_platform in selected:
        command.extend(("--platform", selected_platform))
    subprocess.Popen(
        command,
        cwd=str(root),
        stdout=log_f,
        stderr=subprocess.STDOUT,
    )


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _has_future_campaign_anchor(value: object, *, now: datetime | None = None) -> bool:
    if value in {None, ""}:
        return False
    try:
        anchor = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Campaign Anchor 必須是有效且含時區的時間") from exc
    if anchor.tzinfo is None or anchor.utcoffset() is None:
        raise ValueError("Campaign Anchor 必須包含時區")
    current = now or _utc_now()
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("approval clock 必須包含時區")
    return anchor.astimezone(timezone.utc) > current.astimezone(timezone.utc)


def iso_to_taipei_local(value: str | None) -> str:
    """DB 的 ISO 時間 → datetime-local 欄位的台北時間（``YYYY-MM-DDTHH:MM``）。

    單支發布頁存的是 +08:00，發布排程存的是 UTC（Campaign Anchor）；直接切前 16 個字，
    UTC 的時間會被當成台北時間，差 8 小時。"""
    if not value:
        return ""
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return ""
    if moment.tzinfo is None:
        return moment.strftime("%Y-%m-%dT%H:%M")
    return moment.astimezone(_TAIPEI).strftime("%Y-%m-%dT%H:%M")


def _upload_data_dir() -> Path:
    """Return the machine-shared runtime data directory, including in a worktree."""
    return get_runtime_data_dir()


def _spawn_upload_worker(episode: str, cut_id: str, *worker_args: str) -> Path:
    """Start the desktop publisher with the same runtime data directory as Bridge."""
    acceptance.refuse("上傳或發布")
    data_dir = _upload_data_dir()
    root = Path(__file__).resolve().parent.parent.parent
    script = root / "scripts" / "publish_upload.py"
    log_dir = data_dir / "upload_progress"
    log_dir.mkdir(parents=True, exist_ok=True)
    safe = f"{episode}_{cut_id}".replace("/", "_").replace("\\", "_")
    log_path = log_dir / f"{safe}.log"
    log_f = open(log_path, "a", encoding="utf-8")  # noqa: SIM115
    child_env = os.environ.copy()
    child_env["NAKAMA_DATA_DIR"] = str(data_dir)
    try:
        subprocess.Popen(
            [sys.executable, str(script), *worker_args, "--episode", episode],
            cwd=str(root),
            env=child_env,
            stdout=log_f,
            stderr=subprocess.STDOUT,
        )
    finally:
        # The child inherits/duplicates the handle during Popen.  The Bridge
        # worker must release its copy so repeated retries do not leak handles
        # or keep progress logs locked on Windows.
        log_f.close()
    return log_path


def _ab_alternates(episode: str, cut_id: str, current_title: str | None) -> list[dict]:
    """packaging 的其餘 package 組（title+縮圖）——Test & Compare 無 API
    （2026-08-04 官方 revision history 重查證，同 ADR-054 §7），A/B 測試是
    修修上傳後在 Studio 手動建。這裡把備用組端出來讓他一鍵複製。"""
    try:
        from agents.usopp.video_description import find_packaging_dir

        pdir = find_packaging_dir(get_vault_path(), episode)
        packages = json.loads((pdir / "packages.json").read_text(encoding="utf-8"))
        cut = next((c for c in packages["cuts"] if c["cut_id"] == cut_id), None)
        if cut is None:
            return []
        titles = {x["rank"]: x["text"] for x in cut.get("titles", [])}
        out = []
        for p in cut.get("packages", []):
            title = titles.get(p.get("title_rank"))
            if not title or title == current_title:
                continue
            out.append({"title": title, "thumbnail": p.get("thumbnail_png")})
        return out
    except (ValueError, OSError, json.JSONDecodeError, KeyError):
        return []  # packaging 交接檔缺漏不擋審核頁——A/B 是加值不是必需


def _schedule_key(rel: dict) -> str:
    """發布排程上這一支那一列的 key（跟 episode_deliverables 同一套）。"""
    if rel["cut_id"] == FULL_CUT_ID:
        return "full-youtube"
    return f"{rel['format']}:{rel['cut_id']}"


def _anchor_token(episode: str, cut_id: str) -> str:
    try:
        return get_release_campaign_anchor(episode, cut_id).expected_token
    except ValueError:
        return ""


def _packaging_href(episode: str, cut_id: str) -> str | None:
    """標題、封面、描述都在「標題與封面」那一頁改；這一頁只顯示。"""
    try:
        from agents.usopp.video_description import find_packaging_dir

        pdir = find_packaging_dir(get_vault_path(), episode)
    except (OSError, ValueError):
        return None
    if pdir is None:
        return None
    return f"/bridge/packaging/{quote(pdir.name)}?cut={quote(cut_id)}"


def _parse_time(rel: dict, at: str) -> datetime:
    moment = publish_time.check_ahead(publish_time.parse_local(at), _utc_now())
    if rel["format"] == "short":
        fbp.check_time(moment, _utc_now())  # 短片也發 FB，FB 最遠 29 天
    return moment


def _apply_chosen_time(episode: str, rel: dict, op: str, at: str) -> dict:
    """他在這一頁選的時間，寫到這一支的所有平台；排程頁先記的那個時間就用不到了。"""
    try:
        moment = _utc_now() if op == "now" else _parse_time(rel, at)
        for target in rel["targets"]:
            if target["status"] == "needs_restart":  # 他按了重新上傳，時間才改得動
                update_target(target["id"], status="failed")
        set_release_campaign_anchor(
            episode,
            rel["cut_id"],
            moment,
            expected_anchor_token=_anchor_token(episode, rel["cut_id"]),
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    set_plan(episode, _schedule_key(rel), None)
    return _yt_target(episode, rel["cut_id"])[1]


def change_youtube_time(episode: str, cut_id: str, op: str, at: str) -> None:
    """長片傳到 YouTube 之後改時間（``set``）、取消（``clear``）、現在公開（``now``）。
    排程頁改這一列也走這裡。做不到丟 ValueError，訊息直接給他看。"""
    rel, _ = _yt_target(episode, cut_id)
    if rel["format"] == "short":
        raise ValueError("短片傳出去之後，時間要到各平台改。")
    if op not in {"set", "clear", "now"}:
        raise ValueError("不認得這個動作。")
    moment = _parse_time(rel, at) if op == "set" else None
    try:
        youtube_status.change_time(episode, cut_id, moment, public=op == "now")
    except (ValueError, LookupError) as error:
        raise ValueError(str(error)) from error
    except Exception as error:  # noqa: BLE001 — 憑證、網路、配額，都直接講
        logger.exception("youtube time change failed: %s/%s", episode, cut_id)
        raise ValueError(f"YouTube 沒有收到這次的修改：{str(error)[:200]}") from error


def _apply_planned_time(episode: str, rel: dict, t: dict) -> dict:
    """還沒設公開時間、但排程頁排了：上傳前把那個時間套到這一支所有平台。"""
    if t.get("publish_at"):
        return t
    planned = planned_for_cut(episode, _schedule_key(rel), vault=get_vault_path())
    if planned is None or planned <= datetime.now(timezone.utc):
        return t
    try:
        set_release_campaign_anchor(
            episode,
            rel["cut_id"],
            planned,
            expected_anchor_token=_anchor_token(episode, rel["cut_id"]),
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=f"公開時間沒套上：{error}") from error
    return _yt_target(episode, rel["cut_id"])[1]


@page_router.get("/{episode}/{cut_id}", response_class=HTMLResponse, response_model=None)
def publish_cut(
    episode: str, cut_id: str, request: Request, nakama_auth: str | None = Cookie(None)
) -> HTMLResponse | RedirectResponse:
    if not check_auth(nakama_auth):
        return _login_redirect(request)
    rel, t = _yt_target(episode, cut_id)
    thumb_exists = (
        bool(t.get("thumbnail_path")) and (get_vault_path() / t["thumbnail_path"]).exists()
    )
    now = _utc_now()
    upcoming = publish_time.from_iso(t.get("publish_at")) or planned_for_cut(
        episode, _schedule_key(rel), vault=get_vault_path()
    )
    if upcoming is not None and upcoming <= now:
        upcoming = None
    platform_at = publish_time.from_iso(t.get("platform_publish_at"))
    if platform_at is not None and platform_at <= now:
        platform_at = None
    cc_policy = "sidecar_required" if rel["format"] == "long" else "burned_only"
    # Short 成品的字幕已燒入畫面；不要掃 tight SRT，否則 UI 會誤導為另上 CC。
    # 標籤要說出「實際會上傳的那一份」。之前寫死 tight SRT，實際送的是 Release
    # 那份——頁面上的檔名跟播放器聽到的內容不是同一個東西。
    subs = (
        (
            _plan_subtitle_or_409(_episode_dir(rel), cut_id)
            or latest_tight_srt(_episode_dir(rel), cut_id)
        )
        if cc_policy == "sidecar_required"
        else None
    )
    return _templates.TemplateResponse(
        request,
        "publish_cut.html",
        {
            "ebar": build_episode_bar(episode, here_of(request)),
            "rel": rel,
            "t": t,
            "subs_name": subs.name if subs else None,
            "cc_policy": cc_policy,
            "platform_targets": _platform_targets(rel),
            # Reels 也在 FB、IG 上；橫式只發 YouTube，用不到
            **(_reels_ask(rel, t) if rel["format"] == "short" else {}),
            "ab_alternates": _ab_alternates(episode, cut_id, t.get("title"))
            if rel["format"] == "long"
            else [],
            "locked": t["status"] in ("uploading", "uploaded", "published"),
            # 按了排定／現在發布，正在上傳：按鈕收起來，只留他選的時間
            "sending": _sending(t, now) and (publish_time.stamp(upcoming) if upcoming else "現在"),
            "thumb_exists": thumb_exists,
            # 發布時間那一格：排好的、或排程頁先記的時間；已經過了就空著，讓他重選
            "typed_at": publish_time.to_input(upcoming),
            "platform_when": publish_time.stamp(platform_at),
            "platform_input": publish_time.to_input(platform_at),
            "packaging_href": _packaging_href(episode, cut_id),
            # 上傳之後的真相來自 YouTube（定時檢查或「現在確認」寫回的）。
            "public_now": t.get("status") == "published"
            or t.get("platform_privacy_status") == "public",
            "checked_local": iso_to_taipei_local(t.get("last_reconciled_at")),
            "studio_url": youtube_status.studio_url(t["video_id"]) if t.get("video_id") else None,
            "here": f"/bridge/publish/{quote(episode, safe='')}/{quote(cut_id, safe='')}",
            "file_exists": Path(rel["file_path"]).exists(),
            "duration_min": round(rel["duration_sec"] / 60, 1),
            "size_mb": round(rel["file_bytes"] / 1e6),
            "asset_version": _asset_version(),
        },
    )


@page_router.get("/media/{episode}/{cut_id}")
def publish_media(
    episode: str, cut_id: str, nakama_auth: str | None = Cookie(None)
) -> FileResponse:
    _require_auth(nakama_auth)
    rel, _ = _yt_target(episode, cut_id)
    p = Path(rel["file_path"])
    if not p.exists():
        raise HTTPException(status_code=404, detail="成品檔不存在——重跑 publish_prep")
    return FileResponse(p, media_type="video/mp4")


@page_router.get("/thumb/{episode}/{cut_id}")
def publish_thumb(
    episode: str, cut_id: str, nakama_auth: str | None = Cookie(None)
) -> FileResponse:
    _require_auth(nakama_auth)
    _, t = _yt_target(episode, cut_id)
    if not t.get("thumbnail_path"):
        raise HTTPException(status_code=404, detail="無縮圖")
    p = get_vault_path() / t["thumbnail_path"]
    if not p.exists():
        raise HTTPException(status_code=404, detail=f"縮圖不存在: {p}")
    # 這個網址是固定的，底下的圖卻會換（換 package、重出封面）。沒有這個 header
    # 瀏覽器會沿用先前那張：2026-08-29 修修把主選從 #3 改成 #1、封面也重出過，
    # 頁面卻還顯示舊縮圖，讓他以為選擇沒生效。ETag 仍在，重新驗證很便宜。
    return FileResponse(
        p, media_type="image/png", headers={"Cache-Control": "no-cache, must-revalidate"}
    )


@page_router.get("/subs/{episode}/{cut_id}")
def publish_subs(episode: str, cut_id: str, nakama_auth: str | None = Cookie(None)) -> Response:
    """審核頁影片的字幕軌（`<track>`）——**就是實際會上架的那份 CC**。

    長片成品不燒字幕（ADR-055 Q4b），所以審核時看不到字幕；修修 2026-08-12：
    「可以預設顯示由 SRT 抓來的字幕檔嗎？不需要直接燒到影片裡面去。」
    轉成 WebVTT 是因為瀏覽器的 `<track>` 不吃 SRT。
    """
    _require_auth(nakama_auth)
    rel, _ = _yt_target(episode, cut_id)
    episode_dir = _episode_dir(rel)
    if rel["format"] != "long":
        raise HTTPException(status_code=404, detail="Short 字幕已燒入畫面，不提供 sidecar CC")
    # 必須跟 publish_upload 讀同一份，否則這個頁面就是在騙人：2026-08-29 上傳器
    # 改讀 Release 字幕、這裡沒跟上，於是修修在審核頁看到的是 260 秒舊剪輯的 125
    # 句，實際要上架的是 492 秒成品的 226 句。驗證的對象跟交付的對象不同，比顯示
    # 錯更糟——它讓驗證這件事失去意義。
    srt = _plan_subtitle_or_409(episode_dir, cut_id) or latest_tight_srt(episode_dir, cut_id)
    if srt is None:
        raise HTTPException(status_code=404, detail=f"{cut_id} 沒有可用的字幕")
    return Response(
        srt_to_vtt(srt.read_text(encoding="utf-8")),
        media_type="text/vtt; charset=utf-8",
    )


def _plan_subtitle_or_409(episode_dir: Path, cut_id: str) -> Path | None:
    """成品那份字幕；紀錄壞掉時停下來說原因，不要安靜退回舊 tight SRT。

    `plan_subtitle` 對「沒有紀錄」回 None（短片線正常狀況），對「紀錄讀不回來」
    raise。後者退回 `latest_tight_srt` 就是把 260 秒舊剪輯的字幕當成 492 秒成品
    的交出去——那正是這條接線當初要修掉的事。頁面上寧可紅一塊。
    """

    try:
        return plan_subtitle(episode_dir, cut_id)
    except PublishTimelineError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@page_router.get("/vault-thumb")
def publish_vault_thumb(path: str, nakama_auth: str | None = Cookie(None)) -> FileResponse:
    """A/B 備用縮圖預覽。只放行 vault Attachments/packaging/ 下的 png——
    resolve 後驗前綴，擋 path traversal。"""
    _require_auth(nakama_auth)
    vault = get_vault_path().resolve()
    allowed = (vault / "Attachments" / "packaging").resolve()
    p = (vault / path).resolve()
    if not str(p).startswith(str(allowed)) or p.suffix.lower() != ".png":
        raise HTTPException(status_code=403, detail="僅限 packaging 縮圖")
    if not p.exists():
        raise HTTPException(status_code=404, detail="縮圖不存在")
    return FileResponse(p, media_type="image/png")


@page_router.post("/{episode}/{cut_id}/approve-upload")
def publish_approve_upload(
    episode: str,
    cut_id: str,
    return_to: str = Form(""),
    op: str = Form(""),
    at: str = Form(""),
    nakama_auth: str | None = Cookie(None),
) -> RedirectResponse:
    """上傳並發布（按之前頁面已經確認過）。``op=schedule`` 照 ``at`` 公開，``op=now`` 傳好
    就公開；都沒帶就用已經排好的時間，沒排就留私人。標題、描述在「標題與封面」改，這裡
    只用已經存好的那一份，不收表單文案（2026-12-21：一件事一個地方）。"""
    _require_auth(nakama_auth)
    acceptance.refuse("上傳或發布")
    return_url = _mutation_return_url(return_to, episode=episode, cut_id=cut_id)
    rel, t = _yt_target(episode, cut_id)
    if t["status"] in ("uploading", "uploaded", "published"):
        raise HTTPException(status_code=409, detail="已上傳/上傳中")
    if not str(t.get("title") or "").strip():
        raise HTTPException(status_code=409, detail="還沒有標題，先到標題與封面選")
    if "{{TODO_" in str(t.get("description") or ""):
        raise HTTPException(status_code=409, detail="描述還有待補的地方，先到標題與封面改")
    if op in {"schedule", "now"}:
        t = _apply_chosen_time(episode, rel, op, at)
    elif not op:
        t = _apply_planned_time(episode, rel, t)
    else:
        raise HTTPException(status_code=400, detail="不認得這個動作")
    if not Path(rel["file_path"]).exists():
        error = "成品檔不存在——重跑 publish_prep"
        update_target(t["id"], status="failed", error=error)
        return RedirectResponse(return_url, status_code=303)
    if rel["format"] == "short":
        readiness = short_execution_readiness(rel)
        if not readiness.ready:
            raise HTTPException(status_code=422, detail=readiness.reason)
        from agents.usopp.social_publish import approve_short_targets

        try:
            future_anchor = _has_future_campaign_anchor(t.get("publish_at"))
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        targets = approve_short_targets(rel, t, comment_dm.ask(_episode_dir(rel)))
        if future_anchor:
            native_platforms = tuple(
                target["platform"]
                for target in targets
                if target["platform"] in {"youtube", "facebook_reels"}
                and target["status"] == "approved"
            )
            _spawn_publish_worker(episode, cut_id, platforms=native_platforms)
        else:
            _spawn_publish_worker(episode, cut_id)
        logger.info("publish approve+dispatch: %s/%s（Short multi-target）", episode, cut_id)
        return RedirectResponse(return_url, status_code=303)

    data_dir = _upload_data_dir()
    token_path = data_dir / "youtube_token.json"
    if not token_path.is_file():
        error = f"找不到 {token_path}——先跑 python scripts/youtube_auth.py"
        update_target(t["id"], status="failed", error=error)
        return RedirectResponse(return_url, status_code=303)
    update_target(t["id"], status="approved", error=None)
    # 與 CLI 同一條路：subprocess 跑 uploader（狀態轉移由它寫 DB，頁面 poll）。
    # stdout/stderr 落 log 檔——先前 DEVNULL 把 token 缺失的死訊吞掉，修修按了
    # 上傳「後台沒反應」（2026-08-04）
    log_path = _spawn_upload_worker(episode, cut_id, "--run", "--cut", cut_id)
    logger.info("publish approve+upload: %s/%s（log: %s）", episode, cut_id, log_path)
    return RedirectResponse(return_url, status_code=303)


def _check_back_url(back: str, *, episode: str, cut_id: str) -> str:
    """「現在確認」按完回到哪：這一支的發布頁，或這一集的工作台（專案頁）。"""
    fallback = f"/bridge/publish/{quote(episode, safe='')}/{quote(cut_id, safe='')}"
    decoded = unquote(back or "")
    if not decoded or "\\" in decoded or any(ord(c) < 32 or ord(c) == 127 for c in decoded):
        return fallback
    parsed = urlsplit(decoded)
    if parsed.scheme or parsed.netloc or parsed.query:
        return fallback
    parts = parsed.path.split("/")
    if (
        len(parts) == 4
        and parts[:3] == ["", "bridge", "projects"]
        and parts[3]
        and parts[3] not in {".", ".."}
    ):
        return back
    return fallback


@page_router.post("/{episode}/{cut_id}/youtube-time")
def publish_youtube_time(
    episode: str,
    cut_id: str,
    op: str = Form(...),
    at: str = Form(""),
    nakama_auth: str | None = Cookie(None),
) -> RedirectResponse:
    _require_auth(nakama_auth)
    acceptance.refuse("上傳或發布")
    try:
        change_youtube_time(episode, cut_id, op, at)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    here = f"/bridge/publish/{quote(episode, safe='')}/{quote(cut_id, safe='')}"
    return RedirectResponse(here, status_code=303)


@page_router.post("/{episode}/{cut_id}/check")
def publish_check_youtube(
    episode: str,
    cut_id: str,
    back: str = Form(""),
    nakama_auth: str | None = Cookie(None),
) -> RedirectResponse:
    """「現在確認」：去 YouTube 問這一支公開了沒、字幕生效了沒，寫回紀錄。只讀 YouTube，
    不改影片——驗收站也照常能按。問不到（憑證、網路）時原因會寫在發布頁「確認失敗」。"""

    _require_auth(nakama_auth)
    _, target = _yt_target(episode, cut_id)
    if not target.get("video_id"):
        raise HTTPException(status_code=409, detail="這一支還沒傳到 YouTube")
    youtube_status.check_one(episode, cut_id)
    return RedirectResponse(_check_back_url(back, episode=episode, cut_id=cut_id), status_code=303)


@page_router.post("/{episode}/{cut_id}/retry-cc")
def publish_retry_cc(
    episode: str,
    cut_id: str,
    nakama_auth: str | None = Cookie(None),
) -> RedirectResponse:
    """Retry only zh-TW CC for an existing video; never creates a video upload."""

    _require_auth(nakama_auth)
    acceptance.refuse("上傳或發布")
    _, target = _yt_target(episode, cut_id)
    if not target.get("video_id"):
        raise HTTPException(status_code=409, detail="影片尚未上傳，不能只補 CC")
    if target["status"] in ("approved", "uploading"):
        raise HTTPException(status_code=409, detail="影片仍在上傳，稍後再補 CC")
    if target.get("caption_status") == "serving":
        raise HTTPException(status_code=409, detail="zh-TW CC 已在 serving，不需重傳")
    token_path = _upload_data_dir() / "youtube_token.json"
    if not token_path.is_file():
        raise HTTPException(
            status_code=409,
            detail=f"找不到 {token_path}——先跑 python scripts/youtube_auth.py",
        )
    update_target(target["id"], caption_status="processing", reconciliation_error=None)
    log_path = _spawn_upload_worker(episode, cut_id, "--cc-only", cut_id)
    logger.info("publish CC-only retry: %s/%s（log: %s）", episode, cut_id, log_path)
    return RedirectResponse(f"/bridge/publish/{episode}/{cut_id}", status_code=303)


@page_router.post("/{episode}/{cut_id}/retry/{platform}")
def publish_retry_target(
    episode: str,
    cut_id: str,
    platform: str,
    return_to: str = Form(""),
    nakama_auth: str | None = Cookie(None),
) -> RedirectResponse:
    """Retry exactly one failed target; successful siblings are never reopened."""
    _require_auth(nakama_auth)
    acceptance.refuse("上傳或發布")
    rel, _ = _yt_target(episode, cut_id)
    if rel["format"] != "short" or platform not in _SHORT_PLATFORMS:
        raise HTTPException(status_code=404, detail="publish target 不存在")
    target = next((item for item in rel["targets"] if item["platform"] == platform), None)
    if target is None:
        raise HTTPException(status_code=404, detail="publish target 尚未建立")
    if target["status"] != "failed" and not _missed(target):
        raise HTTPException(status_code=409, detail="這個平台不用重發")
    update_target(target["id"], status="approved", error=None)
    _spawn_publish_worker(episode, cut_id, platform=platform)
    logger.info("publish target retry: %s/%s/%s", episode, cut_id, platform)
    return RedirectResponse(
        _mutation_return_url(return_to, episode=episode, cut_id=cut_id), status_code=303
    )


@page_router.get("/{episode}/{cut_id}/status")
def publish_status(
    episode: str, cut_id: str, nakama_auth: str | None = Cookie(None)
) -> JSONResponse:
    _require_auth(nakama_auth)
    rel, t = _yt_target(episode, cut_id)
    progress = None
    if t["status"] in ("uploading", "uploaded", "published", "failed"):
        pf = _upload_progress_file(episode, cut_id)
        if pf.exists():
            try:
                progress = json.loads(pf.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                progress = None
    return JSONResponse(
        {
            "status": t["status"],
            "upload_status": t["status"],
            "progress": progress,
            "video_id": t.get("video_id"),
            "url": t.get("url"),
            "error": t.get("error"),
            "publish_at": t.get("publish_at"),
            "processing_status": t.get("video_processing_status"),
            "caption_status": t.get("caption_status"),
            "privacy_status": t.get("platform_privacy_status"),
            "platform_publish_at": t.get("platform_publish_at"),
            "reconciliation_error": t.get("reconciliation_error"),
            "last_reconciled_at": t.get("last_reconciled_at"),
            "published": t.get("platform_privacy_status") == "public" or t["status"] == "published",
            "can_retry_cc": bool(t.get("video_id"))
            and t.get("caption_status") != "serving"
            and t["status"] not in ("approved", "uploading"),
            "targets": _platform_targets(rel),
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
    )


# ⚠️ 這條路由必須留在本檔**最後**。`/{episode}` 只吃一段，會跟同前綴下所有
# 單段固定路徑相撞——`/vault-thumb` 就在上面（FastAPI 照註冊順序比對，先中先贏）。
# `/schedule`、`/calendar`、`/time` 不受影響是因為 publish_schedule 的 router 在 app.py 先 include。
# 新增 `/bridge/publish/<固定字串>` 的路由時，請加在這一條**之前**，
# 並在 tests/test_publish_review_board.py 補一條「它仍然走自己的 handler」。
@page_router.get("/{episode}", response_model=None)
def publish_episode(
    episode: str, request: Request, nakama_auth: str | None = Cookie(None)
) -> RedirectResponse:
    """舊的「一集之內有哪些成品」頁：併進發布排程的單集（修修 2026-12-21：
    「這幾個頁面應該是要審核、要整合的」）。舊連結與書籤照樣走得到。"""
    if not check_auth(nakama_auth):
        return _login_redirect(request)
    return RedirectResponse("/bridge/publish?" + urlencode({"ep": episode}), status_code=303)
