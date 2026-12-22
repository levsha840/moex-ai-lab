"""RTS rule: fade a 30-minute FIZ close of at least 910, exit on a 30-minute YUR close."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from app.fiz_fade import (
    DEPOSIT_FRAC,
    deposit_frac_pct,
    EXPIRY_SKIP_DAYS,
    lots_for_deposit,
    trading_days_left,
    with_deltas,
)

ENTRY_CLOSE = 910
EXIT_CLOSE = 349
WINDOW = 6  # FUTOI snapshots, about 30 minutes
MAX_WINDOW = timedelta(minutes=40)


def _i(value: Any) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


def _stamp(row: dict[str, Any] | None) -> datetime | None:
    raw = str((row or {}).get("time") or "")[:19]
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _close_window(deltas: list[dict[str, Any]], who: str, width: int = WINDOW) -> dict[str, int]:
    window = deltas[-width:] if len(deltas) >= width else []
    long_close = -sum(_i(row.get(f"d_{who}_long")) for row in window)
    short_close = -sum(_i(row.get(f"d_{who}_short")) for row in window)
    return {"long_close": long_close, "short_close": short_close, "n": len(window)}


def fiz_close_window(deltas: list[dict[str, Any]], width: int = WINDOW) -> dict[str, int]:
    return _close_window(deltas, "fiz", width)


def close_at(deltas: list[dict[str, Any]], index: int, who: str = "fiz") -> dict[str, int] | None:
    """6 FUTOI snapshots, and the window itself no longer than 40 minutes."""
    if index + 1 < WINDOW:
        return None
    window = deltas[index - WINDOW + 1 : index + 1]
    start = _stamp(window[0])
    end = _stamp(window[-1])
    if start is None or end is None or end - start > MAX_WINDOW:
        return None
    return _close_window(window, who, WINDOW)


def entry_side(deltas: list[dict[str, Any]], threshold: int = ENTRY_CLOSE) -> str | None:
    """Fade the FIZ close. A long close is checked before a short close."""
    closed = close_at(deltas, len(deltas) - 1, "fiz") if deltas else None
    if not closed:
        return None
    if closed["long_close"] >= threshold:
        return "short"
    if closed["short_close"] >= threshold:
        return "long"
    return None


def exit_reason(open_side: str | None, deltas: list[dict[str, Any]], threshold: int = EXIT_CLOSE) -> str | None:
    """Exit when YUR closed the faded side over the same 30-minute window."""
    if not open_side or not deltas:
        return None
    closed = close_at(deltas, len(deltas) - 1, "yur")
    if not closed:
        return None
    if open_side == "short" and closed["long_close"] >= threshold:
        return f"юрики за 30 минут закрыли лонг {closed['long_close']} от {threshold}"
    if open_side == "long" and closed["short_close"] >= threshold:
        return f"юрики за 30 минут закрыли шорт {closed['short_close']} от {threshold}"
    return None


def yur_close_side(deltas: list[dict[str, Any]], threshold: int = EXIT_CLOSE) -> str | None:
    closed = close_at(deltas, len(deltas) - 1, "yur") if deltas else None
    if not closed:
        return None
    if closed["long_close"] >= threshold:
        return "long"
    if closed["short_close"] >= threshold:
        return "short"
    return None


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
    closed = close_at(deltas, len(deltas) - 1, "fiz") if deltas else None
    shown = closed or (fiz_close_window(deltas) if deltas else {"long_close": 0, "short_close": 0, "n": 0})
    yur = close_at(deltas, len(deltas) - 1, "yur") if deltas else None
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
    window_long = bool(deltas) and len(deltas) >= WINDOW and closed is None
    action = "wait"
    reason = "нет ФУТОИ"
    if not snaps:
        reason = "нет ФУТОИ"
    elif len(deltas) < WINDOW:
        reason = f"мало срезов ФУТОИ: {len(deltas)} из {WINDOW}"
    elif open_side:
        why_exit = exit_reason(open_side, deltas)
        action = "exit" if why_exit else "hold"
        reason = why_exit or "позиция открыта, ждём закрытие юриков от 349 за 30 минут против неё"
    elif near_expiry:
        reason = f"до экспирации {days_left} торг. дн., новый вход пропускаем"
    elif window_long:
        reason = "окно из 6 срезов длиннее 40 минут"
    elif side and lots <= 0:
        reason = f"сигнал есть, но {deposit_frac_pct()}% депозита не хватает на 1 контракт"
    elif side:
        action = side
        closed_side = "лонг" if side == "short" else "шорт"
        reason = f"физики за 30 минут закрыли {closed_side} от {ENTRY_CLOSE}"
    else:
        reason = (
            f"закрытие физиков за 30 минут: лонг {shown['long_close']}, "
            f"шорт {shown['short_close']}, порог {ENTRY_CLOSE}"
        )
    return {
        "id": "ri_fade_910",
        "action": action,
        "can_take": action in ("long", "short"),
        "direction": side or "wait",
        "reason": reason,
        "title": "фейд закрытия физиков RI",
        "entry_rule": "Вход: физики за 30 минут закрыли от 910, окно не длиннее 40 минут. Закрыли лонг — шорт. Закрыли шорт — лонг.",
        "exit_rule": "Выход: юрики за 30 минут закрыли от 349 той стороны, которую закрыли физики. Иначе выход на смене контракта.",
        "fiz_long_close": shown["long_close"],
        "fiz_short_close": shown["short_close"],
        "yur_long_close": (yur or {}).get("long_close"),
        "yur_short_close": (yur or {}).get("short_close"),
        "window": shown["n"],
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
        "yur_close": yur_close_side(deltas),
        "d_yur_long": _i((last or {}).get("d_yur_long")),
        "d_yur_short": _i((last or {}).get("d_yur_short")),
        "unit_label": "RI",
    }


def signal_marks(snaps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deltas = with_deltas(snaps)
    marks: list[dict[str, Any]] = []
    prev_side = None
    prev_exit = None
    for i, row in enumerate(deltas):
        prefix = deltas[: i + 1]
        side = entry_side(prefix) if i + 1 >= WINDOW else None
        if side and side != prev_side:
            closed = close_at(prefix, i, "fiz") or {"long_close": 0, "short_close": 0}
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
        closed_yur = yur_close_side(prefix)
        if closed_yur and closed_yur != prev_exit:
            yur = close_at(prefix, i, "yur") or {"long_close": 0, "short_close": 0}
            marks.append(
                {
                    "time": row.get("time"),
                    "systime": row.get("systime"),
                    "kind": "exit",
                    "side": closed_yur,
                    "d_yur_long": -int(yur["long_close"]),
                    "d_yur_short": -int(yur["short_close"]),
                    "label": "Ю×лонг" if closed_yur == "long" else "Ю×шорт",
                }
            )
        prev_exit = closed_yur
    return marks


def live_payload(plan: dict[str, Any]) -> dict[str, Any]:
    action = str(plan.get("action") or "wait")
    direction = action if action in ("long", "short") else "wait"
    return {
        "ok": True,
        "can_take": bool(plan.get("can_take")),
        "direction": direction,
        "action": action,
        "reason": plan.get("reason"),
        "title": plan.get("title") or "фейд закрытия физиков RI",
        "in_session": True,
        "score": None,
        "structure": "ri_fade",
        "unit": f"фьючерс RI, {deposit_frac_pct()}% депозита",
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
