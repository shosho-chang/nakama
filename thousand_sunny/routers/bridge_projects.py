"""Bridge projects — 長期戰線 read surface (ADR-068).

A Project is a grouping key for cross-week tasks (自由艦隊社群、電子報、課程…).
This router replaces the retired ADR-031 7-stage workspace with two thin pages:

- ``GET  /bridge/projects``                 — 戰線清單 + live rollups + 新戰線 form
- ``POST /bridge/projects/new``             — create minimal stub → redirect to detail
- ``GET  /bridge/projects/{name}``          — one thread: all member tasks across weeks
- ``POST /bridge/projects/{name}/status``   — archive / restore toggle
- ``POST /bridge/projects/{name}/delete``   — project + member tasks → recycle bin
- ``POST /bridge/projects/{name}/attach``   — bulk-assign existing tasks into it
- ``POST /bridge/projects/{name}/task/{slug}/done`` — tick a task off in place
- ``POST /bridge/projects/{name}/episode``  — link a podcast project to its episode folder
- ``POST /bridge/projects/{name}/mark``     — 手動標記 Spotify／FB 貼文已發（沒有 API）

A podcast project linked to an episode also shows 產出 — every deliverable of that
episode, its stage and who moves next (``thousand_sunny.episode_deliverables``,
修修 2026-12-05). Like the task rollups, it is computed on read, never stored.
The link itself is made on read when exactly one folder matches (``_auto_link``).

Every number is computed on read (ADR-068: no stats snapshots). Task membership
and 🍅 semantics are shared with the Weekly dashboard: tasks come from
``WeeklyIndexer.read_tasks()``; actual 🍅 is the ADR-039 D3 union of daily-note
``pomodoros[]`` and task ``timeEntries[]`` via ``pomodoro_aggregator``.

Auth: HMAC cookie (mirrors ``bridge_weekly.py``).
"""

from __future__ import annotations

import hashlib
import sys
import unicodedata
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import yaml
from fastapi import APIRouter, Cookie, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from shared import episode_roots
from shared.config import get_vault_path
from shared.export_paths import FULL_CUT_ID
from shared.log import get_logger
from shared.markdown import render_markdown
from shared.pomodoro_aggregator import POMODORO_MINUTES, all_time_actual
from shared.project_index import (
    ProjectEntry,
    ProjectError,
    delete_project_file,
    find_project,
    list_projects,
    set_project_episode,
    set_project_status,
    tasks_for,
)
from shared.project_templates import (
    TemplateError,
    create_project_with_template,
    kind_label,
    load_templates,
    stage_rank,
)
from shared.project_writer import ProjectWriteError, reassign_task_project
from shared.weekly_indexer import WeeklyIndexer, WeeklyTask, today_taipei
from shared.weekly_writer import (
    TaskNotFoundError,
    WeeklyWriteError,
    delete_task,
    set_task_done,
)
from thousand_sunny import acceptance, comment_dm_view, episode_deliverables
from thousand_sunny.auth import check_auth

logger = get_logger("nakama.web.bridge_projects")

page_router = APIRouter(prefix="/bridge", tags=["bridge-projects"])

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates" / "bridge"
_templates = Jinja2Templates(directory=str(_TEMPLATE_DIR))


def _shosho_asset_version() -> str:
    static_dir = Path(__file__).resolve().parent.parent / "static" / "shosho"
    h = hashlib.sha1()
    for css in (
        "tokens.css",
        "bridge.css",
        "bridge-pages.css",
        "bridge-projects.css",
        "comment-dm.css",
        "theme.js",
    ):
        path = static_dir / css
        if path.exists():
            h.update(path.read_bytes())
    return h.hexdigest()[:8]


_SHOSHO_ASSET_VERSION = _shosho_asset_version()

