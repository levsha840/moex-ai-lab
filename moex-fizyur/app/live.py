from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from app.timeutil import bar_bucket, msk_now, msk_wall_now, parse_hms, wall_ts


def _f(v: Any) -> float | None:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if n == n else None  # noqa: PLR0124


def _pos(v: Any) -> float | None:
    n = _f(v)
    if n is None or n <= 0:
        return None
    return n


def quote_age_sec(updatetime: str | None, now: datetime | None = None) -> int | None:
    parts = parse_hms(updatetime)
    if not parts:
        return None
    now = now or msk_now()
    h, m, s = parts
    tick = now.replace(hour=h, minute=m, second=s, microsecond=0)
    age = (now - tick).total_seconds()
    if age < -12 * 3600:
        age += 24 * 3600
    if age > 20 * 3600:
        age -= 24 * 3600
    return int(age)


def session_status(now: datetime | None = None, updatetime: str | None = None) -> dict[str, Any]:
    now = now or msk_now()
    minutes = now.hour * 60 + now.minute
    # FORTS: 09:00–14:00, 14:05–18:50, 19:00–23:50 (MSK).
    in_session = (
        (9 * 60 <= minutes < 14 * 60)
        or (14 * 60 + 5 <= minutes < 18 * 60 + 50)
        or (19 * 60 <= minutes < 23 * 60 + 50)
    )
    age = quote_age_sec(updatetime, now)
    if in_session and age is not None and 0 <= age <= 90:
        state = "live"
        label = "LIVE"
    elif in_session and age is not None and age <= 15 * 60:
        state = "delayed"
        label = "тикер"
    elif in_session:
        state = "open"
        label = "сессия"
    else:
        state = "closed"
        label = "закрыто"
    return {"state": state, "label": label, "in_session": in_session, "age_sec": age}


def dte_days(last_trade_date: str | None, today: str | None = None) -> int | None:
    if not last_trade_date:
        return None
    try:
        exp = datetime.strptime(str(last_trade_date)[:10], "%Y-%m-%d").date()
        day = datetime.strptime(str(today or msk_now().date().isoformat())[:10], "%Y-%m-%d").date()
    except ValueError:
        return None
    return (exp - day).days


def build_quote(
    *,
    ticker: str,
    secid: str,
    security: dict[str, Any],
    market: dict[str, Any],
    tf_minutes: int = 5,
    basis: float | None = None,
) -> dict[str, Any]:
    last = _pos(market.get("LAST")) or _pos(market.get("SETTLEPRICE"))
    bid = _pos(market.get("BID"))
    offer = _pos(market.get("OFFER"))
    spread = _f(market.get("SPREAD"))
    if spread is None and bid and offer:
        spread = offer - bid
    expiry = str(security.get("LASTTRADEDATE") or "")[:10] or None
    sess = session_status(updatetime=str(market.get("UPDATETIME") or "") or None)
    return {
        "ticker": ticker,
        "secid": secid,
        "name": security.get("SHORTNAME"),
        "last": last,
        "bid": bid,
        "offer": offer,
        "spread": spread,
        "open": _pos(market.get("OPEN")),
        "high": _pos(market.get("HIGH")),
        "low": _pos(market.get("LOW")),
        "change": _f(market.get("LASTCHANGE")),
        "change_pct": _f(market.get("LASTTOPREVPRICE")),
        "oi": _f(market.get("OPENPOSITION")),
        "oi_change": _f(market.get("OICHANGE")),
        "volume": _f(market.get("VOLTODAY")),
        "trades": _f(market.get("NUMTRADES")),
        "settle": _pos(market.get("SETTLEPRICE")),
        "prev_settle": _pos(security.get("PREVSETTLEPRICE")),
        "updatetime": market.get("UPDATETIME") or market.get("TIME"),
        "systime": market.get("SYSTIME"),
        "expiry": expiry,
        "dte": dte_days(expiry),
        "minstep": _pos(security.get("MINSTEP")),
        "lotvolume": _f(security.get("LOTVOLUME")),
        "stepprice": _pos(security.get("STEPPRICE")) or 1.0,
        "fee": _f(security.get("BUYSELLFEE")),
        "initial_margin": _f(security.get("INITIALMARGIN")),
        "asset": security.get("ASSETCODE") or ticker,
        "basis": basis,
        "session": sess,
        "tf_minutes": int(tf_minutes),
        "trade_date": msk_now().date().isoformat(),
    }


def forming_bar(
    agg_bars: list[dict[str, Any]],
    last: float | None,
    minutes: int,
    now_wall: datetime | None = None,
) -> dict[str, Any] | None:
    wall = now_wall or msk_wall_now()
    key = bar_bucket(wall, minutes).strftime("%Y-%m-%d %H:%M:%S")
    found = None
    for bar in reversed(agg_bars or []):
        if str(bar.get("time") or "")[:19] == key:
            found = bar
            break
    px = last if last and last > 0 else None
    if found:
        out = {
            "time_str": key,
            "open": float(found["open"]),
            "high": float(found["high"]),
            "low": float(found["low"]),
            "close": float(found["close"]),
            "volume": int(found.get("volume") or 0),
        }
        if px:
            out["high"] = max(out["high"], px)
            out["low"] = min(out["low"], px)
            out["close"] = px
        out["time"] = wall_ts(key)
        return out
    if not px:
        return None
    return {
        "time_str": key,
        "time": wall_ts(key),
        "open": px,
        "high": px,
        "low": px,
        "close": px,
        "volume": 0,
    }


def today_from() -> tuple[str, str]:
    day = msk_now().date()
    return day.isoformat(), (day + timedelta(days=1)).isoformat()
