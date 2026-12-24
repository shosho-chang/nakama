"""各發布頁共用的「發布時間」：讀表單、寫成台北時間、判斷過了沒有。

修修 2026-12-24：「我希望之後能夠在這裡選擇發佈的時間，設定完之後，時間到了就會自動發佈出去」。
FB 貼文、IG 圖卡、長短影片的發布頁都用 ``templates/bridge/_publish_time.html`` 這一塊，
排程頁（``/bridge/publish``）改的也是同一個時間。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

TAIPEI = ZoneInfo("Asia/Taipei")
WEEKDAYS = "一二三四五六日"
# 到點時電腦沒開、晚了這麼久以上，就不自己補發，改成問他（2026-12-24 跟他講好的）
LATE_AFTER = timedelta(hours=1)
MIN_LEAD = timedelta(minutes=15)  # FB 規定至少 10 分鐘後；影片也要留上傳的時間


def parse_local(value: str) -> datetime:
    """``datetime-local`` 欄位（台北時間）→ UTC；看不懂丟 ValueError，訊息直接給他看。"""
    if not (value or "").strip():
        raise ValueError("還沒選時間。")
    try:
        local = datetime.fromisoformat(value.strip())
    except ValueError as error:
        raise ValueError("看不懂這個時間。") from error
    if local.tzinfo is not None:
        raise ValueError("時間要用台北時間。")
    return local.replace(tzinfo=TAIPEI).astimezone(UTC)


def to_input(moment: Optional[datetime]) -> str:
    return moment.astimezone(TAIPEI).strftime("%Y-%m-%dT%H:%M") if moment else ""


def stamp(moment: Optional[datetime]) -> str:
    """``12/25（五）20:00``。"""
    if moment is None:
        return ""
    at = moment.astimezone(TAIPEI)
    return f"{at.month}/{at.day}（{WEEKDAYS[at.weekday()]}）{at:%H:%M}"


def from_iso(value: object) -> Optional[datetime]:
    """存在紀錄裡的時間；沒有、壞掉、沒帶時區都當作沒有。"""
    try:
        moment = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.astimezone(UTC) if moment.tzinfo is not None else None


def check_ahead(at: datetime, now: Optional[datetime] = None) -> datetime:
    """影片要排的時間；太近就丟 ValueError，訊息直接給他看。"""
    if at < (now or datetime.now(UTC)) + MIN_LEAD:
        raise ValueError("最少要排在 15 分鐘以後；要馬上發就按「現在發布」。")
    return at


def is_late(moment: datetime, now: datetime) -> bool:
    return now - moment > LATE_AFTER
