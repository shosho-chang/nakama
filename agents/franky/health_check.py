"""Franky health check — 5-min cron 的核心 probe 模組（ADR-007 §4）。

職責：
- 對 4 個 target 跑 probe（vps_resources / wp_shosho / wp_fleet / nakama_gateway）
- 維護 health_probe_state 表的 N-fail 計數器
- 連續 N 次（預設 3）fail 才推 AlertV1 給 alert_sink（Slice 2 接 alert_router）
- 從 fail → ok 過渡時推 resolved AlertV1（不 dedup，明確發一次「已恢復」）

設計原則（ADR-007 §4）：
- 此模組維護 N-fail 狀態，alert_router 是 stateless dedup
- 單次網路抖動不刷屏（threshold = 3）
- VPS 資源達門檻直接告警（不需連續 3 次，因為這是 sustained state）

執行方式：
    from agents.franky.health_check import run_once
    alerts = run_once(alert_sink=lambda a: print(a))
    # alerts 是該次 cron tick 推給 router 的所有 AlertV1（含升 / 降）

CLI: `python -m agents.franky health`
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

import httpx
import psutil

from shared.log import get_logger
from shared.r2_client import R2Client, R2Unavailable
from shared.schemas.franky import (
    DEFAULT_FAIL_THRESHOLD,
    AlertV1,
    HealthProbeV1,
    ProbeTarget,
)
from shared.state import _get_conn

logger = get_logger("nakama.franky.health_check")

# ---------------------------------------------------------------------------
# Thresholds（ADR-007 §8 Critical 條件）
# ---------------------------------------------------------------------------

VPS_DISK_CRITICAL_PCT: float = 95.0
VPS_DISK_WARNING_PCT: float = 85.0
VPS_RAM_CRITICAL_PCT: float = 95.0  # RAM full
VPS_SWAP_CRITICAL_PCT: float = 80.0  # swap > 80%
VPS_RAM_WARNING_PCT: float = 85.0  # warning level (Bridge dashboard)

# HTTP probe timeouts（reliability.md §7 — 本機 < 3s）
NAKAMA_PROBE_TIMEOUT_S: float = 3.0

# 預設本機 gateway URL；env override 讓 dev/CI 各自指向
DEFAULT_NAKAMA_HEALTHZ_URL: str = "http://127.0.0.1:8000/healthz"

# nakama-backup bucket freshness threshold. 超過此小時數 → sustained-state Critical（inline）。
# 預設 48h：Nakama state.db daily 04:00 Taipei 備份，48h 代表連兩日都沒跑就報警。
NAKAMA_BACKUP_STALE_THRESHOLD_HOURS: float = float(
    os.getenv("FRANKY_NAKAMA_BACKUP_STALE_HOURS", "48")
)

# Phase 5B — cron job heartbeat schedule registry.
# (job_name, expected_interval_minutes, grace_minutes)
# Probe alerts when last_success_at is older than (interval + grace).
#
# 嚴格規則：本 dict 的 entry 必須對應到實際呼叫 `shared.heartbeat.record_success(name)`
# 的生產 cron。否則 probe 永遠看到 hb=None 走「skipped」路徑，false-green。
# 已驗證有 caller 的 jobs（grep `record_success` 各 entry 點）：
#   - nakama-backup            (scripts/backup_nakama_state.py)
#   - nakama-backup-mirror     (scripts/mirror_backup_to_secondary.py)
#   - nakama-backup-integrity  (scripts/verify_backup_integrity.py)
#   - robin-pubmed-digest      (agents/robin/__main__.py via _run_pubmed_digest)
#   - robin-daily-review       (agents/robin/__main__.py via _run_daily_review)
#   - zoro-brainstorm-scout    (agents/zoro/__main__.py via _cmd_scout)
#   - franky-r2-backup-verify  (agents/franky/__main__.py via _cmd_backup_verify)
#   - franky-weekly-report     (agents/franky/__main__.py via _cmd_digest)
#   - franky-news-digest       (agents/franky/__main__.py via _cmd_news)
# 不 instrument 的 cron：
#   - franky-health-probe（self-deadlock：probe 是 franky cron 自己跑，永遠不會 stale。
#     liveness 由 external-uptime-probe 偵測。）
#   - external-uptime-probe（GH Actions runner 沒法直接 record_success；要 webhook
#     架構接收 ping，defer。）
#   - robin-ingest（manual file-watcher：missed run 不掉資料，operator 只是還沒丟
#     檔案到 inbox，alert 是 noise。）
#   - usopp（hourly）/ nami（daily 07:00）/ sanji — 手動或互動為主，未要求高 SLA。
#
# Grace 慣例：daily=60min（cover ad-hoc reboot / NTP drift），weekly=120min。
# Reviewer 過去抓到 5+5min 太緊（見 PR #170 review）— 寧可 grace 一小時換誤報少。
CRON_SCHEDULES: dict[str, tuple[int, int]] = {
    # name                          interval         grace
    "nakama-backup": (24 * 60, 60),  # daily 04:00
    "nakama-backup-mirror": (24 * 60, 60),  # daily 04:30
    "nakama-backup-integrity": (7 * 24 * 60, 120),  # weekly Sun 03:30
    "robin-pubmed-digest": (24 * 60, 60),  # daily 05:30
    "robin-daily-review": (24 * 60, 60),  # daily 05:15 — Centaur 每日回顧 cron
    "zoro-brainstorm-scout": (24 * 60, 60),  # daily 05:00
    "franky-r2-backup-verify": (24 * 60, 60),  # daily 03:30
    "franky-news-digest": (24 * 60, 60),  # daily 06:30
    "franky-weekly-report": (7 * 24 * 60, 120),  # weekly Mon 10:00
    "nakama-cleanup-logs": (24 * 60, 60),  # daily 04:00 — Phase 5C log retention
    "nakama-anomaly-daemon": (15, 5),  # */15 min — Phase 5B-3 anomaly daemon
}


AlertSink = Callable[[AlertV1], None]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso(now: datetime | None = None) -> str:
    return (now or _now()).isoformat()


def _new_operation_id() -> str:
    return f"op_{uuid.uuid4().hex[:8]}"


def _log_alert_only(alert: AlertV1) -> None:
    """Default sink — Slice 1 沒 alert_router，只 log。Slice 2 替換為真路由。"""
    logger.warning(
        "alert severity=%s rule=%s dedup=%s msg=%s op=%s",
        alert.severity,
        alert.rule_id,
        alert.dedup_key,
        alert.message,
        alert.operation_id,
    )


# ---------------------------------------------------------------------------
# Probe state machine — health_probe_state table
# ---------------------------------------------------------------------------


def _get_probe_state(target: ProbeTarget) -> dict[str, Any] | None:
    conn = _get_conn()
    row = conn.execute(
        "SELECT consecutive_fails, last_status, last_check_at, last_error "
        "FROM health_probe_state WHERE target = ?",
        (target,),
    ).fetchone()
    return dict(row) if row else None


def _upsert_probe_state(probe: HealthProbeV1, consecutive_fails: int) -> None:
    conn = _get_conn()
    conn.execute(
        """INSERT INTO health_probe_state
              (target, consecutive_fails, last_check_at, last_status, last_error)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(target) DO UPDATE SET
              consecutive_fails = excluded.consecutive_fails,
              last_check_at     = excluded.last_check_at,
              last_status       = excluded.last_status,
              last_error        = excluded.last_error""",
        (
            probe.target,
            consecutive_fails,
            probe.checked_at.isoformat(),
            probe.status,
            probe.error,
        ),
    )
    conn.commit()


def _record_and_maybe_alert(
    probe: HealthProbeV1,
    *,
    operation_id: str,
    alert_sink: AlertSink,
    fail_threshold: int = DEFAULT_FAIL_THRESHOLD,
    severity_on_threshold: str = "critical",
) -> AlertV1 | None:
    """Update health_probe_state and emit AlertV1 on threshold cross / recovery.

    Returns the AlertV1 emitted (if any), so the caller can collect them for the cron summary.
    """
    prev = _get_probe_state(probe.target)
    prev_fails: int = prev["consecutive_fails"] if prev else 0
    prev_status: str = prev["last_status"] if prev else "ok"

    if probe.status == "fail":
        new_fails = prev_fails + 1
        _upsert_probe_state(probe, new_fails)

        # 跨過門檻才升告警；超過門檻後不重複推（router 自己 dedup，但這樣連 router 都省了）
        if new_fails == fail_threshold:
            alert = AlertV1(
                rule_id=f"{probe.target}_unhealthy",
                severity=severity_on_threshold,  # type: ignore[arg-type]
                title=f"{probe.target} unhealthy",
                message=(
                    f"{probe.target} failed {new_fails} consecutive probes. "
                    f"Last error: {probe.error or 'unknown'}"
                ),
                fired_at=probe.checked_at,
                dedup_key=f"{probe.target}_unhealthy",
                operation_id=operation_id,
                context={
                    "consecutive_fails": new_fails,
                    "latency_ms": probe.latency_ms,
                },
            )
            alert_sink(alert)
            return alert
        return None

    # status == "ok"
    _upsert_probe_state(probe, 0)
    # 從 fail 過渡回 ok（且之前真的有越過門檻）→ 推 resolved
    if prev_status == "fail" and prev_fails >= fail_threshold:
        alert = AlertV1(
            rule_id=f"{probe.target}_recovered",
            severity="info",
            title=f"{probe.target} recovered",
            message=f"{probe.target} probe ok again after {prev_fails} consecutive fails.",
            fired_at=probe.checked_at,
            dedup_key=f"{probe.target}_recovered",
            dedup_window_seconds=60,  # resolved 不需要長 window，避免下次掛掉的 resolved 被吞
            operation_id=operation_id,
            context={"prior_consecutive_fails": prev_fails},
        )
        alert_sink(alert)
        return alert
    return None


# ---------------------------------------------------------------------------
# Probes
# ---------------------------------------------------------------------------


def probe_vps_resources(now: datetime | None = None) -> tuple[HealthProbeV1, list[AlertV1]]:
    """Sample CPU / RAM / disk / swap via psutil; emit Critical-level alerts inline.

    VPS resource alerts are sustained-state (already 95% disk = already bad). We don't
    require 3-consecutive-fail like network probes; instead each threshold breach pushes
    its own AlertV1 (router dedup keeps the noise down).

    Returns: (probe, list_of_inline_alerts)
        probe — pass to _record_and_maybe_alert for state tracking
        list_of_inline_alerts — already-emitted resource alerts (caller adds to summary)
    """
    now = now or _now()
    started = time.monotonic()
    inline_alerts: list[AlertV1] = []

    cpu = psutil.cpu_percent(interval=None)  # non-blocking; uses last reading
    vm = psutil.virtual_memory()
    sw = psutil.swap_memory()
    disk = psutil.disk_usage("/")

    detail: dict[str, str | int | float | bool] = {
        "cpu_pct": float(cpu),
        "ram_pct": float(vm.percent),
        "ram_used_mb": int(vm.used // (1024 * 1024)),
        "ram_total_mb": int(vm.total // (1024 * 1024)),
        "swap_pct": float(sw.percent),
        "disk_pct": float(disk.percent),
    }

    op = _new_operation_id()
    if disk.percent >= VPS_DISK_CRITICAL_PCT:
        inline_alerts.append(
            AlertV1(
                rule_id="vps_disk_critical",
                severity="critical",
                title="VPS disk usage critical",
                message=f"disk at {disk.percent:.1f}% (>= {VPS_DISK_CRITICAL_PCT}%)",
                fired_at=now,
                dedup_key="vps_disk_critical",
                operation_id=op,
                context={"disk_pct": float(disk.percent)},
            )
        )
    if vm.percent >= VPS_RAM_CRITICAL_PCT and sw.percent >= VPS_SWAP_CRITICAL_PCT:
        inline_alerts.append(
            AlertV1(
                rule_id="vps_ram_swap_critical",
                severity="critical",
                title="VPS RAM full + swap saturating",
                message=(
                    f"RAM at {vm.percent:.1f}% AND swap at {sw.percent:.1f}% "
                    f"(both above critical thresholds)"
                ),
                fired_at=now,
                dedup_key="vps_ram_swap_critical",
                operation_id=op,
                context={"ram_pct": float(vm.percent), "swap_pct": float(sw.percent)},
            )
        )

    latency_ms = int((time.monotonic() - started) * 1000)
    probe = HealthProbeV1(
        target="vps_resources",
        status="ok",  # sampling itself doesn't fail; resource alerts surface via inline
        checked_at=now,
        latency_ms=latency_ms,
        detail=detail,
    )
    return probe, inline_alerts


def probe_wp_site(site: str, now: datetime | None = None) -> HealthProbeV1:
    """Probe a WordPress site via WordPressClient.health_check().

    site must be one of: "wp_shosho", "wp_fleet".
    Returns HealthProbeV1; never raises (failures are encoded as status="fail").
    Skips and returns ok if env credentials missing (local dev / CI).
    """
    now = now or _now()
    started = time.monotonic()
    target: ProbeTarget = "wp_shosho" if site == "wp_shosho" else "wp_fleet"

    prefix = site.upper()  # e.g. WP_SHOSHO
    required = [f"{prefix}_BASE_URL", f"{prefix}_USERNAME", f"{prefix}_APP_PASSWORD"]
    if any(not os.getenv(k) for k in required):
        logger.info(
            "wp probe skipped (missing env) site=%s; reporting ok to avoid false-positive on dev",
            site,
        )
        return HealthProbeV1(
            target=target,
            status="ok",
            checked_at=now,
            latency_ms=0,
            detail={"skipped": True, "reason": "missing_env"},
        )

    try:
        from shared.wordpress_client import WordPressClient

        client = WordPressClient.from_env(site)
        ok = client.health_check(operation_id=_new_operation_id())
        latency_ms = int((time.monotonic() - started) * 1000)
        if ok:
            return HealthProbeV1(
                target=target,
                status="ok",
                checked_at=now,
                latency_ms=latency_ms,
            )
        return HealthProbeV1(
            target=target,
            status="fail",
            checked_at=now,
            latency_ms=latency_ms,
            error="health_check returned False",
        )
    except Exception as exc:  # noqa: BLE001 — probe must never raise
        latency_ms = int((time.monotonic() - started) * 1000)
        return HealthProbeV1(
            target=target,
            status="fail",
            checked_at=now,
            latency_ms=latency_ms,
            error=f"{type(exc).__name__}: {exc}"[:200],
        )


def probe_nakama_gateway(
    url: str | None = None,
    *,
    now: datetime | None = None,
    timeout_s: float = NAKAMA_PROBE_TIMEOUT_S,
) -> HealthProbeV1:
    """Probe local Nakama gateway via HTTP GET /healthz.

    Loopback probe detects "process alive but stuck" cases. The external UptimeRobot
    probe covers "VPS down" cases (ADR-007 §2).
    """
    now = now or _now()
    started = time.monotonic()
    # `or DEFAULT` instead of `os.getenv(K, DEFAULT)`: dotenv parses `KEY=` as `""`,
    # which os.getenv treats as set, returning "" — httpx.get("") then UnsupportedProtocols.
    url = url or os.getenv("NAKAMA_HEALTHZ_URL") or DEFAULT_NAKAMA_HEALTHZ_URL

    try:
        with httpx.Client(timeout=timeout_s) as client:
            resp = client.get(url)
        latency_ms = int((time.monotonic() - started) * 1000)
        if resp.status_code == 200:
            return HealthProbeV1(
                target="nakama_gateway",
                status="ok",
                checked_at=now,
                latency_ms=latency_ms,
                detail={"status_code": resp.status_code},
            )
        return HealthProbeV1(
            target="nakama_gateway",
            status="fail",
            checked_at=now,
            latency_ms=latency_ms,
            error=f"unexpected status_code={resp.status_code}",
            detail={"status_code": resp.status_code},
        )
    except (httpx.TimeoutException, httpx.ConnectError, httpx.HTTPError) as exc:
        latency_ms = int((time.monotonic() - started) * 1000)
        return HealthProbeV1(
            target="nakama_gateway",
            status="fail",
            checked_at=now,
            latency_ms=latency_ms,
            error=f"{type(exc).__name__}: {exc}"[:200],
        )


def probe_r2_backup_nakama(
    now: datetime | None = None,
) -> tuple[HealthProbeV1, list[AlertV1]]:
    """Check nakama-backup R2 bucket freshness; emit Critical inline if >48h stale.

    Sustained-state probe pattern (like probe_vps_resources): sampling itself never "fails";
    inline Critical alerts fire directly when the backup is stale / empty — router dedup
    controls repetition. Bypasses the 3-consecutive-fail gate because 48h is already its
    own confirmation window (not a transient blip).

    Transient network errors on list_objects return status='fail' WITHOUT an inline alert,
    so _record_and_maybe_alert's 3-fail gate can still escalate persistent infra issues.

    Env missing → skip with status='ok' + detail.skipped=True (dev / CI safety), mirrors
    probe_wp_site's behavior.

    Returns: (probe, list_of_inline_alerts) — same contract as probe_vps_resources.
    """
    now = now or _now()
    started = time.monotonic()
    inline_alerts: list[AlertV1] = []

    try:
        # Probe is read-only (list_objects). Use mode="read" so this surface
        # never needs the WRITE token — least-privilege.
        client = R2Client.from_nakama_backup_env(mode="read")
    except R2Unavailable as exc:
        logger.info("r2_backup_nakama probe skipped (missing env): %s", exc)
        return (
            HealthProbeV1(
                target="r2_backup_nakama",
                status="ok",
                checked_at=now,
                latency_ms=int((time.monotonic() - started) * 1000),
                detail={"skipped": True, "reason": "missing_env"},
            ),
            [],
        )

    try:
        # state.db only: the bucket also holds other DBs, whose fresh snapshots would
        # hide a stale state.db. The daily tier keeps 30 days, so one page covers it.
        objects = client.list_objects(prefix="state/", max_keys=1000)
    except R2Unavailable as exc:
        latency_ms = int((time.monotonic() - started) * 1000)
        return (
            HealthProbeV1(
                target="r2_backup_nakama",
                status="fail",
                checked_at=now,
                latency_ms=latency_ms,
                error=f"list_objects failed: {exc}"[:200],
                detail={"bucket": client.bucket},
            ),
            [],
        )

    op = _new_operation_id()
    if not objects:
        detail_msg = f"bucket={client.bucket} empty — daily state.db backup job failing?"
        inline_alerts.append(
            AlertV1(
                rule_id="r2_backup_nakama_empty",
                severity="critical",
                title="nakama-backup bucket empty",
                message=detail_msg,
                fired_at=now,
                dedup_key="r2_backup_nakama_empty",
                operation_id=op,
                context={"bucket": client.bucket},
            )
        )
        return (
            HealthProbeV1(
                target="r2_backup_nakama",
                status="fail",
                checked_at=now,
                latency_ms=int((time.monotonic() - started) * 1000),
                error="bucket empty",
                detail={"bucket": client.bucket},
            ),
            inline_alerts,
        )

    latest = max(objects, key=lambda o: o.last_modified)
    age_h = (now - latest.last_modified).total_seconds() / 3600
    latency_ms = int((time.monotonic() - started) * 1000)
    base_detail: dict[str, str | int | float | bool] = {
        "bucket": client.bucket,
        "latest_key": latest.key,
        "latest_size": latest.size,
        "age_hours": round(age_h, 2),
    }

    if age_h > NAKAMA_BACKUP_STALE_THRESHOLD_HOURS:
        msg = (
            f"latest={latest.key} is {age_h:.1f}h old "
            f"(> {NAKAMA_BACKUP_STALE_THRESHOLD_HOURS}h threshold)"
        )
        inline_alerts.append(
            AlertV1(
                rule_id="r2_backup_nakama_stale",
                severity="critical",
                title="nakama-backup is stale",
                message=msg,
                fired_at=now,
                dedup_key="r2_backup_nakama_stale",
                operation_id=op,
                context=base_detail,
            )
        )
        return (
            HealthProbeV1(
                target="r2_backup_nakama",
                status="fail",
                checked_at=now,
                latency_ms=latency_ms,
                error=f"stale {age_h:.1f}h",
                detail=base_detail,
            ),
            inline_alerts,
        )

    return (
        HealthProbeV1(
            target="r2_backup_nakama",
            status="ok",
            checked_at=now,
            latency_ms=latency_ms,
            detail=base_detail,
        ),
        [],
    )


# ---------------------------------------------------------------------------
# Phase 5D — external service auth probes (GSC / Slack / Gmail)
#
# Pattern: cheapest read-only call that exercises the auth handshake. Failure
# means token expired / revoked / scope drift — operator wakes up to refresh
# the credential before the actual cron job (Robin Slack DM, Nami Gmail triage,
# zoro/ai-news GSC enrich) silently breaks. Goes through the standard 3-fail
# gate via _record_and_maybe_alert; transient API blips don't page.
#
# Env-skip: if the credential is absent (dev / CI), return status='ok' +
# detail.skipped=True. Mirrors probe_wp_site / probe_r2_backup_nakama.
# ---------------------------------------------------------------------------


def _skipped_external_probe(
    target: ProbeTarget, now: datetime, started: float, reason: str
) -> HealthProbeV1:
    """Common skip-when-env-missing return for external probes (dev / CI safety)."""
    return HealthProbeV1(
        target=target,
        status="ok",
        checked_at=now,
        latency_ms=int((time.monotonic() - started) * 1000),
        detail={"skipped": True, "reason": reason},
    )


def probe_gsc(now: datetime | None = None) -> HealthProbeV1:
    """Google Search Console auth probe — `sites().list()` is the cheapest token-validating call.

    Service-account creds (no refresh token); failure = SA disabled, JSON file moved/corrupted,
    or scope revoked at GCP project. Triggers operator action (regen SA / re-grant scopes).
    """
    now = now or _now()
    started = time.monotonic()
    if not os.getenv("GCP_SERVICE_ACCOUNT_JSON"):
        return _skipped_external_probe("gsc", now, started, "missing_env")
    try:
        from shared.gsc_client import GSCClient

        client = GSCClient.from_env()
        # `sites().list()` — service-account scopes already granted at SA setup; this just
        # exercises the token handshake + GSC API reachability. No business data fetched.
        # num_retries=0 — probe should fail fast (transient infra is the 3-fail gate's job,
        # not the SDK's silent backoff which would inflate latency_ms).
        resp = client._get_service().sites().list().execute(num_retries=0)
        latency_ms = int((time.monotonic() - started) * 1000)
        return HealthProbeV1(
            target="gsc",
            status="ok",
            checked_at=now,
            latency_ms=latency_ms,
            detail={"site_count": len(resp.get("siteEntry", []))},
        )
    except Exception as exc:  # noqa: BLE001 — probe must never raise
        latency_ms = int((time.monotonic() - started) * 1000)
        return HealthProbeV1(
            target="gsc",
            status="fail",
            checked_at=now,
            latency_ms=latency_ms,
            error=f"{type(exc).__name__}: {exc}"[:200],
        )


def probe_slack(now: datetime | None = None) -> HealthProbeV1:
    """Slack workspace auth probe — `auth.test` validates the FrankySlackBot bot token.

    Token rotation, app uninstall, or workspace boot would silently 4xx every alert; this
    catches it before an actual incident lands in the alert pipeline with nowhere to go.
    """
    now = now or _now()
    started = time.monotonic()
    token = os.getenv("SLACK_FRANKY_BOT_TOKEN")
    if not token:
        return _skipped_external_probe("slack", now, started, "missing_env")
    try:
        from slack_sdk import WebClient
        from slack_sdk.errors import SlackApiError

        # 10s timeout — Slack API is normally <1s; longer-than-10s = real network issue.
        client = WebClient(token=token, timeout=10)
        resp = client.auth_test()
        latency_ms = int((time.monotonic() - started) * 1000)
        return HealthProbeV1(
            target="slack",
            status="ok",
            checked_at=now,
            latency_ms=latency_ms,
            # `team` and `bot_id` are bot identity, not user data; safe for dashboard.
            detail={"team": str(resp.get("team", ""))[:50]},
        )
    except SlackApiError as exc:
        latency_ms = int((time.monotonic() - started) * 1000)
        # Slack returns a structured error code (token_revoked / account_inactive / ...).
        err_code = exc.response.get("error", "unknown") if exc.response else "unknown"
        return HealthProbeV1(
            target="slack",
            status="fail",
            checked_at=now,
            latency_ms=latency_ms,
            error=f"SlackApiError: {err_code}"[:200],
        )
    except Exception as exc:  # noqa: BLE001 — probe must never raise
        latency_ms = int((time.monotonic() - started) * 1000)
        return HealthProbeV1(
            target="slack",
            status="fail",
            checked_at=now,
            latency_ms=latency_ms,
            error=f"{type(exc).__name__}: {exc}"[:200],
        )


def probe_gmail(now: datetime | None = None) -> HealthProbeV1:
    """Gmail OAuth probe — `users.getProfile(me)` validates the user-consent token + scopes.

    OAuth tokens silently revoke on Google security events (password change / security
    alert / 6-month inactivity for testing-mode apps). Probe surfaces it before Nami's
    daily triage cron at 07:00 fails wholesale.
    """
    now = now or _now()
    started = time.monotonic()
    # Gmail uses file-based OAuth token (not env). Skip when token absent — local dev
    # without consent flow ran. NAKAMA_DATA_DIR mirrors shared.google_gmail's resolution.
    from pathlib import Path

    data_dir = Path(os.environ.get("NAKAMA_DATA_DIR", "data"))
    token_path = data_dir / "google_gmail_token.json"
    if not token_path.exists():
        return _skipped_external_probe("gmail", now, started, "missing_token_file")
    try:
        from shared.google_gmail import GoogleGmailAuthError, _get_service

        service = _get_service()
        # users.getProfile(me) — single GET, returns email + counts; lightest probe call.
        resp = service.users().getProfile(userId="me").execute(num_retries=0)
        latency_ms = int((time.monotonic() - started) * 1000)
        # Bot account's own email — not user data, but storing the domain keeps the dashboard
        # readable without leaking the full address back into log lines.
        email = str(resp.get("emailAddress", ""))
        domain = email.rsplit("@", 1)[-1] if "@" in email else ""
        return HealthProbeV1(
            target="gmail",
            status="ok",
            checked_at=now,
            latency_ms=latency_ms,
            detail={"email_domain": domain[:50]},
        )
    except GoogleGmailAuthError as exc:
        latency_ms = int((time.monotonic() - started) * 1000)
        return HealthProbeV1(
            target="gmail",
            status="fail",
            checked_at=now,
            latency_ms=latency_ms,
            error=f"GoogleGmailAuthError: {exc}"[:200],
        )
    except Exception as exc:  # noqa: BLE001 — probe must never raise
        latency_ms = int((time.monotonic() - started) * 1000)
        return HealthProbeV1(
            target="gmail",
            status="fail",
            checked_at=now,
            latency_ms=latency_ms,
            error=f"{type(exc).__name__}: {exc}"[:200],
        )


# ---------------------------------------------------------------------------
# ADR-070 D5（S2a，issue #1321）：llm_lane 復原探針 + OpenRouter 每日 canary
# ---------------------------------------------------------------------------

LLM_LANE_PROBE_INTERVAL_S: float = 30 * 60  # 沒有 resets_at 時的探測間隔
LLM_LANE_OBSERVATION_WINDOW_S: float = 60 * 60  # 切回訂閱後的觀察期
LLM_LANE_OPENROUTER_CANARY_INTERVAL_S: float = 24 * 60 * 60


def _llm_lane_last_check_at(target: str) -> datetime | None:
    prev = _get_probe_state(target)
    if not prev or not prev.get("last_check_at"):
        return None
    return datetime.fromisoformat(prev["last_check_at"])


def _llm_lane_due(cls_state: Any, *, target: str, now: datetime) -> bool:
    if cls_state.resets_at is not None:
        return now.timestamp() >= cls_state.resets_at
    last = _llm_lane_last_check_at(target)
    if last is None:
        return True
    return (now - last).total_seconds() >= LLM_LANE_PROBE_INTERVAL_S


def _llm_lane_in_observation_window(cls_state: Any, *, now: datetime) -> bool:
    """切回訂閱後 60 分鐘內：這段時間內如果又失敗，不再自動重探，只留 DM
    （``shared.llm_lane.record_exhausted`` 已經在失敗當下發過那則 DM）。
    """
    if not cls_state.switched_at:
        return False
    switched = datetime.fromisoformat(cls_state.switched_at)
    return (now - switched).total_seconds() < LLM_LANE_OBSERVATION_WINDOW_S


def _probe_llm_lane_class(call_class: str, *, now: datetime) -> HealthProbeV1 | None:
    """探一個呼叫類別「訂閱好了沒」；回 ``None`` 代表這個 tick 什麼都不用做
    （沒被擋、還沒到探測時機，或在切回後的觀察期內）。

    成功就直接呼叫 :func:`shared.llm_lane.switch_to_subscription`（全系統只有
    這一個 owner，見 ADR-070 §D5）；失敗是預期中的常態（還沒恢復），不再另外
    發通知 —— 用完當下的通知已經由 ``llm_lane`` 自己發過。
    """
    from shared import llm_lane
    from shared.agent_sdk import run_text_probe_subscription

    target = f"llm_lane_{call_class}"
    cls_state = llm_lane.get_state().for_class(call_class)
    if cls_state.status == "subscription":
        return None
    if _llm_lane_in_observation_window(cls_state, now=now):
        return None
    if not _llm_lane_due(cls_state, target=target, now=now):
        return None

    started = time.monotonic()
    model = cls_state.blocked_family or "sonnet"
    try:
        run_text_probe_subscription(
            "Reply with exactly one word: ok", model=model, timeout_s=30.0, call_class=call_class
        )
    except Exception as exc:  # noqa: BLE001 — 還沒恢復是預期結果，不能讓 cron 掛掉
        probe = HealthProbeV1(
            target=target,  # type: ignore[arg-type]
            status="fail",
            checked_at=now,
            latency_ms=int((time.monotonic() - started) * 1000),
            error=f"{type(exc).__name__}: {exc}"[:200],
        )
        _upsert_probe_state(probe, consecutive_fails=0)  # 只借欄位記 last_check_at，不走 3-fail
        return probe

    llm_lane.switch_to_subscription(call_class)
    probe = HealthProbeV1(
        target=target,  # type: ignore[arg-type]
        status="ok",
        checked_at=now,
        latency_ms=int((time.monotonic() - started) * 1000),
        detail={"switched_back_from": cls_state.status},
    )
    _upsert_probe_state(probe, consecutive_fails=0)
    return probe


def probe_llm_lane_openrouter_canary(now: datetime | None = None) -> HealthProbeV1 | None:
    """每天一次，用 OpenRouter 打一次最小的 Haiku 呼叫，確認備援路徑沒壞（ADR-070 D5）。

    不影響 lane 狀態機 —— 只是健康檢查；回 ``None`` 代表今天已經跑過了。
    """
    now = now or _now()
    target = "llm_lane_openrouter_canary"
    last = _llm_lane_last_check_at(target)
    if last is not None and (now - last).total_seconds() < LLM_LANE_OPENROUTER_CANARY_INTERVAL_S:
        return None

    started = time.monotonic()
    try:
        from shared.openrouter_client import ask_openrouter

        ask_openrouter("Reply with exactly one word: ok", model="claude-haiku-4-5", max_tokens=16)
    except Exception as exc:  # noqa: BLE001 — probe must never raise
        probe = HealthProbeV1(
            target=target,  # type: ignore[arg-type]
            status="fail",
            checked_at=now,
            latency_ms=int((time.monotonic() - started) * 1000),
            error=f"{type(exc).__name__}: {exc}"[:200],
        )
        _upsert_probe_state(probe, consecutive_fails=0)
        return probe

    probe = HealthProbeV1(
        target=target,  # type: ignore[arg-type]
        status="ok",
        checked_at=now,
        latency_ms=int((time.monotonic() - started) * 1000),
    )
    _upsert_probe_state(probe, consecutive_fails=0)
    return probe


def probe_llm_lane_recovery(now: datetime | None = None) -> list[HealthProbeV1]:
    """ADR-070 D5：兩個呼叫類別的復原探針 + OpenRouter 每日 canary。全系統只有這一個 owner。"""
    now = now or _now()
    results: list[HealthProbeV1] = []
    for call_class in ("interactive", "batch"):
        r = _probe_llm_lane_class(call_class, now=now)
        if r is not None:
            results.append(r)
    canary = probe_llm_lane_openrouter_canary(now=now)
    if canary is not None:
        results.append(canary)
    return results


def probe_cron_freshness(
    now: datetime | None = None,
) -> tuple[HealthProbeV1, list[AlertV1]]:
    """Phase 5B — meta-probe over the heartbeats table.

    For every cron job in `CRON_SCHEDULES`, alerts critical if
    `last_success_at` is older than `interval + grace` (or has never succeeded).
    Catches silent cron failures the in-script `alert("error", ...)` cannot:
    cron didn't fire (systemd typo / disabled / VPS reboot), env-drift made
    the script crash before the alert call, or the script silently 0-exited.

    Sustained-state pattern (matches probe_r2_backup_nakama): inline Critical
    AlertV1 per stale job; bypasses the 3-fail gate because each job's
    `interval + grace` window is already its own confirmation horizon.

    Empty heartbeats table → status='ok' + detail.skipped=True (fresh deploy
    / dev environment safety).
    """
    from shared import heartbeat

    now = now or _now()
    started = time.monotonic()
    inline_alerts: list[AlertV1] = []
    op = _new_operation_id()

    all_hb = {hb.job_name: hb for hb in heartbeat.list_all()}
    if not all_hb:
        return (
            HealthProbeV1(
                target="cron_freshness",
                status="ok",
                checked_at=now,
                latency_ms=int((time.monotonic() - started) * 1000),
                detail={"skipped": True, "reason": "no_heartbeats_recorded"},
            ),
            [],
        )

    stale_names: list[str] = []
    for job_name, (interval_min, grace_min) in CRON_SCHEDULES.items():
        threshold_min = interval_min + grace_min
        hb = all_hb.get(job_name)
        if hb is None:
            # Registered cron but never recorded — could be: not deployed yet, or
            # heartbeat instrumentation just landed and cron hasn't fired since.
            # Log INFO so operators can grep "registered but no heartbeat" to spot
            # call-site drift; don't alert (would noise on every fresh deploy).
            logger.info("cron registered but no heartbeat row yet job=%s", job_name)
            continue
        success_age = hb.success_age_minutes
        if success_age is not None and success_age <= threshold_min:
            continue  # fresh — skip
        # stale
        age_str = f"{success_age}m" if success_age is not None else "never"
        msg = (
            f"cron job '{job_name}' last success {age_str} ago, "
            f"expected ≤ {threshold_min}m (interval={interval_min}m + grace={grace_min}m)"
        )
        # dedup_window = interval（capped 24h）→ 1 alert per cycle for a stuck job,
        # not 96/day on the default 15-min window. Daily backup → 1 alert/24h until
        # fixed; 5-min probe → 1 alert/5-min（still bounded by 24h cap when probe
        # gets re-registered below）.
        dedup_window_s = min(interval_min * 60, 24 * 3600)
        inline_alerts.append(
            AlertV1(
                rule_id="cron_staleness",
                severity="critical",
                title=f"Cron stale: {job_name}",
                message=msg,
                fired_at=now,
                dedup_key=f"cron-stale-{job_name}",
                dedup_window_seconds=dedup_window_s,
                operation_id=op,
                context={
                    "job_name": job_name,
                    "success_age_minutes": success_age if success_age is not None else -1,
                    "threshold_minutes": threshold_min,
                    "consecutive_failures": hb.consecutive_failures,
                },
            )
        )
        stale_names.append(job_name)

    latency_ms = int((time.monotonic() - started) * 1000)
    if inline_alerts:
        # HealthProbeV1.detail only accepts scalar values; per-job timing/threshold
        # detail lives in each AlertV1.context (richer typing). Probe.detail keeps
        # a comma-joined name list for the dashboard "what's stale at a glance".
        return (
            HealthProbeV1(
                target="cron_freshness",
                status="fail",
                checked_at=now,
                latency_ms=latency_ms,
                error=f"{len(inline_alerts)} stale cron job(s)",
                detail={
                    "stale_count": len(inline_alerts),
                    "stale_jobs": ",".join(stale_names),
                    "registered": len(CRON_SCHEDULES),
                },
            ),
            inline_alerts,
        )
    return (
        HealthProbeV1(
            target="cron_freshness",
            status="ok",
            checked_at=now,
            latency_ms=latency_ms,
            detail={"checked": len(CRON_SCHEDULES), "stale_count": 0},
        ),
        [],
    )


# ---------------------------------------------------------------------------
# Public entry — single cron tick
# ---------------------------------------------------------------------------


def run_once(
    *,
    alert_sink: AlertSink | None = None,
    fail_threshold: int = DEFAULT_FAIL_THRESHOLD,
    nakama_healthz_url: str | None = None,
) -> dict[str, Any]:
    """Run all probes once. Suitable as the body of a 5-min systemd-timer / cron job.

    Args:
        alert_sink: callable that consumes each AlertV1. Default = log only (Slice 1).
                    Slice 2 will inject the real alert_router.dispatch.
        fail_threshold: consecutive fails before threshold-cross AlertV1 is emitted.
        nakama_healthz_url: override default loopback URL (for tests).

    Returns:
        Dict with keys:
          - probes: list[HealthProbeV1] for every target
          - alerts: list[AlertV1] emitted this tick
          - operation_id: cron-tick operation id (observability.md §2)
          - duration_ms: total wall time
    """
    sink: AlertSink = alert_sink or _log_alert_only
    operation_id = _new_operation_id()
    started = time.monotonic()
    now = _now()

    probes: list[HealthProbeV1] = []
    alerts: list[AlertV1] = []

    # 1. VPS resources（每次都採樣，Critical 直接 inline）
    vps_probe, vps_alerts = probe_vps_resources(now=now)
    probes.append(vps_probe)
    for a in vps_alerts:
        sink(a)
        alerts.append(a)
    a = _record_and_maybe_alert(
        vps_probe,
        operation_id=operation_id,
        alert_sink=sink,
        fail_threshold=fail_threshold,
    )
    if a is not None:
        alerts.append(a)

    # 2. WP × 2
    for site in ("wp_shosho", "wp_fleet"):
        probe = probe_wp_site(site, now=now)
        probes.append(probe)
        a = _record_and_maybe_alert(
            probe,
            operation_id=operation_id,
            alert_sink=sink,
            fail_threshold=fail_threshold,
        )
        if a is not None:
            alerts.append(a)

    # 3. Nakama gateway loopback
    nakama_probe = probe_nakama_gateway(url=nakama_healthz_url, now=now)
    probes.append(nakama_probe)
    a = _record_and_maybe_alert(
        nakama_probe,
        operation_id=operation_id,
        alert_sink=sink,
        fail_threshold=fail_threshold,
    )
    if a is not None:
        alerts.append(a)

    # 4. nakama-backup R2 freshness（inline Critical + 3-fail gate for transient errors only）
    r2_nakama_probe, r2_nakama_alerts = probe_r2_backup_nakama(now=now)
    probes.append(r2_nakama_probe)
    for inline in r2_nakama_alerts:
        sink(inline)
        alerts.append(inline)
    # Skip the N-fail gate when inline already fired (stale/empty path) — the explicit
    # r2_backup_nakama_stale / _empty alert is already the right signal; the generic
    # _unhealthy rule would just double-page 15 min later with a different dedup key.
    # Still upsert state so the Bridge dashboard sees consecutive_fails accurately.
    if r2_nakama_alerts:
        _upsert_probe_state(r2_nakama_probe, consecutive_fails=fail_threshold)
    else:
        a = _record_and_maybe_alert(
            r2_nakama_probe,
            operation_id=operation_id,
            alert_sink=sink,
            fail_threshold=fail_threshold,
        )
        if a is not None:
            alerts.append(a)

    # 5. cron freshness meta-probe (Phase 5B) — sustained-state, inline alerts per stale job
    cron_probe, cron_alerts = probe_cron_freshness(now=now)
    probes.append(cron_probe)
    for inline in cron_alerts:
        sink(inline)
        alerts.append(inline)
    # Same skip-gate logic as r2_backup_nakama: each stale-job alert is already
    # confirmed by the (interval + grace) window; don't double-page via the
    # generic 3-fail unhealthy rule.
    if cron_alerts:
        _upsert_probe_state(cron_probe, consecutive_fails=fail_threshold)
    else:
        a = _record_and_maybe_alert(
            cron_probe,
            operation_id=operation_id,
            alert_sink=sink,
            fail_threshold=fail_threshold,
        )
        if a is not None:
            alerts.append(a)

    # 6. External service auth probes (Phase 5D) — GSC / Slack / Gmail
    # Same 3-fail gate as wp_shosho/wp_fleet — transient API blip won't page.
    for probe_fn in (probe_gsc, probe_slack, probe_gmail):
        ext_probe = probe_fn(now=now)
        probes.append(ext_probe)
        a = _record_and_maybe_alert(
            ext_probe,
            operation_id=operation_id,
            alert_sink=sink,
            fail_threshold=fail_threshold,
        )
        if a is not None:
            alerts.append(a)

    # 7. ADR-070 D5：llm_lane 復原探針 + OpenRouter 每日 canary（S2a，issue #1321）。
    # 不走 _record_and_maybe_alert 的 3-fail 告警機制：這裡的「fail」代表「還沒恢復」，
    # 是預期中的常態，通知已經由 shared.llm_lane 自己在狀態轉換時發過（exhausted /
    # 切回訂閱 / 上限用完）；Franky 只負責觸發探測、把結果放進 dashboard。
    probes.extend(probe_llm_lane_recovery(now=now))

    # 8. SDK 部署落後 + model 落後（ADR-070 D10 / S7b）— 自己 gate 成每週一次，
    # 用 shared.alerts.alert 直接 DM，不走這裡的 AlertV1 / alert_sink pipeline。
    from agents.franky.sdk_freshness import check_model_freshness, check_sdk_deploy_lag

    probes.append(check_sdk_deploy_lag(now=now))
    probes.append(check_model_freshness(now=now))

    duration_ms = int((time.monotonic() - started) * 1000)
    logger.info(
        "health_check tick op=%s duration_ms=%s probes=%s alerts=%s",
        operation_id,
        duration_ms,
        len(probes),
        len(alerts),
    )
    return {
        "operation_id": operation_id,
        "probes": probes,
        "alerts": alerts,
        "duration_ms": duration_ms,
    }
