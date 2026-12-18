from app.indicator import _tf_scale, build_terminal_layers


def _snap(time: str, fiz_long: int, fiz_short: int, yur_long: int = 0, yur_short: int = 0, fiz_acc: int = 10, yur_acc: int = 2) -> dict:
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


def _bar(time: str, price: float = 87000.0) -> dict:
    return {"time": time, "open": price, "high": price + 10, "low": price - 10, "close": price, "volume": 1}


def test_short_cluster_is_labeled_short():
    snaps = [
        _snap("2026-08-31 10:00:00", fiz_long=1000, fiz_short=1000, fiz_acc=5),
        _snap("2026-08-31 10:05:00", fiz_long=1000, fiz_short=5000, fiz_acc=8),
    ]
    bars = [_bar("2026-08-31 10:00:00"), _bar("2026-08-31 10:05:00")]
    layers = build_terminal_layers(snaps, bars, bar_minutes=5)
    kinds = [c["kind"] for c in layers["clusters"]]
    labels = [c["label"] for c in layers["clusters"]]
    assert "cluster_f_short" in kinds
    assert any("шорт" in lab.lower() for lab in labels)
    assert layers["clusters"][0].get("action") == "open"
    assert "cluster_f" not in kinds


def test_hourly_aggregates_two_five_min_shorts():
    snaps = [
        _snap("2026-08-31 10:00:00", fiz_long=100, fiz_short=1000, fiz_acc=4),
        _snap("2026-08-31 10:05:00", fiz_long=100, fiz_short=5000, fiz_acc=6),
        _snap("2026-08-31 10:10:00", fiz_long=100, fiz_short=9000, fiz_acc=8),
    ]
    hour = [_bar("2026-08-31 10:00:00")]
    five = [
        _bar("2026-08-31 10:00:00"),
        _bar("2026-08-31 10:05:00"),
        _bar("2026-08-31 10:10:00"),
    ]
    h = build_terminal_layers(snaps, hour, bar_minutes=60)
    f = build_terminal_layers(snaps, five, bar_minutes=5)
    assert h["cluster_threshold"] > f["cluster_threshold"]
    h_short = [c for c in h["clusters"] if c["kind"] == "cluster_f_short"]
    assert len(h_short) == 1
    assert h_short[0]["contracts"] >= 5000
    assert h_short[0]["time"] == "2026-08-31 10:00:00"


def test_scale_grows_with_timeframe():
    assert _tf_scale(5) == 1.0
    assert _tf_scale(60) > _tf_scale(15) > _tf_scale(5)
    assert _tf_scale(1440) > _tf_scale(60)
