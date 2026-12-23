import json
from datetime import datetime, timedelta, timezone

from app.trade_analysis import build_report, review_text
from app.trade_week import post_path, pre_path, refresh


class FakeClient:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def candles(self, secid, from_date, till_date, interval=10):
        self.calls.append((secid, from_date, till_date, interval))
        return list(self.rows)


def test_pre_path_measures_the_move_before_a_short():
    # Entry 16 Dec 15:00 MSK. Window starts 9 Dec 15:00 MSK.
    bars = []
    start = datetime(2026, 12, 9, 16, 0, 0)
    prices = [85000, 84800, 84600, 84500, 84400, 84300, 84200, 84100]
    for i, price in enumerate(prices):
        moment = start + timedelta(days=i)
        bars.append({"t": moment, "open": price, "high": price + 50, "low": price - 80, "close": price})
    path = pre_path(
        bars,
        entry_ts="2026-12-16T12:00:00+00:00",
        entry_px=84000,
        side="short",
        qty=2,
        step=1,
    )
    assert path["ok"] is True
    assert path["complete"] is True
    assert path["from_px"] == 85000
    # Short: a fall before entry is a move in the trade direction.
    assert path["net_rub"] == 2000
    # The 16 Dec bar is after 15:00 MSK, so the window ends on the 15 Dec low.
    assert path["best_rub"] == 1760
    assert path["worst_rub"] == -100


def test_short_pre_window_is_marked_incomplete():
    bars = [{"t": datetime(2026, 12, 16, 12, 0, 0), "open": 84100, "high": 84120, "low": 84000, "close": 84050}]
    path = pre_path(
        bars,
        entry_ts="2026-12-16T12:00:00+00:00",
        entry_px=84000,
        side="short",
        qty=1,
        step=1,
    )
    assert path["ok"] is True
    assert path["complete"] is False
    assert "короче" in path["note"]


def test_post_path_keeps_watching_until_seven_days():
    exit_ts = "2026-12-16T13:00:00+00:00"
    bars = [
        {"t": datetime(2026, 12, 17, 12, 0, 0), "open": 83800, "high": 83850, "low": 83600, "close": 83700},
    ]
    watching = post_path(
        bars,
        exit_ts=exit_ts,
        exit_px=83900,
        side="short",
        qty=2,
        step=1,
        now=datetime(2026, 12, 18, 13, 0, tzinfo=timezone.utc),
    )
    assert watching["ok"] is True
    assert watching["watching"] is True
    assert watching["complete"] is False
    assert watching["net_rub"] == 400

    done_bars = bars + [
        {"t": datetime(2026, 12, 23, 12, 0, 0), "open": 83200, "high": 83300, "low": 83000, "close": 83100},
    ]
    done = post_path(
        done_bars,
        exit_ts=exit_ts,
        exit_px=83900,
        side="short",
        qty=2,
        step=1,
        now=datetime(2026, 12, 24, 13, 0, tzinfo=timezone.utc),
    )
    assert done["watching"] is False
    assert done["complete"] is True
    assert done["net_rub"] == 1600
    assert done["best_rub"] == 2 * (83900 - 83000)


def test_review_stores_week_observation_without_changing_rules(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    entry_ts = "2026-12-16T12:00:00+00:00"
    exit_ts = "2026-12-16T13:00:00+00:00"
    trade = {
        "ticker": "Si",
        "secid": "SiH7",
        "side": "short",
        "qty": 2,
        "entry": 84000,
        "exit": 83900,
        "entry_ts": entry_ts,
        "exit_ts": exit_ts,
        "stepprice": 1,
        "net_rub": 184,
        "mae_rub": -100,
        "mfe_rub": 200,
        "giveback_rub": 16,
        "exit_reason": "юрики закрыли",
    }
    journal = tmp_path / "trade_journal.jsonl"
    journal.write_text(
        json.dumps({"kind": "entry", "ts": entry_ts, "secid": "SiH7", "ticker": "Si", "side": "sell", "qty": 2, "price": 84000})
        + "\n"
        + json.dumps({"kind": "exit", "ts": exit_ts, "secid": "SiH7", "trade": trade})
        + "\n",
        encoding="utf-8",
    )
    rows = []
    start = datetime(2026, 12, 9, 16, 0, 0)
    prices = [85000, 84800, 84600, 84500, 84400, 84300, 84200, 84100, 83800, 83700, 83600, 83500, 83400, 83300, 83100]
    for i, price in enumerate(prices):
        moment = start + timedelta(days=i)
        rows.append(
            {
                "begin": moment.strftime("%Y-%m-%d %H:%M:%S"),
                "open": price,
                "high": price + 20,
                "low": price - 20,
                "close": price,
            }
        )
    client = FakeClient(rows)
    refresh(
        client,
        [trade],
        now=datetime(2026, 12, 24, 14, 0, tzinfo=timezone.utc),
        force=True,
    )
    assert client.calls and client.calls[0][0] == "SiH7"
    assert client.calls[0][3] == 10

    report = build_report({"fills": [], "positions": {}})
    assert report["rules_changed"] is False
    assert report["live_orders"] is False
    card = report["trades"][0]
    assert card["pre_week"]["ok"] is True
    assert card["pre_week"]["net_rub"] == 2000
    assert card["post_week"]["complete"] is True
    assert card["post_week"]["net_rub"] > 0
    assert report["week"]["pre_n"] == 1
    assert report["week"]["post_n"] == 1
    titles = [row["title"] for row in report["findings"]]
    assert "Рынок за 7 дней до входа" in titles
    assert "Рынок за 7 дней после выхода" in titles
    text = review_text(report, closed=card)
    assert "7 дней до входа" in text
    assert "7 дней после выхода" in text
    assert "Правила входа и выхода не меняются" in text
