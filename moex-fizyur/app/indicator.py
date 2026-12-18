from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from typing import Any


def _i(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _f(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def pivot_futoi_snapshots(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        key = (str(row.get("tradedate")), str(row.get("tradetime")), str(row.get("ticker") or ""))
        snap = buckets.setdefault(
            key,
            {
                "tradedate": row.get("tradedate"),
                "tradetime": row.get("tradetime"),
                "systime": row.get("systime"),
                "ticker": row.get("ticker"),
                "time": f"{row.get('tradedate')} {str(row.get('tradetime'))[:8]}",
            },
        )
        group = str(row.get("clgroup") or "").upper()
        prefix = "fiz" if group == "FIZ" else "yur"
        snap[f"{prefix}_pos"] = _i(row.get("pos"))
        snap[f"{prefix}_long"] = abs(_i(row.get("pos_long")))
        snap[f"{prefix}_short"] = abs(_i(row.get("pos_short")))
        snap[f"{prefix}_long_accounts"] = _i(row.get("pos_long_num"))
        snap[f"{prefix}_short_accounts"] = _i(row.get("pos_short_num"))
    out = list(buckets.values())
    out.sort(key=lambda x: str(x.get("time")))
    return out


def _delta_snaps(snaps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    prev = None
    for s in snaps:
        d = dict(s)
        if prev:
            for side in ("long", "short"):
                for who in ("fiz", "yur"):
                    d[f"d_{who}_{side}"] = _i(s.get(f"{who}_{side}")) - _i(prev.get(f"{who}_{side}"))
                    d[f"d_{who}_{side}_accounts"] = _i(s.get(f"{who}_{side}_accounts")) - _i(
                        prev.get(f"{who}_{side}_accounts")
                    )
        else:
            for side in ("long", "short"):
                for who in ("fiz", "yur"):
                    d[f"d_{who}_{side}"] = 0
                    d[f"d_{who}_{side}_accounts"] = 0
        d["fiz_net"] = _i(s.get("fiz_long")) - _i(s.get("fiz_short"))
        d["yur_net"] = _i(s.get("yur_long")) - _i(s.get("yur_short"))
        out.append(d)
        prev = s
    return out


@dataclass
class Marker:
    time: str
    price: float
    kind: str
    label: str
    contracts: int
    accounts: int
    fiz_share: float
    note: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _tf_scale(bar_minutes: int, power: float = 0.25) -> float:
    """Scale 5m cluster thresholds to the chart timeframe."""
    return max(1.0, (max(int(bar_minutes or 5), 1) / 5.0) ** power)


def build_terminal_layers(
    snaps: list[dict[str, Any]],
    bars: list[dict[str, Any]],
    bar_minutes: int = 5,
) -> dict[str, Any]:
    deltas = _delta_snaps(snaps)
    by_time = {b["time"]: b for b in bars}
    bar_times = sorted(by_time.keys())
    scale = _tf_scale(bar_minutes)
    acc_scale = _tf_scale(bar_minutes, 0.5)
    # Base 1k on 5m (trader default); larger TF → higher contract threshold.
    ctr_th = int(round(1000 * scale))
    fiz_acc_cap = int(round(80 * acc_scale))
    yur_acc_cap = int(round(40 * acc_scale))
    stop_acc = int(round(30 * acc_scale))

    def _find_bar(t: str) -> tuple[dict[str, Any] | None, str]:
        if len(t) == 16:
            t = t + ":00"
        if t in by_time:
            return by_time[t], t
        best_key = None
        for key in bar_times:
            if key <= t:
                best_key = key
            else:
                break
        if best_key:
            return by_time[best_key], best_key
        return None, t

    buckets: dict[str, dict[str, Any]] = {}
    for d in deltas:
        t = str(d.get("time") or "")
        bar, bt = _find_bar(t)
        if not bt:
            continue
        bkt = buckets.get(bt)
        if bkt is None:
            bkt = {
                "time": bt,
                "bar": bar,
                "d_fiz_long": 0,
                "d_fiz_short": 0,
                "d_fiz_long_accounts": 0,
                "d_fiz_short_accounts": 0,
                "d_yur_long": 0,
                "d_yur_short": 0,
                "d_yur_long_accounts": 0,
                "d_yur_short_accounts": 0,
                "fiz_net": 0,
                "yur_net": 0,
            }
            buckets[bt] = bkt
        for key in (
            "d_fiz_long",
            "d_fiz_short",
            "d_fiz_long_accounts",
            "d_fiz_short_accounts",
            "d_yur_long",
            "d_yur_short",
            "d_yur_long_accounts",
            "d_yur_short_accounts",
        ):
            bkt[key] += _i(d.get(key))
        bkt["fiz_net"] = _i(d.get("fiz_net"))
        bkt["yur_net"] = _i(d.get("yur_net"))

    physic_long: list[dict[str, Any]] = []
    physic_short: list[dict[str, Any]] = []
    yur_long: list[dict[str, Any]] = []
    yur_short: list[dict[str, Any]] = []
    clusters: list[dict[str, Any]] = []
    stops: list[dict[str, Any]] = []
    timeline: list[dict[str, Any]] = []

    for bt in sorted(buckets):
        d = buckets[bt]
        bar = d.get("bar")
        t = bt
        price = float(bar["close"]) if bar else 0.0

        d_fl_a = _i(d.get("d_fiz_long_accounts"))
        d_fs_a = _i(d.get("d_fiz_short_accounts"))
        d_fl = _i(d.get("d_fiz_long"))
        d_fs = _i(d.get("d_fiz_short"))
        d_yl = _i(d.get("d_yur_long"))
        d_ys = _i(d.get("d_yur_short"))
        d_yl_a = _i(d.get("d_yur_long_accounts"))
        d_ys_a = _i(d.get("d_yur_short_accounts"))

        timeline.append(
            {
                "time": t,
                "price": price,
                "physic_long_accounts": d_fl_a,
                "physic_short_accounts": d_fs_a,
                "physic_long_contracts": d_fl,
                "physic_short_contracts": d_fs,
                "yur_long_accounts": d_yl_a,
                "yur_short_accounts": d_ys_a,
                "yur_long_contracts": d_yl,
                "yur_short_contracts": d_ys,
                "yur_net": _i(d.get("yur_net")),
                "fiz_net": _i(d.get("fiz_net")),
                **_conflict_fields(d),
            }
        )

        if d_fl_a > 0 and price:
            physic_long.append(
                Marker(t, price, "physic_long", f"+{d_fl_a}", max(d_fl, 0), d_fl_a, 1.0,
                       f"physic long: {d_fl_a} счетов, {max(d_fl, 0)} контрактов").to_dict()
            )
        if d_fs_a > 0 and price:
            physic_short.append(
                Marker(t, price, "physic_short", f"+{d_fs_a}", max(d_fs, 0), d_fs_a, 1.0,
                       f"physic short: {d_fs_a} счетов, {max(d_fs, 0)} контрактов").to_dict()
            )
        if d_yl_a > 0 and price:
            yur_long.append(
                Marker(t, price, "yur_long", f"U+{d_yl_a}", max(d_yl, 0), d_yl_a, 0.0,
                       f"юр long: {d_yl_a} счетов, {max(d_yl, 0)} контрактов").to_dict()
            )
        if d_ys_a > 0 and price:
            yur_short.append(
                Marker(t, price, "yur_short", f"U+{d_ys_a}", max(d_ys, 0), d_ys_a, 0.0,
                       f"юр short: {d_ys_a} счетов, {max(d_ys, 0)} контрактов").to_dict()
            )

        def _cluster(
            *,
            who: str,
            side: str,
            action: str,
            contracts: int,
            accounts: int,
            px: float,
            kind: str,
            label: str,
            note: str,
            share: float,
        ) -> None:
            row = Marker(t, px, kind, label, contracts, accounts, share, note).to_dict()
            row.update({"who": who, "side": side, "action": action})
            clusters.append(row)

        # Large OPEN = side OI up (≥ threshold). Concentration cap for "залп".
        if d_fl >= ctr_th and d_fl_a <= fiz_acc_cap and price:
            _cluster(
                who="fiz", side="long", action="open", contracts=d_fl, accounts=max(d_fl_a, 0),
                px=float(bar["low"]) if bar else price, kind="cluster_f_long", label="Ф откр лонг",
                note=f"ФИЗ открыли ЛОНГ +{d_fl:,} контрактов · {d_fl_a} счетов",
                share=d_fl / max(d_fl + max(d_yl, 0), 1),
            )
        if d_fs >= ctr_th and d_fs_a <= fiz_acc_cap and price:
            _cluster(
                who="fiz", side="short", action="open", contracts=d_fs, accounts=max(d_fs_a, 0),
                px=float(bar["high"]) if bar else price, kind="cluster_f_short", label="Ф откр шорт",
                note=f"ФИЗ открыли ШОРТ +{d_fs:,} контрактов · {d_fs_a} счетов",
                share=1.0,
            )
        if d_yl >= ctr_th and d_yl_a <= yur_acc_cap and price:
            _cluster(
                who="yur", side="long", action="open", contracts=d_yl, accounts=max(d_yl_a, 0),
                px=float(bar["low"]) if bar else price, kind="cluster_u_long", label="Ю откр лонг",
                note=f"ЮР открыли ЛОНГ +{d_yl:,} контрактов · {d_yl_a} счетов",
                share=0.0,
            )
        if d_ys >= ctr_th and d_ys_a <= yur_acc_cap and price:
            _cluster(
                who="yur", side="short", action="open", contracts=d_ys, accounts=max(d_ys_a, 0),
                px=float(bar["high"]) if bar else price, kind="cluster_u_short", label="Ю откр шорт",
                note=f"ЮР открыли ШОРТ +{d_ys:,} контрактов · {d_ys_a} счетов",
                share=0.0,
            )
        # Large CLOSE = side OI down (≥ threshold). No account-cap: exits often spread out.
        if d_fl <= -ctr_th and price:
            _cluster(
                who="fiz", side="long", action="close", contracts=abs(d_fl), accounts=abs(min(d_fl_a, 0)),
                px=float(bar["high"]) if bar else price, kind="cluster_f_long_close", label="Ф закр лонг",
                note=f"ФИЗ закрыли ЛОНГ −{abs(d_fl):,} контрактов · счета Δ {d_fl_a}",
                share=1.0,
            )
        if d_fs <= -ctr_th and price:
            _cluster(
                who="fiz", side="short", action="close", contracts=abs(d_fs), accounts=abs(min(d_fs_a, 0)),
                px=float(bar["low"]) if bar else price, kind="cluster_f_short_close", label="Ф закр шорт",
                note=f"ФИЗ закрыли ШОРТ −{abs(d_fs):,} контрактов · счета Δ {d_fs_a}",
                share=1.0,
            )
        if d_yl <= -ctr_th and price:
            _cluster(
                who="yur", side="long", action="close", contracts=abs(d_yl), accounts=abs(min(d_yl_a, 0)),
                px=float(bar["high"]) if bar else price, kind="cluster_u_long_close", label="Ю закр лонг",
                note=f"ЮР закрыли ЛОНГ −{abs(d_yl):,} контрактов · счета Δ {d_yl_a}",
                share=0.0,
            )
        if d_ys <= -ctr_th and price:
            _cluster(
                who="yur", side="short", action="close", contracts=abs(d_ys), accounts=abs(min(d_ys_a, 0)),
                px=float(bar["low"]) if bar else price, kind="cluster_u_short_close", label="Ю закр шорт",
                note=f"ЮР закрыли ШОРТ −{abs(d_ys):,} контрактов · счета Δ {d_ys_a}",
                share=0.0,
            )
        if d_fl_a < -stop_acc and price:
            stops.append(Marker(t, price, "stop_long", str(d_fl_a), abs(min(d_fl, 0)), abs(d_fl_a), 1.0,
                                f"стопы long: {d_fl_a} счетов").to_dict())
        if d_fs_a < -stop_acc and price:
            stops.append(Marker(t, price, "stop_short", str(d_fs_a), abs(min(d_fs, 0)), abs(d_fs_a), 1.0,
                                f"стопы short: {d_fs_a} счетов").to_dict())

    return {
        "physic_long": physic_long,
        "physic_short": physic_short,
        "yur_long": yur_long,
        "yur_short": yur_short,
        "clusters": clusters,
        "stops": stops,
        "timeline": timeline,
        "tf_minutes": int(bar_minutes or 5),
        "cluster_threshold": ctr_th,
    }


def _conflict_fields(d: dict[str, Any]) -> dict[str, Any]:
    crowd_long = max(_i(d.get("d_fiz_long_accounts")), 0)
    crowd_short = max(_i(d.get("d_fiz_short_accounts")), 0)
    yur_long = max(_i(d.get("d_yur_long")), 0)
    yur_short = max(_i(d.get("d_yur_short")), 0)
    bear = crowd_long / 80.0 + yur_short / 4000.0
    bull = crowd_short / 80.0 + yur_long / 4000.0
    score = 50.0 + 35.0 * (bull - bear) / max(bull + bear, 1.0)
    score = max(0.0, min(100.0, score))
    if _i(d.get("fiz_net")) > 0 and _i(d.get("yur_net")) < 0:
        score = min(score, 42.0)
        structure = "crowd_long_yur_short"
    elif _i(d.get("fiz_net")) < 0 and _i(d.get("yur_net")) > 0:
        score = max(score, 58.0)
        structure = "crowd_short_yur_long"
    else:
        structure = "aligned"
    if score <= 35:
        bias = "bearish"
    elif score >= 65:
        bias = "bullish"
    else:
        bias = "neutral"
    return {
        "conflict_score": round(score, 1),
        "conflict_bias": bias,
        "conflict_structure": structure,
        "d_fiz_long_accounts": _i(d.get("d_fiz_long_accounts")),
        "d_fiz_short_accounts": _i(d.get("d_fiz_short_accounts")),
        "d_yur_long": _i(d.get("d_yur_long")),
        "d_yur_short": _i(d.get("d_yur_short")),
    }


def cluster_levels(clusters: list[dict[str, Any]], step: float = 50.0, top_n: int = 8) -> list[dict[str, Any]]:
    buckets: dict[int, dict[str, Any]] = {}
    for m in clusters:
        price = _f(m.get("price"))
        if not price:
            continue
        key = int(round(price / step) * step)
        b = buckets.setdefault(key, {"price": float(key), "contracts": 0, "fiz": 0, "yur": 0, "hits": 0})
        qty = abs(_i(m.get("contracts")))
        b["contracts"] += qty
        b["hits"] += 1
        if str(m.get("kind") or "").startswith("cluster_u") or str(m.get("label") or "").startswith("U"):
            b["yur"] += qty
        else:
            b["fiz"] += qty
    out = sorted(buckets.values(), key=lambda x: x["contracts"], reverse=True)[:top_n]
    out.sort(key=lambda x: x["price"])
    return out


def session_markers(from_date: str, till_date: str) -> list[dict[str, Any]]:
    times = [("07:00:00", "night"), ("10:00:00", "main_open"), ("18:50:00", "main_close"), ("19:00:00", "evening")]
    start = date.fromisoformat(from_date)
    end = date.fromisoformat(till_date)
    out: list[dict[str, Any]] = []
    cur = start
    while cur <= end:
        if cur.weekday() < 6:
            for clock, kind in times:
                out.append({"time": f"{cur.isoformat()} {clock}", "kind": kind, "label": kind})
        cur += timedelta(days=1)
    return out


def cot_from_history(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_day: dict[str, dict[str, dict[str, Any]]] = {}
    for row in rows:
        day = str(row.get("tradedate") or "")
        grp = "FIZ" if int(row.get("is_fiz") or 0) == 1 or row.get("group") == "FIZ" else "YUR"
        by_day.setdefault(day, {})[grp] = row
    days = sorted(by_day)
    series = []
    for day in days:
        fiz = by_day[day].get("FIZ") or {}
        yur = by_day[day].get("YUR") or {}
        fl, fs = _i(fiz.get("open_position_long")), _i(fiz.get("open_position_short"))
        yl, ys = _i(yur.get("open_position_long")), _i(yur.get("open_position_short"))
        total = max(fl + fs + yl + ys, 1)
        series.append(
            {
                "tradedate": day,
                "fiz_net": fl - fs,
                "yur_net": yl - ys,
                "fiz_share": round((fl + fs) / total, 4),
                "yur_share": round((yl + ys) / total, 4),
                "fiz_persons_long": _i(fiz.get("persons_long")),
                "fiz_persons_short": _i(fiz.get("persons_short")),
                "yur_persons_long": _i(yur.get("persons_long")),
                "yur_persons_short": _i(yur.get("persons_short")),
            }
        )
    week_ago = series[-6] if len(series) >= 6 else (series[0] if series else None)
    last = series[-1] if series else None
    delta_week = None
    if last and week_ago:
        delta_week = {
            "fiz_net": last["fiz_net"] - week_ago["fiz_net"],
            "yur_net": last["yur_net"] - week_ago["yur_net"],
            "fiz_persons_long": last["fiz_persons_long"] - week_ago["fiz_persons_long"],
        }
    return {"series": series, "last": last, "delta_week": delta_week}


def _bar_hour(t: Any) -> int:
    s = str(t or "")
    try:
        return int(s[11:13])
    except (ValueError, IndexError):
        return -1


def _bar_day(t: Any) -> str:
    return str(t or "")[:10]


def _hours_between(a: Any, b: Any) -> float:
    try:
        da = datetime.strptime(str(a)[:19], "%Y-%m-%d %H:%M:%S")
        db = datetime.strptime(str(b)[:19], "%Y-%m-%d %H:%M:%S")
        return max((db - da).total_seconds() / 3600.0, 1.0)
    except (ValueError, TypeError):
        return 4.0


def atm_straddle_points(forward: float, hours: float, sigma: float = 0.18) -> float:
    """ATM straddle in underlying points, Black-76 with r=0: ~ 0.8 F σ √T."""
    t_years = max(float(hours), 1.0) / (365.0 * 24.0)
    return 0.8 * float(forward) * float(sigma) * (t_years ** 0.5)


def _trade_stats(trades: list[dict[str, Any]]) -> dict[str, Any]:
    if not trades:
        return {
            "trades": 0,
            "winrate": None,
            "avg_pnl": None,
            "profit_factor": None,
            "net": 0,
            "max_dd": 0,
            "sample": [],
        }
    pnls = [_f(t.get("pnl")) for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gp, gl = sum(wins), abs(sum(losses))
    eq = peak = 0.0
    dd = 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    return {
        "trades": len(trades),
        "winrate": round(len(wins) / len(trades), 3),
        "avg_pnl": round(sum(pnls) / len(trades), 1),
        "profit_factor": round(gp / gl, 2) if gl else None,
        "net": round(sum(pnls), 1),
        "max_dd": round(dd, 1),
        "sample": trades[-16:],
    }


def backtest_conflict_straddle(
    timeline: list[dict[str, Any]],
    bars: list[dict[str, Any]],
    score_max: float = 35.0,
    session: tuple[int, int] = (10, 18),
    sigma: float = 0.18,
) -> dict[str, Any]:
    """Long ATM vol (2 puts + 1 future) on F/U conflict, exit at session close.

    P&L in Si points per 1-lot unit: |ΔS| minus Black-76 ATM straddle debit
    for the hours actually held. No directional stop — same idea as the reel.
    One entry per calendar day, main session only.
    """
    if not bars or not timeline:
        out = _trade_stats([])
        out.update({"id": "conflict_straddle", "sigma": sigma, "score_max": score_max})
        return out
    tl = sorted(timeline, key=lambda r: str(r.get("time") or ""))
    trades: list[dict[str, Any]] = []
    used_days: set[str] = set()
    ti = 0
    i = 0
    n = len(bars)
    sess_lo, sess_hi = session
    while i < n:
        bar = bars[i]
        t = str(bar.get("time") or "")
        while ti + 1 < len(tl) and str(tl[ti + 1].get("time") or "") <= t:
            ti += 1
        row = tl[ti] if ti < len(tl) and str(tl[ti].get("time") or "") <= t else None
        hour = _bar_hour(t)
        day = _bar_day(t)
        if (
            row is None
            or day in used_days
            or hour < sess_lo
            or hour >= sess_hi
        ):
            i += 1
            continue
        score = _f(row.get("conflict_score"))
        struct = str(row.get("conflict_structure") or "")
        if struct not in ("crowd_long_yur_short", "crowd_short_yur_long") or score > score_max:
            i += 1
            continue
        entry = _f(bar.get("close"))
        exit_i = i
        exit_bar = bar
        for k in range(i + 1, n):
            nxt = bars[k]
            nt = str(nxt.get("time") or "")
            if _bar_day(nt) != day or _bar_hour(nt) >= sess_hi:
                exit_i = k
                exit_bar = nxt
                break
            exit_i = k
            exit_bar = nxt
        et = str(exit_bar.get("time") or "")
        if _bar_hour(et) >= sess_hi:
            exit_px = _f(exit_bar.get("open") or exit_bar.get("close"))
            reason = "session"
        else:
            exit_px = _f(exit_bar.get("close"))
            reason = "eod"
        hours = _hours_between(t, et)
        cost = atm_straddle_points(entry, hours, sigma)
        move = abs(exit_px - entry)
        pnl = move - cost
        trades.append(
            {
                "time": t,
                "exit_time": et,
                "side": "straddle",
                "structure": struct,
                "entry": round(entry, 1),
                "exit": round(exit_px, 1),
                "move": round(move, 1),
                "cost": round(cost, 1),
                "pnl": round(pnl, 1),
                "score": round(score, 1),
                "hours": round(hours, 2),
                "reason": reason,
                "day": day,
            }
        )
        used_days.add(day)
        i = exit_i + 1
    out = _trade_stats(trades)
    out.update(
        {
            "id": "conflict_straddle",
            "title": "Стреддл конфликта Ф/Ю",
            "sigma": sigma,
            "score_max": score_max,
            "session": f"{sess_lo:02d}:00–{sess_hi:02d}:00",
            "unit": "пункты Si · 1 фьючерс + 2 ATM пута",
            "trades_all": trades,
        }
    )
    return out


def backtest_conflict(timeline: list[dict[str, Any]], bars: list[dict[str, Any]], hold: int = 12) -> dict[str, Any]:
    by_time = {b["time"]: b for b in bars}
    ordered = [t for t in timeline if t.get("time") in by_time]
    trades: list[dict[str, Any]] = []
    i = 0
    while i < len(ordered):
        row = ordered[i]
        score = _f(row.get("conflict_score"))
        side = 0
        if score <= 32:
            side = -1
        elif score >= 68:
            side = 1
        if not side:
            i += 1
            continue
        entry_bar = by_time[row["time"]]
        exit_row = ordered[min(i + hold, len(ordered) - 1)]
        exit_bar = by_time.get(exit_row["time"]) or entry_bar
        pnl = (float(exit_bar["close"]) - float(entry_bar["close"])) * side
        trades.append(
            {
                "time": row["time"],
                "side": "long" if side > 0 else "short",
                "entry": float(entry_bar["close"]),
                "exit": float(exit_bar["close"]),
                "pnl": round(pnl, 1),
                "score": score,
            }
        )
        i += hold
    if not trades:
        return {"trades": 0, "winrate": None, "avg_pnl": None, "profit_factor": None, "net": 0, "sample": []}
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    losses = [t["pnl"] for t in trades if t["pnl"] <= 0]
    gp, gl = sum(wins), abs(sum(losses))
    return {
        "trades": len(trades),
        "winrate": round(len(wins) / len(trades), 3),
        "avg_pnl": round(sum(t["pnl"] for t in trades) / len(trades), 1),
        "profit_factor": round(gp / gl, 2) if gl else None,
        "net": round(sum(t["pnl"] for t in trades), 1),
        "sample": trades[-12:],
    }


def pearson(xs: list[float], ys: list[float]) -> float | None:
    n = min(len(xs), len(ys))
    if n < 5:
        return None
    xs, ys = xs[:n], ys[:n]
    mx, my = sum(xs) / n, sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    denx = sum((x - mx) ** 2 for x in xs) ** 0.5
    deny = sum((y - my) ** 2 for y in ys) ** 0.5
    if not denx or not deny:
        return None
    return round(num / (denx * deny), 3)


def summarize_daily(rows: list[dict[str, Any]]) -> dict[str, Any]:
    fiz = next((r for r in rows if r.get("group") == "FIZ"), None)
    yur = next((r for r in rows if r.get("group") == "YUR"), None)
    if not fiz or not yur:
        return {"error": "incomplete daily openpositions", "raw": rows}
    fiz_long = _i(fiz.get("open_position_long"))
    fiz_short = _i(fiz.get("open_position_short"))
    yur_long = _i(yur.get("open_position_long"))
    yur_short = _i(yur.get("open_position_short"))
    crowd_side = "long" if _i(fiz.get("persons_long")) > _i(fiz.get("persons_short")) else "short"
    total = max(fiz_long + fiz_short + yur_long + yur_short, 1)
    return {
        "tradedate": fiz.get("tradedate"),
        "asset": fiz.get("asset"),
        "fiz": {
            "persons_long": _i(fiz.get("persons_long")),
            "persons_short": _i(fiz.get("persons_short")),
            "oi_long": fiz_long,
            "oi_short": fiz_short,
            "net": fiz_long - fiz_short,
            "oi_share": round((fiz_long + fiz_short) / total, 4),
        },
        "yur": {
            "persons_long": _i(yur.get("persons_long")),
            "persons_short": _i(yur.get("persons_short")),
            "oi_long": yur_long,
            "oi_short": yur_short,
            "net": yur_long - yur_short,
            "oi_share": round((yur_long + yur_short) / total, 4),
        },
        "crowd_accounts_side": crowd_side,
        "heuristic": "против толпы по счетам" if (
            (crowd_side == "long" and (yur_long - yur_short) < 0)
            or (crowd_side == "short" and (yur_long - yur_short) > 0)
        ) else "нет явного конфликта толпа/юр",
    }


def build_analysis(
    ticker: str,
    name: str,
    daily: dict[str, Any],
    snapshot: dict[str, Any] | None,
    timeline: list[dict[str, Any]],
    levels: list[dict[str, Any]],
    spot: dict[str, Any],
    backtest: dict[str, Any],
    last_price: float | None,
    delta_last: float | None,
    hi2_latest: dict[str, Any] | None,
) -> dict[str, Any]:
    fiz = daily.get("fiz") or {}
    yur = daily.get("yur") or {}
    snap = snapshot or {}
    fiz_net = _i(snap.get("fiz_net") if snap else fiz.get("net"))
    yur_net = _i(snap.get("yur_net") if snap else yur.get("net"))
    last_row = timeline[-1] if timeline else {}
    score = _f(last_row.get("conflict_score")) if last_row else 50.0
    recent = timeline[-24:] if len(timeline) >= 24 else timeline
    avg_score = (sum(_f(r.get("conflict_score")) for r in recent) / len(recent)) if recent else score

    if fiz_net > 0 and yur_net < 0:
        structure = "crowd_long_yur_short"
        setup = "против толпы"
        direction = "short"
        direction_label = "скорее вниз"
        why = (
            f"Физики в нетто-лонге ({fiz_net:+,}), юридические лица в нетто-шорте ({yur_net:+,}). "
            "Толпа держит рост, крупняк держит падение — базовый сетап «против толпы»."
        )
    elif fiz_net < 0 and yur_net > 0:
        structure = "crowd_short_yur_long"
        setup = "против толпы"
        direction = "long"
        direction_label = "скорее вверх"
        why = (
            f"Физики в нетто-шорте ({fiz_net:+,}), юрики в нетто-лонге ({yur_net:+,}). "
            "Толпа продаёт, крупняк покупает — сетап на откуп."
        )
    else:
        structure = "aligned"
        setup = "нет конфликта"
        direction = "wait"
        direction_label = "ждать"
        why = "Физики и юрики сейчас на одной стороне. Без конфликта сигнал слабый — лучше не торговать идею «против толпы»."

    if direction != "wait" and avg_score < 38 and direction == "short":
        confidence = "высокая"
    elif direction != "wait" and avg_score > 62 and direction == "long":
        confidence = "высокая"
    elif direction != "wait":
        confidence = "средняя"
    else:
        confidence = "низкая"

    if direction == "wait":
        headline = f"{name}: конфликт физ/юр не выражен — лучше ждать"
        action = "Не входить по физ/юр. Смотри сканер, пока на другом инструменте не появится красная или зелёная ячейка."
    elif direction == "short":
        headline = f"{name}: юрики против толпы — рабочая идея вниз"
        action = (
            "Идея: шорт от сопротивления (жёлтый уровень U) или после всплеска покупок физиков, который не удержал цену. "
            "Не шортить вдогонку на самом низу бара."
        )
    else:
        headline = f"{name}: юрики против толпы — рабочая идея вверх"
        action = (
            "Идея: лонг от поддержки (жёлтый уровень U) после сброса физиков. "
            "Не покупать вдогонку, если дельта уже сильно зелёная и цена убежала."
        )

    flow = "нейтральный поток"
    if delta_last is not None:
        if delta_last > 0:
            flow = "в ленте больше покупок, чем продаж (дельта плюс)"
        elif delta_last < 0:
            flow = "в ленте больше продаж, чем покупок (дельта минус)"

    level_txt = []
    price = last_price or 0
    for lv in sorted(levels, key=lambda x: abs(_f(x.get("price")) - price)):
        kind = "юр" if _i(lv.get("yur")) > _i(lv.get("fiz")) else "физ"
        rel = "выше" if _f(lv.get("price")) > price else "ниже"
        level_txt.append(f"{int(_f(lv.get('price')))} ({kind}, {rel} рынка)")
        if len(level_txt) >= 3:
            break

    points = [
        why,
        f"Индекс конфликта сейчас {score:.0f} из 100 (ниже 35 — давление вниз, выше 65 — вверх, около 50 — шум).",
        f"Поток сделок: {flow}.",
        f"Доля OI у юриков {round(_f(yur.get('oi_share')) * 100, 1)}%, у физиков {round(_f(fiz.get('oi_share')) * 100, 1)}%.",
    ]
    if snap.get("fiz_long_accounts") is not None:
        points.append(
            f"Счетов физиков в лонге {snap.get('fiz_long_accounts')}, в шорте {snap.get('fiz_short_accounts')}. "
            "Чем больше счетов в одну сторону — тем «толпее» позиция."
        )
    if level_txt:
        points.append("Ближние уровни кластеров: " + "; ".join(level_txt) + ".")
    if spot.get("basis") is not None and ticker in ("Si", "USDRUBF"):
        points.append(f"Базис фьючерс−спот: {spot.get('basis')}. Растущий базис часто сопровождает спрос на фьючерс.")
    if backtest.get("trades"):
        wr = backtest.get("winrate")
        wr_pct = f"{round(wr * 100)}%" if isinstance(wr, (int, float)) else "—"
        points.append(
            f"На этой истории идея «fade конфликта» дала {backtest.get('trades')} входов, winrate {wr_pct}. Это проверка логики, не гарантия."
        )

    how = [
        "1. Открой вкладку «Анализ» — здесь вывод простым языком.",
        "2. На «Графике» верхняя панель — цена. Зелёные стрелки — физики покупают, красные — продают. Жёлтые/фиолетовые кружки — юрики.",
        "3. Средняя панель: зелёная линия — нетто физиков, жёлтая — нетто юриков. Расхождение линий = конфликт.",
        "4. Нижняя панель: голубая — конфликт 0–100, столбики — кто агрессивнее в сделках (зелёный покупки, красный продажи).",
        "5. «Сканер» — весь рынок. Красная карточка = толпа лонг / юрики шорт (идея вниз). Зелёная — наоборот.",
        "6. Смени инструмент кнопкой слева или клавишей S. Таймфрейм — кнопки 5m/15m/1h.",
    ]
    return {
        "headline": headline,
        "setup": setup,
        "direction": direction,
        "direction_label": direction_label,
        "confidence": confidence,
        "structure": structure,
        "score": round(score, 1),
        "score_avg": round(avg_score, 1),
        "action": action,
        "why": why,
        "points": points,
        "levels": level_txt,
        "how": how,
        "disclaimer": "Это разбор позиций физ/юр по MOEX, не инвестрекомендация. Вход только со стопом.",
    }


def build_signals(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    snaps = _delta_snaps(pivot_futoi_snapshots(rows))
    out = []
    for s in snaps:
        d_fl_a = _i(s.get("d_fiz_long_accounts"))
        d_fs_a = _i(s.get("d_fiz_short_accounts"))
        d_fl = _i(s.get("d_fiz_long"))
        d_fs = _i(s.get("d_fiz_short"))
        score = 0.0
        notes = []
        if d_fl_a >= 50 and abs(d_fl) / max(abs(d_fl_a), 1) < 80:
            score -= 1
            notes.append(f"толпа long +{d_fl_a}")
        if d_fl >= 5000 and abs(d_fl_a) <= 50:
            score += 1.5
        if d_fs_a >= 50:
            score += 1
        bias = "bullish_si" if score >= 1 else "bearish_si" if score <= -1 else "neutral"
        out.append({"timestamp": s.get("time"), "bias": bias, "score": round(score, 2),
                    "note": "; ".join(notes) if notes else "нет сигнала",
                    "d_fiz_long_accounts": d_fl_a, "d_fiz_short_accounts": d_fs_a})
    return out
