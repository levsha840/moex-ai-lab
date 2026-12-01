from datetime import date

from app.options import (
    black76_greeks,
    black76_price,
    construction_payload,
    years_to_expiry,
)


def test_put_call_parity_r0():
    f, k, t, sig = 87000.0, 87000.0, 7 / 365, 0.20
    call = black76_price(f, k, t, sig, "call")
    put = black76_price(f, k, t, sig, "put")
    assert abs((call - put) - (f - k)) < 1e-6


def test_atm_approx_straddle():
    f, t, sig = 100000.0, 30 / 365, 0.25
    call = black76_price(f, f, t, sig, "call")
    approx = 0.4 * f * sig * (t ** 0.5)
    assert 0.6 * approx < call < 1.5 * approx


def test_greeks_signs():
    g_call = black76_greeks(87000, 87000, 7 / 365, 0.2, "call")
    g_put = black76_greeks(87000, 87000, 7 / 365, 0.2, "put")
    assert g_call["delta"] > 0.4
    assert g_put["delta"] < -0.4
    assert g_call["vega"] > 0
    assert g_call["theta"] < 0
    assert abs(g_call["delta"] - g_put["delta"] - 1) < 1e-6


def test_put_plus_futures_is_long_vol():
    f0, k = 87000.0, 87000.0
    t = years_to_expiry("2026-09-07", today=date(2026, 8, 31))
    iv = 20.0
    prem = black76_price(f0, k, t, 0.20, "put")
    legs = [
        {"kind": "put", "qty": 200, "strike": k, "entry": prem, "iv": iv, "secid": "PUT"},
        {"kind": "futures", "qty": 100, "strike": None, "entry": f0, "secid": "SIU6"},
    ]
    payload = construction_payload(legs, f0, t, "2026-09-07", points=81, spot_min=70000, spot_max=104000)
    spots = payload["spots"]
    expiry = payload["expiry"]
    at = {round(s): v for s, v in zip(spots, expiry)}
    down = min(expiry[:10])
    up = min(expiry[-10:])
    atm = expiry[len(expiry) // 2]
    assert atm < 0
    assert down > atm
    assert up > atm
    assert payload["at_spot"]["delta"] > 0
    greeks_now = payload["at_spot"]
    assert greeks_now["vega"] > 0
    put_leg = payload["legs"][0]
    assert put_leg["chart_tag"] == "P+200"
    assert put_leg["action"] == "куплен"
    assert "intrinsic" in put_leg
    assert payload["at_spot"]["realized"] == 0


def test_years_to_expiry_positive():
    assert years_to_expiry("2026-09-07", today=date(2026, 8, 31)) == 7 / 365
    assert years_to_expiry("2026-08-31", today=date(2026, 8, 31)) > 0
