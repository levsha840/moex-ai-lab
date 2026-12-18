from datetime import datetime, timezone

from app.live import dte_days, forming_bar, quote_age_sec, session_status
from app.paper import apply_fill, mark_account
from app.timeutil import bar_bucket, wall_ts


def test_wall_ts_tags_moscow_clock_as_utc():
    ts = wall_ts("2026-08-31 10:00:00")
    assert ts == int(datetime(2026, 8, 31, 10, 0, tzinfo=timezone.utc).timestamp())


def test_bar_bucket_5m():
    dt = datetime(2026, 8, 31, 16, 57, 40)
    assert bar_bucket(dt, 5).strftime("%H:%M:%S") == "16:55:00"
    assert bar_bucket(dt, 1).strftime("%H:%M:%S") == "16:57:00"
    assert bar_bucket(dt, 60).strftime("%H:%M:%S") == "16:00:00"
    assert bar_bucket(dt, 1440).strftime("%H:%M:%S") == "00:00:00"


def test_forming_bar_merges_last_into_current_bucket():
    bars = [{"time": "2026-08-31 16:55:00", "open": 86200, "high": 86240, "low": 86190, "close": 86210, "volume": 12}]
    now = datetime(2026, 8, 31, 16, 57, 10)
    bar = forming_bar(bars, 86250, 5, now)
    assert bar["time_str"] == "2026-08-31 16:55:00"
    assert bar["open"] == 86200
    assert bar["high"] == 86250
    assert bar["close"] == 86250
    assert bar["time"] == wall_ts("2026-08-31 16:55:00")


def test_forming_bar_starts_new_bucket():
    bars = [{"time": "2026-08-31 16:50:00", "open": 1, "high": 2, "low": 1, "close": 2, "volume": 1}]
    now = datetime(2026, 8, 31, 16, 57, 10)
    bar = forming_bar(bars, 86221, 5, now)
    assert bar["time_str"] == "2026-08-31 16:55:00"
    assert bar["open"] == bar["close"] == 86221


def test_dte_and_session():
    assert dte_days("2026-09-17", "2026-08-31") == 17
    now = datetime(2026, 8, 31, 17, 10, 0)
    live = session_status(now, "17:09:40")
    assert live["state"] == "live"
    closed = session_status(datetime(2026, 8, 31, 3, 0, 0), "02:00:00")
    assert closed["state"] == "closed"
    assert quote_age_sec("17:09:40", now) == 20


def test_paper_roundtrip_pnl():
    acc = {"capital": 1000.0, "realized": 0.0, "fees": 0.0, "positions": {}, "fills": []}
    acc = apply_fill(acc, secid="SiU6", ticker="Si", side="buy", qty=2, price=100, stepprice=1, fee=4)
    assert acc["positions"]["SiU6"]["qty"] == 2
    assert acc["positions"]["SiU6"]["avg"] == 100
    acc = apply_fill(acc, secid="SiU6", ticker="Si", side="sell", qty=2, price=110, stepprice=1, fee=4)
    assert acc["positions"] == {}
    assert acc["realized"] == 20
    marked = mark_account(acc, {})
    assert marked["equity"] == 1000 + 20 - 8
