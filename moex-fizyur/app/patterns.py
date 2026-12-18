"""Working FIZ/YUR trade patterns mined from live Cluster / FUTOI markers.

Core edge on the recent Si window was not «fade the crowd», but following
large YUR *opens* with filters that kill chase entries.

Patterns are intentionally simple and event-driven (cluster markers), so they
map 1:1 to what the chart shows.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

MSK = timezone(timedelta(hours=3))

Side = Literal["long", "short"]
ExitMode = Literal["opp", "opp_or_time", "time"]


@dataclass(frozen=True)
class PatternSpec:
    id: str
    title: str
    thesis: str
    who: Literal["yur"] = "yur"
    action: Literal["open"] = "open"
    min_contracts: int = 5000
    confirm_candle: bool = True
    no_chase_pts: int | None = 350
    session_only: bool = False
    skip_hour_ge: int | None = None
    max_hold_bars: int = 8
    exit_mode: ExitMode = "opp_or_time"
    # Quality gates for «working» label on a sample
    min_trades: int = 4
    min_winrate: float = 0.6
    min_profit_factor: float = 1.5


# Ordered playbook — first match wins for live hints.
PLAYBOOK: list[PatternSpec] = [
    PatternSpec(
        id="yur_follow_open",
        title="Follow Ю open ≥5k",
        thesis=(
            "Крупное открытие юриков — рабочий импульс. Вход по стороне открытия, "
            "свеча подтверждает направление, не догоняем ход дня >350 пт. "
            "Выход: встречное открытие Ю или через 8 баров."
        ),
        min_contracts=5000,
        confirm_candle=True,
        no_chase_pts=350,
        max_hold_bars=8,
        exit_mode="opp_or_time",
    ),
    PatternSpec(
        id="yur_follow_open_wide",
        title="Follow Ю open ≥5k (без confirm)",
        thesis=(
            "Тот же follow Ю, но без фильтра цвета свечи — больше сделок, "
            "чуть ниже качество. Используем, если confirm режет слишком много."
        ),
        min_contracts=5000,
        confirm_candle=False,
        no_chase_pts=350,
        max_hold_bars=12,
        exit_mode="opp",
    ),
    PatternSpec(
        id="yur_follow_session",
        title="Follow Ю open ≥5k · сессия 10–18",
        thesis=(
            "Follow Ю только в основную сессию MOEX. Меньше ночного шума FUTOI, "
            "выход opp/время 8 баров."
        ),
        min_contracts=5000,
        confirm_candle=True,
        no_chase_pts=350,
        session_only=True,
        max_hold_bars=8,
        exit_mode="opp_or_time",
    ),
]


ANTI_PATTERNS: list[dict[str, str]] = [
    {
        "id": "fade_fiz_open",
        "title": "Fade Ф open ≥5k",
        "thesis": "Автоматически шортить покупки физиков / лонговать их продажи на этой неделе дало WR≈20% и крупный минус.",
    },
    {
        "id": "fade_conflict_state",
        "title": "Шорт из‑за «Ю в нетто-шорте»",
        "thesis": "Состояние конфликта (Ф+/Ю−) без события открытия Ю — ловит отскоки; score около 50 = шум.",
    },
    {
        "id": "chase_yur",
        "title": "Догон Ю после хода дня",
        "thesis": "Открытие Ю, когда цена уже ушла >350 пт от дневного open в ту же сторону — главный стоп-фильтр playbook.",
    },
]


def _i(v: Any) -> int:
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def _f(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _msk(ts: int | float) -> datetime:
    return datetime.fromtimestamp(int(ts), tz=MSK)


def _in_session(ts: int | float) -> bool:
    return 10 <= _msk(ts).hour < 18


def _day_open(bars: list[dict[str, Any]], ts: int) -> float | None:
    day = _msk(ts).date()
    for b in bars:
        if _msk(b["time"]).date() == day:
            return _f(b.get("open") or b.get("close"))
    return None


def _index(bars: list[dict[str, Any]]) -> dict[int, int]:
    return {int(b["time"]): i for i, b in enumerate(bars)}


def _yur_opens(clusters: list[dict[str, Any]], min_contracts: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for c in clusters:
        if str(c.get("who") or "") != "yur":
            continue
        if str(c.get("action") or "open") != "open":
            continue
        if abs(_i(c.get("contracts"))) < min_contracts:
            continue
        side = str(c.get("side") or "")
        if side not in ("long", "short"):
            continue
        out.append(c)
    out.sort(key=lambda c: int(c["time"]))
    return out


def _passes_filters(
    spec: PatternSpec,
    event: dict[str, Any],
    bars: list[dict[str, Any]],
    idx: int,
) -> bool:
    t = int(event["time"])
    if spec.session_only and not _in_session(t):
        return False
    if spec.skip_hour_ge is not None and _msk(t).hour >= spec.skip_hour_ge:
        return False
    side = str(event["side"])
    bar = bars[idx]
    if spec.confirm_candle:
        o, c = _f(bar.get("open")), _f(bar.get("close"))
        if side == "long" and c < o:
            return False
        if side == "short" and c > o:
            return False
    if spec.no_chase_pts is not None:
        dopen = _day_open(bars, t)
        px = _f(event.get("price")) or _f(bar.get("close"))
        if dopen is not None:
            moved = px - dopen
            if side == "long" and moved > spec.no_chase_pts:
                return False
            if side == "short" and moved < -spec.no_chase_pts:
                return False
    return True


def _exit_trade(
    spec: PatternSpec,
    events: list[dict[str, Any]],
    start_i: int,
    bars: list[dict[str, Any]],
    by_t: dict[int, int],
    entry_idx: int,
    side: str,
) -> tuple[float, int, str]:
    t0 = int(events[start_i]["time"])
    # Opposite YUR open
    if spec.exit_mode in ("opp", "opp_or_time"):
        for n in events[start_i + 1 :]:
            nt = int(n["time"])
            if nt <= t0:
                continue
            nidx = by_t.get(nt)
            if nidx is None:
                continue
            if nidx - entry_idx > spec.max_hold_bars and spec.exit_mode == "opp_or_time":
                break
            if str(n.get("side")) == side:
                continue
            px = _f(n.get("price")) or _f(bars[nidx].get("close"))
            return px, nt, "opp_yur_open"
    j = min(entry_idx + spec.max_hold_bars, len(bars) - 1)
    return _f(bars[j].get("close")), int(bars[j]["time"]), "time"


def backtest_pattern(
    spec: PatternSpec,
    clusters: list[dict[str, Any]],
    bars: list[dict[str, Any]],
) -> dict[str, Any]:
    if not bars:
        return {"id": spec.id, "trades": 0, "ok": False, "reason": "no bars"}
    by_t = _index(bars)
    events = _yur_opens(clusters, spec.min_contracts)
    trades: list[dict[str, Any]] = []
    i = 0
    while i < len(events):
        e = events[i]
        t = int(e["time"])
        idx = by_t.get(t)
        if idx is None:
            i += 1
            continue
        if not _passes_filters(spec, e, bars, idx):
            i += 1
            continue
        side = str(e["side"])
        entry = _f(e.get("price")) or _f(bars[idx].get("close"))
        exit_px, exit_t, reason = _exit_trade(spec, events, i, bars, by_t, idx, side)
        direction = 1 if side == "long" else -1
        pnl = round((exit_px - entry) * direction, 1)
        trades.append(
            {
                "time": t,
                "exit_time": exit_t,
                "side": side,
                "contracts": abs(_i(e.get("contracts"))),
                "entry": entry,
                "exit": exit_px,
                "pnl": pnl,
                "reason": reason,
                "pattern": spec.id,
            }
        )
        while i < len(events) and int(events[i]["time"]) < exit_t:
            i += 1
        if i < len(events) and int(events[i]["time"]) == t:
            i += 1

    if not trades:
        return {
            "id": spec.id,
            "title": spec.title,
            "thesis": spec.thesis,
            "trades": 0,
            "ok": False,
            "winrate": None,
            "net": 0.0,
            "avg_pnl": None,
            "profit_factor": None,
            "sample": [],
            "spec": asdict(spec),
        }

    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    losses = [t["pnl"] for t in trades if t["pnl"] <= 0]
    gp, gl = sum(wins), abs(sum(losses))
    wr = len(wins) / len(trades)
    pf = round(gp / gl, 2) if gl else None  # None = no losing trades
    net = round(sum(t["pnl"] for t in trades), 1)
    pf_ok = gl == 0 or (pf is not None and pf >= spec.min_profit_factor)
    ok = len(trades) >= spec.min_trades and wr >= spec.min_winrate and pf_ok and net > 0
    return {
        "id": spec.id,
        "title": spec.title,
        "thesis": spec.thesis,
        "trades": len(trades),
        "ok": ok,
        "winrate": round(wr, 3),
        "net": net,
        "avg_pnl": round(net / len(trades), 1),
        "profit_factor": pf,
        "sample": trades,
        "spec": asdict(spec),
    }


def backtest_playbook(
    clusters: list[dict[str, Any]],
    bars: list[dict[str, Any]],
) -> dict[str, Any]:
    results = [backtest_pattern(spec, clusters, bars) for spec in PLAYBOOK]
    working = [r for r in results if r.get("ok")]
    working.sort(key=lambda r: (r.get("profit_factor") or 0, r.get("net") or 0), reverse=True)
    return {
        "patterns": results,
        "working": working,
        "best": working[0] if working else (results[0] if results else None),
        "anti_patterns": ANTI_PATTERNS,
        "unit": "пункты Si · 1 фьючерс · без комиссий",
        "note": (
            "Паттерны собраны event-driven по маркерам Ф/Ю (FUTOI Δ). "
            "Окно валидации короткое — это playbook, не гарантия OOS."
        ),
    }


def live_pattern_hits(
    clusters: list[dict[str, Any]],
    bars: list[dict[str, Any]],
    *,
    lookback_bars: int = 3,
) -> list[dict[str, Any]]:
    """Patterns that fired on the last few bars (for HUD / strip)."""
    if not bars:
        return []
    by_t = _index(bars)
    last_ts = {int(b["time"]) for b in bars[-max(1, lookback_bars) :]}
    hits: list[dict[str, Any]] = []
    for spec in PLAYBOOK:
        for e in _yur_opens(clusters, spec.min_contracts):
            t = int(e["time"])
            if t not in last_ts:
                continue
            idx = by_t.get(t)
            if idx is None or not _passes_filters(spec, e, bars, idx):
                continue
            hits.append(
                {
                    "pattern": spec.id,
                    "title": spec.title,
                    "side": e["side"],
                    "contracts": abs(_i(e.get("contracts"))),
                    "time": t,
                    "price": _f(e.get("price")) or _f(bars[idx].get("close")),
                    "thesis": spec.thesis,
                }
            )
    return hits
