"""Thousand Sunny — Nakama web server entry point."""

import os
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

# Windows uvicorn inherits cp1252 stdout/stderr → any 中文 log message would
# raise UnicodeEncodeError per-record (logging then floods stderr with stack
# traces and silently drops the message). Force UTF-8 BEFORE any router
# import — routers create module-level loggers via shared.log.get_logger,
# which captures sys.stdout at handler-attach time.
from shared.log import force_utf8_console, get_logger

force_utf8_console()

# `.env` must be in os.environ BEFORE any router import: auth reads its config at
# import time, and `_episode_dir` reads PODCAST_EPISODES_ROOT straight from the
# environment. Relying on the launcher to inject it (`uvicorn --env-file`) meant a
# Bridge started without that flag answered「PODCAST_EPISODES_ROOT 未設定」to every
# packaging approval — the same app served two ports with different behaviour.
# `load_config` walks up to the repo-level `.env`, so this also works from a
# worktree, which a bare `Path(__file__).parent.parent / ".env"` would not.
from shared.config import load_config  # noqa: E402
from shared.llm_context import set_runtime_group  # noqa: E402

load_config()

from thousand_sunny.middleware.csp import add_csp_middleware  # noqa: E402
from thousand_sunny.preflight import run_preflight  # noqa: E402
from thousand_sunny.promotion_wiring import (  # noqa: E402
    load_promotion_wiring_config,
    wire_promotion_surfaces,
)
from thousand_sunny.routers import (  # noqa: E402
    architecture,
    auth,
    bridge,
    bridge_digests,
    bridge_models,
    bridge_projects,
    bridge_rental,
    bridge_weekly,
    bridge_zoro,
    brook,
    carousel_review,
    centaur_zettel,
    crew,
    focus_music,
    franky,
    highlight_review,
    ig_stories,
    inventory,
    kb_review,
    llm_lane,
    packaging,
    podcast_pipeline,
    progress,
    promotion_review,
    publish_review,
    publish_schedule,
    repurpose,
    social_cover,
    social_post_review,
    video_plan,
    writing_assist,
    youtube_packaging,
    zoro,
)

_logger = get_logger("nakama.web.app")


# ── ADR-024 Promotion wiring (N518a-b / issue #540) ─────────────────────────
#
# The env → adapter → service injection plumbing lives in
# ``thousand_sunny.promotion_wiring`` (extracted from this file in N518b
# C2 carry-over). ``app.py`` only owns route inclusion, middleware setup,
# and the FastAPI lifespan that triggers the wiring.


def _serving_for_real() -> bool:
    """這個 process 是真的在服務，還是只是有人把 app 拉起來看看？

    測試會用 TestClient 驅動 lifespan，而 `.env` 裡 `NAKAMA_CAROUSEL_AUTORUN=1`、
    `PODCAST_EPISODES_ROOT=G:/Footages` 都是**真的**。沒有這道閘，跑一次測試就會
    去掃 footage 磁碟，甚至真的認領一張 queued 修正單開 Chrome 出圖——那是拿
    production 的工作單餵測試。開機掃孤兒是伺服器的職責，不是「有人 import 了
    這個模組」的職責。
    """
    return "pytest" not in sys.modules and "PYTEST_CURRENT_TEST" not in os.environ


def _carousel_sweep_body() -> None:
    from thousand_sunny.routers.carousel_review import run_queued_autorun_sweep

    try:
        run_queued_autorun_sweep()
    except Exception:  # noqa: BLE001 — 背景執行緒不能把例外丟進虛空
        _logger.exception("carousel autorun sweep crashed")


def _start_carousel_autorun_sweep() -> None:
    """開機撿一次 carousel 孤兒修正單（見 `carousel_review.sweep_queued_autorunnable_jobs`）。

    丟到 daemon thread：掃描本身很輕，但撿到的單會一路跑到出圖，那是分鐘級的，
    不能擋住 uvicorn 起來。autorun 關著時 sweep 自己會回空清單。
    """
    if not _serving_for_real():
        return
    threading.Thread(
        target=_carousel_sweep_body, name="carousel-autorun-sweep", daemon=True
    ).start()


