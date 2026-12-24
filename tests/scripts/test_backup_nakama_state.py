"""Tests for scripts/backup_nakama_state.py."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest


@pytest.fixture
def _external_sources(tmp_path, _data_dir_with_state, monkeypatch) -> dict[str, Path]:
    """Treat the tmp data dir as production, with cake/fleet at their own tmp paths."""
    sources = {stem: tmp_path / "external" / f"{stem}.db" for stem in ("cake", "fleet")}
    monkeypatch.setattr("shared.backup_targets._EXTERNAL_SOURCES", sources)
    monkeypatch.setattr("shared.backup_targets.DEFAULT_DATA_DIR", _data_dir_with_state)
    return sources


@pytest.fixture
def _data_dir_with_state(tmp_path: Path, monkeypatch) -> Path:
    """Create a realistic Nakama data/ dir with a non-empty state.db."""
    data = tmp_path / "data"
    data.mkdir()
    state = data / "state.db"
    conn = sqlite3.connect(str(state))
    conn.execute("CREATE TABLE smoke (id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO smoke (v) VALUES ('hello')")
    conn.commit()
    conn.close()
    # nakama.db present but empty (matches observed VPS layout)
    (data / "nakama.db").touch()

    monkeypatch.setenv("NAKAMA_DATA_DIR", str(data))
    monkeypatch.setenv("NAKAMA_R2_BACKUP_BUCKET", "nakama-backup")
    monkeypatch.setenv("R2_ACCOUNT_ID", "acct12345678")
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "sk")
    monkeypatch.setenv("R2_BUCKET_NAME", "xcloud-backup")  # unused by backup, but from_env needs it
    yield data


@pytest.fixture
def _fake_r2(monkeypatch):
    """Stub R2Client.from_nakama_backup_env → MagicMock so no boto3 call runs."""
    fake = MagicMock()
    fake.delete_older_than.return_value = 0
    with (
        patch("scripts.backup_nakama_state.R2Client") as mock_cls,
        patch("scripts.backup_nakama_state.load_config", lambda: {}),
    ):
        mock_cls.from_nakama_backup_env.return_value = fake
        yield fake


def _patch_now(taipei_dt: datetime):
    """Return a context manager that pins backup_mod.datetime.now(tz) to `taipei_dt`."""
    import scripts.backup_nakama_state as backup_mod

    class _FakeDateTime:
        @staticmethod
        def now(tz):
            assert tz is not None
            return taipei_dt.astimezone(tz)

    return patch.object(backup_mod, "datetime", _FakeDateTime)


# ---- happy-path daily-only behavior (Mon-Sat, day != 1) --------------------


def test_main_uploads_non_empty_dbs_on_ordinary_weekday(_data_dir_with_state, _fake_r2):
    from scripts.backup_nakama_state import main

    # Friday 2026-04-24 — neither Sunday nor 1st of month → daily only
    with _patch_now(datetime(2026, 4, 24, 4, 0, tzinfo=ZoneInfo("Asia/Taipei"))):
        assert main() == 0

    # state.db got uploaded (1 daily call); nakama.db skipped (0 bytes)
    calls = _fake_r2.upload_file.call_args_list
    assert len(calls) == 1
    local_path, key = calls[0].args[:2]
    assert str(local_path).endswith("state.db.gz")
    assert key == "state/2026/04/24/state.db.gz"


def test_main_calls_retention_per_tier_per_db(_data_dir_with_state, _fake_r2):
    """Retention runs across all 3 tiers × every DB even on a daily-only day."""
    from scripts.backup_nakama_state import main
    from shared.backup_targets import BACKUP_STEMS

    with _patch_now(datetime(2026, 4, 24, 4, 0, tzinfo=ZoneInfo("Asia/Taipei"))):
        assert main() == 0

    retention_calls = _fake_r2.delete_older_than.call_args_list
    prefixes = [c.kwargs["prefix"] for c in retention_calls]
    assert sorted(prefixes) == sorted(
        f"{stem}{suffix}/" for stem in BACKUP_STEMS for suffix in ("", "-weekly", "-monthly")
    )


def test_main_respects_custom_daily_retention(_data_dir_with_state, _fake_r2, monkeypatch):
    from scripts.backup_nakama_state import main

    monkeypatch.setenv("NAKAMA_BACKUP_RETENTION_DAYS", "7")
    with _patch_now(datetime(2026, 4, 24, 4, 0, tzinfo=ZoneInfo("Asia/Taipei"))):
        assert main() == 0

    daily_prune = [
        c
        for c in _fake_r2.delete_older_than.call_args_list
        if c.kwargs["prefix"] in ("state/", "nakama/")
    ]
    assert len(daily_prune) == 2
    for c in daily_prune:
        assert c.args[0] == 7  # custom value


# ---- weekly tier (Sundays) --------------------------------------------------


def test_main_writes_weekly_on_sunday(_data_dir_with_state, _fake_r2):
    from scripts.backup_nakama_state import main

    # Sunday 2026-04-26 (NOT 1st of month) → daily + weekly, no monthly
    with _patch_now(datetime(2026, 4, 26, 4, 0, tzinfo=ZoneInfo("Asia/Taipei"))):
        assert main() == 0

    keys = [c.args[1] for c in _fake_r2.upload_file.call_args_list]
    assert keys == [
        "state/2026/04/26/state.db.gz",
        "state-weekly/2026-W17/state.db.gz",
    ]


def test_weekly_retention_uses_weeks_env(_data_dir_with_state, _fake_r2, monkeypatch):
    from scripts.backup_nakama_state import main
    from shared.backup_targets import BACKUP_STEMS

    monkeypatch.setenv("NAKAMA_BACKUP_WEEKLY_RETENTION_WEEKS", "4")
    with _patch_now(datetime(2026, 4, 26, 4, 0, tzinfo=ZoneInfo("Asia/Taipei"))):
        assert main() == 0

    weekly_prune = [
        c
        for c in _fake_r2.delete_older_than.call_args_list
        if c.kwargs["prefix"].endswith("-weekly/")
    ]
    assert len(weekly_prune) == len(BACKUP_STEMS)
    for c in weekly_prune:
        assert c.args[0] == 4 * 7  # 4 weeks → 28 days


# ---- monthly tier (1st of month) -------------------------------------------


def test_main_writes_monthly_on_first(_data_dir_with_state, _fake_r2):
    from scripts.backup_nakama_state import main

    # 2026-05-01 is Friday → daily + monthly, no weekly
    with _patch_now(datetime(2026, 5, 1, 4, 0, tzinfo=ZoneInfo("Asia/Taipei"))):
        assert main() == 0

    keys = [c.args[1] for c in _fake_r2.upload_file.call_args_list]
    assert keys == [
        "state/2026/05/01/state.db.gz",
        "state-monthly/2026-05/state.db.gz",
    ]


def test_monthly_retention_uses_months_env(_data_dir_with_state, _fake_r2, monkeypatch):
    from scripts.backup_nakama_state import main

    monkeypatch.setenv("NAKAMA_BACKUP_MONTHLY_RETENTION_MONTHS", "3")
    with _patch_now(datetime(2026, 5, 1, 4, 0, tzinfo=ZoneInfo("Asia/Taipei"))):
        assert main() == 0

    monthly_prune = [
        c
        for c in _fake_r2.delete_older_than.call_args_list
        if c.kwargs["prefix"].endswith("-monthly/")
    ]
    for c in monthly_prune:
        assert c.args[0] == 3 * 31  # 3 months × 31 days cushion


# ---- triple-tier write (Sunday + 1st) --------------------------------------


def test_main_writes_all_three_when_first_is_sunday(_data_dir_with_state, _fake_r2):
    """E.g. 2026-11-01 is a Sunday → daily + weekly + monthly all fire."""
    from scripts.backup_nakama_state import main

    with _patch_now(datetime(2026, 11, 1, 4, 0, tzinfo=ZoneInfo("Asia/Taipei"))):
        assert main() == 0

    keys = [c.args[1] for c in _fake_r2.upload_file.call_args_list]
    assert keys == [
        "state/2026/11/01/state.db.gz",
        "state-weekly/2026-W44/state.db.gz",
        "state-monthly/2026-11/state.db.gz",
    ]


# ---- failure paths ---------------------------------------------------------


def test_main_skips_missing_db(tmp_path, monkeypatch, _fake_r2):
    from scripts.backup_nakama_state import main

    data = tmp_path / "data"
    data.mkdir()
    # no state.db, no nakama.db — both missing
    monkeypatch.setenv("NAKAMA_DATA_DIR", str(data))
    monkeypatch.setenv("NAKAMA_R2_BACKUP_BUCKET", "nakama-backup")
    monkeypatch.setenv("R2_ACCOUNT_ID", "acct")
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "sk")
    monkeypatch.setenv("R2_BUCKET_NAME", "xcloud-backup")

    with _patch_now(datetime(2026, 4, 24, 4, 0, tzinfo=ZoneInfo("Asia/Taipei"))):
        assert main() == 0
    _fake_r2.upload_file.assert_not_called()


def test_main_returns_1_when_data_dir_missing(tmp_path, monkeypatch, _fake_r2):
    from scripts.backup_nakama_state import main

    monkeypatch.setenv("NAKAMA_DATA_DIR", str(tmp_path / "does-not-exist"))
    monkeypatch.setenv("NAKAMA_R2_BACKUP_BUCKET", "nakama-backup")
    monkeypatch.setenv("R2_ACCOUNT_ID", "acct")
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "sk")
    monkeypatch.setenv("R2_BUCKET_NAME", "xcloud-backup")

    assert main() == 1
    _fake_r2.upload_file.assert_not_called()


def test_main_retention_failure_does_not_fail_run(_data_dir_with_state, _fake_r2):
    from scripts.backup_nakama_state import main
    from shared.r2_client import R2Unavailable

    _fake_r2.delete_older_than.side_effect = R2Unavailable("prune failed")
    # Upload succeeded; retention warning is non-fatal.
    with _patch_now(datetime(2026, 4, 24, 4, 0, tzinfo=ZoneInfo("Asia/Taipei"))):
        assert main() == 0


def test_main_upload_failure_returns_1(_data_dir_with_state, _fake_r2):
    from scripts.backup_nakama_state import main
    from shared.r2_client import R2Unavailable

    _fake_r2.upload_file.side_effect = R2Unavailable("access denied")
    with _patch_now(datetime(2026, 4, 24, 4, 0, tzinfo=ZoneInfo("Asia/Taipei"))):
        assert main() == 1


def test_main_returns_1_when_r2_env_missing(tmp_path, monkeypatch):
    """from_nakama_backup_env raises → main logs + exits 1 (does not crash)."""
    from scripts.backup_nakama_state import main

    # Clear every R2 env; main should catch and return 1, not raise.
    for key in (
        "R2_ACCOUNT_ID",
        "R2_ACCESS_KEY_ID",
        "R2_SECRET_ACCESS_KEY",
        "NAKAMA_R2_BACKUP_BUCKET",
        "NAKAMA_R2_ACCESS_KEY_ID",
        "NAKAMA_R2_SECRET_ACCESS_KEY",
        "NAKAMA_R2_WRITE_ACCESS_KEY_ID",
        "NAKAMA_R2_WRITE_SECRET_ACCESS_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    # Stub load_config so main() doesn't reload these from disk `.env`.
    with patch("scripts.backup_nakama_state.load_config", lambda: {}):
        assert main() == 1


# ---- timezone-correctness regression --------------------------------------


def test_main_uses_taipei_date_for_key_across_utc_day_boundary(_data_dir_with_state, _fake_r2):
    """Key must use Asia/Taipei date, not UTC.

    04:00 Asia/Taipei = 20:00 UTC previous day; a UTC-based key would stamp
    the backup with yesterday's folder. Regression guard for the PR #67
    category of timezone bug.
    """
    # 2026-04-24 04:00 Taipei → 2026-04-23 20:00 UTC. A UTC-based key would
    # produce state/2026/04/23/...; our Taipei-aware code must produce 04/24.
    with _patch_now(datetime(2026, 4, 24, 4, 0, tzinfo=ZoneInfo("Asia/Taipei"))):
        assert main_call() == 0

    keys = [c.args[1] for c in _fake_r2.upload_file.call_args_list]
    # Friday → daily only; key uses Taipei date 04/24
    assert keys == ["state/2026/04/24/state.db.gz"], f"expected Taipei-date key but got {keys!r}"


def test_main_records_heartbeat_success_on_happy_path(_data_dir_with_state, _fake_r2):
    from scripts.backup_nakama_state import main
    from shared import heartbeat

    assert main() == 0

    hb = heartbeat.get_heartbeat("nakama-backup")
    assert hb is not None
    assert hb.last_status == "success"
    assert hb.consecutive_failures == 0


def test_main_records_heartbeat_failure_on_r2_unavailable(tmp_path, monkeypatch):
    """When env missing, backup fails fast — heartbeat must still record the failure."""
    from scripts.backup_nakama_state import main
    from shared import heartbeat

    for key in (
        "R2_ACCOUNT_ID",
        "R2_ACCESS_KEY_ID",
        "R2_SECRET_ACCESS_KEY",
        "NAKAMA_R2_BACKUP_BUCKET",
        "NAKAMA_R2_ACCESS_KEY_ID",
        "NAKAMA_R2_SECRET_ACCESS_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    with patch("scripts.backup_nakama_state.load_config", lambda: {}):
        assert main() == 1

    hb = heartbeat.get_heartbeat("nakama-backup")
    assert hb is not None
    assert hb.last_status == "fail"
    assert "r2 client unavailable" in (hb.last_error or "").lower()
    assert hb.consecutive_failures == 1


def test_main_records_heartbeat_failure_on_upload_error(_data_dir_with_state, _fake_r2):
    from scripts.backup_nakama_state import main
    from shared import heartbeat
    from shared.r2_client import R2Unavailable

    _fake_r2.upload_file.side_effect = R2Unavailable("access denied")
    assert main() == 1

    hb = heartbeat.get_heartbeat("nakama-backup")
    assert hb is not None
    assert hb.last_status == "fail"
    assert "backup failed" in (hb.last_error or "").lower()


def main_call() -> int:
    """Indirection lets the timezone-regression test patch the module-level datetime
    using `_patch_now` without colliding with `from scripts.backup_nakama_state import main`
    being bound to the original module reference at import time."""
    import scripts.backup_nakama_state as backup_mod

    return backup_mod.main()


# ---- gzip round-trip integrity --------------------------------------------


def test_backed_up_content_matches_source(_data_dir_with_state, tmp_path):
    """Smoke test the .backup + gzip chain: what we upload is what gunzips back to the DB."""
    import gzip

    from scripts.backup_nakama_state import _backup_one

    captured: dict[str, Path] = {}

    class _CapturingClient:
        bucket = "nakama-backup"

        def upload_file(self, local_path, key, *, content_type=None):
            captured.setdefault("paths", []).append(Path(local_path))
            captured.setdefault("keys", []).append(key)
            # Copy out before tempdir cleanup.
            dst = tmp_path / f"captured.{len(captured['keys'])}.gz"
            dst.write_bytes(Path(local_path).read_bytes())
            captured.setdefault("copies", []).append(dst)

    client = _CapturingClient()
    # Use ZoneInfo so weekday/day calc matches production (Mon=0..Sun=6 from
    # tz-aware datetime — same as what backup_one sees in main()).
    now = datetime(2026, 4, 23, 12, 0, tzinfo=timezone.utc)
    ok = _backup_one(_data_dir_with_state, "state.db", client, now)
    assert ok
    # 2026-04-23 (Thursday in UTC) — daily only
    assert captured["keys"] == ["state/2026/04/23/state.db.gz"]

    # Gunzip the uploaded bytes, open as SQLite, confirm our test row is intact.
    restored = tmp_path / "restored.db"
    with gzip.open(captured["copies"][0], "rb") as f_in:
        restored.write_bytes(f_in.read())
    conn = sqlite3.connect(str(restored))
    try:
        row = conn.execute("SELECT v FROM smoke").fetchone()
        assert row == ("hello",)
    finally:
        conn.close()


# ---- DBs outside the Nakama data dir ----------------------------------------


def test_main_backs_up_external_and_data_dir_dbs(_data_dir_with_state, _external_sources, _fake_r2):
    from scripts.backup_nakama_state import main

    for path in (
        _external_sources["cake"],
        _external_sources["fleet"],
        _data_dir_with_state / "conversations.db",
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path))
        conn.execute("CREATE TABLE t (id INTEGER)")
        conn.commit()
        conn.close()

    with _patch_now(datetime(2026, 4, 24, 4, 0, tzinfo=ZoneInfo("Asia/Taipei"))):
        assert main() == 0

    assert sorted(c.args[1] for c in _fake_r2.upload_file.call_args_list) == [
        "cake/2026/04/24/cake.db.gz",
        "conversations/2026/04/24/conversations.db.gz",
        "fleet/2026/04/24/fleet.db.gz",
        "state/2026/04/24/state.db.gz",
    ]


def test_all_backup_scripts_share_one_db_list():
    from scripts import (
        backup_nakama_state,
        mirror_backup_to_secondary,
        restore_from_r2,
        verify_backup_integrity,
    )
    from shared.backup_targets import BACKUP_STEMS

    assert backup_nakama_state._DBS == tuple(f"{s}.db" for s in BACKUP_STEMS)
    assert mirror_backup_to_secondary._DBS == BACKUP_STEMS
    assert verify_backup_integrity._DBS == BACKUP_STEMS
    assert restore_from_r2._VALID_DBS == BACKUP_STEMS


def test_source_path_overridden_data_dir_sandboxes_external_dbs(tmp_path):
    from shared.backup_targets import DEFAULT_DATA_DIR, source_path

    assert source_path("cake", DEFAULT_DATA_DIR) == Path("/var/lib/cake/cake.db")
    assert source_path("cake", tmp_path) == tmp_path / "cake.db"
