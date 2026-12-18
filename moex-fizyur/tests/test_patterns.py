from app.patterns import PLAYBOOK, backtest_pattern, backtest_playbook, live_pattern_hits


def _bar(t, o, h, l, c, v=1000):
    return {"time": t, "open": o, "high": h, "low": l, "close": c, "volume": v}


def _cluster(t, side, contracts, price, who="yur", action="open"):
    return {
        "time": t,
        "who": who,
        "side": side,
        "action": action,
        "contracts": contracts,
        "accounts": 8,
        "price": price,
    }


def test_follow_yur_open_takes_confirm_and_no_chase():
    # Day open 85000; long open at 85100 with green candle — ok
    bars = [
        _bar(100, 85000, 85100, 84950, 85050),
        _bar(200, 85050, 85200, 85040, 85180),  # green confirm
        _bar(300, 85180, 85300, 85150, 85250),
        _bar(400, 85250, 85350, 85100, 85120),  # later opposite short exit context
        _bar(500, 85120, 85150, 84800, 84850),
        _bar(600, 84850, 84900, 84700, 84750),
        _bar(700, 84750, 84800, 84600, 84650),
        _bar(800, 84650, 84700, 84500, 84550),
        _bar(900, 84550, 84600, 84400, 84450),
        _bar(1000, 84450, 84500, 84300, 84350),
    ]
    clusters = [
        _cluster(200, "long", 12000, 85180),
        _cluster(500, "short", 9000, 84850),  # opposite exit
    ]
    spec = next(p for p in PLAYBOOK if p.id == "yur_follow_open")
    out = backtest_pattern(spec, clusters, bars)
    assert out["trades"] >= 1
    assert out["sample"][0]["side"] == "long"
    assert out["sample"][0]["pnl"] < 0 or out["sample"][0]["reason"] in ("opp_yur_open", "time")


def test_no_chase_skips_extended_day_move():
    bars = [
        _bar(100, 84000, 84100, 83900, 84050),
        _bar(200, 84450, 84600, 84400, 84550),  # already +550 from day open
        _bar(300, 84550, 84650, 84500, 84600),
        _bar(400, 84600, 84700, 84550, 84650),
        _bar(500, 84650, 84750, 84600, 84700),
        _bar(600, 84700, 84800, 84650, 84750),
        _bar(700, 84750, 84850, 84700, 84800),
        _bar(800, 84800, 84900, 84750, 84850),
        _bar(900, 84850, 84950, 84800, 84900),
    ]
    # Same calendar day via synthetic timestamps far apart but we use same day by using consecutive hours from a real epoch
    # Rebuild with real MSK day stamps
    import datetime as dt

    base = int(dt.datetime(2026, 12, 18, 10, 0, tzinfo=dt.timezone(dt.timedelta(hours=3))).timestamp())
    bars = []
    px = 84000
    for i in range(10):
        o = px
        c = px + 80
        bars.append(_bar(base + i * 3600, o, c + 20, o - 20, c))
        px = c
    # chase long after +560 pts from day open
    entry_t = base + 7 * 3600
    clusters = [_cluster(entry_t, "long", 15000, bars[7]["close"])]
    spec = next(p for p in PLAYBOOK if p.id == "yur_follow_open")
    out = backtest_pattern(spec, clusters, bars)
    assert out["trades"] == 0


def test_playbook_returns_anti_patterns():
    out = backtest_playbook([], [])
    assert out["anti_patterns"]
    assert out["patterns"]
    assert live_pattern_hits([], []) == []