def _start_youtube_status_checks() -> None:
    """每 30 分鐘問一次 YouTube：已上傳的影片公開了沒（只讀，見 `youtube_status`）。"""
    if not _serving_for_real():
        return
    from thousand_sunny.youtube_status import start_background_checks

    start_background_checks()


def _start_due_publish() -> None:
    """時間到了自己發 IG 圖卡、IG Reels（見 `due_publish`）；要設 NAKAMA_DUE_PUBLISH=1。"""
    if not _serving_for_real():
        return
    from thousand_sunny.due_publish import start_background

    start_background()


@asynccontextmanager
async def _lifespan(app_: FastAPI):
    """FastAPI lifespan that wires ADR-024 promotion surfaces at startup.

    Honours ``DISABLE_ROBIN=1`` (mirrors the existing routes-level guard
    below) — when set, the promotion services are NOT constructed and the
    routers fall through to their 503 default. The ``/`` redirect path
    elsewhere still works.

    Startup failures (missing ``VAULT_PATH``, unknown promotion
    mode, empty ``WEB_PASSWORD`` in production) propagate as ``RuntimeError``
    so uvicorn / systemd surface the crash to the operator (W4) — silent
    fallback would mask the misconfig.
    """
    # ADR-070：這個 process 是 Bridge（VPS 與桌機的 Thousand Sunny 都是）；S1c 依這個
    # 值把 Bridge 的 Claude 呼叫切到 L1。process 層級的值，所以在 lifespan 設就涵蓋所有 request。
    set_runtime_group("bridge")
    run_preflight()
    if not os.getenv("DISABLE_ROBIN"):
        config = load_promotion_wiring_config()
        wire_promotion_surfaces(config)
    _start_carousel_autorun_sweep()
    _start_youtube_status_checks()
    _start_due_publish()
    yield
    # No teardown wired in N518 — services hold no per-request state.


app = FastAPI(docs_url=None, redoc_url=None, lifespan=_lifespan)

# Reader CSP must be installed BEFORE routes so middleware wraps everything.
add_csp_middleware(app)

app.include_router(auth.router)
app.include_router(bridge.router)
app.include_router(bridge.page_router)
app.include_router(bridge_digests.page_router)
app.include_router(bridge_models.router)
app.include_router(llm_lane.router)
app.include_router(bridge_projects.page_router)
app.include_router(packaging.page_router)
app.include_router(youtube_packaging.page_router)
app.include_router(highlight_review.page_router)
app.include_router(video_plan.page_router)
app.include_router(carousel_review.page_router)
app.include_router(social_post_review.page_router)
app.include_router(social_cover.page_router)
app.include_router(ig_stories.page_router)
# /bridge/publish/schedule、/calendar、/time 要排在 publish_review 的 /bridge/publish/{episode} 前面
app.include_router(publish_schedule.page_router)
app.include_router(publish_review.page_router)
app.include_router(bridge_weekly.page_router)
app.include_router(focus_music.page_router)
app.include_router(bridge_zoro.page_router)
app.include_router(bridge_rental.page_router)
app.include_router(repurpose.page_router)
# Franky /healthz must be mounted unconditionally — UptimeRobot probes this regardless of
# DISABLE_ROBIN or any other feature flag (ADR-007 §2).
app.include_router(franky.router)
app.include_router(franky.page_router)

