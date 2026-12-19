from datetime import datetime, timezone

from app.combo import build_combo_plan, option_overlay, regime_for


def _ts(hour: int, day: int = 18) -> int:
    # wall_ts style: MSK clock tagged as UTC
    return int(datetime(2026, 12, day, hour, 0, tzinfo=timezone.utc).timestamp())


def _bars(hour: int = 14, n: int = 20, rng: float = 80.0) -> list[dict]:
    start = _ts(hour) - (n - 1) * 3600
    out = []
    px = 85000.0
    for i in range(n):
        o = px
        c = px + 20
        out.append(
            {
                "time": start + i * 3600,
                "open": o,
                "high": o + rng,
                "low": o - 10,
                "close": c,
                "volume": 1000,
            }
        )
        px = c
    # force last bar hour
    out[-1]["time"] = _ts(hour)
    return out


def test_press_regime_on_calm_day():
    r = regime_for(hour=14, atr=160, drawdown=0.0)
    assert r["id"] == "press"
    assert r["frac"] == 0.70


def test_caution_after_19_or_hot_atr():
    assert regime_for(hour=19, atr=120)["id"] == "caution"
    assert regime_for(hour=14, atr=260)["id"] == "caution"


def test_defend_on_drawdown():
    assert regime_for(hour=14, atr=120, drawdown=0.03)["id"] == "defend"


def test_option_overlay_only_on_strong_day_yur():
    ok = option_overlay(side="long", contracts=18000, hour=14, atr=150, price=85120)
    assert ok and ok["kind"] == "call" and ok["qty"] == 4
    assert option_overlay(side="short", contracts=18000, hour=14, atr=150, price=85120)["kind"] == "put"
    assert option_overlay(side="long", contracts=9000, hour=14, atr=150, price=85120) is None
    assert option_overlay(side="long", contracts=18000, hour=19, atr=150, price=85120) is None
    assert option_overlay(side="long", contracts=18000, hour=14, atr=280, price=85120) is None


def test_combo_plan_sizes_go70_and_adds_four_atm():
    bars = _bars(14, rng=60)
    hit = {
        "pattern": "yur_follow_open",
        "side": "long",
        "contracts": 22000,
        "time": bars[-1]["time"],
        "price": bars[-1]["close"],
    }
    plan = build_combo_plan(bars, [hit], equity=100_000, go=13_218)
    assert plan["action"] == "long"
    assert plan["regime"]["id"] == "press"
    assert plan["planned_lots"] == int((100_000 * 0.70) // 13_218)  # 5
    assert plan["option"]["qty"] == 4
    assert plan["stop_pts"] == 400
    assert plan["stop_price"] == bars[-1]["close"] - 400


def test_combo_plan_waits_without_hit():
    plan = build_combo_plan(_bars(14), [], equity=100_000, go=13_218)
    assert plan["action"] == "wait"
    assert plan["option"] is None
