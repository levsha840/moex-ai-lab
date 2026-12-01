from app.indicator import atm_straddle_points, backtest_conflict_straddle


def _bar(time: str, close: float, high: float | None = None, low: float | None = None) -> dict:
    h = high if high is not None else close + 20
    l = low if low is not None else close - 20
    return {"time": time, "open": close, "high": h, "low": l, "close": close, "volume": 1}


def _row(time: str, score: float, structure: str = "crowd_long_yur_short") -> dict:
    return {"time": time, "conflict_score": score, "conflict_structure": structure, "fiz_net": 1, "yur_net": -1}


def test_straddle_cost_grows_with_time():
    c1 = atm_straddle_points(86000, 2, 0.18)
    c8 = atm_straddle_points(86000, 8, 0.18)
    assert 80 < c1 < 250
    assert c8 > c1
    assert 280 < c8 < 450


def test_big_move_day_is_profitable():
    bars = [
        _bar("2026-08-19 10:00:00", 85700),
        _bar("2026-08-19 12:00:00", 85000),
        _bar("2026-08-19 18:00:00", 84500),
    ]
    timeline = [_row("2026-08-19 10:00:00", 22)]
    out = backtest_conflict_straddle(timeline, bars)
    assert out["trades"] == 1
    trade = out["trades_all"][0]
    assert trade["move"] == 1200
    assert trade["pnl"] > 700


def test_flat_day_pays_premium():
    bars = [
        _bar("2026-08-21 11:00:00", 83400),
        _bar("2026-08-21 18:00:00", 83410),
    ]
    timeline = [_row("2026-08-21 11:00:00", 24)]
    out = backtest_conflict_straddle(timeline, bars)
    assert out["trades"] == 1
    assert out["trades_all"][0]["pnl"] < 0


def test_aligned_market_skips():
    bars = [_bar("2026-08-21 11:00:00", 83400), _bar("2026-08-21 18:00:00", 84000)]
    timeline = [_row("2026-08-21 11:00:00", 50, structure="aligned")]
    out = backtest_conflict_straddle(timeline, bars)
    assert out["trades"] == 0


def test_one_trade_per_day():
    bars = [
        _bar("2026-08-19 10:00:00", 85000),
        _bar("2026-08-19 12:00:00", 84800),
        _bar("2026-08-19 18:00:00", 84000),
    ]
    timeline = [
        _row("2026-08-19 10:00:00", 20),
        _row("2026-08-19 12:00:00", 18),
    ]
    out = backtest_conflict_straddle(timeline, bars)
    assert out["trades"] == 1
