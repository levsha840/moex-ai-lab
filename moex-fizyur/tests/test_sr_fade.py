from datetime import date

from app.paper import apply_fill, load_account, mark_account, own_positions, reset_account, save_account
from app.sr_fade import build_plan, entry_side, signal_marks, with_deltas
from app.sr_trader import ruble_step, tradable_contract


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


def test_fade_fiz_long_close_goes_short():
    fiz_long = [100000] + [100000 - 500 * i for i in range(1, 7)]
    fiz_short = [20000] * 7
    assert entry_side(with_deltas(_snaps(fiz_long, fiz_short))) == "short"


def test_fade_fiz_short_close_goes_long():
    fiz_long = [100000] * 7
    fiz_short = [20000] + [20000 - 500 * i for i in range(1, 7)]
    assert entry_side(with_deltas(_snaps(fiz_long, fiz_short))) == "long"


def test_long_close_is_checked_before_short_close():
    fiz_long = [100000] + [100000 - 500 * i for i in range(1, 7)]
    fiz_short = [20000] + [20000 - 500 * i for i in range(1, 7)]
    assert entry_side(with_deltas(_snaps(fiz_long, fiz_short))) == "short"


def test_window_longer_than_40_minutes_does_not_enter():
    fiz_long = [100000] + [100000 - 500 * i for i in range(1, 7)]
    fiz_short = [20000] * 7
    snaps = _snaps(fiz_long, fiz_short, step=9)
    assert entry_side(with_deltas(snaps)) is None
    plan = build_plan(snaps, today=date(2026, 12, 21), expiry="2027-03-18", equity=1_000_000, go=5108.36)
    assert plan["action"] == "wait"
    assert "40" in plan["reason"]


def test_fifteen_percent_of_one_million_opens_sber():
    fiz_long = [100000] + [100000 - 500 * i for i in range(1, 7)]
    fiz_short = [20000] * 7
    plan = build_plan(
        _snaps(fiz_long, fiz_short),
        today=date(2026, 12, 21),
        expiry="2027-03-18",
        equity=1_000_000,
        go=5108.36,
    )
    assert plan["action"] == "short"
    assert plan["planned_lots"] == 29
    assert plan["can_take"] is True


def test_ruble_step_is_stepprice_over_minstep():
    assert ruble_step(1.0, 1.0) == 1.0


def test_sber_paper_pnl_uses_ruble_step(tmp_path):
    store = tmp_path / "paper_sr.json"
    reset_account(1_000_000, store=store)
    acc = load_account(store=store)
    step = ruble_step(1.0, 1.0)
    acc = apply_fill(
        acc,
        secid="SRH7",
        ticker="SR",
        side="buy",
        qty=1,
        price=27000.0,
        stepprice=step,
        fee=5.48,
        initial_margin=5108.36,
    )
    acc = apply_fill(
        acc,
        secid="SRH7",
        ticker="SR",
        side="sell",
        qty=1,
        price=27100.0,
        stepprice=step,
        fee=5.48,
        initial_margin=5108.36,
    )
    save_account(acc, store=store)
    marked = mark_account(load_account(store=store), {})
    assert marked["realized"] == 100.0
    assert marked["positions"] == []


def test_shared_book_keeps_sber_apart(tmp_path, monkeypatch):
    monkeypatch.setattr("app.paper.STORE", tmp_path / "paper.json")
    reset_account(1_000_000)
    acc = load_account()
    acc = apply_fill(acc, secid="SiH7", ticker="Si", side="sell", qty=3, price=84419, initial_margin=13286)
    acc = apply_fill(
        acc,
        secid="SRH7",
        ticker="SR",
        side="buy",
        qty=1,
        price=27000.0,
        stepprice=1.0,
        initial_margin=5108.36,
    )
    save_account(acc)
    marked = mark_account(
        load_account(),
        {
            "SiH7": {"last": 84419, "stepprice": 1},
            "SRH7": {"last": 27000.0, "stepprice": 1.0},
        },
    )
    assert [row["secid"] for row in own_positions(marked, "Si")] == ["SiH7"]
    assert [row["secid"] for row in own_positions(marked, "SR")] == ["SRH7"]


def test_tradable_contract_skips_spreads_and_five_days():
    class Client:
        def list_contracts(self, asset):
            assert asset == "SR"
            return [
                {"SECID": "SRZ6", "LASTTRADEDATE": "2026-12-17"},
                {"SECID": "SRH7SRM7", "LASTTRADEDATE": "2027-03-18"},
                {"SECID": "SRH7", "LASTTRADEDATE": "2027-03-18"},
                {"SECID": "SRM7", "LASTTRADEDATE": "2027-06-17"},
            ]

    assert tradable_contract(Client(), "2026-12-22") == "SRH7"
    assert tradable_contract(Client(), "2027-03-11") == "SRM7"


def test_signal_marks_fade_a_long_close():
    fiz_long = [100000] + [100000 - 500 * i for i in range(1, 7)]
    fiz_short = [20000] * 7
    marks = [row for row in signal_marks(_snaps(fiz_long, fiz_short)) if row["kind"] == "entry"]
    assert marks and marks[0]["side"] == "short"


def test_yur_close_does_not_exit_the_faded_position():
    fiz_long = [100000] + [100000 - 500 * i for i in range(1, 7)]
    fiz_short = [20000] * 7
    yur_long = [10000] + [10000 - 600 * i for i in range(1, 7)]
    plan = build_plan(
        _snaps(fiz_long, fiz_short, yur_long=yur_long),
        today=date(2026, 12, 21),
        expiry="2027-03-18",
        equity=1_000_000,
        go=5108.36,
        open_side="short",
    )
    assert plan["action"] == "hold"


def test_opposite_fiz_close_exits_the_faded_position():
    fiz_long = [100000] * 7
    fiz_short = [20000] + [20000 - 500 * i for i in range(1, 7)]
    plan = build_plan(
        _snaps(fiz_long, fiz_short),
        today=date(2026, 12, 21),
        expiry="2027-03-18",
        equity=1_000_000,
        go=5108.36,
        open_side="short",
    )
    assert plan["action"] == "exit"
    assert plan["fiz_short_close"] == 3000
