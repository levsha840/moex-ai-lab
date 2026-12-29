"""Follow rules for OJ, FF and GD: enter with the FIZ close, exit on a YUR close."""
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

WINDOW = 12  # FUTOI snapshots, about 60 minutes
MAX_WINDOW = timedelta(minutes=75)

SPECS: dict[str, dict[str, Any]] = {
    "OJ": {
        "ticker": "OJ",
        "name": "Orange",
        "entry": 261,
        "exit": 41,
        "exit_kind": "yur_snap",
    },
    "FF": {
        "ticker": "FF",
        "name": "TTF",
        "entry": 1959,
        "exit": 3430,
        "exit_kind": "yur_win",
    },
    "GD": {
        "ticker": "GD",
        "name": "Gold",
        "entry": 1850,
        "exit": 2810,
        "exit_kind": "yur_win",
    },
}


def spec_for(ticker: str) -> dict[str, Any]:
    spec = SPECS.get(ticker)
    if spec is None:
        raise KeyError(ticker)
    return spec


def _fmt(value: int) -> str:
    return f"{int(value):,}".replace(",", " ")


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
    """12 FUTOI snapshots, and the window itself no longer than 75 minutes."""
    if index + 1 < WINDOW:
        return None
    window = deltas[index - WINDOW + 1 : index + 1]
    start = _stamp(window[0])
    end = _stamp(window[-1])
    if start is None or end is None or end - start > MAX_WINDOW:
        return None
    return _close_window(window, who, WINDOW)


def entry_side(deltas: list[dict[str, Any]], threshold: int) -> str | None:
    """Follow the FIZ close. A long close is checked before a short close."""
    closed = close_at(deltas, len(deltas) - 1, "fiz") if deltas else None
    if not closed:
        return None
    if closed["long_close"] >= threshold:
        return "long"
    if closed["short_close"] >= threshold:
        return "short"
    return None


def yur_snap_side(last: dict[str, Any] | None, threshold: int) -> str | None:
    if not last:
        return None
    if _i(last.get("d_yur_long")) <= -threshold:
        return "long"
    if _i(last.get("d_yur_short")) <= -threshold:
        return "short"
    return None


def yur_window_side(deltas: list[dict[str, Any]], threshold: int) -> str | None:
    closed = close_at(deltas, len(deltas) - 1, "yur") if deltas else None
    if not closed:
        return None
    if closed["long_close"] >= threshold:
        return "long"
    if closed["short_close"] >= threshold:
        return "short"
    return None


def exit_reason(spec: dict[str, Any], open_side: str | None, deltas: list[dict[str, Any]]) -> str | None:
    if not open_side or not deltas:
        return None
    threshold = int(spec["exit"])
    shown = _fmt(threshold)
    if spec["exit_kind"] == "yur_win":
        closed = yur_window_side(deltas, threshold)
        if open_side == "short" and closed == "long":
            return f"юрики за 60 минут закрыли лонг от {shown}"
        if open_side == "long" and closed == "short":
            return f"юрики за 60 минут закрыли шорт от {shown}"
        return None
    last = deltas[-1]
    closed = yur_snap_side(last, threshold)
    if open_side == "short" and closed == "long":
        return f"юрики закрыли лонг от {shown}"
    if open_side == "long" and closed == "short":
        return f"юрики закрыли шорт от {shown}"
    return None


def entry_rule_text(spec: dict[str, Any]) -> str:
    extra = " Новый вход пропускается, пока выход по юрикам уже действует." if spec.get("ticker") == "FF" else ""
    return (
        f"Вход: физики за 60 минут закрыли от {_fmt(spec['entry'])}, окно не длиннее 75 минут. "
        f"Закрыли лонг — лонг. Закрыли шорт — шорт.{extra}"
    )


def exit_rule_text(spec: dict[str, Any]) -> str:
    shown = _fmt(spec["exit"])
    if spec["exit_kind"] == "yur_win":
        extra = " Новый вход пропускается, пока это условие выхода ещё действует." if spec.get("ticker") == "FF" else ""
        return (
            f"Выход: юрики за 60 минут закрыли от {shown} той стороны, которую закрыли физики. "
            f"Иначе выход на смене контракта.{extra}"
        )
    return (
        f"Выход: юрики закрыли от {shown} той стороны, которую закрыли физики. "
        "Иначе выход на смене контракта."
    )


