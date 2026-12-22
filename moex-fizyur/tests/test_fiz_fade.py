from datetime import date

from app.fiz_fade import (
    build_plan,
    entry_side,
    exit_reason,
    live_payload,
    lots_for_deposit,
    signal_marks,
    trading_days_left,
    with_deltas,
)


def _snaps(fiz_long, fiz_short, yur_long=1000, yur_short=1000):
    rows = []
    for i, (fl, fs) in enumerate(zip(fiz_long, fiz_short)):
        rows.append(
            {
                "time": f"2026-12-21 10:{i:02d}:00",
                "systime": f"2026-12-21 10:{i:02d}:00",
                "fiz_long": fl,
                "fiz_short": fs,
                "yur_long": yur_long[i] if isinstance(yur_long, list) else yur_long,
                "yur_short": yur_short[i] if isinstance(yur_short, list) else yur_short,
            }
        )
    return rows


def test_fade_fiz_long_close_goes_short():
    # 12 intervals of long close totaling 8000, plus the snap before the window.
    fiz_long = [100000] + [100000 - 700 * i for i in range(1, 13)]
    fiz_short = [20000] * 13
    assert fiz_long[-1] == 100000 - 8400
    assert entry_side(with_deltas(_snaps(fiz_long, fiz_short))) == "short"


def test_fade_fiz_short_close_goes_long():
    fiz_long = [100000] * 13
    fiz_short = [20000] + [20000 - 700 * i for i in range(1, 13)]
    assert entry_side(with_deltas(_snaps(fiz_long, fiz_short))) == "long"


def test_long_close_wins_when_both_sides_close():
    fiz_long = [100000] + [100000 - 700 * i for i in range(1, 13)]
    fiz_short = [30000] + [30000 - 700 * i for i in range(1, 13)]
    assert entry_side(with_deltas(_snaps(fiz_long, fiz_short))) == "short"


def test_short_exits_on_yur_long_close_and_long_does_not():
    last = {"d_yur_long": -8000, "d_yur_short": -9000}
    assert exit_reason("short", last) == "юрики закрыли лонг от 8 000"
    assert exit_reason("long", last) is None


def test_long_exits_on_yur_short_close():
    last = {"d_yur_long": -100, "d_yur_short": -8000}
    assert exit_reason("long", last) == "юрики закрыли шорт от 8 000"


def test_expiry_skip_when_five_or_fewer_trading_days_remain():
    # Friday 2026-12-11 through Friday 2026-12-18 is 5 weekdays after the 11th.
    assert trading_days_left(date(2026, 12, 11), date(2026, 12, 18)) == 5
    fiz_long = [100000] + [100000 - 700 * i for i in range(1, 13)]
    fiz_short = [20000] * 13
    plan = build_plan(
        _snaps(fiz_long, fiz_short),
        today=date(2026, 12, 11),
        expiry="2026-12-18",
        equity=100_000,
        go=13_000,
    )
    assert plan["action"] == "wait"
    assert plan["near_expiry"] is True
    assert plan["can_take"] is False


def test_lots_use_fifteen_percent_of_the_deposit():
    assert lots_for_deposit(100_000, 13_286.49) == 1
    assert lots_for_deposit(100_000, 977.96) == 15
    assert lots_for_deposit(100_000, 977.96, free=5_000) == 5


def test_live_payload_marks_entry():
    fiz_long = [100000] + [100000 - 700 * i for i in range(1, 13)]
    fiz_short = [20000] * 13
    plan = build_plan(_snaps(fiz_long, fiz_short), today=date(2026, 12, 21), expiry="2027-03-18", equity=100_000, go=900)
    sig = live_payload(plan)
    assert plan["action"] == "short"
    assert sig["can_take"] is True
    assert sig["direction"] == "short"
    assert sig["planned_lots"] == 16
    assert plan["deposit_frac"] == 0.15


def test_signal_marks_only_fade_entry_edge_and_yur_exit():
    fiz_long = [100000] + [100000 - 700 * i for i in range(1, 14)]
    fiz_short = [20000] * 14
    yur_long = [50000] * 13 + [50000 - 8500]
    yur_short = [20000] * 14
    marks = signal_marks(_snaps(fiz_long, fiz_short, yur_long, yur_short))
    entries = [m for m in marks if m["kind"] == "entry"]
    exits = [m for m in marks if m["kind"] == "exit"]
    assert len(entries) == 1
    assert entries[0]["side"] == "short"
    assert len(exits) == 1
    assert exits[0]["side"] == "long"
