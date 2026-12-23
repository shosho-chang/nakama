"""Franky CLI entry point.

Usage:
    python -m agents.franky              # legacy weekly report (backward-compat for current cron)
    python -m agents.franky health       # Slice 1: run one health-check tick + dispatch alerts
    python -m agents.franky alert --test # Slice 2: send a test alert through the router
    python -m agents.franky backup-verify  # Slice 2: verify R2 daily snapshot
    python -m agents.franky digest       # Slice 3: weekly digest (5-section Slack DM)
    python -m agents.franky anomaly      # Phase 5B-3: 15-min anomaly daemon tick
    python -m agents.franky gsc-daily    # ADR-008 Phase 2a-min: daily 7-day GSC pull → state.db
    python -m agents.franky synthesis    # ADR-023 §7 S3: weekly synthesis → proposal inbox
    python -m agents.franky retrospective  # ADR-023 §7 S4: monthly retrospective
    python -m agents.franky rental-watch   # 2026-10-23: 租屋物件追蹤 → Slack DM
    python -m agents.franky home-watch     # 2026-12-03: 買屋物件追蹤 → Slack DM

The default (no-subcommand) path preserves existing cron behavior until Slice 3 flips
the default to the new digest. See ADR-007 §11 for the module layout plan.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone

# Windows cp1252 stdout 無法印中文 — 統一 UTF-8（feedback_windows_stdout_utf8）.
# Must run before imports that build module-level loggers (StreamHandler
# captures sys.stdout at attach time).
from shared.log import force_utf8_console

force_utf8_console()

from shared.heartbeat import record_failure, record_success  # noqa: E402

# Phase 5B-2 — heartbeat keys consumed by probe_cron_freshness via CRON_SCHEDULES.
# Stable across releases (changing breaks the probe's prior-state continuity).
_JOB_NAME_BACKUP_VERIFY = "franky-r2-backup-verify"
_JOB_NAME_DIGEST = "franky-weekly-report"
_JOB_NAME_NEWS = "franky-news-digest"
_JOB_NAME_ANOMALY = "nakama-anomaly-daemon"
_JOB_NAME_GSC_DAILY = "franky-gsc-daily"
_JOB_NAME_SYNTHESIS = "franky-news-synthesis"
_JOB_NAME_RETROSPECTIVE = "franky-news-retrospective"
_JOB_NAME_CAL_RECONCILE = "franky-calendar-reconcile"
_JOB_NAME_TASK_ARCHIVE = "franky-task-archive"
_JOB_NAME_RENTAL_WATCH = "franky-rental-watch"
_JOB_NAME_HOME_WATCH = "franky-home-watch"


def _cmd_health(_args: argparse.Namespace) -> int:
    from agents.franky.alert_router import make_default_sink
    from agents.franky.health_check import run_once

    sink = make_default_sink()
    result = run_once(alert_sink=sink)
    summary = {
        "operation_id": result["operation_id"],
        "duration_ms": result["duration_ms"],
        "probes": [
            {
                "target": p.target,
                "status": p.status,
                "latency_ms": p.latency_ms,
                "error": p.error,
            }
            for p in result["probes"]
        ],
        "alerts": [
            {
                "rule_id": a.rule_id,
                "severity": a.severity,
                "dedup_key": a.dedup_key,
            }
            for a in result["alerts"]
        ],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _cmd_alert(args: argparse.Namespace) -> int:
    """Test path — send a synthetic AlertV1 through the router to verify Slack wiring."""
    if not getattr(args, "test", False):
        print("Run `python -m agents.franky alert --test` to send a test alert.", file=sys.stderr)
        return 2

    import uuid

    from agents.franky.alert_router import dispatch
    from agents.franky.slack_bot import FrankySlackBot
    from shared.schemas.franky import AlertV1

    alert = AlertV1(
        rule_id="franky_alert_self_test",
        severity="info",
        title="Franky self-test",
        message="If you can read this in Slack, alert_router + slack_bot are wired correctly.",
        fired_at=datetime.now(timezone.utc),
        dedup_key=f"franky_alert_self_test_{uuid.uuid4().hex[:8]}",
        dedup_window_seconds=60,
        operation_id=f"op_{uuid.uuid4().hex[:8]}",
        context={"mode": "self_test"},
    )
    result = dispatch(alert, slack_bot=FrankySlackBot.from_env())
    print(json.dumps({"alert_rule": alert.rule_id, **result}, ensure_ascii=False, indent=2))
    return 0


def _cmd_backup_verify(_args: argparse.Namespace) -> int:
    from agents.franky.alert_router import make_default_sink
    from agents.franky.r2_backup_verify import verify_all_prefixes

    try:
        results = verify_all_prefixes()
    except Exception as exc:
        record_failure(_JOB_NAME_BACKUP_VERIFY, f"{type(exc).__name__}: {exc}"[:200])
        raise

    summary = [
        {
            "prefix": r["prefix"],
            "operation_id": r["operation_id"],
            "status": r["status"],
            "detail": r["detail"],
            "alert_emitted": r["alert"] is not None,
        }
        for r in results
    ]
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    # Dispatch any critical alerts through the normal router (per-prefix dedup + Slack)
    sink = make_default_sink()
    for r in results:
        if r["alert"] is not None:
            sink(r["alert"])
    # The cron itself succeeded (it ran and produced a verdict, possibly emitting an
    # alert about the *backed-up data* being stale). probe_cron_freshness watches the
    # cron's liveness; the backup-content alert path is probe_r2_backup_nakama's job.
    record_success(_JOB_NAME_BACKUP_VERIFY)
    # Exit 0 on ok/too-early-fail; exit 1 only if any prefix emitted Critical alert
    return 1 if any(r["alert"] is not None for r in results) else 0


def _cmd_digest(_args: argparse.Namespace) -> int:
    from agents.franky.weekly_digest import send_digest

    try:
        result = send_digest()
    except Exception as exc:
        record_failure(_JOB_NAME_DIGEST, f"{type(exc).__name__}: {exc}"[:200])
        raise
    print(json.dumps(result, ensure_ascii=False, indent=2))
    record_success(_JOB_NAME_DIGEST)
    return 0


def _cmd_news(args: argparse.Namespace) -> int:
    """Slice A: AI ecosystem daily digest from official blogs."""
    from agents.franky.news_digest import run_news_digest

    dry_run = getattr(args, "dry_run", False)
    try:
        summary = run_news_digest(
            dry_run=dry_run,
            no_publish=getattr(args, "no_publish", False),
        )
    except Exception as exc:
        # dry-run is manual / ad-hoc — recording its failures would corrupt the
        # cron staleness signal. Only the production path emits heartbeats.
        if not dry_run:
            record_failure(_JOB_NAME_NEWS, f"{type(exc).__name__}: {exc}"[:200])
        raise
    print(summary)
    if not dry_run:
        record_success(_JOB_NAME_NEWS)
    return 0


def _cmd_anomaly(_args: argparse.Namespace) -> int:
    """Phase 5B-3 — one anomaly daemon tick (cost / latency / error rate / cron cluster).

    ``run_once`` itself records ``record_success`` on the happy path; the
    outer ``record_failure`` here only fires if the daemon crashed before
    completing (e.g. SQLite locked, disk full). Per-check exception
    isolation lives inside ``run_once``.
    """
    from agents.franky.anomaly_daemon import run_once

    try:
        anomalies = run_once()
    except Exception as exc:
        record_failure(_JOB_NAME_ANOMALY, f"{type(exc).__name__}: {exc}"[:200])
        raise
    summary = {
        "count": len(anomalies),
        "anomalies": [
            {
                "metric": a.metric,
                "target": a.target,
                "current": a.current,
                "baseline_mean": a.baseline_mean,
                "baseline_stddev": a.baseline_stddev,
                "sample_size": a.sample_size,
            }
            for a in anomalies
        ],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _cmd_gsc_daily(args: argparse.Namespace) -> int:
    """ADR-008 Phase 2a-min — daily 7-day GSC pull → state.db gsc_rows.

    Heartbeats: success on every non-fail verdict (skipped is fine — env not
    yet provisioned is a config gap, not a cron-stuck signal). Failure
    heartbeat fires only when the cron itself crashed or ``status='fail'``
    (all keywords failed) so probe_cron_freshness doesn't false-positive
    during early bring-up.
    """
    from agents.franky.jobs.gsc_daily import run_once

    dry_run = getattr(args, "dry_run", False)
    try:
        result = run_once(dry_run=dry_run)
    except Exception as exc:
        if not dry_run:
            record_failure(_JOB_NAME_GSC_DAILY, f"{type(exc).__name__}: {exc}"[:200])
        raise

    print(json.dumps(result.to_summary_dict(), ensure_ascii=False, indent=2))

    if dry_run:
        return 0
    if result.status == "fail":
        record_failure(_JOB_NAME_GSC_DAILY, result.detail[:200])
        return 1
    record_success(_JOB_NAME_GSC_DAILY)
    return 0


def _cmd_calendar_reconcile(args: argparse.Namespace) -> int:
    """N543 — daily task ↔ Google Calendar drift sweep. Auto-links the unambiguous
    unlinked tasks and Slacks 修修 a report on any drift/repair. Heartbeat: success on
    every non-crash run (finding drift is a healthy detection, not a cron failure)."""
    from agents.franky.jobs.calendar_reconcile_daily import run_once

    dry_run = getattr(args, "dry_run", False)
    no_publish = getattr(args, "no_publish", False)
    slack_bot = None
    if not dry_run and not no_publish:
        from agents.franky.slack_bot import FrankySlackBot

        slack_bot = FrankySlackBot.from_env()
    try:
        result = run_once(dry_run=dry_run, slack_bot=slack_bot)
    except Exception as exc:
        if not dry_run:
            record_failure(_JOB_NAME_CAL_RECONCILE, f"{type(exc).__name__}: {exc}"[:200])
        raise

    print(json.dumps(result.to_summary_dict(), ensure_ascii=False, indent=2))
    if not dry_run:
        record_success(_JOB_NAME_CAL_RECONCILE)
    return 0


def _cmd_task_archive(args: argparse.Namespace) -> int:
    """修修 2026-07-29 裁決 — done task 完成滿 14 天收進 TaskNotes/Archive/。
    對齊 TaskNotes plugin 歸檔慣例（同資料夾、搬移語義）。Heartbeat: 非 crash 即成功。"""
    from agents.franky.jobs.task_archive_daily import run_once

    dry_run = getattr(args, "dry_run", False)
    no_publish = getattr(args, "no_publish", False)
    slack_bot = None
    if not dry_run and not no_publish:
        from agents.franky.slack_bot import FrankySlackBot

        slack_bot = FrankySlackBot.from_env()
    try:
        result = run_once(dry_run=dry_run, slack_bot=slack_bot)
    except Exception as exc:
        if not dry_run:
            record_failure(_JOB_NAME_TASK_ARCHIVE, f"{type(exc).__name__}: {exc}"[:200])
        raise

    print(json.dumps(result.to_summary_dict(), ensure_ascii=False, indent=2))
    if not dry_run:
        record_success(_JOB_NAME_TASK_ARCHIVE)
    return 0


def _cmd_rental_watch(args: argparse.Namespace) -> int:
    """修修 2026-10-23 — 錄音室搬遷找物件：每小時掃三站，新物件／降價 DM。
    Heartbeat: 非 crash 即成功（單一站抓不到會在 run_once 內累計、連 3 次才 DM）。"""
    from agents.franky.jobs.rental_watch import run_once

    dry_run = getattr(args, "dry_run", False)
    no_publish = getattr(args, "no_publish", False)
    slack_bot = None
    if not dry_run and not no_publish:
        from agents.franky.slack_bot import FrankySlackBot

        slack_bot = FrankySlackBot.from_env()
    try:
        result = run_once(dry_run=dry_run, slack_bot=slack_bot)
    except Exception as exc:
        if not dry_run:
            record_failure(_JOB_NAME_RENTAL_WATCH, f"{type(exc).__name__}: {exc}"[:200])
        raise

    print(json.dumps(result.to_summary_dict(), ensure_ascii=False, indent=2))
    if not dry_run:
        record_success(_JOB_NAME_RENTAL_WATCH)
    return 0


def _cmd_home_watch(args: argparse.Namespace) -> int:
    """修修 2026-12-03 — 明年／後年買新家：每天兩輪掃六站，新物件／降價 DM。
    Heartbeat: 非 crash 即成功（單一站抓不到會在 run_once 內累計、連 2 輪才 DM）。"""
    from agents.franky.jobs.home_watch import run_once

    dry_run = getattr(args, "dry_run", False)
    no_publish = getattr(args, "no_publish", False)
    slack_bot = None
    if not dry_run and not no_publish:
        from agents.franky.slack_bot import FrankySlackBot

        slack_bot = FrankySlackBot.from_env()
    try:
        result = run_once(dry_run=dry_run, slack_bot=slack_bot)
    except Exception as exc:
        if not dry_run:
            record_failure(_JOB_NAME_HOME_WATCH, f"{type(exc).__name__}: {exc}"[:200])
        raise

    print(json.dumps(result.to_summary_dict(), ensure_ascii=False, indent=2))
    if not dry_run:
        record_success(_JOB_NAME_HOME_WATCH)
    return 0


def _cmd_synthesis(args: argparse.Namespace) -> int:
    """ADR-023 §7 S3 — weekly synthesis → two-stage proposal inbox."""
    from agents.franky.news_synthesis import _re_scan_and_promote_page, run_synthesis

    if getattr(args, "re_scan_promotions", False):
        target = getattr(args, "page", None)
        if not target:
            print(
                "--re-scan-promotions requires --page <vault-page-path>",
                file=__import__("sys").stderr,
            )
            return 2
        _re_scan_and_promote_page(target)
        return 0

    dry_run = getattr(args, "dry_run", False)
    try:
        summary = run_synthesis(
            dry_run=dry_run,
            no_publish=getattr(args, "no_publish", False),
        )
    except Exception as exc:
        if not dry_run:
            record_failure(_JOB_NAME_SYNTHESIS, f"{type(exc).__name__}: {exc}"[:200])
        raise
    print(summary)
    if not dry_run:
        record_success(_JOB_NAME_SYNTHESIS)
    return 0


def _cmd_retrospective(args: argparse.Namespace) -> int:
    """ADR-023 §7 S4 — monthly retrospective → metric_type 三類處理 + vault + Slack."""
    from agents.franky.news_retrospective import run_retrospective

    dry_run = getattr(args, "dry_run", False)
    try:
        summary = run_retrospective(
            dry_run=dry_run,
            no_publish=getattr(args, "no_publish", False),
        )
    except Exception as exc:
        if not dry_run:
            record_failure(_JOB_NAME_RETROSPECTIVE, f"{type(exc).__name__}: {exc}"[:200])
        raise
    print(summary)
    if not dry_run:
        record_success(_JOB_NAME_RETROSPECTIVE)
    return 0


def _cmd_legacy_weekly(_args: argparse.Namespace) -> int:
    """Backward-compat: the current VPS cron still runs `python -m agents.franky` without args."""
    from agents.franky.agent import FrankyAgent

    FrankyAgent().execute()
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agents.franky", description="Franky maintenance agent")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("health", help="Run one health-check tick (Slice 1+2)")
    alert = sub.add_parser("alert", help="Alert router self-test (Slice 2)")
    alert.add_argument(
        "--test",
        action="store_true",
        help="Send a synthetic info alert through the router (verifies Slack wiring).",
    )
    sub.add_parser("backup-verify", help="Verify R2 daily backup (Slice 2)")
    sub.add_parser("digest", help="Send weekly digest to Slack DM (Slice 3)")
    sub.add_parser("anomaly", help="Phase 5B-3: anomaly daemon tick (cron every 15 min)")
    news = sub.add_parser("news", help="AI ecosystem daily digest (Slice A: official blogs)")
    news.add_argument(
        "--dry-run",
        action="store_true",
        help="Run pipeline without writing vault, sending Slack, or persisting state.",
    )
    news.add_argument(
        "--no-publish",
        action="store_true",
        help="Write vault digest but skip Slack DM (dev use).",
    )
    gsc = sub.add_parser(
        "gsc-daily", help="ADR-008 Phase 2a-min: daily 7-day GSC pull → state.db gsc_rows"
    )
    gsc.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse keywords + compute window only; no GSC API call, no DB write.",
    )
    cal = sub.add_parser(
        "calendar-reconcile",
        help="N543: daily task ↔ Google Calendar drift sweep (auto-link + Slack report)",
    )
    cal.add_argument(
        "--dry-run",
        action="store_true",
        help="Audit only — no vault writes, no Slack.",
    )
    cal.add_argument(
        "--no-publish",
        action="store_true",
        help="Auto-link drift but skip the Slack report (dev use).",
    )
    tarch = sub.add_parser(
        "task-archive",
        help="修修 2026-07-29: done task 完成滿 14 天 → TaskNotes/Archive/（+ Slack 摘要）",
    )
    tarch.add_argument(
        "--dry-run",
        action="store_true",
        help="盤點 only — 不搬檔、不發 Slack。",
    )
    tarch.add_argument(
        "--no-publish",
        action="store_true",
        help="搬檔但不發 Slack 摘要（dev use）。",
    )
    rental = sub.add_parser(
        "rental-watch",
        help="2026-10-23: 租屋物件追蹤 — 591／信義／好房網新物件與降價 → Slack DM",
    )
    rental.add_argument(
        "--dry-run",
        action="store_true",
        help="只抓資料印出 — 不寫 DB、不發 Slack。",
    )
    rental.add_argument(
        "--no-publish",
        action="store_true",
        help="寫 DB 但不發 Slack（dev use）。",
    )
    home = sub.add_parser(
        "home-watch",
        help="2026-12-03: 買屋物件追蹤 — 六家房仲網站新物件與降價 → Slack DM",
    )
    home.add_argument(
        "--dry-run",
        action="store_true",
        help="只抓列表印出 — 不寫 DB、不發 Slack、不抓詳細頁。",
    )
    home.add_argument(
        "--no-publish",
        action="store_true",
        help="寫 DB 但不發 Slack（dev use）。",
    )
    synthesis = sub.add_parser(
        "synthesis",
        help="ADR-023 §7 S3: weekly synthesis → two-stage proposal inbox (週日 22:00)",
    )
    synthesis.add_argument(
        "--dry-run",
        action="store_true",
        help="Run pipeline without writing vault, DB insert, or Slack DM.",
    )
    synthesis.add_argument(
        "--no-publish",
        action="store_true",
        help="Write vault + DB but skip Slack DM.",
    )
    synthesis.add_argument(
        "--re-scan-promotions",
        action="store_true",
        help="Scan a Weekly vault page for promote=true candidates and open GH issues.",
    )
    synthesis.add_argument(
        "--page",
        metavar="PATH",
        help="Path to vault page for --re-scan-promotions.",
    )
    retro = sub.add_parser(
        "retrospective",
        help="ADR-023 §7 S4: monthly retrospective — metric_type 三類處理 (月底最後週日 22:00)",
    )
    retro.add_argument(
        "--dry-run",
        action="store_true",
        help="Run pipeline without writing vault, DB updates, or Slack DM.",
    )
    retro.add_argument(
        "--no-publish",
        action="store_true",
        help="Write vault but skip Slack DM.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    # Must run before any subcommand reads env (e.g. SlackBot.from_env in make_default_sink).
    # Other agents trigger this indirectly via get_db_path(); Franky can send an alert
    # without touching the DB first, so we load explicitly here.
    from shared.config import load_config

    load_config()

    parser = _build_parser()
    args = parser.parse_args(argv)

    dispatch = {
        "health": _cmd_health,
        "alert": _cmd_alert,
        "backup-verify": _cmd_backup_verify,
        "digest": _cmd_digest,
        "news": _cmd_news,
        "anomaly": _cmd_anomaly,
        "gsc-daily": _cmd_gsc_daily,
        "calendar-reconcile": _cmd_calendar_reconcile,
        "task-archive": _cmd_task_archive,
        "rental-watch": _cmd_rental_watch,
        "home-watch": _cmd_home_watch,
        "synthesis": _cmd_synthesis,
        "retrospective": _cmd_retrospective,
    }
    handler = dispatch.get(args.command, _cmd_legacy_weekly)
    return handler(args)


if __name__ == "__main__":
    from shared.llm_context import set_runtime_group

    set_runtime_group("cron")  # ADR-070：VPS cron 入口（S1b 依這個值切 L1）
    sys.exit(main())