def build_plan(
    spec: dict[str, Any],
    snaps: list[dict[str, Any]],
    *,
    today: date | None = None,
    expiry: str | None = None,
    equity: float = 100_000.0,
    go: float = 0.0,
    open_side: str | None = None,
    free: float | None = None,
) -> dict[str, Any]:
    ticker = str(spec["ticker"])
    entry = int(spec["entry"])
    exit_at = int(spec["exit"])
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
    side = entry_side(deltas, entry)
    near_expiry = days_left is not None and days_left <= EXPIRY_SKIP_DAYS
    window_long = bool(deltas) and len(deltas) >= WINDOW and closed is None
    action = "wait"
    reason = "нет ФУТОИ"
    if not snaps:
        reason = "нет ФУТОИ"
    elif len(deltas) < WINDOW:
        reason = f"мало срезов ФУТОИ: {len(deltas)} из {WINDOW}"
    elif open_side:
        why_exit = exit_reason(spec, open_side, deltas)
        action = "exit" if why_exit else "hold"
        if why_exit:
            reason = why_exit
        elif spec["exit_kind"] == "yur_win":
            reason = f"позиция открыта, ждём закрытие юриков от {_fmt(exit_at)} за 60 минут против неё"
        else:
            reason = f"позиция открыта, ждём закрытие юриков от {_fmt(exit_at)} против неё"
    elif near_expiry:
        reason = f"до экспирации {days_left} торг. дн., новый вход пропускаем"
    elif window_long:
        reason = "окно из 12 срезов длиннее 75 минут"
    elif side and lots <= 0:
        reason = f"сигнал есть, но {deposit_frac_pct()}% депозита не хватает на 1 контракт"
    elif side and ticker == "FF" and exit_reason(spec, side, deltas):
        # The 60-minute YUR exit can already be true on the entry snapshot.
        # Entering then exits on the next poll and pays the spread again.
        reason = "выход по газу уже действует, новый вход пропускаем"
    elif side:
        action = side
        closed_side = "лонг" if side == "long" else "шорт"
        reason = f"физики за 60 минут закрыли {closed_side} от {_fmt(entry)}"
    else:
        reason = (
            f"закрытие физиков за 60 минут: лонг {shown['long_close']}, "
            f"шорт {shown['short_close']}, порог {_fmt(entry)}"
        )
    yur_close = (
        yur_window_side(deltas, exit_at)
        if spec["exit_kind"] == "yur_win"
        else yur_snap_side(last, exit_at)
    )
    return {
        "id": f"{ticker.lower()}_follow_{entry}",
        "action": action,
        "can_take": action in ("long", "short"),
        "direction": side or "wait",
        "reason": reason,
        "title": f"следование закрытию физиков {ticker}",
        "entry_rule": entry_rule_text(spec),
        "exit_rule": exit_rule_text(spec),
        "fiz_long_close": shown["long_close"],
        "fiz_short_close": shown["short_close"],
        "yur_long_close": (yur or {}).get("long_close"),
        "yur_short_close": (yur or {}).get("short_close"),
        "window": shown["n"],
        "threshold": entry,
        "exit_threshold": exit_at,
        "exit_kind": spec["exit_kind"],
        "days_left": days_left,
        "expiry": expiry_day.isoformat() if expiry_day else None,
        "near_expiry": near_expiry,
        "planned_lots": lots,
        "deposit_frac": DEPOSIT_FRAC,
        "go": go,
        "equity": equity,
        "snapshot_time": (last or {}).get("time"),
        "systime": (last or {}).get("systime"),
        "yur_close": yur_close,
        "d_yur_long": _i((last or {}).get("d_yur_long")),
        "d_yur_short": _i((last or {}).get("d_yur_short")),
        "unit_label": ticker,
    }


def signal_marks(spec: dict[str, Any], snaps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deltas = with_deltas(snaps)
    marks: list[dict[str, Any]] = []
    prev_side = None
    prev_exit = None
    entry = int(spec["entry"])
    exit_at = int(spec["exit"])
    for i, row in enumerate(deltas):
        prefix = deltas[: i + 1]
        side = entry_side(prefix, entry) if i + 1 >= WINDOW else None
        if side and spec.get("ticker") == "FF" and exit_reason(spec, side, prefix):
            side = None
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
                    "label": "лонг" if side == "long" else "шорт",
                }
            )
        prev_side = side
        if spec["exit_kind"] == "yur_win":
            closed_yur = yur_window_side(prefix, exit_at)
        else:
            closed_yur = yur_snap_side(row, exit_at)
        if closed_yur and closed_yur != prev_exit:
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
        prev_exit = closed_yur
    return marks


def live_payload(spec: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    ticker = str(spec["ticker"])
    action = str(plan.get("action") or "wait")
    direction = action if action in ("long", "short") else "wait"
    return {
        "ok": True,
        "can_take": bool(plan.get("can_take")),
        "direction": direction,
        "action": action,
        "reason": plan.get("reason"),
        "title": plan.get("title") or f"следование закрытию физиков {ticker}",
        "in_session": True,
        "score": None,
        "structure": f"{ticker.lower()}_follow",
        "unit": f"фьючерс {ticker}, {deposit_frac_pct()}% депозита",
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
