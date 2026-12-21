from app.combo_trader import _fill_price, _snapshot_fresh
from app.paper import apply_fill, mark_account, reset_account


def test_fill_price_uses_offer_for_buy_and_bid_for_sell():
    assert _fill_price("buy", 10, 12, 11) == 12
    assert _fill_price("sell", 10, 12, 11) == 10


def test_snapshot_fresh_rejects_bad_stamp():
    assert _snapshot_fresh("") is False
    assert _snapshot_fresh("not-a-time") is False


def test_option_fill_marks_without_futures_go(tmp_path, monkeypatch):
    monkeypatch.setattr("app.paper.STORE", tmp_path / "paper.json")
    acc = reset_account(100_000)
    acc = apply_fill(
        acc,
        secid="Si85000BA7",
        ticker="Si",
        side="buy",
        qty=4,
        price=400,
        kind="option",
        initial_margin=0,
    )
    marked = mark_account(acc, {"Si85000BA7": {"last": 450, "stepprice": 1}})
    assert marked["capital"] == 100_000
    assert marked["go"] == 0
    assert marked["unrealized"] == 200
    assert marked["positions"][0]["kind"] == "option"
