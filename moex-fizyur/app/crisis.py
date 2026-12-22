"""Si crisis audit: free ISS openpositions (futures + options) + board flow."""
from __future__ import annotations

import json
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx

ISS = "https://iss.moex.com/iss"
CACHE_PATH = Path("/tmp/moex-crisis-cache.json")

# Recalibrated for 2025–26 structural regime (true OI = sum of longs)
ALERT_FIZ_PCT_WARN = 28.0
ALERT_FIZ_PCT_CRIT = 32.0
ALERT_NET_SPIKE = 250_000
ALERT_OI_DROP_PCT = -15.0
ALERT_PRICE_UP_PCT = 2.0
ALERT_REBOUND_PP = 8.0
CRISIS_SEP_LOW_PCT = 11.73  # 2026-09-21 reference low

_THREAD_LOCAL = threading.local()
_BOARD_LOCK = threading.Lock()
_BOARD_RAW: dict[str, Any] = {"at": 0.0, "secs": [], "mds": {}}
# ROPD mixes futures options with options on the cash underlying.
_SPOT_OPTION_UNDERLYING = {"USD000UTSTOM", "EUR_RUB__TOM", "SBER", "SBERP"}


def _client() -> httpx.Client:
    """Per-thread ISS client (verify=False for Cloud Agent MITM)."""
    c = getattr(_THREAD_LOCAL, "client", None)
    if c is None or c.is_closed:
        c = httpx.Client(
            timeout=httpx.Timeout(45.0, connect=20.0),
            follow_redirects=True,
            verify=False,
            headers={"User-Agent": "moex-fizyur/1.1.3"},
        )
        _THREAD_LOCAL.client = c
    return c


def _get(url: str, params: dict | None = None, timeout: float = 45.0, tries: int = 3) -> dict:
    last: Exception | None = None
    for i in range(tries):
        try:
            r = _client().get(url, params=params or {"iss.meta": "off"}, timeout=timeout)
            r.raise_for_status()
            return r.json()
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(0.25 * (i + 1))
    raise RuntimeError(f"ISS GET failed after {tries} tries: {last}") from last


def _table(payload: dict, name: str) -> list[dict]:
    block = payload.get(name) or {}
    cols = block.get("columns") or []
    rows = block.get("data") or []
    if cols == ["ERROR_MESSAGE"] and rows:
        raise RuntimeError(str(rows[0][0]))
    return [dict(zip(cols, row)) for row in rows]


