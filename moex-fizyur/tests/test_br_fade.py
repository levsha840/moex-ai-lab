from datetime import date

from app.br_fade import build_plan, entry_side, signal_marks, with_deltas
from app.br_trader import ruble_step, tradable_contract
from app.paper import apply_fill, load_account, mark_account, own_positions, reset_account, save_account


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


def test_follow_fiz_long_close_goes_long():
    fiz_long = [100000] + [100000 - 500 * i for i in range(1, 7)]
    fiz_short = [20000] * 7
    assert entry_side(with_deltas(_snaps(fiz_long, fiz_short))) == "long"


def test_follow_fiz_short_close_goes_short():
    fiz_long = [100000] * 7
    fiz_short = [20000] + [20000 - 500 * i for i in range(1, 7)]
    assert entry_side(with_deltas(_snaps(fiz_long, fiz_short))) == "short"


def test_long_close_is_checked_before_short_close():
    fiz_long = [100000] + [100000 - 500 * i for i in range(1, 7)]
    fiz_short = [20000] + [20000 - 500 * i for i in range(1, 7)]
    assert entry_side(with_deltas(_snaps(fiz_long, fiz_short))) == "long"


def test_window_longer_than_40_minutes_does_not_enter():
    fiz_long = [100000] + [100000 - 500 * i for i in range(1, 7)]
    fiz_short = [20000] * 7
    # 5 intervals of 9 minutes span 45 minutes from the first window snap.
    snaps = _snaps(fiz_long, fiz_short, step=9)
    assert entry_side(with_deltas(snaps)) is None
    plan = build_plan(snaps, today=date(2026, 12, 21), expiry="2027-01-04", equity=200_000, go=15919.54)
    assert plan["action"] == "wait"
    assert "40" in plan["reason"]


def test_fifteen_percent_of_100k_cannot_open_brent():
    fiz_long = [100000] + [100000 - 500 * i for i in range(1, 7)]
    fiz_short = [20000] * 7
    plan = build_plan(
        _snaps(fiz_long, fiz_short),
        today=date(2026, 12, 21),
        expiry="2027-01-04",
        equity=100_000,
        go=15919.54,
    )
    assert plan["action"] == "wait"
    assert plan["direction"] == "long"
    assert plan["planned_lots"] == 0
    assert plan["can_take"] is False
    assert "15%" in plan["reason"]


def test_ruble_step_is_stepprice_over_minstep():
    assert round(ruble_step(8.32114, 0.01), 5) == 832.114


def test_brent_paper_pnl_uses_ruble_step(tmp_path):
    store = tmp_path / "paper_br.json"
    reset_account(100_000, store=store)
    acc = load_account(store=store)
    step = ruble_step(8.32114, 0.01)
    acc = apply_fill(
        acc,
        secid="BRF7",
        ticker="BR",
        side="buy",
        qty=1,
        price=90.00,
        stepprice=step,
        fee=9.92,
        initial_margin=15919.54,
    )
    acc = apply_fill(
        acc,
        secid="BRF7",
        ticker="BR",
        side="sell",
        qty=1,
        price=91.00,
        stepprice=step,
        fee=9.92,
        initial_margin=15919.54,
    )
    save_account(acc, store=store)
    marked = mark_account(load_account(store=store), {})
    assert marked["realized"] == 832.11
    assert marked["positions"] == []


def test_shared_book_keeps_brent_apart(tmp_path, monkeypatch):
    monkeypatch.setattr("app.paper.STORE", tmp_path / "paper.json")
    reset_account(100_000)
    acc = load_account()
    acc = apply_fill(acc, secid="SiH7", ticker="Si", side="sell", qty=3, price=84419, initial_margin=13286)
    acc = apply_fill(
        acc,
        secid="BRF7",
        ticker="BR",
        side="buy",
        qty=1,
        price=90.38,
        stepprice=832.114,
        initial_margin=15919.54,
    )
    save_account(acc)
    marked = mark_account(
        load_account(),
        {
            "SiH7": {"last": 84419, "stepprice": 1},
            "BRF7": {"last": 90.38, "stepprice": 832.114},
        },
    )
    assert [row["secid"] for row in own_positions(marked, "Si")] == ["SiH7"]
    assert [row["secid"] for row in own_positions(marked, "BR")] == ["BRF7"]


def test_tradable_contract_skips_spreads_and_five_days():
    class Client:
        def list_contracts(self, asset):
            assert asset == "BR"
            return [
                {"SECID": "BRZ6", "LASTTRADEDATE": "2026-12-01"},
                {"SECID": "BRF7BRG7", "LASTTRADEDATE": "2027-01-04"},
                {"SECID": "BRF7", "LASTTRADEDATE": "2027-01-04"},
                {"SECID": "BRG7", "LASTTRADEDATE": "2027-02-01"},
            ]

    assert tradable_contract(Client(), "2026-12-22") == "BRF7"
    assert tradable_contract(Client(), "2026-12-28") == "BRG7"


def test_signal_marks_follow_a_long_close():
    fiz_long = [100000] + [100000 - 500 * i for i in range(1, 7)]
    fiz_short = [20000] * 7
    marks = [row for row in signal_marks(_snaps(fiz_long, fiz_short)) if row["kind"] == "entry"]
    assert marks and marks[0]["side"] == "long"


def test_yur_close_exits_the_followed_position():
    fiz_long = [100000] + [100000 - 500 * i for i in range(1, 7)]
    fiz_short = [20000] * 7
    yur_short = [10000] * 6 + [1000]
    plan = build_plan(
        _snaps(fiz_long, fiz_short, yur_short=yur_short),
        today=date(2026, 12, 21),
        expiry="2027-01-04",
        equity=200_000,
        go=15919.54,
        open_side="long",
    )
    assert plan["action"] == "exit"
