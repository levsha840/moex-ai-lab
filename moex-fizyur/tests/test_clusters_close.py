from app.indicator import build_terminal_layers


def _snap(time, fiz_long, fiz_short, yur_long=0, yur_short=0, fiz_acc=8, yur_acc=3):
    return {
        "time": time,
        "fiz_long": fiz_long,
        "fiz_short": fiz_short,
        "yur_long": yur_long,
        "yur_short": yur_short,
        "fiz_long_accounts": fiz_acc,
        "fiz_short_accounts": fiz_acc,
        "yur_long_accounts": yur_acc,
        "yur_short_accounts": yur_acc,
    }


def _bar(time, price=87000.0):
    return {"time": time, "open": price, "high": price + 10, "low": price - 10, "close": price, "volume": 1}


def test_default_threshold_is_1k_on_5m():
    snaps = [
        _snap("2026-08-31 10:00:00", 1000, 1000),
        _snap("2026-08-31 10:05:00", 2500, 1000, fiz_acc=5),
    ]
    layers = build_terminal_layers(snaps, [_bar("2026-08-31 10:00:00"), _bar("2026-08-31 10:05:00")], 5)
    assert layers["cluster_threshold"] == 1000
    opens = [c for c in layers["clusters"] if c.get("action") == "open" and c["kind"] == "cluster_f_long"]
    assert len(opens) == 1
    assert opens[0]["contracts"] == 1500


def test_close_cluster_when_side_drops():
    snaps = [
        _snap("2026-08-31 10:00:00", fiz_long=5000, fiz_short=1000, yur_long=1000, yur_short=8000, yur_acc=4),
        _snap("2026-08-31 10:05:00", fiz_long=5000, fiz_short=1000, yur_long=1000, yur_short=5000, yur_acc=3),
    ]
    layers = build_terminal_layers(snaps, [_bar("2026-08-31 10:00:00"), _bar("2026-08-31 10:05:00")], 5)
    closes = [c for c in layers["clusters"] if c.get("action") == "close"]
    assert any(c["kind"] == "cluster_u_short_close" for c in closes)
    hit = next(c for c in closes if c["kind"] == "cluster_u_short_close")
    assert hit["who"] == "yur"
    assert hit["side"] == "short"
    assert hit["contracts"] == 3000