_ERRORS = {
    "invalid": '戰線名稱不可為空，且不可含 \\ / : * ? " < > | 等字元（80 字內）。',
    "exists": "同名戰線已存在。",
    "missing": "找不到該戰線檔，可能已在 Obsidian 改名或移除。",
    "template": "找不到該專案類型，或樣板任務檔名已被佔用——請看 config/project-templates.yaml。",
    "attach_none": "沒有勾選任何任務。",
    "task": "找不到該任務檔，可能已在 Obsidian 改名或移除。",
    "delete_failed": (
        "沒有刪除成功——有檔案可能正被 Obsidian 或同步程式佔用。"
        "剩下的任務和專案都還在，關掉佔用的程式後再按一次刪除。"
    ),
    "bracket": (
        "戰線名稱不可含 [ ] # ^ —— Obsidian 的 [[連結]] 沒有辦法跳脫它，"
        "任務歸屬與反向連結都會壞掉。改用全形版本即可，例如「【Pod】蘇予昕」。"
    ),
    "episode": "找不到這個集數資料夾，專案沒有變動。",
    "mark": "標記沒有寫進去——這個專案還沒連結集數，或集數資料夾讀不到。",
}


# ── rollup helpers (all computed on read — ADR-068) ──────────────────────────


def _actual_by_slug(vault: Path, tasks: list[WeeklyTask]) -> dict[str, int]:
    """All-time actual 🍅 per task slug — the shared cross-week rollup, the same
    one the Weekly dashboard's 「全部」 tab uses."""
    if not tasks:
        return {}
    rollup = all_time_actual(
        vault,
        [(t.slug, t.time_entries) for t in tasks],
        work_task_keys={t.slug for t in tasks},
    )
    return rollup.by_task


def _last_activity(t: WeeklyTask) -> Optional[date]:
    """Most recent trace of the task: latest plan date or timeEntry end date."""
    dates: list[date] = [a.date for a in t.plan]
    for e in t.time_entries:
        if isinstance(e, dict):
            raw = str(e.get("endTime") or e.get("startTime") or "")[:10]
            try:
                dates.append(date.fromisoformat(raw))
            except ValueError:
                continue
    return max(dates) if dates else None


def _when_label(t: WeeklyTask) -> str:
    """The task's scheduled time as one short string: ``09-12 10:00–12:00`` for a
    single timed entry, ``09-18 · 09-19`` for two days, ``09-18 +3`` beyond that.
    Empty when the task has no ``plan[]`` at all — the caller renders that as the
    amber 未排時間, because an unscheduled task is what makes the ETA a lie."""
    if not t.plan:
        return ""
    entries = sorted(t.plan, key=lambda a: a.date)
    if len(entries) == 1:
        e = entries[0]
        stamp = e.date.strftime("%m-%d")
        detail = e.time_range or e.time_label
        return f"{stamp} {detail}".strip() if detail and detail != "整天" else stamp
    days = [e.date.strftime("%m-%d") for e in entries]
    return " · ".join(days[:2]) if len(days) == 2 else f"{days[0]} +{len(days) - 1}"


def _task_view(t: WeeklyTask, actual: dict[str, int], project: str) -> dict:
    last = _last_activity(t)
    # Legacy prefix-only members (no ``projects:`` fm) keep the full title in
    # t.name — strip the thread prefix here so rows read uniformly.
    name = t.name
    prefix = f"{project} - "
    if name.startswith(prefix):
        name = name[len(prefix) :] or name
    act = actual.get(t.slug, 0)
    return {
        "slug": t.slug,
        "name": name,
        "done": t.done,
        "status": t.status,
        "stage": t.stage,
        "est": t.est_pomodoros,
        "actual": act,
        "remaining": max(0, t.est_pomodoros - act) if not t.done else 0,
        "when": _when_label(t),
        "scheduled": bool(t.plan),
        "last": last.isoformat() if last else "",
    }


