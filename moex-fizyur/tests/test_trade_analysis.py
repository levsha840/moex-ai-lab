from app.trade_analysis import build_report, notify_closed, publish_review, review_text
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


def test_legacy_open_card_keeps_fill_time_and_fee(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    account = {
        "positions": {
            "SiH7": {"ticker": "Si", "secid": "SiH7", "qty": 11, "avg": 83644, "stepprice": 1},
        },
        "fills": [
            {"ts": "2026-12-23T14:05:34+00:00", "secid": "SiH7", "ticker": "Si", "side": "buy", "qty": 11, "price": 83644, "realized": 0, "fee": 42.35},
        ],
    }
    from app.trade_journal import seed_legacy, load_open

    seed_legacy(account)
    card = load_open()["Si:SiH7"]
    assert card["entry_ts"] == "2026-12-23T14:05:34+00:00"
    assert card["entry_fee"] == 42.35


def test_open_card_restores_signal_and_counts_days_from_today(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    from app import trade_journal
    from app.trade_analysis import repair_open_cards

    trade_journal.seed_legacy(
        {
            "positions": {"SiH7": {"ticker": "Si", "secid": "SiH7", "qty": -3, "avg": 84000, "stepprice": 1}},
            "fills": [
                {"ts": "2026-12-23T07:15:28+00:00", "secid": "SiH7", "ticker": "Si", "side": "sell", "qty": 3, "price": 84000, "fee": 12, "realized": 0},
            ],
        }
    )
    opened = trade_journal.load_open()
    opened["Si:SiH7"]["entry_ts"] = "2026-12-23T07:46:51+00:00"
    opened["Si:SiH7"]["entry_fee"] = 0
    opened["Si:SiH7"]["days_left"] = 61
    opened["Si:SiH7"]["expiry"] = "2027-03-18"
    trade_journal._write_json(trade_journal.open_path(), opened)
    trade_journal.record_fill(
        ticker="Si",
        secid="SiH7",
        side="sell",
        qty=3,
        price=84000,
        fee=12,
        stepprice=1,
        context={"fiz_long_close": 8200, "fiz_short_close": 100, "threshold": 8000, "signal_time": "2026-12-23 10:15:00"},
    )
    # record_fill opens a fresh card; put the legacy stamp back and drop the signal.
    opened = trade_journal.load_open()
    opened["Si:SiH7"]["fiz_long_close"] = None
    opened["Si:SiH7"]["fiz_short_close"] = None
    opened["Si:SiH7"]["threshold"] = None
    opened["Si:SiH7"]["days_left"] = 61
    opened["Si:SiH7"]["expiry"] = "2027-03-18"
    trade_journal._write_json(trade_journal.open_path(), opened)
    monkeypatch.setattr("app.trade_analysis.msk_now", lambda: __import__("datetime").datetime(2026, 12, 25, 12, 0))
    cards = repair_open_cards()
    card = cards[0]
    assert card["fiz_long_close"] == 8200
    assert card["fiz_short_close"] == 100
    assert card["threshold"] == 8000
    assert card["days_left"] == 59


def test_seeded_close_restores_entry_fee_and_hold(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    from app import trade_journal

    trade_journal.seed_legacy(
        {
            "positions": {"SiH7": {"ticker": "Si", "qty": 11, "avg": 83699, "stepprice": 1}},
            "fills": [
                {"ts": "2026-12-23T07:15:28+00:00", "secid": "SiH7", "ticker": "Si", "side": "sell", "qty": 11, "price": 83699, "realized": 0, "fee": 42.35},
            ],
        }
    )
    # Simulate the old seed that stamped "now" and a zero entry fee.
    opened = trade_journal.load_open()
    opened["Si:SiH7"]["entry_ts"] = "2026-12-23T07:46:51+00:00"
    opened["Si:SiH7"]["entry_fee"] = 0
    trade_journal._write_json(trade_journal.open_path(), opened)
    trade_journal.record_fill(
        ticker="Si",
        secid="SiH7",
        side="buy",
        qty=11,
        price=83351,
        fee=42.35,
        stepprice=1,
        realized=3828,
        context={"reason": "юрики закрыли лонг от 8 000"},
    )
    account = {
        "positions": {},
        "fills": [
            {"ts": "2026-12-23T07:15:28+00:00", "secid": "SiH7", "ticker": "Si", "side": "sell", "qty": 11, "price": 83699, "realized": 0, "fee": 42.35},
            {"ts": "2026-12-23T09:35:27+00:00", "secid": "SiH7", "ticker": "Si", "side": "buy", "qty": 11, "price": 83351, "realized": 3828, "fee": 42.35},
        ],
    }
    report = build_report(account)
    trade = report["trades"][0]
    assert trade["entry_ts"] == "2026-12-23T07:15:28+00:00"
    assert trade["fees"] == 84.7
    assert trade["net_rub"] == 3743.3
    assert trade["hold_sec"] == 8400 - 1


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


def test_review_text_repeats_the_terminal_findings(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    record_fill(
        ticker="Si",
        secid="SiH7",
        side="sell",
        qty=2,
        price=84000,
        fee=8,
        stepprice=1,
        context={"reason": "физики закрыли лонг", "fiz_long_close": 8100, "threshold": 8000, "mid": 84000},
    )
    watch_price(ticker="Si", secid="SiH7", price=83800, stepprice=1)
    record_fill(
        ticker="Si",
        secid="SiH7",
        side="buy",
        qty=2,
        price=84100,
        fee=8,
        stepprice=1,
        context={"reason": "юрики закрыли", "mid": 84100},
    )
    text = review_text()
    assert "Разбор сделок" in text
    assert "Правила входа и выхода не меняются" in text
    assert "Закрыто 1" in text
    assert "Выборка ещё короткая" in text
    assert "Заявка на биржу не уходит" in text


def test_closed_trade_review_is_sent_to_telegram_once(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    sent: list[str] = []

    def fake_send(text: str) -> bool:
        sent.append(text)
        return True

    monkeypatch.setattr("app.telegram_notify.send", fake_send)
    monkeypatch.setattr("app.trade_analysis.refresh_week", lambda *args, **kwargs: None)
    record_fill(ticker="Si", secid="SiH7", side="sell", qty=1, price=84000, fee=4, stepprice=1, context={"reason": "вход"})
    record_fill(ticker="Si", secid="SiH7", side="buy", qty=1, price=83900, fee=4, stepprice=1, context={"reason": "выход"})
    assert len(sent) == 1
    assert "Разбор сделок" in sent[0]
    assert "Закрыта Si шорт SiH7" in sent[0]
    publish_review()
    publish_review()
    assert len(sent) == 2
    assert sent[1].startswith("Разбор сделок")
