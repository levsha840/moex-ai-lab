from app.fiz_fade import lots_for_deposit
from app.paper import DEFAULT_CAPITAL, load_account, mark_account, persist_peak, reset_account, save_account


def test_default_capital_is_one_million():
    assert DEFAULT_CAPITAL == 1_000_000


def test_fifteen_percent_of_one_million_covers_each_front_contract():
    equity = DEFAULT_CAPITAL
    assert lots_for_deposit(equity, 13_260.80) >= 1  # Si
    assert lots_for_deposit(equity, 969.71) >= 1  # BT
    assert lots_for_deposit(equity, 6_472.33) >= 1  # SV
    assert lots_for_deposit(equity, 15_919.54) >= 1  # BR
    assert lots_for_deposit(equity, 21_814.82) >= 1  # RI
    assert lots_for_deposit(equity, 5_108.36) >= 1  # SR


def test_raising_capital_keeps_the_open_short(tmp_path):
    store = tmp_path / "paper.json"
    reset_account(100_000, store=store)
    acc = load_account(store=store)
    acc["capital"] = 1_000_000
    acc["peak_equity"] = 1_000_000
    acc["positions"] = {
        "SiH7": {
            "secid": "SiH7",
            "ticker": "Si",
            "qty": -3,
            "avg": 84419.0,
            "stepprice": 1.0,
            "initial_margin": 13286.49,
        }
    }
    acc["fills"] = [{"secid": "SiH7", "side": "sell", "qty": 3, "price": 84419.0}]
    save_account(acc, store=store)
    marked = mark_account(load_account(store=store), {"SiH7": {"last": 84138.0, "stepprice": 1}})
    assert marked["capital"] == 1_000_000
    assert marked["positions"][0]["qty"] == -3
    assert marked["equity"] > 1_000_000
    assert lots_for_deposit(marked["equity"], 15_919.54, free=marked["free"]) >= 1


def test_drawdown_uses_saved_peak_after_a_pullback(tmp_path):
    store = tmp_path / "paper.json"
    reset_account(1_000_000, store=store)
    acc = load_account(store=store)
    acc["positions"] = {
        "SiH7": {
            "secid": "SiH7",
            "ticker": "Si",
            "qty": -2,
            "avg": 84000.0,
            "stepprice": 1.0,
            "initial_margin": 13000.0,
        }
    }
    save_account(acc, store=store)
    high = mark_account(load_account(store=store), {"SiH7": {"last": 83000.0, "stepprice": 1}})
    persist_peak(high["peak_equity"], store=store)
    low = mark_account(load_account(store=store), {"SiH7": {"last": 84500.0, "stepprice": 1}})
    assert high["equity"] > 1_000_000
    assert low["peak_equity"] == high["equity"]
    assert low["equity"] < high["equity"]
    assert low["drawdown"] > 0