def _schedule_rows(
    members: list[WeeklyTask], views: dict[str, dict]
) -> tuple[list[dict], list[dict]]:
    """Day-keyed rows for the 時程 view: one row per (task, plan entry), grouped
    by date and ordered by time. Unscheduled open tasks come back as a final
    pseudo-day so they cannot quietly fall off the plan."""
    by_day: dict[date, list[dict]] = {}
    for t in members:
        for e in t.plan:
            by_day.setdefault(e.date, []).append(
                {
                    "slug": t.slug,
                    "name": views[t.slug]["name"],
                    "done": t.done,
                    "time": e.time_range or e.time_label or "整天",
                    "sort": e.start or "",
                    "pomodoros": e.pomodoros,
                }
            )
    rows = [
        {
            "date": d.isoformat(),
            "label": d.strftime("%m-%d"),
            "weekday": "週" + "一二三四五六日"[d.weekday()],
            # NOT "items": Jinja resolves ``d.items`` to the dict method, not the key.
            "slots": sorted(items, key=lambda i: (i["sort"] == "", i["sort"])),
        }
        for d, items in sorted(by_day.items())
    ]
    loose = [
        {"slug": t.slug, "name": views[t.slug]["name"], "pomodoros": views[t.slug]["est"]}
        for t in members
        if not t.plan and not t.done
    ]
    return rows, loose


def _project_view(p: ProjectEntry, members: list[WeeklyTask], actual: dict[str, int]) -> dict:
    views = [_task_view(t, actual, p.name) for t in members]
    by_slug = {v["slug"]: v for v in views}
    # 未完在前、已完成沉底；兩組內都以最近活動新→舊排。
    open_views = sorted([v for v in views if not v["done"]], key=lambda v: v["last"], reverse=True)
    done_views = sorted([v for v in views if v["done"]], key=lambda v: v["last"], reverse=True)
    # …then, for a template project, put them back in the order the work is meant
    # to happen. Without this a fresh podcast project lists 上架 before 訪綱撰寫,
    # because the vault scan is alphabetical. Stable sort ⇒ the recency order above
    # survives as the tie-break inside a stage (修修 2026-09-11).
    rank = stage_rank(p)
    if rank:
        last_rank = len(rank)
        for group in (open_views, done_views):
            group.sort(key=lambda v: rank.get(v["stage"], last_rank))
    ordered = open_views + done_views
    last = max((v["last"] for v in ordered if v["last"]), default="")

    # ── 「還差多久 / 還剩多少」(修修 2026-09-10) — every figure read-time ──
    remaining_pom = sum(v["remaining"] for v in open_views)
    est_sum = sum(v["est"] for v in views)
    actual_sum = sum(v["actual"] for v in views)
    unscheduled = [v for v in open_views if not v["scheduled"]]
    eta_dates = [a.date for t in members if not t.done for a in t.plan]
    eta = max(eta_dates) if eta_dates else None
    eta_days = (eta - today_taipei()).days if eta else None

    sched_rows, sched_loose = _schedule_rows(members, by_slug)

    return {
        "name": p.name,
        "status": p.status,
        "kind": p.kind,
        "kind_label": kind_label(p.kind) if p.kind else "",
        "created": p.created[:10],
        "tasks": ordered,
        "kanban": {
            "todo": [v for v in ordered if not v["done"] and v["status"] != "doing"],
            "doing": [v for v in ordered if not v["done"] and v["status"] == "doing"],
            "done": done_views,
        },
        "sched_rows": sched_rows,
        "sched_loose": sched_loose,
        "open_count": len(open_views),
        "done_count": len(done_views),
        "total_count": len(ordered),
        "est_total": est_sum,
        "actual_total": actual_sum,
        "remaining_pom": remaining_pom,
        "remaining_hours": round(remaining_pom * POMODORO_MINUTES / 60, 1),
        "eta": eta.strftime("%m-%d") if eta else "",
        "eta_days": eta_days,
        "unscheduled_count": len(unscheduled),
        "pct": round(len(done_views) * 100 / len(ordered)) if ordered else 0,
        # 實際/預估 fill, capped at 100 so an over-run doesn't overflow the track
        # (the number beside it still shows the real over-run).
        "pom_pct": min(100, round(actual_sum * 100 / est_sum)) if est_sum else 0,
        "last": last,
    }


