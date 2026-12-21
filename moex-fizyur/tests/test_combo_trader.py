from app.combo_trader import (
    _empty_state,
    _fill_price,
    _snapshot_fresh,
    load_state,
    reset_forward,
    save_state,
)
from app.paper import apply_fill, load_account, mark_account, reset_account, save_account


def test_fill_price_uses_offer_for_buy_and_bid_for_sell():
    assert _fill_price("buy", 10, 12, 11) == 12
    assert _fill_price("sell", 10, 12, 11) == 10


def test_snapshot_fresh_rejects_bad_stamp():
    assert _snapshot_fresh("") is False
    assert _snapshot_fresh("not-a-time") is False


def test_reset_forward_clears_open_and_paper(tmp_path, monkeypatch):
    monkeypatch.setattr("app.paper.STORE", tmp_path / "paper.json")
    monkeypatch.setattr("app.combo_trader.STATE_PATH", tmp_path / "combo.json")
    monkeypatch.setattr("app.combo_trader._THREAD", None)
    acc = reset_account(100_000)
    acc = apply_fill(
        acc,
        secid="SiH7",
        ticker="Si",
        side="sell",
        qty=5,
        price=85000,
        initial_margin=13000,
    )
    save_account(acc)
    st = _empty_state()
    st["open"] = {"side": "short", "lots": 5, "secid": "SiH7"}
    save_state(st)

    reset_forward(100_000)
    state = load_state()
    book = load_account()
    assert state.get("open") is None
    assert book.get("fills") == []
    assert not book.get("positions")
    assert float(book.get("capital") or 0) == 100_000
    assert state.get("enabled") is True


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
