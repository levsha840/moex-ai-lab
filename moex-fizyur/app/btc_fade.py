"""Bitcoin rule: fade a 60-minute FIZ close above the prior-day 95th percentile."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from app.fiz_fade import (
    DEPOSIT_FRAC,
    deposit_frac_pct,
    EXPIRY_SKIP_DAYS,
    WINDOW,
    fiz_close_window,
    lots_for_deposit,
    trading_days_left,
    with_deltas,
)

PERCENTILE = 0.95
MIN_SAMPLES = 200
HOLD_SNAPS = 12
MAX_WINDOW = timedelta(minutes=75)
LOOKBACK_DAYS = 8


def percentile(values: list[int], p: float = PERCENTILE) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * p))))
    return ordered[idx]


def _stamp(row: dict[str, Any]) -> datetime | None:
    raw = str(row.get("time") or "")[:19]
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def close_at(deltas: list[dict[str, Any]], index: int) -> dict[str, int] | None:
    if index + 1 < WINDOW:
        return None
    window = deltas[index - WINDOW + 1 : index + 1]
    start = _stamp(window[0])
    end = _stamp(window[-1])
    if start is None or end is None or end - start > MAX_WINDOW:
        return None
    closed = fiz_close_window(window)
    return closed


def prior_closes(snaps: list[dict[str, Any]], day: date) -> list[int]:
    start = day - timedelta(days=LOOKBACK_DAYS)
    prior = []
    for snap in snaps:
        stamp = str(snap.get("tradedate") or snap.get("time") or "")[:10]
        try:
            snap_day = date.fromisoformat(stamp)
        except ValueError:
            continue
        if start <= snap_day < day:
            prior.append(snap)
    deltas = with_deltas(prior)
    values: list[int] = []
    for i in range(len(deltas)):
        closed = close_at(deltas, i)
        if not closed:
            continue
        if closed["long_close"] > 0:
            values.append(closed["long_close"])
        if closed["short_close"] > 0:
            values.append(closed["short_close"])
    return values


def threshold_for(snaps: list[dict[str, Any]], day: date) -> int | None:
    values = prior_closes(snaps, day)
    if len(values) < MIN_SAMPLES:
        return None
    return max(1, percentile(values))


def entry_side(deltas: list[dict[str, Any]], threshold: int | None) -> str | None:
    if threshold is None or len(deltas) < WINDOW:
        return None
    closed = close_at(deltas, len(deltas) - 1)
    if not closed:
        return None
    if closed["long_close"] >= threshold:
        return "short"
    if closed["short_close"] >= threshold:
        return "long"
    return None


def snaps_after(snaps: list[dict[str, Any]], entry_time: str) -> int:
    if not entry_time:
        return 0
    return sum(1 for snap in snaps if str(snap.get("time") or "") > entry_time[:19])


def build_plan(
    snaps: list[dict[str, Any]],
    *,
    prior_snaps: list[dict[str, Any]] | None = None,
    today: date | None = None,
    expiry: str | None = None,
    equity: float = 100_000.0,
    go: float = 0.0,
    open_side: str | None = None,
    entry_time: str | None = None,
    free: float | None = None,
) -> dict[str, Any]:
    day = today or date.today()
    history = list(prior_snaps or []) + list(snaps)
    threshold = threshold_for(history, day)
    deltas = with_deltas(snaps)
    closed = close_at(deltas, len(deltas) - 1) if deltas else None
    last = deltas[-1] if deltas else None
    expiry_day = None
    days_left = None
    if expiry:
        try:
            expiry_day = date.fromisoformat(str(expiry)[:10])
            days_left = trading_days_left(day, expiry_day)
        except ValueError:
            expiry_day = None
    lots = lots_for_deposit(equity, go, free=free)
    side = entry_side(deltas, threshold)
    near_expiry = days_left is not None and days_left <= EXPIRY_SKIP_DAYS
    held = snaps_after(snaps, entry_time or "")
    action = "wait"
    reason = "нет ФУТОИ"
    long_close = (closed or {}).get("long_close", 0)
    short_close = (closed or {}).get("short_close", 0)
    if not snaps:
        reason = "нет ФУТОИ"
    elif len(deltas) < WINDOW or closed is None:
        reason = f"мало срезов ФУТОИ: {len(deltas)} из {WINDOW}"
    elif open_side:
        if held >= HOLD_SNAPS:
            action = "exit"
            reason = f"удержание {HOLD_SNAPS} срезов, около 60 минут"
        else:
            action = "hold"
            reason = f"позиция открыта, выход через {HOLD_SNAPS - held} срезов"
    elif threshold is None:
        reason = "мало прошлых срезов, порог объёма ещё не посчитан"
    elif near_expiry:
        reason = f"до экспирации {days_left} торг. дн., новый вход пропускаем"
    elif side and lots <= 0:
        reason = f"сигнал есть, но {deposit_frac_pct()}% депозита не хватает на 1 контракт"
    elif side:
        action = side
        closed_side = "лонг" if side == "short" else "шорт"
        reason = f"физики за 60 минут закрыли {closed_side} от {threshold}"
    else:
        reason = (
            f"закрытие физиков за 60 минут: лонг {long_close}, "
            f"шорт {short_close}, порог {threshold}"
        )
    return {
        "id": "btc_fade_p95",
        "action": action,
        "can_take": action in ("long", "short"),
        "direction": side or "wait",
        "reason": reason,
        "title": "фейд закрытия физиков BT",
        "entry_rule": "Вход: физики за 60 минут закрыли не меньше 95-го процентиля прошлых дней. Закрыли лонг — шорт. Закрыли шорт — лонг.",
        "exit_rule": "Выход через 12 срезов ФУТОИ, около 60 минут, либо на смене контракта.",
        "fiz_long_close": long_close,
        "fiz_short_close": short_close,
        "window": WINDOW if closed else 0,
        "threshold": threshold,
        "days_left": days_left,
        "expiry": expiry_day.isoformat() if expiry_day else None,
        "near_expiry": near_expiry,
        "planned_lots": lots,
        "deposit_frac": DEPOSIT_FRAC,
        "go": go,
        "equity": equity,
        "held_snaps": held,
        "snapshot_time": (last or {}).get("time"),
        "systime": (last or {}).get("systime"),
        "unit_label": "BT",
    }


def live_payload(plan: dict[str, Any]) -> dict[str, Any]:
    action = str(plan.get("action") or "wait")
    direction = action if action in ("long", "short") else "wait"
    return {
        "ok": True,
        "can_take": bool(plan.get("can_take")),
        "direction": direction,
        "action": action,
        "reason": plan.get("reason"),
        "title": plan.get("title") or "фейд закрытия физиков BT",
        "in_session": True,
        "score": None,
        "structure": "btc_fade",
        "unit": f"фьючерс BT, {deposit_frac_pct()}% депозита",
        "planned_lots": plan.get("planned_lots"),
        "fiz_long_close": plan.get("fiz_long_close"),
        "fiz_short_close": plan.get("fiz_short_close"),
        "threshold": plan.get("threshold"),
        "days_left": plan.get("days_left"),
        "snapshot_time": plan.get("snapshot_time"),
        "systime": plan.get("systime"),
        "entry_rule": plan.get("entry_rule"),
        "exit_rule": plan.get("exit_rule"),
        "marker": None,
    }


def signal_marks(snaps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    marks: list[dict[str, Any]] = []
    prev_side = None
    for i, row in enumerate(snaps):
        day_raw = str(row.get("tradedate") or row.get("time") or "")[:10]
        try:
            day = date.fromisoformat(day_raw)
        except ValueError:
            continue
        threshold = threshold_for(snaps[: i + 1], day)
        side = entry_side(with_deltas(snaps[: i + 1]), threshold)
        if side and side != prev_side:
            closed = close_at(with_deltas(snaps[: i + 1]), i) or {}
            marks.append(
                {
                    "time": row.get("time"),
                    "systime": row.get("systime"),
                    "kind": "entry",
                    "side": side,
                    "fiz_long_close": closed.get("long_close"),
                    "fiz_short_close": closed.get("short_close"),
                    "label": "шорт" if side == "short" else "лонг",
                }
            )
        prev_side = side
    return marks
