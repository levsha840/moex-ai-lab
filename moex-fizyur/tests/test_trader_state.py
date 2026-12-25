from app import btc_trader


def test_plan_refresh_keeps_the_loop_heartbeat(tmp_path, monkeypatch):
    monkeypatch.setattr(btc_trader, "STATE_PATH", tmp_path / "btc_trader.json")
    state = btc_trader._empty_state()
    state["updated"] = "2026-12-25 11:47:00"
    state["last_action"] = "держу позицию"
    state["open"] = {"side": "short", "lots": 2, "secid": "BTZ6"}
    btc_trader.save_state(state)

    stale = btc_trader.load_state()
    stale["plan"] = {"action": "wait", "secid": "BTZ6"}

    latest = btc_trader.load_state()
    latest["updated"] = "2026-12-25 17:21:00"
    latest["last_action"] = "шаг автоторговли"
    btc_trader.save_state(latest)

    def store_plan(current):
        current["plan"] = stale["plan"]

    btc_trader.update_state(store_plan)
    saved = btc_trader.load_state()
    assert saved["updated"] == "2026-12-25 17:21:00"
    assert saved["last_action"] == "шаг автоторговли"
    assert saved["open"]["secid"] == "BTZ6"
    assert saved["plan"]["secid"] == "BTZ6"
