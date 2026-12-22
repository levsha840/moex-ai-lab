from datetime import date

from app.paper import apply_fill, load_account, mark_account, own_positions, reset_account, save_account
from app.sv_fade import build_plan, entry_side, signal_marks, with_deltas
from app.sv_trader import ruble_step, tradable_contract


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
    fiz_long = [100000] + [100000 - 700 * i for i in range(1, 13)]
    fiz_short = [20000] * 13
    assert entry_side(with_deltas(_snaps(fiz_long, fiz_short))) == "short"


def test_window_longer_than_75_minutes_does_not_enter():
    fiz_long = [100000] + [100000 - 700 * i for i in range(1, 13)]
    fiz_short = [20000] * 13
    # 12 intervals of 7 minutes span 84 minutes from the first window snap.
    snaps = _snaps(fiz_long, fiz_short, step=7)
    assert entry_side(with_deltas(snaps)) is None
    plan = build_plan(snaps, today=date(2026, 12, 21), expiry="2027-03-19", equity=100_000, go=6400)
    assert plan["action"] == "wait"
    assert "75" in plan["reason"]


def test_silver_lots_fit_fifteen_percent():
    fiz_long = [100000] + [100000 - 700 * i for i in range(1, 13)]
    fiz_short = [20000] * 13
    plan = build_plan(
        _snaps(fiz_long, fiz_short),
        today=date(2026, 12, 21),
        expiry="2027-03-19",
        equity=100_000,
        go=6400.07,
    )
    assert plan["action"] == "short"
    assert plan["planned_lots"] == 2
    assert plan["can_take"] is True


def test_ruble_step_is_stepprice_over_minstep():
    assert round(ruble_step(8.34458, 0.01), 5) == 834.458


def test_silver_paper_pnl_uses_ruble_step(tmp_path):
    store = tmp_path / "paper_sv.json"
    reset_account(100_000, store=store)
    acc = load_account(store=store)
    step = ruble_step(8.34458, 0.01)
    acc = apply_fill(
        acc,
        secid="SVH7",
        ticker="SV",
        side="sell",
        qty=1,
        price=43.25,
        stepprice=step,
        fee=4.8,
        initial_margin=6400.07,
    )
    acc = apply_fill(
        acc,
        secid="SVH7",
        ticker="SV",
        side="buy",
        qty=1,
        price=42.25,
        stepprice=step,
        fee=4.8,
        initial_margin=6400.07,
    )
    save_account(acc, store=store)
    marked = mark_account(load_account(store=store), {})
    assert marked["realized"] == 834.46
    assert marked["positions"] == []


def test_shared_book_keeps_silver_apart(tmp_path, monkeypatch):
    monkeypatch.setattr("app.paper.STORE", tmp_path / "paper.json")
    reset_account(100_000)
    acc = load_account()
    acc = apply_fill(acc, secid="SiH7", ticker="Si", side="sell", qty=3, price=84419, initial_margin=13286)
    acc = apply_fill(
        acc,
        secid="SVH7",
        ticker="SV",
        side="sell",
        qty=1,
        price=43.25,
        stepprice=834.458,
        initial_margin=6400.07,
    )
    save_account(acc)
    marked = mark_account(
        load_account(),
        {
            "SiH7": {"last": 84419, "stepprice": 1},
            "SVH7": {"last": 43.25, "stepprice": 834.458},
        },
    )
    assert [row["secid"] for row in own_positions(marked, "Si")] == ["SiH7"]
    assert [row["secid"] for row in own_positions(marked, "SV")] == ["SVH7"]


def test_tradable_contract_skips_five_days_or_less():
    class Client:
        def list_contracts(self, asset):
            assert asset == "SV"
            return [
                {"SECID": "SVZ6", "LASTTRADEDATE": "2026-12-18"},
                {"SECID": "SVH7", "LASTTRADEDATE": "2027-03-19"},
            ]

    assert tradable_contract(Client(), "2026-12-11") == "SVH7"
    assert tradable_contract(Client(), "2026-12-22") == "SVH7"


def test_signal_marks_skip_a_stretched_window():
    fiz_long = [100000] + [100000 - 700 * i for i in range(1, 13)]
    fiz_short = [20000] * 13
    marks = signal_marks(_snaps(fiz_long, fiz_short, step=7))
    assert [row for row in marks if row["kind"] == "entry"] == []
