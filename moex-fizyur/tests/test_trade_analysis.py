from app.trade_analysis import build_report
from app.trade_journal import note_skip, record_fill, watch_price


def test_journal_keeps_path_and_does_not_change_rules(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    record_fill(
        ticker="Si",
        secid="SiH7",
        side="sell",
        qty=2,
        price=84000,
        fee=8,
        stepprice=1,
        context={
            "reason": "физики закрыли лонг",
            "source": "auto",
            "bid": 83999,
            "offer": 84001,
            "last": 84000,
            "mid": 84000,
            "fiz_long_close": 8100,
            "threshold": 8000,
            "days_left": 24,
            "signal_time": "2026-12-23 12:00:00",
        },
    )
    watch_price(ticker="Si", secid="SiH7", price=83800, stepprice=1)
    watch_price(ticker="Si", secid="SiH7", price=84250, stepprice=1)
    record_fill(
        ticker="Si",
        secid="SiH7",
        side="buy",
        qty=2,
        price=84100,
        fee=8,
        stepprice=1,
        realized=-200,
        context={
            "reason": "юрики закрыли",
            "source": "auto",
            "bid": 84099,
            "offer": 84101,
            "mid": 84100,
            "fiz_short_close": 8200,
            "signal_time": "2026-12-23 13:00:00",
        },
    )
    note_skip(ticker="BR", signal_time="2026-12-23 12:05:00", reason="ГО 200000 больше свободного equity 1000")
    note_skip(ticker="BR", signal_time="2026-12-23 12:05:00", reason="ГО 200000 больше свободного equity 1000")

    report = build_report({"fills": [], "positions": {}})
    assert report["rules_changed"] is False
    assert report["live_orders"] is False
    assert report["closed"] == 1
    trade = report["trades"][0]
    assert trade["side"] == "short"
    assert trade["mfe_rub"] == 400
    assert trade["mae_rub"] == -500
    assert trade["net_rub"] == -216
    assert trade["giveback_rub"] == 600
    assert trade["fiz_long_close"] == 8100
    assert trade["threshold"] == 8000
    assert trade["days_left"] == 24
    assert trade["exit_fiz_short_close"] == 8200
    assert trade["entry_bid"] == 83999
    assert trade["exit_offer"] == 84101
    assert trade["signal_ratio"] == 1.012
    assert trade["green_then_loss"] is True
    assert trade["red_then_win"] is False
    assert report["skips"] == 1
    assert report["by_signal"]["сигнал у порога"]["n"] == 1
    assert report["by_exit"]["юрики закрыли"]["n"] == 1
    assert report["by_days"]["до экспирации 11–30 дней"]["n"] == 1
    titles = [row["title"] for row in report["findings"]]
    assert "Выборка ещё короткая" in titles
    assert "Сделки успели быть в плюсе и закрылись в минус" in titles
    assert "Входы пропускались из‑за ГО" in titles


def test_legacy_paper_fills_are_paired_without_a_path(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    account = {
        "positions": {},
        "fills": [
            {"ts": "2026-12-21T15:45:32+00:00", "secid": "SiH7", "ticker": "Si", "side": "sell", "qty": 3, "price": 84419, "realized": 0, "fee": 12},
            {"ts": "2026-12-22T12:30:21+00:00", "secid": "SiH7", "ticker": "Si", "side": "buy", "qty": 3, "price": 83881, "realized": 1614, "fee": 12},
        ],
    }
    report = build_report(account)
    assert report["closed"] == 1
    trade = report["trades"][0]
    assert trade["legacy"] is True
    assert trade["mae_rub"] is None
    assert trade["net_rub"] == 1590
