from datetime import datetime

from app.indicator import _delta_snaps
from app.paper import DEFAULT_CAPITAL, apply_fill, go_used, mark_account
from app.signal import live_signal


def _snap(time: str, fiz_long: int, fiz_short: int, yur_long: int, yur_short: int, fiz_acc: int = 90, yur_acc: int = 5) -> dict:
    return {
        "time": time,
        "fiz_long": fiz_long,
        "fiz_short": fiz_short,
        "yur_long": yur_long,
        "yur_short": yur_short,
        "fiz_long_accounts": fiz_acc if fiz_long else 0,
        "fiz_short_accounts": fiz_acc if fiz_short else 0,
        "yur_long_accounts": yur_acc if yur_long else 0,
        "yur_short_accounts": yur_acc if yur_short else 0,
    }


def test_strong_bear_conflict_can_take_in_session():
    snaps = [
        _snap("2026-08-31 10:00:00", fiz_long=1000, fiz_short=1000, yur_long=1000, yur_short=1000),
        _snap("2026-08-31 10:05:00", fiz_long=20000, fiz_short=1000, yur_long=1000, yur_short=20000, fiz_acc=90, yur_acc=8),
    ]
    now = datetime(2026, 8, 31, 11, 0, 0)
    sig = live_signal(snaps, now=now, last_price=86000, tf_minutes=5)
    assert sig["conflict"] is True
    assert sig["structure"] == "crowd_long_yur_short"
    assert sig["can_take"] is True
    assert sig["direction"] == "short"


def test_aligned_cannot_take():
    snaps = [
        _snap("2026-08-31 10:00:00", fiz_long=5000, fiz_short=100, yur_long=5000, yur_short=100),
        _snap("2026-08-31 10:05:00", fiz_long=5100, fiz_short=100, yur_long=5100, yur_short=100),
    ]
    sig = live_signal(snaps, now=datetime(2026, 8, 31, 11, 0, 0))
    assert sig["can_take"] is False
    assert "конфликта" in sig["reason"]


def test_outside_session_cannot_take():
    snaps = [
        _snap("2026-08-31 10:00:00", fiz_long=1000, fiz_short=1000, yur_long=1000, yur_short=1000),
        _snap("2026-08-31 10:05:00", fiz_long=20000, fiz_short=1000, yur_long=1000, yur_short=20000, fiz_acc=90, yur_acc=8),
    ]
    sig = live_signal(snaps, now=datetime(2026, 8, 31, 19, 30, 0))
    assert sig["can_take"] is False
    assert "сессии" in sig["reason"]


def test_delta_snaps_exist():
    snaps = [
        _snap("2026-08-31 10:00:00", 1, 1, 1, 1),
        _snap("2026-08-31 10:05:00", 2, 1, 1, 2),
    ]
    d = _delta_snaps(snaps)
    assert d[-1]["d_fiz_long"] == 1


def test_paper_go_used():
    acc = apply_fill(
        {"capital": 1_000_000, "realized": 0, "fees": 0, "positions": {}, "fills": []},
        secid="SiU6",
        ticker="Si",
        side="buy",
        qty=2,
        price=100,
        initial_margin=10000,
    )
    assert go_used(acc) == 20000
    marked = mark_account(acc, {"SiU6": {"last": 100, "initial_margin": 10000}})
    assert marked["go"] == 20000
    assert marked["capital"] == DEFAULT_CAPITAL or marked["capital"] == 1_000_000
    assert acc["capital"] == 1_000_000
