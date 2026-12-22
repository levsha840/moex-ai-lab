from app.crisis import fetch_opt_openpositions, options_board_summary
from app.main import _oi_asset, analysis_desk
from app.options import asset_code_for, iss_option_asset


def test_option_assets_follow_the_traded_future():
    assert asset_code_for("Si") == "SI"
    assert asset_code_for("SV") == "SILV"
    assert asset_code_for("BR") == "BR"
    assert asset_code_for("RI") == "RTS"
    assert asset_code_for("SR") == "SBRF"
    assert iss_option_asset("Si") == "Si"
    assert iss_option_asset("SV") == "SILV"
    assert iss_option_asset("BR") == "BR"
    assert iss_option_asset("RI") == "RTS"
    assert iss_option_asset("SR") == "SBRF"
    assert iss_option_asset("BT") is None
    assert _oi_asset("RI") == "RTS"
    assert _oi_asset("SR") == "SBRF"
    assert _oi_asset("SV") == "SILV"
    assert _oi_asset("Si") == "Si"


def test_openpositions_request_uses_the_asset(monkeypatch):
    seen = {}

    def fake_get(url, params=None, timeout=45.0, tries=3):
        seen["url"] = url
        return {
            "open_positions": {
                "columns": [
                    "tradedate",
                    "is_fiz",
                    "open_position_long",
                    "open_position_short",
                    "persons_long",
                    "persons_short",
                    "oichange_long",
                    "oichange_short",
                ],
                "data": [
                    ["2026-12-21", 0, 10, 4, 1, 1, 0, 0],
                    ["2026-12-21", 1, 20, 8, 2, 2, 0, 0],
                ],
            }
        }

    monkeypatch.setattr("app.crisis._get", fake_get)
    row = fetch_opt_openpositions("P", asset="SBRF")
    assert seen["url"].endswith("/openpositions/SBRF.json")
    assert row["yur_net"] == 6
    assert row["fiz_net"] == 12


def test_board_keeps_silver_strikes_and_drops_si(monkeypatch):
    import app.crisis as crisis

    crisis._BOARD_RAW["at"] = 0
    crisis._BOARD_RAW["secs"] = []
    crisis._BOARD_RAW["mds"] = {}

    def fake_get(url, params=None, timeout=45.0, tries=3):
        return {
            "securities": {
                "columns": ["SECID", "ASSETCODE", "STRIKE", "OPTIONTYPE", "LASTTRADEDATE", "PREVOPENPOSITION", "PREVSETTLEPRICE", "UNDERLYINGASSET"],
                "data": [
                    ["SI82000", "Si", 82000, "P", "2026-12-24", 10, 1, "SiH7"],
                    ["SV40P", "SILV", 40, "P", "2026-12-24", 5, 1, "SVH7"],
                    ["SV45C", "SILV", 45, "C", "2026-12-24", 7, 1, "SVH7"],
                    ["BR90P", "BR", 90, "P", "2026-12-24", 3, 1, "BRF7"],
                    ["SR270P", "SBRF", 270, "P", "2026-12-24", 900, 1, "SBER"],
                    ["SR27000P", "SBRF", 27000, "P", "2026-12-24", 40, 1, "SRH7"],
                    ["SR28500C", "SBRF", 28500, "C", "2026-12-24", 30, 1, "SRH7"],
                ],
            },
            "marketdata": {
                "columns": ["SECID", "OPENPOSITION", "VOLTODAY", "OICHANGE", "BID", "OFFER", "LAST", "SETTLEPRICE"],
                "data": [
                    ["SI82000", 900, 10, 1, 1, 2, 1, 1],
                    ["SV40P", 120, 4, 2, 1, 2, 1, 1],
                    ["SV45C", 80, 3, -1, 1, 2, 1, 1],
                    ["BR90P", 50, 2, 0, 1, 2, 1, 1],
                    ["SR270P", 5000, 20, 0, 1, 2, 1, 1],
                    ["SR27000P", 40, 2, 0, 1, 2, 1, 1],
                    ["SR28500C", 30, 2, 0, 1, 2, 1, 1],
                ],
            },
        }

    monkeypatch.setattr(crisis, "_get", fake_get)
    board = options_board_summary(asset="SILV", spot=42.3)
    assert board["asset"] == "SILV"
    assert board["totals"]["oi_p"] == 120
    assert board["totals"]["oi_c"] == 80
    assert board["near_expiry"]["put_wall"]["strike"] == 40
    assert board["near_expiry"]["call_wall"]["strike"] == 45
    assert "Si" not in board["direction"]

    sber = options_board_summary(asset="SBRF", spot=27751)
    assert sber["totals"]["oi_p"] == 40
    assert sber["near_expiry"]["put_wall"]["strike"] == 27000
    assert sber["near_expiry"]["call_wall"]["strike"] == 28500


def test_desk_for_bitcoin_does_not_reuse_si_crisis(monkeypatch):
    import app.main as main

    monkeypatch.setattr(
        main.crisis_audit,
        "build_desk",
        lambda: {
            "front": {"secid": "SiH7", "last": 84000},
            "spot": {"last": 79.5},
            "put_wall": {"strike": 82000, "oi": 10},
            "call_wall": {"strike": 85500, "oi": 10},
            "verdict": "WARNING",
            "alerts": [{"level": "warn", "msg": "Si"}],
        },
    )
    monkeypatch.setattr(
        main,
        "_instrument_desk",
        lambda ticker: {
            "ticker": ticker,
            "front": {"secid": "BTF7", "last": 46370},
            "spot": None,
            "put_wall": None,
            "call_wall": None,
            "verdict": None,
            "alerts": [],
            "direction": "нет опционов на BT",
        },
    )
    monkeypatch.setattr(main, "yur_follow_api", lambda ticker: {"ticker": ticker, "title": f"нет явной стороны юрлиц · {ticker}", "direction": "wait"})
    main._LIVE_CACHE.clear()

    si = analysis_desk("Si")
    bt = analysis_desk("BT")
    assert si["ticker"] == "Si"
    assert si["front"]["secid"] == "SiH7"
    assert bt["ticker"] == "BT"
    assert bt["front"]["secid"] == "BTF7"
    assert bt["spot"] is None
    assert bt["put_wall"] is None
    assert bt["call_wall"] is None
    assert bt["yur_follow"]["title"].endswith("BT")
    assert "SiH7" not in str(bt["front"])
