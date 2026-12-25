from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class OptionLegIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    kind: str
    qty: float
    secid: str | None = None
    strike: float | None = None
    entry: float | None = None
    iv: float | None = None


class ConstructionIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    series: str | None = None
    legs: list[OptionLegIn] = Field(default_factory=list)
    points: int = Field(default=161, ge=21, le=501)
    spot_min: float | None = None
    spot_max: float | None = None


def asset_code_for(ticker: str) -> str:
    raw = (ticker or "").strip()
    mapped = {
        "Si": "SI",
        "Eu": "EU",
        "GD": "GOLD",
        "OJ": "ORANGE",
        "FF": "TTF",
        "SV": "SILV",
        "MX": "MIX",
        "RI": "RTS",
        "GZ": "GAZR",
        "LK": "LKOH",
        "NA": "GMKN",
        "RN": "ROSN",
        "MM": "MAGN",
        "MG": "MGNT",
        "AF": "AFLT",
        "AL": "ALRS",
        "VB": "VTBR",
        "MC": "MOEX",
        "SF": "SPYF",
        "DX": "DAX",
        "HS": "HANG",
        "TN": "TATN",
        "SN": "SNGR",
        "HY": "HYDR",
        "CNYRUBF": "CNY",
        "USDRUBF": "SI",
        "EURRUBF": "EU",
        "IMOEXF": "MIX",
        "GAZPF": "GAZR",
        "SBERF": "SBRF",
        "SR": "SBRF",
        "BR": "BR",
    }
    if raw in mapped:
        return mapped[raw]
    return raw.upper()


# ISS openpositions and the ROPD board use these asset codes.
# Option-calc uses SI for the dollar future; the board and openpositions use Si.
_ISS_OPTION_ASSET = {
    "Si": "Si",
    "SV": "SILV",
    "BR": "BR",
    "RI": "RTS",
    "SR": "SBRF",
}


def iss_option_asset(ticker: str) -> str | None:
    """Return the ISS options asset for a traded future, or None if it has no listed options."""
    return _ISS_OPTION_ASSET.get((ticker or "").strip())


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def years_to_expiry(expiration_date: str, today: date | None = None) -> float:
    day = today or date.today()
    try:
        exp = date.fromisoformat(str(expiration_date)[:10])
    except ValueError:
        return 7.0 / 365.0
    days = (exp - day).days
    if days > 0:
        return days / 365.0
    return 1.0 / 365.0 / 8.0


def as_vol(iv: float | None, default: float = 0.20) -> float:
    if iv is None or iv <= 0:
        return default
    return iv / 100.0 if iv > 1.5 else iv


def black76_price(forward: float, strike: float, years: float, sigma: float, kind: str) -> float:
    """FORTS-style Black-76 with r=0, premium in underlying points."""
    if forward <= 0 or strike <= 0:
        return 0.0
    is_call = kind == "call"
    if years <= 1e-8 or sigma <= 1e-8:
        return max(forward - strike, 0.0) if is_call else max(strike - forward, 0.0)
    sqrt_t = math.sqrt(years)
    d1 = (math.log(forward / strike) + 0.5 * sigma * sigma * years) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    if is_call:
        return forward * norm_cdf(d1) - strike * norm_cdf(d2)
    return strike * norm_cdf(-d2) - forward * norm_cdf(-d1)


def black76_greeks(forward: float, strike: float, years: float, sigma: float, kind: str) -> dict[str, float]:
    price = black76_price(forward, strike, years, sigma, kind)
    is_call = kind == "call"
    if forward <= 0 or strike <= 0:
        return {"price": 0.0, "delta": 0.0, "gamma": 0.0, "vega": 0.0, "theta": 0.0}
    if years <= 1e-8 or sigma <= 1e-8:
        if is_call:
            delta = 1.0 if forward > strike else (0.5 if forward == strike else 0.0)
        else:
            delta = -1.0 if forward < strike else (-0.5 if forward == strike else 0.0)
        return {"price": price, "delta": delta, "gamma": 0.0, "vega": 0.0, "theta": 0.0}
    sqrt_t = math.sqrt(years)
    d1 = (math.log(forward / strike) + 0.5 * sigma * sigma * years) / (sigma * sqrt_t)
    pdf = norm_pdf(d1)
    delta = norm_cdf(d1) if is_call else (norm_cdf(d1) - 1.0)
    gamma = pdf / (forward * sigma * sqrt_t)
    vega = forward * pdf * sqrt_t / 100.0
    theta = -forward * pdf * sigma / (2.0 * sqrt_t) / 365.0
    return {"price": price, "delta": delta, "gamma": gamma, "vega": vega, "theta": theta}