def _save_cache(payload: dict[str, Any]) -> None:
    try:
        CACHE_PATH.write_text(json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _load_cache() -> dict[str, Any] | None:
    try:
        if not CACHE_PATH.exists():
            return None
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("positions"):
            data["from_cache"] = True
            return data
    except Exception:  # noqa: BLE001
        return None
    return None


def _forts_quote(secid: str) -> dict[str, Any]:
    data = _get(f"{ISS}/engines/futures/markets/forts/securities/{secid}.json")
    md_rows = _table(data, "marketdata")
    if not md_rows:
        return {}
    m = md_rows[0]
    last = m.get("LAST")
    settle = m.get("SETTLEPRICE")
    return {
        "secid": secid,
        "trade_date": m.get("TRADEDATE"),
        "last": last,
        "settle": settle,
        "chg_pct": m.get("LASTTOPREVPRICE"),
        "open": m.get("OPEN"),
        "high": m.get("HIGH"),
        "low": m.get("LOW"),
        "oi": m.get("OPENPOSITION"),
        "oi_chg": m.get("OICHANGE"),
        "volume": m.get("VOLTODAY"),
        "updated": m.get("UPDATETIME"),
        "alive": bool(last or settle),
    }


def fetch_siz6() -> dict[str, Any]:
    return _forts_quote("SiZ6")


def fetch_sih7() -> dict[str, Any]:
    return _forts_quote("SiH7")


def front_si_quote() -> dict[str, Any]:
    """Prefer live front quarterly after SiZ6 expiry."""
    h7 = fetch_sih7()
    z6 = fetch_siz6()
    if h7.get("alive") and (not z6.get("alive") or float(h7.get("oi") or 0) >= float(z6.get("oi") or 0)):
        return h7
    return z6 if z6.get("alive") else h7


def fetch_spot_usd() -> dict[str, Any]:
    data = _get(f"{ISS}/engines/currency/markets/selt/securities/USD000UTSTOM.json")
    md_rows = _table(data, "marketdata")
    if not md_rows:
        return {}
    m = md_rows[0]
    return {
        "secid": "USD000UTSTOM",
        "last": m.get("LAST"),
        "change": m.get("CHANGE"),
        "updated": m.get("UPDATETIME"),
        "status": m.get("TRADINGSTATUS"),
    }


def fetch_fut_openpositions(day: str) -> dict[str, Any] | None:
    data = _get(
        f"{ISS}/statistics/engines/futures/markets/forts/openpositions/Si.json",
        {"date": day, "iss.meta": "off"},
        timeout=45.0,
        tries=4,
    )
    rows = _table(data, "open_positions")
    if len(rows) < 2:
        return None
    by = {r["is_fiz"]: r for r in rows}
    if 0 not in by or 1 not in by:
        return None
    f, y = by[1], by[0]
    fl, fs = int(f["open_position_long"]), int(f["open_position_short"])
    yl, ys = int(y["open_position_long"]), int(y["open_position_short"])
    oi = fl + yl
    net = fl - fs
    return {
        "date": day,
        "fiz_long": fl,
        "fiz_short": fs,
        "fiz_net": net,
        "fiz_long_num": int(f["persons_long"]),
        "fiz_short_num": int(f["persons_short"]),
        "yur_long": yl,
        "yur_short": ys,
        "yur_net": yl - ys,
        "yur_long_num": int(y["persons_long"]),
        "yur_short_num": int(y["persons_short"]),
        "oi_total": oi,
        "fiz_net_pct_oi": round(net / oi * 100, 2) if oi else 0.0,
        "d_fiz_long": int(f.get("oichange_long") or 0),
        "d_fiz_short": int(f.get("oichange_short") or 0),
        "d_yur_long": int(y.get("oichange_long") or 0),
        "d_yur_short": int(y.get("oichange_short") or 0),
    }


def fut_history(n_days: int = 20) -> list[dict[str, Any]]:
    """Fetch last n trading days of Si openpositions (parallel, weekdays only)."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    # Build weekday candidates with slack for holidays/empty rows
    candidates: list[str] = []
    d = date.today()
    while len(candidates) < n_days + 12:
        if d.weekday() < 5:
            candidates.append(d.isoformat())
        d -= timedelta(days=1)

    out: list[dict[str, Any]] = []
    # Parallel ISS pulls — sequential path was ~3–4 min for 40 days
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {pool.submit(fetch_fut_openpositions, day): day for day in candidates}
        for fut in as_completed(futs):
            try:
                snap = fut.result()
            except Exception:  # noqa: BLE001
                continue
            if snap:
                out.append(snap)
    out.sort(key=lambda x: x["date"])
    if len(out) > n_days:
        out = out[-n_days:]
    return out


def _iss_asset_code(asset: str) -> str:
    code = (asset or "Si").strip()
    if not code or not all(ch.isalnum() for ch in code):
        raise ValueError(f"bad options asset: {asset}")
    return code


def fetch_opt_openpositions(
    option_type: str,
    day: str | None = None,
    *,
    asset: str = "Si",
    margin_style: str = "M",
    exec_type: str = "A",
    settle_type: str = "D",
    option_on_spot: int = 0,
) -> dict[str, Any] | None:
    params: dict[str, Any] = {
        "iss.meta": "off",
        "option_type": option_type,
        "margin_style": margin_style,
        "exec_type": exec_type,
        "settle_type": settle_type,
        "option_on_spot": option_on_spot,
    }
    if day:
        params["date"] = day
    code = _iss_asset_code(asset)
    data = _get(
        f"{ISS}/statistics/engines/futures/markets/options/openpositions/{code}.json",
        params,
        timeout=50.0,
        tries=4,
    )
    rows = _table(data, "open_positions")
    if len(rows) < 2:
        return None
    by = {r["is_fiz"]: r for r in rows}
    if 0 not in by or 1 not in by:
        return None
    f, y = by[1], by[0]
    fl, fs = int(f["open_position_long"]), int(f["open_position_short"])
    yl, ys = int(y["open_position_long"]), int(y["open_position_short"])
    oi = fl + yl
    tradedate = f.get("tradedate") or y.get("tradedate") or day
    return {
        "date": tradedate,
        "option_type": option_type,
        "fiz_long": fl,
        "fiz_short": fs,
        "fiz_net": fl - fs,
        "fiz_persons_long": int(f["persons_long"]),
        "fiz_persons_short": int(f["persons_short"]),
        "yur_long": yl,
        "yur_short": ys,
        "yur_net": yl - ys,
        "yur_persons_long": int(y["persons_long"]),
        "yur_persons_short": int(y["persons_short"]),
        "oi_total": oi,
        "d_fiz_long": int(f.get("oichange_long") or 0),
        "d_fiz_short": int(f.get("oichange_short") or 0),
        "d_yur_long": int(y.get("oichange_long") or 0),
        "d_yur_short": int(y.get("oichange_short") or 0),
    }


def options_fiz_yur(day: str | None = None, asset: str = "Si") -> dict[str, Any]:
    code = _iss_asset_code(asset)
    calls = fetch_opt_openpositions("C", day, asset=code)
    puts = fetch_opt_openpositions("P", day, asset=code)
    return {
        "date": (calls or puts or {}).get("date"),
        "asset": code,
        "calls": calls,
        "puts": puts,
        "read": _options_read(calls, puts, asset=code),
    }


def _options_read(calls: dict | None, puts: dict | None, asset: str = "Si") -> str:
    if not calls or not puts:
        return "неполные данные"
    parts = []
    if puts["yur_net"] > 0:
        hedge = "хедж от падения Si" if asset == "Si" else "хедж от падения"
        parts.append(f"ЮР нетто покупают путы ({hedge})")
    if puts["fiz_net"] < 0:
        parts.append("ФИЗ нетто продают путы (сбор премии)")
    if calls["fiz_net"] > 0:
        parts.append("ФИЗ слегка нетто-лонг коллов")
    elif calls["fiz_net"] < 0:
        parts.append("ФИЗ нетто-шорт коллов")
    if calls["yur_net"] < 0:
        parts.append("ЮР нетто продают коллы")
    return "; ".join(parts) if parts else "нейтрально"


def _options_board_raw() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    now = time.time()
    with _BOARD_LOCK:
        if _BOARD_RAW["secs"] and now - float(_BOARD_RAW["at"]) < 55:
            return _BOARD_RAW["secs"], _BOARD_RAW["mds"]
    data = _get(
        f"{ISS}/engines/futures/markets/options/boards/ROPD/securities.json",
        {"iss.meta": "off", "iss.only": "securities,marketdata"},
        timeout=90.0,
        tries=4,
    )
    secs = _table(data, "securities")
    mds = {r["SECID"]: r for r in _table(data, "marketdata")}
    with _BOARD_LOCK:
        _BOARD_RAW["at"] = time.time()
        _BOARD_RAW["secs"] = secs
        _BOARD_RAW["mds"] = mds
    return secs, mds


def options_board_summary(asset: str = "Si", spot: float | None = None) -> dict[str, Any]:
    code = _iss_asset_code(asset)
    secs, mds = _options_board_raw()
    if code == "Si" and not spot:
        spot_info = front_si_quote()
        spot = float(spot_info.get("last") or spot_info.get("settle") or 0)
    else:
        spot = float(spot or 0)
        spot_info = {"last": spot or None, "secid": code}

    rows = []
    for s in secs:
        if s.get("ASSETCODE") != code:
            continue
        underlying = str(s.get("UNDERLYINGASSET") or "")
        # SBRF lists both Sber share options (~300) and SR futures options (~28000).
        if underlying in _SPOT_OPTION_UNDERLYING:
            continue
        if code == "SBRF" and underlying and not underlying.startswith("SR"):
            continue
        if code == "Si" and underlying and not underlying.startswith("Si"):
            continue
        strike = s.get("STRIKE")
        # Si strikes sit near the dollar future. Silver and Brent strikes are below 1000.
        if not strike or float(strike) <= 0 or (code == "Si" and float(strike) < 1000):
            continue
        m = mds.get(s["SECID"]) or {}
        oi = m.get("OPENPOSITION") or 0
        vol = m.get("VOLTODAY") or 0
        oichg = m.get("OICHANGE")
        if oichg is None:
            oichg = oi - (s.get("PREVOPENPOSITION") or 0)
        bid, ask = m.get("BID"), m.get("OFFER")
        mid = ((bid + ask) / 2) if bid and ask else (m.get("LAST") or m.get("SETTLEPRICE") or s.get("PREVSETTLEPRICE") or 0)
        rows.append(
            {
                "type": s.get("OPTIONTYPE"),
                "strike": float(strike),
                "exp": s.get("LASTTRADEDATE"),
                "oi": oi,
                "oichg": oichg or 0,
                "vol": vol,
                "mid": mid or 0,
                "mny": (float(strike) / spot - 1) * 100 if spot else None,
            }
        )

    oi_c = sum(r["oi"] for r in rows if r["type"] == "C")
    oi_p = sum(r["oi"] for r in rows if r["type"] == "P")
    vol_c = sum(r["vol"] for r in rows if r["type"] == "C")
    vol_p = sum(r["vol"] for r in rows if r["type"] == "P")
    doi_c = sum(r["oichg"] for r in rows if r["type"] == "C")
    doi_p = sum(r["oichg"] for r in rows if r["type"] == "P")

    by_exp: dict[str, list] = {}
    for r in rows:
        by_exp.setdefault(r["exp"], []).append(r)

    expiries = []
    for exp in sorted(by_exp):
        xs = by_exp[exp]
        c = sum(x["oi"] for x in xs if x["type"] == "C")
        p = sum(x["oi"] for x in xs if x["type"] == "P")
        if c + p == 0:
            continue
        if spot:
            puts = [x for x in xs if x["type"] == "P" and x["strike"] <= spot]
            calls = [x for x in xs if x["type"] == "C" and x["strike"] >= spot]
        else:
            puts, calls = [], []
        put_wall = max(puts, key=lambda z: z["oi"]) if puts else None
        call_wall = max(calls, key=lambda z: z["oi"]) if calls else None
        expiries.append(
            {
                "exp": exp,
                "oi_c": c,
                "oi_p": p,
                "pcr": round(p / c, 2) if c else None,
                "doi_c": sum(x["oichg"] for x in xs if x["type"] == "C"),
                "doi_p": sum(x["oichg"] for x in xs if x["type"] == "P"),
                "put_wall": put_wall,
                "call_wall": call_wall,
            }
        )

    top_doi = sorted(rows, key=lambda z: -abs(z["oichg"]))[:12]
    top_oi = sorted(rows, key=lambda z: -z["oi"])[:12]

    direction = "смешанно" if rows else "нет опционов"
    if doi_p > doi_c * 1.3 and oi_p > 0:
        direction = (
            "ближний flow в сторону путов (защита от падения Si / слабый USD)"
            if code == "Si"
            else "ближний flow в сторону путов"
        )
    elif doi_c > doi_p * 1.3:
        direction = (
            "ближний flow в сторону коллов (ставки на рост Si / сильный USD)"
            if code == "Si"
            else "ближний flow в сторону коллов"
        )

    near = next((e for e in expiries if e.get("put_wall") or e.get("call_wall")), None)

    return {
        "asset": code,
        "spot": spot,
        "siz6": spot_info,
        "totals": {
            "oi_c": oi_c,
            "oi_p": oi_p,
            "pcr_oi": round(oi_p / oi_c, 2) if oi_c else None,
            "vol_c": vol_c,
            "vol_p": vol_p,
            "pcr_vol": round(vol_p / vol_c, 2) if vol_c else None,
            "doi_c": doi_c,
            "doi_p": doi_p,
        },
        "expiries": expiries,
        "near_expiry": near,
        "top_doi": top_doi,
        "top_oi": top_oi,
        "direction": direction,
    }


def evaluate_alerts(
    hist: list[dict[str, Any]],
    price_now: float | None,
    price_old: float | None = None,
) -> list[dict[str, str]]:
    if not hist:
        return []
    snap = hist[-1]
    alerts: list[dict[str, str]] = []

    pct = snap["fiz_net_pct_oi"]
    if pct >= ALERT_FIZ_PCT_CRIT:
        alerts.append({"level": "critical", "id": "FIZ_NET_PCT_EXTREME", "msg": f"Нетто ФИЗ/OI = {pct}% (≥{ALERT_FIZ_PCT_CRIT}%)"})
    elif pct >= ALERT_FIZ_PCT_WARN:
        alerts.append({"level": "warning", "id": "FIZ_NET_PCT_HIGH", "msg": f"Нетто ФИЗ/OI = {pct}% (≥{ALERT_FIZ_PCT_WARN}%)"})

    if snap["yur_net"] > 0:
        alerts.append({"level": "critical", "id": "YUR_NET_LONG", "msg": f"ЮР нетто-лонг: {snap['yur_net']:,}"})

    rebound = pct - CRISIS_SEP_LOW_PCT
    if rebound >= ALERT_REBOUND_PP:
        alerts.append(
            {
                "level": "warning",
                "id": "REBOUND_FROM_LOW",
                "msg": f"Нетто ФИЗ/OI {pct}% (+{rebound:.1f} п.п. от сент. мин {CRISIS_SEP_LOW_PCT}%)",
            }
        )

    if len(hist) >= 6:
        old = hist[-6]
        d_net = snap["fiz_net"] - old["fiz_net"]
        d_oi = (snap["oi_total"] - old["oi_total"]) / old["oi_total"] * 100 if old["oi_total"] else 0
        if d_net >= ALERT_NET_SPIKE and d_oi > 0:
            alerts.append(
                {
                    "level": "warning",
                    "id": "FIZ_NET_SPIKE",
                    "msg": f"Нетто ФИЗ +{d_net:,} за ~5д, OI {d_oi:+.1f}%",
                }
            )
        if d_oi <= ALERT_OI_DROP_PCT:
            px_old = price_old
            px_new = price_now
            if px_old and px_new:
                d_px = (px_new - px_old) / px_old * 100
                if d_px >= ALERT_PRICE_UP_PCT:
                    alerts.append(
                        {
                            "level": "critical",
                            "id": "OI_COLLAPSE_PRICE_UP",
                            "msg": f"OI {d_oi:.1f}% за ~5д при росте Si {d_px:+.1f}%",
                        }
                    )
                else:
                    alerts.append(
                        {
                            "level": "warning",
                            "id": "OI_COLLAPSE",
                            "msg": f"OI {d_oi:.1f}% за ~5д; цена {d_px:+.1f}%",
                        }
                    )

    return alerts


def crisis_checklist(snap: dict[str, Any], alerts: list[dict[str, str]]) -> list[dict[str, Any]]:
    ids = {a["id"] for a in alerts}
    return [
        {"id": "FIZ_PCT", "label": f"ФИЗ/OI ≥{ALERT_FIZ_PCT_WARN}% / {ALERT_FIZ_PCT_CRIT}%", "value": f"{snap.get('fiz_net_pct_oi')}%", "ok": snap.get("fiz_net_pct_oi", 0) < ALERT_FIZ_PCT_WARN},
        {"id": "YUR_LONG", "label": "ЮР нетто-лонг", "value": f"{snap.get('yur_net'):,}", "ok": snap.get("yur_net", 0) <= 0},
        {"id": "SPIKE", "label": "Spike net ФИЗ +250k / 5д", "value": "см. алерты", "ok": "FIZ_NET_SPIKE" not in ids},
        {"id": "OI_UP", "label": "OI↓ + цена↑ (шок)", "value": "см. алерты", "ok": "OI_COLLAPSE_PRICE_UP" not in ids},
        {"id": "REBOUND", "label": f"Rebound ≥{ALERT_REBOUND_PP} п.п. от 11.73%", "value": f"+{snap.get('fiz_net_pct_oi', 0) - CRISIS_SEP_LOW_PCT:.1f} п.п.", "ok": "REBOUND_FROM_LOW" not in ids},
    ]


def _verdict(alerts: list[dict[str, str]]) -> str:
    if any(a["level"] == "critical" for a in alerts):
        return "CRITICAL — похоже на вход/внутри шока"
    if alerts:
        return "WARNING — есть мягкие предвестники, не шок"
    return "Кризисных сигналов нет"


def _window5d(hist: list[dict[str, Any]]) -> dict[str, Any] | None:
    if len(hist) < 6:
        return None
    old, new = hist[-6], hist[-1]
    return {
        "from": old["date"],
        "to": new["date"],
        "d_fiz_net": new["fiz_net"] - old["fiz_net"],
        "d_pct": round(new["fiz_net_pct_oi"] - old["fiz_net_pct_oi"], 2),
        "d_oi_pct": round((new["oi_total"] - old["oi_total"]) / old["oi_total"] * 100, 2) if old["oi_total"] else None,
        "old_pct": old["fiz_net_pct_oi"],
        "new_pct": new["fiz_net_pct_oi"],
        "rebound_pp": round(new["fiz_net_pct_oi"] - CRISIS_SEP_LOW_PCT, 2),
    }


def build_core(n_days: int = 40) -> dict[str, Any]:
    """Fast path: Si quotes + futures FIZ/YUR history + alerts (no options board)."""
    errors: list[str] = []
    siz6: dict[str, Any] = {}
    sih7: dict[str, Any] = {}
    spot: dict[str, Any] = {}
    hist: list[dict[str, Any]] = []

    front: dict[str, Any] = {}
    try:
        siz6 = fetch_siz6()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"SiZ6: {exc}")
    try:
        sih7 = fetch_sih7()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"SiH7: {exc}")
    try:
        front = front_si_quote()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"front: {exc}")
        front = sih7 or siz6
    try:
        spot = fetch_spot_usd()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"spot: {exc}")
    try:
        hist = fut_history(n_days)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"fut_history: {exc}")

    snap = hist[-1] if hist else None
    price_now = float(front.get("last") or front.get("settle") or 0) or None
    alerts = evaluate_alerts(hist, price_now) if snap else []
    return {
        "asof": date.today().isoformat(),
        "verdict": _verdict(alerts) if snap else ("нет данных openpositions" if errors else "—"),
        "front": front,
        "siz6": siz6,
        "sih7": sih7,
        "spot": spot,
        "positions": snap,
        "history": hist,
        "window5d": _window5d(hist),
        "alerts": alerts,
        "checklist": crisis_checklist(snap, alerts) if snap else [],
        "thresholds": {
            "fiz_pct_warn": ALERT_FIZ_PCT_WARN,
            "fiz_pct_crit": ALERT_FIZ_PCT_CRIT,
            "net_spike": ALERT_NET_SPIKE,
            "rebound_pp": ALERT_REBOUND_PP,
            "sep_low_pct": CRISIS_SEP_LOW_PCT,
        },
        "errors": errors,
        "partial": bool(errors),
    }


def build_dashboard() -> dict[str, Any]:
    """Full dashboard with resilient partials + disk cache fallback."""
    errors: list[str] = []
    core = build_core(40)
    errors.extend(core.get("errors") or [])

    opt_pos: dict[str, Any] | None = None
    board: dict[str, Any] | None = None
    try:
        opt_pos = options_fiz_yur()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"options_fiz_yur: {exc}")
    try:
        board = options_board_summary()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"options_board: {exc}")

    if not core.get("positions"):
        cached = _load_cache()
        if cached:
            cached["errors"] = errors + ["served_from_disk_cache"]
            cached["partial"] = True
            return cached

    out = {
        **core,
        "options_fiz_yur": opt_pos,
        "options_board": (
            {
                "spot": board["spot"],
                "totals": board["totals"],
                "direction": board["direction"],
                "expiries": board["expiries"],
                "near_expiry": board.get("near_expiry"),
                "top_doi": board["top_doi"][:8],
                "top_oi": board["top_oi"][:8],
            }
            if board
            else None
        ),
        "errors": errors,
        "partial": bool(errors) or not board or not opt_pos,
        "from_cache": False,
    }
    if core.get("positions"):
        _save_cache(out)
    return out


def build_desk() -> dict[str, Any]:
    """One-screen analysis strip: core + options + near walls (best-effort)."""
    core = build_core(24)
    errors = list(core.get("errors") or [])
    opt_pos = None
    board = None
    try:
        opt_pos = options_fiz_yur()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"options: {exc}")
    try:
        board = options_board_summary()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"board: {exc}")

    near = (board or {}).get("near_expiry") if board else None
    totals = (board or {}).get("totals") if board else None
    try:
        from app.yur_follow import enrich_options_payload

        opt_pos = enrich_options_payload(opt_pos)
    except Exception:  # noqa: BLE001
        pass
    return {
        "asof": core.get("asof"),
        "verdict": core.get("verdict"),
        "spot": core.get("spot"),
        "front": core.get("front"),
        "siz6": core.get("siz6"),
        "sih7": core.get("sih7"),
        "positions": core.get("positions"),
        "window5d": core.get("window5d"),
        "alerts": core.get("alerts") or [],
        "checklist": core.get("checklist") or [],
        "thresholds": core.get("thresholds"),
        "history": core.get("history") or [],
        "options_fiz_yur": opt_pos,
        "pcr_oi": (totals or {}).get("pcr_oi"),
        "pcr_vol": (totals or {}).get("pcr_vol"),
        "direction": (board or {}).get("direction"),
        "put_wall": (near or {}).get("put_wall"),
        "call_wall": (near or {}).get("call_wall"),
        "near_exp": (near or {}).get("exp"),
        "errors": errors,
        "partial": bool(errors),
    }