# /progress + /architecture are now cookie-authed internal Bridge docs
# (chassis nav, reachable via the Ops dropdown) — they redirect to /login
# when unauthenticated. /bridge/inventory (agent capability inventory) joins
# them. Their routers self-gate via check_auth; registration order is moot.
app.include_router(progress.router)
app.include_router(architecture.router)
app.include_router(inventory.page_router)
# /bridge/podcast-pipeline：Podcast 全流程圖＋開發進度（Ops 下拉，內容在
# docs/pages/podcast_pipeline.yaml 手工維護，走 docs 快速通道）。
app.include_router(podcast_pipeline.page_router)
# Public, indexable crew/system-architecture showcase (linked from shosho.tw).
app.include_router(crew.router)
# Public, indexable Centaur Zettelkasten methodology doc (shareable, iterated).
app.include_router(centaur_zettel.router)

# /static must mount unconditionally — public surfaces (/progress,
# /architecture) and every authenticated page pull /static/shosho/*.css +
# the bundled LINE Seed TW fonts, regardless of DISABLE_ROBIN.
_static_dir = Path(__file__).resolve().parent / "static"
if _static_dir.is_dir():
    app.mount(
        "/static",
        StaticFiles(directory=str(_static_dir)),
        name="static",
    )

# Favicon — browsers auto-request /favicon.ico from the root path. Serve the
# SVG file (modern browsers accept SVG content at the .ico URL, and the
# explicit <link rel="icon" type="image/svg+xml"> in page <head> takes
# precedence anyway). Orange lightning bolt matches --sho-accent.
_favicon_path = _static_dir / "favicon.svg"
if _favicon_path.is_file():

    @app.get("/favicon.ico", include_in_schema=False)
    async def _favicon() -> FileResponse:
        return FileResponse(_favicon_path, media_type="image/svg+xml")


# Robin（KB ingest + reader）僅本機執行，VPS 設 DISABLE_ROBIN=1 跳過
if not os.getenv("DISABLE_ROBIN"):
    from thousand_sunny.routers import books, robin

    app.include_router(robin.router)
    app.include_router(robin.robin_router)
    app.include_router(robin.legacy_router)
    app.include_router(books.router)
    app.include_router(books.legacy_router)
    # Centaur 每日回顧 Web UI + 開卡 endpoint (N523) — KB surface, vault-backed.
    app.include_router(kb_review.router)

    # foliate-js must be served from the same origin as /robin/books/* so
    # CSP ``script-src 'self'`` allows it. Mount the vendored submodule
    # under /vendor/foliate-js/ as static files. Missing dir (fresh
    # checkout forgot ``git submodule update --init``) → skip the mount
    # and log; the reader page will fail to load JS but /robin/books
    # library still works.
    _foliate_dir = Path(__file__).resolve().parent.parent / "vendor" / "foliate-js"
    if _foliate_dir.is_dir():
        app.mount(
            "/vendor/foliate-js",
            StaticFiles(directory=str(_foliate_dir)),
            name="foliate-js",
        )
else:

    @app.get("/")
    async def root_redirect():
        # Home = the weekly dashboard (修修's daily surface). Was /brook/handoff (the
        # Brook→Claude.ai context handoff), which is a niche tool, not a landing page.
        return RedirectResponse("/bridge/weekly", status_code=302)


app.include_router(zoro.router)
app.include_router(brook.router)

# Promotion Review UI (ADR-024 Slice 8 / issue #516). Production service
# wiring lives in the ``_lifespan`` context manager above (N518a / #540).
# Without DISABLE_ROBIN the lifespan calls ``set_service`` so requests are
# served. With DISABLE_ROBIN=1 the lifespan skips wiring and the routes
# fall through to their 503 default (which the VPS deployment expects).
# Tests reload the module to inject a fake service.
app.include_router(promotion_review.router)
app.include_router(promotion_review.legacy_router)

# Writing Assist scaffold (ADR-024 Slice 9 / issue #517). Same dependency-
# injection pattern as #516 — service wired by ``_lifespan`` above. The
# route NEVER composes prose — only renders scaffold structure; the surface
# enforces W1-W7 no-ghostwriting invariants.
app.include_router(writing_assist.router)
app.include_router(writing_assist.legacy_router)