def _is_podcast(entry: ProjectEntry) -> bool:
    # 【Pod】蘇予昕 的專案筆記沒有 kind，名字上標了【Pod】也算
    return entry.kind == "podcast" or bool(entry.episode) or entry.name.startswith("【Pod】")


def _auto_link(vault: Path, projects: list[ProjectEntry]) -> list[ProjectEntry]:
    """名字剛好對到唯一一個集數資料夾的 podcast 專案，直接連上（修修 2026-12-30）。

    不猜的情況都留給手動選單：資料夾已被別的專案連走、兩個專案搶同一個資料夾、
    這個專案連過或解除過（``episode_link`` 有值）、已封存。驗收站只看不寫；看不到
    集數根目錄的 Bridge（VPS）也不寫。回傳更新後的專案清單。"""
    waiting = [p for p in projects if _is_podcast(p) and not p.episode and not p.episode_link]
    root = episode_deliverables.episodes_root()
    if not any(not p.archived for p in waiting) or root is None or acceptance.active():
        return projects
    if episode_roots.offline_roots():
        return projects  # 有磁碟連不上，清單不完整，「唯一一個」不可靠
    try:
        # 不設上限：清單被截斷的話，「唯一一個」就不可靠了
        folders = episode_deliverables.list_episode_folders(root, limit=sys.maxsize)
    except OSError:
        logger.exception("auto-link: episode root unreadable: %s", root)
        return projects
    taken = {p.episode for p in projects if p.episode}
    hits = {p.name: episode_deliverables.suggest_episode(p.name, folders) for p in waiting}
    claims = Counter(h for h in hits.values() if h)
    linked = False
    for p in waiting:
        hit = hits[p.name]
        if p.archived or not hit or claims[hit] > 1:
            continue
        if unicodedata.normalize("NFC", hit) in taken:
            continue
        try:
            if set_project_episode(vault, p.name, hit, auto=True):
                linked = True
                logger.info("project episode auto-linked: %s → %r", p.name, hit)
        except (ProjectError, OSError, yaml.YAMLError):
            # 檔案被 Obsidian／同步佔用之類：頁面照常顯示手動選單，下次開頁再試
            logger.exception("auto-link failed: %s → %r", p.name, hit)
    return list_projects(vault) if linked else projects


def _episode_date(episode: str) -> str:
    d = episode[:8]
    return f"{d[:4]}-{d[4:6]}-{d[6:]}" if d.isdigit() else ""


def _overview(active: list[dict], entries: dict[str, ProjectEntry], vault: Path) -> dict:
    """專案總覽（修修 2026-12-05）：連好集數的 podcast 專案一列一集、一欄一種產出；
    還沒連結的、其他專案照舊一行一個。每一格都是讀的時候即時算（ADR-068）。"""
    podcast = [v for v in active if _is_podcast(entries[v["name"]])]
    others = [{"v": v, "note": ""} for v in active if not _is_podcast(entries[v["name"]])]
    out: dict = {
        "rows": [],
        "unlinked": [],
        "others": others,
        "pod_plain": [],
        "error": "",
        "you_items": 0,
        "you_rows": 0,
        "done_rows": 0,
    }
    if not podcast:
        return out

    root = episode_deliverables.episodes_root()
    if root is None or not root.is_dir():
        # VPS：算不出產出，podcast 專案照舊一行一個，連了哪一集照實寫
        out["error"] = episode_deliverables.NO_ROOT_ERROR
        out["pod_plain"] = [
            {"v": v, "note": entries[v["name"]].episode or "還沒連結集數"} for v in podcast
        ]
        return out

    folders = episode_deliverables.list_episode_folders(root, limit=500)
    for v in podcast:
        entry = entries[v["name"]]
        if not entry.episode:
            hit = episode_deliverables.suggest_episode(entry.name, folders)
            note = f"有資料夾「{hit}」，還沒連結" if hit else "還沒有對得上的集數資料夾"
            out["unlinked"].append({"v": v, "note": note})
            continue
        result = episode_deliverables.for_project(entry.episode, vault=vault)
        if result is None or result.error:
            out["unlinked"].append({"v": v, "note": result.error if result else ""})
            continue
        cells = episode_deliverables.overview_cells(result, f"/bridge/projects/{quote(entry.name)}")
        out["rows"].append(
            {
                "v": v,
                "episode": entry.episode,
                "date": _episode_date(entry.episode),
                "auto": entry.episode_link == "auto",
                "cells": cells,
                "you": sum(1 for c in cells.values() if c.who == episode_deliverables.YOU),
                "done": bool(cells)
                and all(c.who == episode_deliverables.DONE for c in cells.values()),
            }
        )
    rows = sorted(out["rows"], key=lambda r: r["episode"], reverse=True)
    out["rows"] = rows
    out["you_items"] = sum(r["you"] for r in rows)
    out["you_rows"] = sum(1 for r in rows if r["you"])
    out["done_rows"] = sum(1 for r in rows if r["done"])
    return out


