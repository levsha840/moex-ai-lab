from app.main import TRADED_TICKERS, traded_instruments


class _Client:
    def front_contract(self, ticker: str) -> str:
        return {"Si": "SiH7"}[ticker]


def test_picker_keeps_only_traded_instruments(monkeypatch):
    import app.main as main

    monkeypatch.setattr(main, "_tradable_secid", lambda client, ticker: f"{ticker}H7")
    items = traded_instruments(
        _Client(),
        {"Si": "SiH7", "GD": "GDH7", "Eu": "EuH7", "BT": "BTF7"},
    )
    assert [item["ticker"] for item in items] == list(TRADED_TICKERS)
    assert {item["ticker"] for item in items} == {"Si", "BT", "SV", "BR", "RI", "SR", "OJ", "FF", "GD"}
    assert all(item["ticker"] not in {"Eu", "MX", "SBERF", "SP"} for item in items)
    assert items[0]["secid"] == "SiH7"
    assert items[1]["name"] == "Bitcoin"
    assert items[-1]["ticker"] == "GD"
    assert items[-1]["name"] == "Gold"
