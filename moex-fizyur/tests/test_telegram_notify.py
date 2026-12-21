from app import telegram_notify
from app.combo_trader import _notify_once, load_state, save_state, _empty_state


def test_send_is_noop_without_credentials(monkeypatch, tmp_path):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    assert telegram_notify.configured() is False
    assert telegram_notify.send("Si · вход шорт") is False


def test_saved_file_configures_telegram_without_env(monkeypatch, tmp_path):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    telegram_notify.save_credentials("123:abc", "42", "si_bot")
    assert telegram_notify.configured() is True
    assert telegram_notify._chat_id() == "42"


def test_setup_code_matches_only_configured_hash(monkeypatch):
    monkeypatch.setenv("TELEGRAM_SETUP_SHA256", "2bb80d537b1da3e38bd30361aa855686bde0eacd7162fef6a25fe97bf527a25b")
    assert telegram_notify.setup_code_ok("secret") is True
    assert telegram_notify.setup_code_ok("other") is False


def test_entry_text_names_side_size_and_paper_only():
    text = telegram_notify.entry_text(
        {
            "action": "short",
            "reason": "физики за 60 минут закрыли лонг от 8000",
            "systime": "2026-12-21 14:30:10",
        },
        lots=3,
        price=84560,
        secid="SiH7",
    )
    assert "вход шорт" in text
    assert "SiH7, 3 конт. по 84560" in text
    assert "Заявка на биржу не уходит" in text


def test_notify_once_sends_each_signal_key_only_once(tmp_path, monkeypatch):
    monkeypatch.setattr("app.combo_trader.STATE_PATH", tmp_path / "combo.json")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    sent: list[str] = []

    def fake_send(text: str) -> bool:
        sent.append(text)
        return True

    monkeypatch.setattr("app.telegram_notify.send", fake_send)
    save_state(_empty_state())
    _notify_once("entry:1:short", "Si · вход шорт")
    _notify_once("entry:1:short", "Si · вход шорт")
    assert sent == ["Si · вход шорт"]
    assert load_state()["tg_sent"] == ["entry:1:short"]


def test_failed_send_is_retried(tmp_path, monkeypatch):
    monkeypatch.setattr("app.combo_trader.STATE_PATH", tmp_path / "combo.json")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    calls = {"n": 0}

    def fake_send(text: str) -> bool:
        calls["n"] += 1
        return calls["n"] > 1

    monkeypatch.setattr("app.telegram_notify.send", fake_send)
    save_state(_empty_state())
    _notify_once("exit:1", "Si · выход")
    assert load_state().get("tg_sent") == []
    assert load_state()["tg_pending"][0]["key"] == "exit:1"
    _notify_once("exit:1", "Si · выход")
    assert load_state()["tg_sent"] == ["exit:1"]
    assert load_state().get("tg_pending") == []
    assert calls["n"] == 2
