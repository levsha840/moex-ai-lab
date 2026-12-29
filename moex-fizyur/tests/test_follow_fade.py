from datetime import date

from app.fiz_fade import lots_for_deposit
from app.follow_fade import SPECS, build_plan, entry_side, signal_marks, with_deltas
from app.follow_trader import trader_for
from app.paper import apply_fill, load_account, mark_account, reset_account, save_account


def _snaps(fiz_long, fiz_short, yur_long=1000, yur_short=1000, start_minute=0, step=5):
    rows = []
    for i, (fl, fs) in enumerate(zip(fiz_long, fiz_short)):
        minute = start_minute + i * step
        stamp = f"2026-12-21 {10 + minute // 60:02d}:{minute % 60:02d}:00"
        rows.append(
            {
                "time": stamp,
                "systime": stamp,
                "fiz_long": fl,
                "fiz_short": fs,
                "yur_long": yur_long[i] if isinstance(yur_long, list) else yur_long,
                "yur_short": yur_short[i] if isinstance(yur_short, list) else yur_short,
            }
        )
    return rows


def _follow_long(threshold: int, width: int = 12):
    step = max(1, threshold // width + 1)
    fiz_long = [100000] + [100000 - step * i for i in range(1, width + 1)]
    fiz_short = [20000] * (width + 1)
    return fiz_long, fiz_short


def test_follow_fiz_long_close_goes_long():
    fiz_long, fiz_short = _follow_long(261)
    assert entry_side(with_deltas(_snaps(fiz_long, fiz_short)), 261) == "long"


def test_follow_fiz_short_close_goes_short():
    fiz_long = [100000] * 13
    fiz_short = [20000] + [20000 - 30 * i for i in range(1, 13)]
    assert entry_side(with_deltas(_snaps(fiz_long, fiz_short)), 261) == "short"


def test_window_longer_than_75_minutes_does_not_enter():
    fiz_long, fiz_short = _follow_long(261)
    snaps = _snaps(fiz_long, fiz_short, step=7)
    assert entry_side(with_deltas(snaps), 261) is None
    plan = build_plan(SPECS["OJ"], snaps, today=date(2026, 12, 21), expiry="2027-03-01", equity=1_000_000, go=1958.47)
    assert plan["action"] == "wait"
    assert "75" in plan["reason"]


def test_fifteen_percent_sizes_orange_on_shared_million():
    fiz_long, fiz_short = _follow_long(261)
    plan = build_plan(
        SPECS["OJ"],
        _snaps(fiz_long, fiz_short),
        today=date(2026, 12, 21),
        expiry="2027-03-01",
        equity=1_000_000,
        go=1958.47,
    )
    assert plan["action"] == "long"
    assert plan["deposit_frac"] == 0.15
    assert plan["planned_lots"] == lots_for_deposit(1_000_000, 1958.47)
    assert plan["planned_lots"] == 76
    assert plan["can_take"] is True


def test_fifteen_percent_of_small_equity_cannot_open_gold():
    fiz_long, fiz_short = _follow_long(1850)
    plan = build_plan(
        SPECS["GD"],
        _snaps(fiz_long, fiz_short),
        today=date(2026, 12, 21),
        expiry="2027-06-18",
        equity=100_000,
        go=24044.36,
    )
    assert plan["action"] == "wait"
    assert plan["direction"] == "long"
    assert plan["planned_lots"] == 0
    assert "15%" in plan["reason"]


def test_orange_exits_on_yur_snap_close():
    fiz_long, fiz_short = _follow_long(261)
    yur_short = [10000] * 12 + [10000 - 41]
    plan = build_plan(
        SPECS["OJ"],
        _snaps(fiz_long, fiz_short, yur_short=yur_short),
        today=date(2026, 12, 21),
        expiry="2027-03-01",
        equity=1_000_000,
        go=1958.47,
        open_side="long",
    )
    assert plan["action"] == "exit"


def test_ttf_snap_close_does_not_exit_without_window():
    fiz_long, fiz_short = _follow_long(1959)
    # Last snap closes 4 000 shorts, but earlier snaps in the window reopened them.
    yur_short = [20000 + 200 * i for i in range(12)] + [20000 + 200 * 11 - 4000]
    plan = build_plan(
        SPECS["FF"],
        _snaps(fiz_long, fiz_short, yur_short=yur_short),
        today=date(2026, 12, 21),
        expiry="2027-02-26",
        equity=1_000_000,
        go=2484.81,
        open_side="long",
    )
    assert plan["action"] == "hold"
    assert plan["d_yur_short"] == -4000


def test_ttf_does_not_enter_while_exit_already_holds():
    fiz_long, fiz_short = _follow_long(1959)
    step = 3430 // 12 + 1
    yur_short = [20000] + [20000 - step * i for i in range(1, 13)]
    plan = build_plan(
        SPECS["FF"],
        _snaps(fiz_long, fiz_short, yur_short=yur_short),
        today=date(2026, 12, 21),
        expiry="2027-02-26",
        equity=1_000_000,
        go=2484.81,
    )
    assert plan["direction"] == "long"
    assert plan["action"] == "wait"
    assert plan["can_take"] is False
    assert "выход" in plan["reason"]


def test_ttf_enters_when_exit_window_is_clear():
    fiz_long, fiz_short = _follow_long(1959)
    plan = build_plan(
        SPECS["FF"],
        _snaps(fiz_long, fiz_short),
        today=date(2026, 12, 21),
        expiry="2027-02-26",
        equity=1_000_000,
        go=2484.81,
    )
    assert plan["action"] == "long"
    assert plan["can_take"] is True


def test_ttf_exits_when_yur_window_closes_short():
    fiz_long, fiz_short = _follow_long(1959)
    step = 3430 // 12 + 1
    yur_short = [20000] + [20000 - step * i for i in range(1, 13)]
    plan = build_plan(
        SPECS["FF"],
        _snaps(fiz_long, fiz_short, yur_short=yur_short),
        today=date(2026, 12, 21),
        expiry="2027-02-26",
        equity=1_000_000,
        go=2484.81,
        open_side="long",
    )
    assert plan["action"] == "exit"


def test_gold_fifteen_percent_on_million():
    fiz_long, fiz_short = _follow_long(1850)
    plan = build_plan(
        SPECS["GD"],
        _snaps(fiz_long, fiz_short),
        today=date(2026, 12, 21),
        expiry="2027-06-18",
        equity=1_000_000,
        go=24044.36,
    )
    assert plan["planned_lots"] == 6
    assert plan["action"] == "long"


def test_ruble_step_is_stepprice_over_minstep():
    trader = trader_for("OJ")
    assert round(trader.ruble_step(8.20458, 0.001), 2) == 8204.58


def test_orange_paper_pnl_uses_ruble_step(tmp_path):
    store = tmp_path / "paper_oj.json"
    reset_account(1_000_000, store=store)
    acc = load_account(store=store)
    step = trader_for("OJ").ruble_step(8.20458, 0.001)
    acc = apply_fill(
        acc,
        secid="OJF7",
        ticker="OJ",
        side="buy",
        qty=1,
        price=1.270,
        stepprice=step,
        fee=1.38,
        initial_margin=1958.47,
    )
    acc = apply_fill(
        acc,
        secid="OJF7",
        ticker="OJ",
        side="sell",
        qty=1,
        price=1.271,
        stepprice=step,
        fee=1.38,
        initial_margin=1958.47,
    )
    save_account(acc, store=store)
    marked = mark_account(load_account(store=store), {})
    assert marked["realized"] == 8.2
    assert marked["positions"] == []


def test_tradable_contract_skips_near_expiry_and_spreads():
    class Client:
        def list_contracts(self, asset):
            assert asset == "FF"
            return [
                {"SECID": "FFZ6", "LASTTRADEDATE": "2026-12-30"},
                {"SECID": "FFZ6FFF7", "LASTTRADEDATE": "2026-12-30"},
                {"SECID": "FFF7", "LASTTRADEDATE": "2027-01-29"},
                {"SECID": "FFG7", "LASTTRADEDATE": "2027-02-26"},
            ]

    assert trader_for("FF").tradable_contract(Client(), "2026-12-25") == "FFF7"


def test_signal_marks_follow_a_long_close():
    fiz_long, fiz_short = _follow_long(261)
    marks = [row for row in signal_marks(SPECS["OJ"], _snaps(fiz_long, fiz_short)) if row["kind"] == "entry"]
    assert marks and marks[0]["side"] == "long"