def expiry_payoff(forward: float, strike: float, kind: str) -> float:
    if kind == "call":
        return max(forward - strike, 0.0)
    if kind == "put":
        return max(strike - forward, 0.0)
    return 0.0


def option_mid(row: dict[str, Any] | None) -> float | None:
    if not row:
        return None
    bid = float(row.get("bid") or 0)
    offer = float(row.get("offer") or 0)
    last = float(row.get("last") or 0)
    theor = float(row.get("theorprice") or row.get("theorprice_rub") or 0)
    if bid > 0 and offer > 0:
        return (bid + offer) / 2.0
    if last > 0:
        return last
    if theor > 0:
        return theor
    if bid > 0:
        return bid
    if offer > 0:
        return offer
    return None


def _leg_pnl_expiry(leg: dict[str, Any], spot: float) -> float:
    qty = float(leg["qty"])
    kind = str(leg["kind"])
    entry = float(leg.get("entry") or 0)
    if kind == "futures":
        return qty * (spot - entry)
    strike = float(leg["strike"])
    return qty * (expiry_payoff(spot, strike, kind) - entry)


def _leg_value_now(leg: dict[str, Any], spot: float, years: float) -> float:
    qty = float(leg["qty"])
    kind = str(leg["kind"])
    if kind == "futures":
        return qty * (spot - float(leg.get("entry") or 0))
    strike = float(leg["strike"])
    sigma = as_vol(leg.get("iv"))
    price = black76_price(spot, strike, years, sigma, kind)
    return qty * (price - float(leg.get("entry") or 0))


def _leg_greeks(leg: dict[str, Any], spot: float, years: float) -> dict[str, float]:
    qty = float(leg["qty"])
    kind = str(leg["kind"])
    if kind == "futures":
        return {"delta": qty, "gamma": 0.0, "vega": 0.0, "theta": 0.0}
    g = black76_greeks(spot, float(leg["strike"]), years, as_vol(leg.get("iv")), kind)
    return {
        "delta": qty * g["delta"],
        "gamma": qty * g["gamma"],
        "vega": qty * g["vega"],
        "theta": qty * g["theta"],
    }


def _breakevens(spots: list[float], values: list[float]) -> list[float]:
    out: list[float] = []
    for i in range(1, len(spots)):
        a, b = values[i - 1], values[i]
        if a == 0:
            out.append(round(spots[i - 1], 2))
        elif a * b < 0:
            frac = abs(a) / (abs(a) + abs(b))
            out.append(round(spots[i - 1] + frac * (spots[i] - spots[i - 1]), 2))
    return out


def _leg_detail(leg: dict[str, Any], forward: float, years: float, expiration: str) -> dict[str, Any]:
    qty = float(leg["qty"])
    kind = str(leg["kind"])
    entry = float(leg.get("entry") or 0)
    bought = qty > 0
    out = dict(leg)
    out["action"] = "куплен" if bought else "продан"
    if kind == "futures":
        result = qty * (forward - entry)
        tag = str(leg.get("secid") or "фьючерс")
        out.update(
            {
                "premium": 0.0,
                "intrinsic": 0.0,
                "time_value": 0.0,
                "result": round(result, 2),
                "label": f"{qty:+.0f} {tag} ({out['action']})",
                "chart_tag": f"{qty:+.0f} {tag}",
            }
        )
        return out
    strike = float(leg["strike"])
    sigma = as_vol(leg.get("iv"))
    intrinsic_one = expiry_payoff(forward, strike, kind)
    now_one = black76_price(forward, strike, years, sigma, kind)
    time_one = max(now_one - intrinsic_one, 0.0)
    prefix = "C" if kind == "call" else "P"
    out.update(
        {
            "premium": round(qty * entry, 2),
            "intrinsic": round(qty * intrinsic_one, 2),
            "intrinsic_one": round(intrinsic_one, 2),
            "time_value": round(qty * time_one, 2),
            "result": round(qty * (now_one - entry), 2),
            "label": f"{int(strike)} {kind.capitalize()} {qty:+.0f} ({out['action']})",
            "chart_tag": f"{prefix}{qty:+.0f}",
            "expiration": expiration,
        }
    )
    return out


