from app.yur_follow import follow_large_player, _opt_bias


def _snap(time, fiz_long, fiz_short, yur_long, yur_short, fiz_acc=80, yur_acc=5):
    return {
        "time": time,
        "tradedate": time[:10],
        "tradetime": time[11:],
        "fiz_long": fiz_long,
        "fiz_short": fiz_short,
        "yur_long": yur_long,
        "yur_short": yur_short,
        "fiz_long_accounts": fiz_acc,
        "fiz_short_accounts": 20,
        "yur_long_accounts": yur_acc,
        "yur_short_accounts": yur_acc,
    }


def test_follow_short_when_fut_and_opt_agree():
    snaps = [
        _snap("2026-12-18 18:00:00", 1_100_000, 100_000, 2_920_000, 3_880_000, yur_acc=150),
        _snap("2026-12-18 18:05:00", 1_099_000, 104_000, 2_900_000, 3_906_000, yur_acc=156),
    ]
    opt = {
        "calls": {"yur_net": -1205, "fiz_net": 1205, "date": "2026-12-17"},
        "puts": {"yur_net": 39014, "fiz_net": -39014, "date": "2026-12-17"},
    }
    out = follow_large_player(snaps, options=opt, last_price=84800, ticker="Si")
    assert out["direction"] == "short"
    assert out["can_enter"] is True
    assert out["agree"] is True
    assert out["confidence"] == "high"
    assert out["title"] == "с юрлицами · шорт Si"


def test_follow_title_uses_selected_ticker():
    snaps = [
        _snap("2026-12-18 18:00:00", 1_100_000, 100_000, 2_920_000, 3_880_000, yur_acc=150),
        _snap("2026-12-18 18:05:00", 1_099_000, 104_000, 2_900_000, 3_906_000, yur_acc=156),
    ]
    out = follow_large_player(snaps, options=None, last_price=46000, ticker="BT")
    assert "Si" not in out["title"]
    assert "BT" in out["title"]
    assert out["can_enter"] is False


def test_wait_when_options_neutral():
    snaps = [
        _snap("2026-12-18 18:00:00", 1_100_000, 100_000, 2_900_000, 3_900_000, yur_acc=150),
        _snap("2026-12-18 18:05:00", 1_100_000, 100_000, 2_900_000, 3_900_000, yur_acc=150),
    ]
    opt = {
        "calls": {"yur_net": 0, "fiz_net": 0},
        "puts": {"yur_net": 0, "fiz_net": 0},
    }
    out = follow_large_player(snaps, options=opt)
    assert out["direction"] == "short"
    assert out["can_enter"] is False
    assert out["confidence"] == "medium"


def test_opt_bias_short_book():
    b = _opt_bias(
        {"yur_net": -10000, "fiz_net": 10000},
        {"yur_net": 40000, "fiz_net": -40000},
    )
    assert b["side"] == "short"
    assert b["score"] <= -2
