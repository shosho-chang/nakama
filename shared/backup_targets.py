"""Which SQLite DBs the off-VPS backup covers — one list for every backup script.

Used by `scripts/backup_nakama_state.py` (write), `scripts/mirror_backup_to_secondary.py`
(R2 → B2), `scripts/verify_backup_integrity.py` (weekly check) and
`scripts/restore_from_r2.py`. Each script used to carry its own copy, and `fleet.db`
silently fell out of backup when freedom-fleet split into its own repo (ADR-071).

Adding a DB: add its stem to `BACKUP_STEMS`; if it lives outside the Nakama data dir,
also add its absolute path to `_EXTERNAL_SOURCES`. The backup cron runs as root, so it
can read DBs owned by other services.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath

# The stem is also the R2 prefix (`<stem>/`, `<stem>-weekly/`, `<stem>-monthly/`), so
# renaming one orphans its existing snapshots.
BACKUP_STEMS: tuple[str, ...] = (
    "state",
    "nakama",  # unused (0 bytes) today; kept so future use doesn't bypass backup
    "conversations",  # Slack conversation state (gateway/conversation_state.py)
    "home_watch",  # agents/franky/jobs/home_watch.py
    "rental_watch",  # agents/franky/jobs/rental_watch.py
    "cake",  # CAKE vocabulary app — separate service, /opt/cake on the VPS
    "fleet",  # freedom-fleet repo
)

DEFAULT_DATA_DIR = Path("/home/nakama/data")

# VPS paths, hence POSIX regardless of where this module is imported.
_EXTERNAL_SOURCES: dict[str, PurePosixPath] = {
    "cake": PurePosixPath("/var/lib/cake/cake.db"),
    "fleet": PurePosixPath("/home/freedom-fleet/data/fleet.db"),
}


def source_path(stem: str, data_dir: Path) -> Path:
    """Live DB path for `stem`: its own service's path, else `<data_dir>/<stem>.db`.

    An overridden data dir (`NAKAMA_DATA_DIR`, used for restore drills) sandboxes every
    DB, so a drill never writes to another service's live DB.
    """
    external = _EXTERNAL_SOURCES.get(stem)
    if external is not None and data_dir == DEFAULT_DATA_DIR:
        return Path(external)
    return data_dir / f"{stem}.db"
