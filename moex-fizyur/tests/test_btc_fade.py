from datetime import date

from app.btc_fade import build_plan, entry_side, percentile, snaps_after, threshold_for, with_deltas
from app.paper import apply_fill, load_account, mark_account, reset_account, save_account


def _snap(day: str, minute: int, fiz_long: int, fiz_short: int) -> dict:
    hh = 10 + minute // 60
    mm = minute % 60
    stamp = f"{day} {hh:02d}:{mm:02d}:00"
    return {
        "time": stamp,
        "systime": stamp,
        "tradedate": day,
        "fiz_long": fiz_long,
        "fiz_short": fiz_short,
        "yur_long": 1000,
        "yur_short": 1000,
    }


def _day(day: str, close_each: int) -> list[dict]:
    rows = []
    long_pos = 200_000
    short_pos = 40_000
    for i in range(80):
        rows.append(_snap(day, i * 5, long_pos, short_pos))
        long_pos -= close_each
    return rows


def test_percentile_matches_research_index():
    assert percentile([1, 2, 3, 4, 100], 0.95) == 100


def test_threshold_uses_prior_days_only():
    prior = []
    for day in ("2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17"):
        prior.extend(_day(day, 50))
    today = _day("2026-12-18", 5000)
    threshold = threshold_for(prior + today, date(2026, 12, 18))
    assert threshold is not None
    assert threshold < 5000
    assert entry_side(with_deltas(today), threshold) == "short"


def test_hold_exit_after_twelve_snaps():
    snaps = _day("2026-12-18", 10)
    plan = build_plan(
        snaps,
        prior_snaps=_day("2026-12-17", 10) + _day("2026-12-16", 10) + _day("2026-12-15", 10) + _day("2026-12-14", 10),
        today=date(2026, 12, 18),
        expiry="2027-01-29",
        equity=100_000,
        go=978,
        open_side="short",
        entry_time=snaps[0]["time"],
    )
    assert snaps_after(snaps, snaps[0]["time"]) >= 12
    assert plan["action"] == "exit"


def test_bitcoin_paper_book_keeps_stepprice(tmp_path):
    store = tmp_path / "paper_btc.json"
    reset_account(100_000, store=store)
    acc = load_account(store=store)
    acc = apply_fill(
        acc,
        secid="BTF7",
        ticker="BT",
        side="sell",
        qty=10,
        price=45000,
        stepprice=0.08345,
        fee=15.5,
        initial_margin=978,
    )
    acc = apply_fill(
        acc,
        secid="BTF7",
        ticker="BT",
        side="buy",
        qty=10,
        price=44900,
        stepprice=0.08345,
        fee=15.5,
        initial_margin=978,
    )
    save_account(acc, store=store)
    marked = mark_account(load_account(store=store), {})
    # 100 points * 0.08345 * 10 contracts
    assert marked["realized"] == 83.45
    assert marked["positions"] == []


def test_shared_book_keeps_si_and_bitcoin_apart(tmp_path, monkeypatch):
    from app.paper import own_positions

    monkeypatch.setattr("app.paper.STORE", tmp_path / "paper.json")
    reset_account(100_000)
    acc = load_account()
    acc = apply_fill(acc, secid="SiH7", ticker="Si", side="sell", qty=3, price=84419, initial_margin=13286)
    acc = apply_fill(
        acc,
        secid="BTF7",
        ticker="BT",
        side="sell",
        qty=10,
        price=45000,
        stepprice=0.08345,
        initial_margin=978,
    )
    save_account(acc)
    marked = mark_account(
        load_account(),
        {
            "SiH7": {"last": 84419, "stepprice": 1},
            "BTF7": {"last": 45000, "stepprice": 0.08345},
        },
    )
    assert [row["secid"] for row in own_positions(marked, "Si")] == ["SiH7"]
    assert [row["secid"] for row in own_positions(marked, "BT")] == ["BTF7"]
    assert marked["go"] == 3 * 13286 + 10 * 978
