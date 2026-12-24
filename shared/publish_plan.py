"""發布排程的預定時間（修修 2026-12-21：「排時間」搬進 /bridge/publish）。

一列內容一個時間（ADR-055 D4：同一樣內容的平台共用一個時間）。這裡只存**還沒有成品紀錄**
的內容的時間——短片還沒選段、圖卡、FB 貼文、MP3。內容一旦有了 Release，時間以
``release_targets.publish_at`` 為準（``shared.release_store.set_release_campaign_anchor``）。

``piece`` 就是排程頁那一列的 key：``full-youtube``、``podcast-audio``、``carousel``、
``fb-post``、``long:<cut>``、``short:<cut>``，或還沒選段的 ``long-plan:<n>``、
``short-plan:<n>``（選了段之後第 n 支沿用第 n 個時間）。
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Optional

from shared.state import _get_conn

_PIECE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{0,119}$")


def valid_piece(piece: str) -> bool:
    return bool(_PIECE.fullmatch(piece or ""))


def get_plans(episode: Optional[str] = None) -> dict[tuple[str, str], datetime]:
    """``{(episode, piece): 時間（UTC）}``；給 ``episode`` 只讀那一集。"""
    conn = _get_conn()
    if episode is None:
        rows = conn.execute("SELECT episode, piece, planned_at FROM publish_plans").fetchall()
    else:
        rows = conn.execute(
            "SELECT episode, piece, planned_at FROM publish_plans WHERE episode = ?", (episode,)
        ).fetchall()
    out: dict[tuple[str, str], datetime] = {}
    for row in rows:
        try:
            out[(row["episode"], row["piece"])] = datetime.fromisoformat(row["planned_at"])
        except (TypeError, ValueError):
            continue  # 壞掉的一筆當作沒排，不讓整頁掛掉
    return out


def set_plan(episode: str, piece: str, at: Optional[datetime]) -> None:
    """排時間；``at`` 給 None 就是清掉。時間一定要帶時區。"""
    if not episode or not valid_piece(piece):
        raise ValueError(f"不認得的內容：{piece!r}")
    conn = _get_conn()
    if at is None:
        conn.execute("DELETE FROM publish_plans WHERE episode = ? AND piece = ?", (episode, piece))
        conn.commit()
        return
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("預定時間要帶時區")
    now = datetime.now(UTC).isoformat()
    conn.execute(
        """
        INSERT INTO publish_plans (episode, piece, planned_at, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (episode, piece) DO UPDATE
            SET planned_at = excluded.planned_at, updated_at = excluded.updated_at
        """,
        (episode, piece, at.astimezone(UTC).isoformat(), now),
    )
    conn.commit()