def construction_payload(
    legs: list[dict[str, Any]],
    forward: float,
    years: float,
    expiration: str,
    points: int = 161,
    spot_min: float | None = None,
    spot_max: float | None = None,
) -> dict[str, Any]:
    if forward <= 0:
        raise ValueError("нужна цена фьючерса")
    lo = spot_min if spot_min and spot_min > 0 else forward * 0.72
    hi = spot_max if spot_max and spot_max > lo else forward * 1.28
    n = max(21, int(points))
    step = (hi - lo) / (n - 1)
    spots = [round(lo + i * step, 4) for i in range(n)]
    expiry = [sum(_leg_pnl_expiry(leg, s) for leg in legs) for s in spots]
    current = [sum(_leg_value_now(leg, s, years) for leg in legs) for s in spots]
    greeks = {"delta": 0.0, "gamma": 0.0, "vega": 0.0, "theta": 0.0}
    for leg in legs:
        g = _leg_greeks(leg, forward, years)
        for k, v in g.items():
            greeks[k] += v
    detailed = [_leg_detail(leg, forward, years, expiration) for leg in legs]
    pnl_now = sum(_leg_value_now(leg, forward, years) for leg in legs)
    pnl_expiry = sum(_leg_pnl_expiry(leg, forward) for leg in legs)
    premium = sum(float(d.get("premium") or 0) for d in detailed)
    intrinsic = sum(float(d.get("intrinsic") or 0) for d in detailed)
    return {
        "underlying": forward,
        "expiration": expiration,
        "years": years,
        "spots": spots,
        "expiry": [round(v, 2) for v in expiry],
        "current": [round(v, 2) for v in current],
        "legs": detailed,
        "at_spot": {
            "pnl_now": round(pnl_now, 2),
            "pnl_expiry": round(pnl_expiry, 2),
            "delta": round(greeks["delta"], 4),
            "gamma": round(greeks["gamma"], 8),
            "vega": round(greeks["vega"], 2),
            "theta": round(greeks["theta"], 2),
            "premium": round(premium, 2),
            "premium_side": "дебет (заплачено)" if premium > 0 else ("кредит (получено)" if premium < 0 else "—"),
            "intrinsic": round(intrinsic, 2),
            "intrinsic_result": round(intrinsic - premium, 2),
            "realized": 0.0,
            "total": round(pnl_now, 2),
            "max_loss_expiry": round(min(expiry), 2) if expiry else 0.0,
            "max_gain_expiry": round(max(expiry), 2) if expiry else 0.0,
            "breakevens": _breakevens(spots, expiry),
        },
        "computed_at": datetime.now().isoformat(timespec="seconds"),
    }


def chain_rows(board: dict[str, Any], central: float | None, forward: float | None) -> list[dict[str, Any]]:
    by_k: dict[float, dict[str, Any]] = {}
    for side in ("call", "put"):
        for row in board.get(side) or []:
            try:
                strike = float(row.get("strike") or 0)
            except (TypeError, ValueError):
                continue
            if strike <= 0:
                continue
            by_k.setdefault(strike, {})[side] = row
    atm = forward or central
    rows = []
    for strike in sorted(by_k):
        item = by_k[strike]
        rows.append(
            {
                "strike": strike,
                "atm": bool(atm) and abs(strike - atm) < 1e-6,
                "call": item.get("call"),
                "put": item.get("put"),
            }
        )
    if atm and rows and not any(r["atm"] for r in rows):
        nearest = min(rows, key=lambda r: abs(r["strike"] - atm))
        nearest["atm"] = True
    return rows
