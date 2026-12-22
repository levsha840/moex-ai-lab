"""Combo execution plan: GO sizing by market regime + ATM week overlay.

Rules agreed for the 100k working deposit:
- core 1h YUR open is the only entry
- calm day session -> 70% of equity in GO
- after 19:00 MSK or ATR14 >= 250 -> 50% GO
- drawdown from peak >= 3% -> ladder, start 3 lots, +1 per +15k
- ATM week x4 only if YUR >= 15k, session 10-18, calm ATR
- hard stop 400 pts
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

# Chart timestamps are MSK wall-clock tagged as UTC.
WALL = timezone.utc

EQUITY_DEFAULT = 1_000_000.0
GO_FALLBACK = 13_218.0
PRESS_FRAC = 0.70
CAUTION_FRAC = 0.50
ATR_CAUTION = 250.0
LATE_HOUR = 19
SESSION_START = 10
SESSION_END = 18
YUR_OPT_MIN = 15_000
OPT_CONTRACTS = 4
STOP_PTS = 400
DD_DEFEND = 0.03
LADDER_START = 3
LADDER_STEP = 15_000
MAX_LOTS = 16
STRIKE_STEP = 500


def _f(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _i(v: Any) -> int:
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def wall_hour(ts: int | float) -> int:
    return datetime.fromtimestamp(int(ts), tz=WALL).hour


def atr14(bars: list[dict[str, Any]]) -> float | None:
    if len(bars) < 2:
        return None
    trs: list[float] = []
    prev_close = None
    for b in bars:
        high, low, close = _f(b.get("high")), _f(b.get("low")), _f(b.get("close"))
        if prev_close is None:
            tr = high - low
        else:
            tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)
        prev_close = close
    window = trs[-14:]
    if not window:
        return None
    return sum(window) / len(window)


def nearest_strike(price: float, step: int = STRIKE_STEP) -> int:
    if price <= 0:
        return 0
    return int(round(price / step) * step)


def go_lots(equity: float, go: float, frac: float, max_lots: int = MAX_LOTS) -> int:
    if equity <= 0 or go <= 0 or frac <= 0:
        return 0
    lots = int((equity * frac) // go)
    return max(0, min(lots, max_lots))


def ladder_lots(equity: float, start_equity: float = EQUITY_DEFAULT) -> int:
    grown = LADDER_START + int(max(0.0, equity - start_equity) // LADDER_STEP)
    return max(1, min(grown, 12))


def regime_for(
    *,
    hour: int,
    atr: float | None,
    drawdown: float = 0.0,
) -> dict[str, Any]:
    atr_v = float(atr or 0)
    if drawdown >= DD_DEFEND:
        return {
            "id": "defend",
            "title": "защита",
            "frac": None,
            "why": f"просадка {drawdown * 100:.1f}% от пика ≥ 3% → лесенка",
        }
    late = hour >= LATE_HOUR
    hot = atr_v >= ATR_CAUTION
    if late or hot:
        bits = []
        if late:
            bits.append(f"час {hour}:00 ≥ 19:00")
        if hot:
            bits.append(f"ATR {atr_v:.0f} ≥ {ATR_CAUTION:.0f}")
        return {
            "id": "caution",
            "title": "осторожно",
            "frac": CAUTION_FRAC,
            "why": " · ".join(bits) + " → ГО 50%",
        }
    return {
        "id": "press",
        "title": "рабочий",
        "frac": PRESS_FRAC,
        "why": "день и спокойный ATR → ГО 70%",
    }


def option_overlay(
    *,
    side: str,
    contracts: int,
    hour: int,
    atr: float | None,
    price: float,
) -> dict[str, Any] | None:
    session = SESSION_START <= hour < SESSION_END
    calm = hour < LATE_HOUR and float(atr or 0) < ATR_CAUTION
    if contracts < YUR_OPT_MIN or not session or not calm:
        return None
    kind = "call" if side == "long" else "put"
    return {
        "kind": kind,
        "qty": OPT_CONTRACTS,
        "strike": nearest_strike(price),
        "tenor": "week",
        "why": f"Ю {contracts:,} ≥ 15k, сессия, спокойный ATR → ATM week ×{OPT_CONTRACTS}".replace(",", " "),
    }


def _core_hit(hits: list[dict[str, Any]]) -> dict[str, Any] | None:
    core = [h for h in hits if str(h.get("pattern") or "") == "yur_follow_open"]
    pool = core or hits
    if not pool:
        return None
    return sorted(pool, key=lambda h: int(h.get("time") or 0))[-1]


def build_combo_plan(
    bars: list[dict[str, Any]],
    hits: list[dict[str, Any]] | None = None,
    *,
    equity: float = EQUITY_DEFAULT,
    go: float | None = None,
    drawdown: float = 0.0,
    start_equity: float = EQUITY_DEFAULT,
) -> dict[str, Any]:
    go_v = float(go or 0) or GO_FALLBACK
    equity_v = float(equity or EQUITY_DEFAULT)
    atr = atr14(bars)
    last = bars[-1] if bars else {}
    ts = _i(last.get("time"))
    hour = wall_hour(ts) if ts else 12
    price = _f(last.get("close"))
    regime = regime_for(hour=hour, atr=atr, drawdown=drawdown)

    if regime["id"] == "defend":
        fut_lots = min(ladder_lots(equity_v, start_equity), go_lots(equity_v, go_v, PRESS_FRAC) or 1)
    else:
        fut_lots = go_lots(equity_v, go_v, float(regime["frac"] or PRESS_FRAC))
    fut_lots = max(fut_lots, 0)

    hit = _core_hit(hits or [])
    action = "wait"
    side = None
    overlay = None
    if hit:
        side = str(hit.get("side") or "")
        contracts = abs(_i(hit.get("contracts")))
        hit_hour = wall_hour(hit.get("time") or ts)
        hit_px = _f(hit.get("price")) or price
        overlay = option_overlay(
            side=side,
            contracts=contracts,
            hour=hit_hour,
            atr=atr,
            price=hit_px,
        )
        if side in ("long", "short") and fut_lots > 0:
            action = side

    stop = None
    if action in ("long", "short") and price:
        stop = price - STOP_PTS if action == "long" else price + STOP_PTS

    title = "ждать core 1h"
    if action == "long":
        title = f"ЛОНГ · {fut_lots} Si"
    elif action == "short":
        title = f"ШОРТ · {fut_lots} Si"
    if overlay and action in ("long", "short"):
        title += f" + {overlay['kind']} ×{overlay['qty']}"

    return {
        "id": "combo_go_atm4",
        "title": title,
        "action": action,
        "side": side,
        "regime": regime,
        "equity": round(equity_v, 2),
        "go": round(go_v, 2),
        "atr": None if atr is None else round(atr, 1),
        "hour": hour,
        "futures_lots": fut_lots if action != "wait" else fut_lots,
        "planned_lots": fut_lots,
        "stop_pts": STOP_PTS,
        "stop_price": None if stop is None else round(stop, 1),
        "option": overlay,
        "hit": hit,
        "rules": [
            "Вход только core 1h: Ю open ≥5k, свеча своего цвета, no-chase 350",
            "День и ATR < 250: размер ГО 70%",
            "После 19:00 или ATR ≥ 250: размер ГО 50%",
            "Просадка ≥ 3%: лесенка",
            "Ю ≥ 15k, сессия 10–18, спокойный ATR: ATM week ×4",
            "Стоп 400 пт, выход по встречному Ю или через 8 часов",
        ],
    }