# ── routes ───────────────────────────────────────────────────────────────────


@page_router.get("/projects", response_class=HTMLResponse)
async def projects_index(
    request: Request,
    err: str | None = None,
    deleted: str | None = None,
    n: int = 0,
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/projects", status_code=302)

    saved_msg = None
    if deleted:
        with_tasks = f"和底下 {n} 個任務" if n else ""
        saved_msg = f"已刪除「{deleted}」{with_tasks}，可從資源回收筒救回。"

    vault = get_vault_path()
    projects = _auto_link(vault, list_projects(vault))
    all_tasks = WeeklyIndexer(vault).read_tasks()
    members = {p.name: tasks_for(p.name, all_tasks) for p in projects}
    involved = [t for ts in members.values() for t in ts]
    actual = _actual_by_slug(vault, involved)

    views = [_project_view(p, members[p.name], actual) for p in projects]
    active = sorted(
        [v for v in views if v["status"] == "active"], key=lambda v: v["last"], reverse=True
    )
    archived = sorted(
        [v for v in views if v["status"] == "archived"], key=lambda v: v["last"], reverse=True
    )
    overview = _overview(active, {p.name: p for p in projects}, vault)

    return _templates.TemplateResponse(
        request,
        "projects/index.html",
        {
            "active": active,
            "archived": archived,
            "ov": overview,
            "columns": episode_deliverables.OVERVIEW_COLUMNS,
            "kinds": [(k, t.label) for k, t in sorted(load_templates().items())],
            "error_msg": _ERRORS.get(err) if err else None,
            "saved_msg": saved_msg,
            "asset_version": _SHOSHO_ASSET_VERSION,
        },
    )


@page_router.post("/projects/new")
async def projects_create(
    name: str = Form(""),
    kind: str = Form(""),
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/projects", status_code=302)
    try:
        entry, tasks = create_project_with_template(get_vault_path(), name, kind)
    except ProjectError as e:
        return RedirectResponse(f"/bridge/projects?err={e.code}", status_code=303)
    except (TemplateError, ProjectWriteError):
        logger.exception("template create failed for %r (kind=%r)", name, kind)
        return RedirectResponse("/bridge/projects?err=template", status_code=303)
    logger.info("project created: %s (kind=%s, %d tasks)", entry.name, kind or "-", len(tasks))
    return RedirectResponse(f"/bridge/projects/{quote(entry.name)}", status_code=303)


def _comment_dm(deliverables: Optional[episode_deliverables.EpisodeDeliverables]):
    """「社群」那一組上面的自動私訊；集數資料夾讀不到就不顯示。"""
    if deliverables is None or deliverables.error:
        return None
    root = episode_deliverables.episodes_root()
    folder = episode_deliverables.resolve_episode_dir(root, deliverables.episode)
    return comment_dm_view.for_episode(folder) if folder else None


@page_router.get("/projects/{name}", response_class=HTMLResponse)
async def project_detail(
    request: Request,
    name: str,
    err: str | None = None,
    saved: str | None = None,
    n: int = 0,
    failed: int = 0,
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/projects", status_code=302)

    name = unicodedata.normalize("NFC", name)
    vault = get_vault_path()
    entry = find_project(vault, name)
    if entry is None:
        return RedirectResponse("/bridge/projects?err=missing", status_code=303)
    if _is_podcast(entry) and not entry.episode and not entry.episode_link:
        _auto_link(vault, list_projects(vault))
        entry = find_project(vault, name) or entry

    all_tasks = WeeklyIndexer(vault).read_tasks()
    members = tasks_for(entry.name, all_tasks)
    actual = _actual_by_slug(vault, members)
    view = _project_view(entry, members, actual)

    # Attach picker: every OPEN task that isn't already a member. Tasks belonging
    # to another project stay selectable but carry their owner's name, so moving
    # one is a deliberate act rather than an accident (修修 2026-09-10).
    member_slugs = {t.slug for t in members}
    candidates = [
        {"slug": t.slug, "name": t.name or t.title, "owner": t.project}
        for t in all_tasks
        if not t.done and t.slug not in member_slugs
    ]
    candidates.sort(key=lambda c: (bool(c["owner"]), c["name"]))

    # `n` = succeeded, `failed` = did not. Reported separately so an all-failed
    # batch can never render as "部分成功" (review 2026-09-10).
    saved_msg = error_msg_extra = None
    if saved == "attached":
        if n and failed:
            saved_msg = (
                f"已加入 {n} 個任務；{failed} 個失敗（檔名衝突或已在 Obsidian 改名／移動）。"
            )
        elif n:
            saved_msg = f"已把 {n} 個任務加入這個專案。"
        elif failed:
            error_msg_extra = (
                f"{failed} 個任務都沒有加入成功"
                f"（檔名衝突或已在 Obsidian 改名／移動）——這個專案沒有變動。"
            )

    # 產出區：podcast 專案一律出現（還沒連結集數時給一個選單），其他專案有連結才出現。
    show_deliverables = entry.kind == "podcast" or bool(entry.episode)
    deliverables = (
        episode_deliverables.for_project(entry.episode, vault=vault) if entry.episode else None
    )
    # 集數選單只在還沒連結時出現（連好之後不在頁面上換——修修 2026-12-05）。
    episode_choices: list[str] = []
    episode_suggest = ""
    if show_deliverables and not entry.episode:
        episode_choices = episode_deliverables.list_episode_folders(
            episode_deliverables.episodes_root()
        )
        if entry.episode_link != "off":  # 解除過的那一集不再預選，免得一按又連回去
            episode_suggest = episode_deliverables.suggest_episode(entry.name, episode_choices)
    if saved == "episode":
        saved_msg = f"已連結集數「{entry.episode}」。" if entry.episode else "已解除集數連結。"

    return _templates.TemplateResponse(
        request,
        "projects/detail.html",
        {
            "p": view,
            "episode": entry.episode,
            "episode_auto": bool(entry.episode) and entry.episode_link == "auto",
            "show_deliverables": show_deliverables,
            "deliverables": deliverables,
            "comment_dm": _comment_dm(deliverables),
            "episode_choices": episode_choices,
            "episode_suggest": episode_suggest,
            "mark_labels": episode_deliverables.MARK_KEYS,
            "candidates": candidates,
            "notes_html": render_markdown(entry.body) if entry.body else "",
            "error_msg": (_ERRORS.get(err) if err else None) or error_msg_extra,
            "saved_msg": saved_msg,
            "asset_version": _SHOSHO_ASSET_VERSION,
        },
    )


@page_router.post("/projects/{name}/attach")
async def project_attach_tasks(
    name: str,
    task: list[str] = Form(default=[]),
    nakama_auth: str | None = Cookie(None),
):
    """Bulk-assign existing tasks into this project (修修 2026-09-10).

    Each pick goes through the ordinary ``reassign_task_project`` path so the
    filename prefix, ``projects:`` frontmatter and any linked calendar event
    titles all stay in step — one rule, not a second bulk-only code path.
    Failures are counted and reported rather than aborting the whole batch.
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/projects", status_code=302)
    name = unicodedata.normalize("NFC", name)
    back = f"/bridge/projects/{quote(name)}"

    # A missing project is the more fundamental failure — report it even when the
    # selection is also empty, so the redirect lands somewhere that exists.
    if find_project(get_vault_path(), name) is None:
        return RedirectResponse("/bridge/projects?err=missing", status_code=303)
    picks = [t.strip() for t in task if t and t.strip()]
    if not picks:
        return RedirectResponse(f"{back}?err=attach_none", status_code=303)

    ok = failed = 0
    for slug in picks:
        try:
            reassign_task_project(vault_root=get_vault_path(), task_slug=slug, project_slug=name)
            ok += 1
        except (ProjectWriteError, OSError):
            logger.exception("attach failed: %s → %s", slug, name)
            failed += 1
    return RedirectResponse(f"{back}?saved=attached&n={ok}&failed={failed}", status_code=303)


@page_router.post("/projects/{name}/episode")
async def project_link_episode(
    name: str,
    episode: str = Form(""),
    nakama_auth: str | None = Cookie(None),
):
    """把 podcast 專案連到它的集數資料夾（寫 ``episode:`` frontmatter）。空字串＝解除，
    解除後不再自動連。

    這台 Bridge 看得到集數根目錄時，先確認資料夾真的在——選單選錯字會讓產出區
    整片讀不到；看不到根目錄（VPS）就只驗名字形狀，照寫。"""
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/projects", status_code=302)
    name = unicodedata.normalize("NFC", name)
    episode = unicodedata.normalize("NFC", episode).strip()
    back = f"/bridge/projects/{quote(name)}"
    root = episode_deliverables.episodes_root()
    if (
        episode
        and root is not None
        and root.is_dir()
        and episode_deliverables.resolve_episode_dir(root, episode) is None
    ):
        return RedirectResponse(f"{back}?err=episode", status_code=303)
    try:
        set_project_episode(get_vault_path(), name, episode)
    except ProjectError as e:
        code = e.code if e.code == "missing" else "episode"
        return RedirectResponse(f"{back}?err={code}", status_code=303)
    logger.info("project episode linked: %s → %r", name, episode)
    return RedirectResponse(f"{back}?saved=episode#deliverables", status_code=303)


@page_router.post("/projects/{name}/mark")
async def project_mark_deliverable(
    name: str,
    key: str = Form(""),
    done: int = Form(1),
    nakama_auth: str | None = Cookie(None),
):
    """Spotify、FB 宣傳貼文沒有發布 API：修修自己發完，在產出列上按一下記下來。"""
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/projects", status_code=302)
    name = unicodedata.normalize("NFC", name)
    back = f"/bridge/projects/{quote(name)}"
    entry = find_project(get_vault_path(), name)
    if entry is None:
        return RedirectResponse("/bridge/projects?err=missing", status_code=303)
    episode_dir = episode_deliverables.resolve_episode_dir(
        episode_deliverables.episodes_root(), entry.episode
    )
    if episode_dir is None or key not in episode_deliverables.MARK_KEYS:
        return RedirectResponse(f"{back}?err=mark", status_code=303)
    try:
        episode_deliverables.write_mark(episode_dir, key, bool(done))
    except OSError:
        logger.exception("mark failed: %s %s", episode_dir, key)
        return RedirectResponse(f"{back}?err=mark", status_code=303)
    return RedirectResponse(f"{back}#deliverables", status_code=303)


@page_router.post("/projects/{name}/export-full")
async def project_export_full(
    name: str,
    nakama_auth: str | None = Cookie(None),
):
    """工作台「用 Resolve 輸出完整版」：定稿後完整版還沒輸出時的那顆按鈕（按之前已確認）。

    跟看成片頁的「輸出 N 支成品」同一套背景輸出；輸出好就登錄、套上已選的標題封面。
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/projects", status_code=302)
    acceptance.refuse("用 Resolve 輸出影片")
    name = unicodedata.normalize("NFC", name)
    back = f"/bridge/projects/{quote(name)}"
    entry = find_project(get_vault_path(), name)
    if entry is None:
        return RedirectResponse("/bridge/projects?err=missing", status_code=303)
    episode_dir = episode_deliverables.resolve_episode_dir(
        episode_deliverables.episodes_root(), entry.episode
    )
    if episode_dir is None:
        return RedirectResponse(f"{back}?err=mark", status_code=303)
    if not episode_deliverables._master_sealed(episode_dir):
        raise HTTPException(status_code=409, detail="完整版還沒定稿，沒有東西可以輸出")
    from thousand_sunny.routers import highlight_review

    highlight_review.start_export_batch(episode_dir, "full", [FULL_CUT_ID])
    return RedirectResponse(f"{back}#dl-full-youtube", status_code=303)


@page_router.post("/projects/{name}/task/{slug}/done")
async def project_task_done(
    name: str,
    slug: str,
    done: int = Form(0),  # 1 = mark done, 0 = re-open
    nakama_auth: str | None = Cookie(None),
):
    """Tick a task off without leaving the project page (修修 2026-09-10).

    Delegates to the SAME ``weekly_writer.set_task_done`` the Weekly dashboard's
    checkbox uses, so a task ticked here mirrors down to its ``plan[]`` day slices
    exactly as it would there — one rule, not a project-page-only variant.
    """
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/projects", status_code=302)
    name = unicodedata.normalize("NFC", name)
    back = f"/bridge/projects/{quote(name)}"
    try:
        set_task_done(get_vault_path(), unicodedata.normalize("NFC", slug), bool(done))
    except TaskNotFoundError:
        return RedirectResponse(f"{back}?err=task", status_code=303)
    except WeeklyWriteError:
        logger.exception("project_task_done failed: %s", slug)
        return RedirectResponse(f"{back}?err=task", status_code=303)
    return RedirectResponse(f"{back}#task-{quote(slug)}", status_code=303)


@page_router.post("/projects/{name}/delete")
async def project_delete(
    name: str,
    nakama_auth: str | None = Cookie(None),
):
    """刪除專案 (修修 2026-11-12)：連同所有成員任務一起移到資源回收筒。

    Tasks go first, each through the same ``delete_task`` the task page uses
    (linked Google Calendar events are cancelled). If any task survives, the
    project file is kept so the leftovers still have a home and the page can
    say what went wrong — never a half-deleted project with orphaned tasks."""
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/projects", status_code=302)
    name = unicodedata.normalize("NFC", name)
    vault = get_vault_path()
    entry = find_project(vault, name)
    if entry is None:
        return RedirectResponse("/bridge/projects?err=missing", status_code=303)

    members = tasks_for(entry.name, WeeklyIndexer(vault).read_tasks())
    left = [t.slug for t in members if not delete_task(vault, t.slug)]
    if left:
        logger.warning("project_delete: %s kept, %d task(s) not removed: %s", name, len(left), left)
        return RedirectResponse(
            f"/bridge/projects/{quote(name)}?err=delete_failed", status_code=303
        )
    try:
        delete_project_file(vault, entry.name)
    except ProjectError as e:
        return RedirectResponse(f"/bridge/projects/{quote(name)}?err={e.code}", status_code=303)
    logger.info("project deleted: %s (%d tasks)", name, len(members))
    return RedirectResponse(
        f"/bridge/projects?deleted={quote(name)}&n={len(members)}", status_code=303
    )


@page_router.post("/projects/{name}/status")
async def project_status(
    name: str,
    status: str = Form(...),
    nakama_auth: str | None = Cookie(None),
):
    if not check_auth(nakama_auth):
        return RedirectResponse("/login?next=/bridge/projects", status_code=302)
    name = unicodedata.normalize("NFC", name)
    try:
        set_project_status(get_vault_path(), name, status)
    except ProjectError:
        return RedirectResponse("/bridge/projects?err=missing", status_code=303)
    return RedirectResponse(f"/bridge/projects/{quote(name)}", status_code=303)
