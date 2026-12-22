"""Si rule: fade a 60-minute FIZ close, exit on a YUR close against the position."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

ENTRY_CLOSE = 8000
EXIT_CLOSE = 8000
WINDOW = 12  # FUTOI snapshots, about 60 minutes
EXPIRY_SKIP_DAYS = 5
DEPOSIT_FRAC = 0.15


def deposit_frac_pct() -> int:
    return int(round(DEPOSIT_FRAC * 100))


def _i(value: Any) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


def with_deltas(snaps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    prev = None
    for snap in snaps:
        row = dict(snap)
        if prev is None:
            for who in ("fiz", "yur"):
                for side in ("long", "short"):
                    row[f"d_{who}_{side}"] = 0
        else:
            for who in ("fiz", "yur"):
                for side in ("long", "short"):
                    row[f"d_{who}_{side}"] = _i(snap.get(f"{who}_{side}")) - _i(prev.get(f"{who}_{side}"))
        out.append(row)
        prev = snap
    return out


def fiz_close_window(deltas: list[dict[str, Any]], width: int = WINDOW) -> dict[str, int]:
    window = deltas[-width:] if len(deltas) >= width else []
    long_close = -sum(_i(row.get("d_fiz_long")) for row in window)
    short_close = -sum(_i(row.get("d_fiz_short")) for row in window)
    return {"long_close": long_close, "short_close": short_close, "n": len(window)}


def entry_side(deltas: list[dict[str, Any]], threshold: int = ENTRY_CLOSE) -> str | None:
    """Fade the FIZ close. A long close is checked before a short close."""
    if len(deltas) < WINDOW:
        return None
    closed = fiz_close_window(deltas)
    if closed["long_close"] >= threshold:
        return "short"
    if closed["short_close"] >= threshold:
        return "long"
    return None


def yur_close_side(last: dict[str, Any] | None, threshold: int = EXIT_CLOSE) -> str | None:
    """Return 'long' if YUR closed longs, 'short' if YUR closed shorts. Long close wins ties."""
    if not last:
        return None
    if _i(last.get("d_yur_long")) <= -threshold:
        return "long"
    if _i(last.get("d_yur_short")) <= -threshold:
        return "short"
    return None


def exit_reason(open_side: str, last: dict[str, Any] | None, threshold: int = EXIT_CLOSE) -> str | None:
    closed = yur_close_side(last, threshold)
    if open_side == "short" and closed == "long":
        return "юрики закрыли лонг от 8 000"
    if open_side == "long" and closed == "short":
        return "юрики закрыли шорт от 8 000"
    return None


def trading_days_left(today: date, expiry: date) -> int:
    """Weekdays strictly after today through expiry. Expiry day itself is 0 if today is expiry."""
    if expiry <= today:
        return 0
    left = 0
    cur = today
    while cur < expiry:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            left += 1
    return left


def lots_for_deposit(equity: float, go: float, frac: float = DEPOSIT_FRAC, free: float | None = None) -> int:
    if equity <= 0 or go <= 0 or frac <= 0:
        return 0
    budget = equity * frac
    lots = int(budget // go)
    available = equity if free is None else max(0.0, free)
    fit = int(available // go)
    return max(0, min(lots, fit))


def build_plan(
    snaps: list[dict[str, Any]],
    *,
    today: date | None = None,
    expiry: str | None = None,
    equity: float = 100_000.0,
    go: float = 0.0,
    open_side: str | None = None,
    free: float | None = None,
) -> dict[str, Any]:
    deltas = with_deltas(snaps)
    closed = fiz_close_window(deltas) if deltas else {"long_close": 0, "short_close": 0, "n": 0}
    last = deltas[-1] if deltas else None
    day = today or date.today()
    expiry_day = None
    days_left = None
    if expiry:
        try:
            expiry_day = date.fromisoformat(str(expiry)[:10])
            days_left = trading_days_left(day, expiry_day)
        except ValueError:
            expiry_day = None
    lots = lots_for_deposit(equity, go, free=free)
    side = entry_side(deltas)
    near_expiry = days_left is not None and days_left <= EXPIRY_SKIP_DAYS
    action = "wait"
    reason = "нет ФУТОИ"
    if not snaps:
        reason = "нет ФУТОИ"
    elif len(deltas) < WINDOW:
        reason = f"мало срезов ФУТОИ: {len(deltas)} из {WINDOW}"
    elif open_side:
        why_exit = exit_reason(open_side, last)
        action = "exit" if why_exit else "hold"
        reason = why_exit or "позиция открыта, ждём закрытие юриков от 8 000 против неё"
    elif near_expiry:
        reason = f"до экспирации {days_left} торг. дн., новый вход пропускаем"
    elif side and lots <= 0:
        reason = f"сигнал есть, но {deposit_frac_pct()}% депозита не хватает на 1 контракт"
    elif side:
        action = side
        closed_side = "лонг" if side == "short" else "шорт"
        reason = f"физики за 60 минут закрыли {closed_side} от {ENTRY_CLOSE}"
    else:
        reason = (
            f"закрытие физиков за 60 минут: лонг {closed['long_close']}, "
            f"шорт {closed['short_close']}, порог {ENTRY_CLOSE}"
        )
    return {
        "id": "fiz_fade_60m",
        "action": action,
        "can_take": action in ("long", "short"),
        "direction": side or "wait",
        "reason": reason,
        "title": "фейд закрытия физиков",
        "entry_rule": "Вход: физики за 60 минут закрыли от 8 000. Закрыли лонг — шорт. Закрыли шорт — лонг.",
        "exit_rule": "Выход: юрики закрыли от 8 000 той стороны, которую закрыли физики. Иначе выход на смене контракта.",
        "fiz_long_close": closed["long_close"],
        "fiz_short_close": closed["short_close"],
        "window": closed["n"],
        "threshold": ENTRY_CLOSE,
        "exit_threshold": EXIT_CLOSE,
        "days_left": days_left,
        "expiry": expiry_day.isoformat() if expiry_day else None,
        "near_expiry": near_expiry,
        "planned_lots": lots,
        "deposit_frac": DEPOSIT_FRAC,
        "go": go,
        "equity": equity,
        "snapshot_time": (last or {}).get("time"),
        "systime": (last or {}).get("systime"),
        "yur_close": yur_close_side(last),
        "d_yur_long": _i((last or {}).get("d_yur_long")),
        "d_yur_short": _i((last or {}).get("d_yur_short")),
    }


def signal_marks(snaps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Entry edges of the 60m FIZ fade, plus YUR close snapshots used for exit."""
    deltas = with_deltas(snaps)
    marks: list[dict[str, Any]] = []
    prev_side = None
    for i, row in enumerate(deltas):
        side = entry_side(deltas[: i + 1]) if i + 1 >= WINDOW else None
        if side and side != prev_side:
            closed = fiz_close_window(deltas[: i + 1])
            marks.append(
                {
                    "time": row.get("time"),
                    "systime": row.get("systime"),
                    "kind": "entry",
                    "side": side,
                    "fiz_long_close": closed["long_close"],
                    "fiz_short_close": closed["short_close"],
                    "label": "шорт" if side == "short" else "лонг",
                }
            )
        prev_side = side
        closed_yur = yur_close_side(row)
        if closed_yur:
            marks.append(
                {
                    "time": row.get("time"),
                    "systime": row.get("systime"),
                    "kind": "exit",
                    "side": closed_yur,
                    "d_yur_long": _i(row.get("d_yur_long")),
                    "d_yur_short": _i(row.get("d_yur_short")),
                    "label": "Ю×лонг" if closed_yur == "long" else "Ю×шорт",
                }
            )
    return marks


def live_payload(plan: dict[str, Any]) -> dict[str, Any]:
    """Shape the fade plan for the terminal signal badge."""
    action = str(plan.get("action") or "wait")
    direction = action if action in ("long", "short") else "wait"
    return {
        "ok": True,
        "can_take": bool(plan.get("can_take")),
        "direction": direction,
        "action": action,
        "reason": plan.get("reason"),
        "title": plan.get("title") or "фейд закрытия физиков",
        "in_session": True,
        "score": None,
        "structure": "fiz_fade",
        "unit": f"фьючерс Si, {deposit_frac_pct()}% депозита",
        "planned_lots": plan.get("planned_lots"),
        "fiz_long_close": plan.get("fiz_long_close"),
        "fiz_short_close": plan.get("fiz_short_close"),
        "days_left": plan.get("days_left"),
        "snapshot_time": plan.get("snapshot_time"),
        "systime": plan.get("systime"),
        "entry_rule": plan.get("entry_rule"),
        "exit_rule": plan.get("exit_rule"),
        "marker": None,
    }
