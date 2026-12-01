from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

MSK = ZoneInfo("Europe/Moscow")


def msk_now() -> datetime:
    return datetime.now(MSK)


def msk_wall_now() -> datetime:
    """Moscow wall-clock as a naive datetime (ISS candle timestamps)."""
    return msk_now().replace(tzinfo=None)


def wall_ts(value: str | datetime | None) -> int | None:
    """Tag ISS/Moscow wall-clock as UTC so Lightweight Charts shows 10:00 as 10:00."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value.replace(tzinfo=None)
    else:
        try:
            dt = datetime.strptime(str(value)[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    return int(dt.replace(tzinfo=timezone.utc).timestamp())


def bar_bucket(dt: datetime, minutes: int) -> datetime:
    wall = dt.replace(tzinfo=None, second=0, microsecond=0)
    minutes = max(int(minutes or 1), 1)
    if minutes >= 1440:
        return wall.replace(hour=0, minute=0)
    total = wall.hour * 60 + wall.minute
    snapped = (total // minutes) * minutes
    return wall.replace(hour=snapped // 60, minute=snapped % 60)


def parse_hms(value: str | None) -> tuple[int, int, int] | None:
    raw = str(value or "").strip()
    if len(raw) < 8:
        return None
    try:
        h, m, s = raw[:8].split(":")
        return int(h), int(m), int(s)
    except ValueError:
        return None
