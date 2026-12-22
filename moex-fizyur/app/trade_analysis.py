"""Deep read of paper trade cards. Findings are hypotheses, not rule changes."""
from __future__ import annotations

from collections import defaultdict
from statistics import median
from typing import Any

from app import paper as paper_book
from app import trade_journal


def _closed_trades(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for event in events:
        if event.get("kind") == "exit" and isinstance(event.get("trade"), dict):
            rows.append(event["trade"])
    return rows


def _skips(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [event for event in events if event.get("kind") == "skip"]


def _legacy_fills(account: dict[str, Any], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pair paper fills that happened before the journal existed."""
    journaled = {
        (str(event.get("secid")), str(event.get("side")), int(event.get("qty") or 0), round(float(event.get("price") or 0), 4))
        for event in events
        if event.get("kind") in ("entry", "exit")
    }
    books: dict[str, list[dict[str, Any]]] = defaultdict(list)
    closed = []
    for fill in account.get("fills") or []:
        key = (
            str(fill.get("secid")),
            str(fill.get("side")),
            int(fill.get("qty") or 0),
            round(float(fill.get("price") or 0), 4),
        )
        if key in journaled:
            continue
        secid = str(fill.get("secid") or "")
        side = str(fill.get("side") or "")
        qty = abs(int(fill.get("qty") or 0))
        price = float(fill.get("price") or 0)
        opened = books[secid]
        if opened and ((opened[0]["side"] == "buy" and side == "sell") or (opened[0]["side"] == "sell" and side == "buy")):
            entry = opened.pop(0)
            direction = 1 if entry["side"] == "buy" else -1
            step = float(fill.get("stepprice") or entry.get("stepprice") or 1) or 1.0
            pnl = direction * min(qty, entry["qty"]) * (price - entry["price"]) * step
            closed.append(
                {
                    "ticker": fill.get("ticker") or entry.get("ticker"),
                    "secid": secid,
                    "side": "long" if entry["side"] == "buy" else "short",
                    "qty": min(qty, entry["qty"]),
                    "entry": entry["price"],
                    "exit": price,
                    "entry_ts": entry.get("ts"),
                    "exit_ts": fill.get("ts"),
                    "pnl_rub": round(float(fill.get("realized") or pnl), 2),
                    "fees": round(float(entry.get("fee") or 0) + float(fill.get("fee") or 0), 2),
                    "net_rub": round(float(fill.get("realized") or pnl) - float(entry.get("fee") or 0) - float(fill.get("fee") or 0), 2),
                    "mae_rub": None,
                    "mfe_rub": None,
                    "giveback_rub": None,
                    "exit_reason": "исполнение до журнала",
                    "legacy": True,
                    "hold_sec": None,
                }
            )
        else:
            opened.append(
                {
                    "side": side,
                    "qty": qty,
                    "price": price,
                    "ts": fill.get("ts"),
                    "fee": fill.get("fee"),
                    "ticker": fill.get("ticker"),
                    "stepprice": fill.get("stepprice"),
                }
            )
    return closed


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    return round(float(median(values)), 2)


def _bucket(trades: list[dict[str, Any]]) -> dict[str, Any]:
    nets = [float(t.get("net_rub") or 0) for t in trades]
    wins = [t for t in trades if float(t.get("net_rub") or 0) > 0]
    losses = [t for t in trades if float(t.get("net_rub") or 0) <= 0]
    holds = [float(t["hold_sec"]) / 3600 for t in trades if t.get("hold_sec") is not None]
    win_holds = [float(t["hold_sec"]) / 3600 for t in wins if t.get("hold_sec") is not None]
    loss_holds = [float(t["hold_sec"]) / 3600 for t in losses if t.get("hold_sec") is not None]
    maes = [float(t["mae_rub"]) for t in trades if t.get("mae_rub") is not None]
    mfes = [float(t["mfe_rub"]) for t in trades if t.get("mfe_rub") is not None]
    givebacks = [float(t["giveback_rub"]) for t in trades if t.get("giveback_rub") is not None]
    green_then_loss = [
        t for t in trades
        if t.get("mfe_rub") is not None and float(t.get("mfe_rub") or 0) > 0 and float(t.get("net_rub") or 0) <= 0
    ]
    slips = []
    for trade in trades:
        for key in ("entry_slip", "exit_slip"):
            if trade.get(key) is not None:
                slips.append(float(trade[key]))
    net = round(sum(nets), 2)
    top = sorted(nets, reverse=True)[:3]
    return {
        "n": len(trades),
        "net_rub": net,
        "win": round(len(wins) / len(trades), 3) if trades else None,
        "avg_win": round(sum(float(t["net_rub"]) for t in wins) / len(wins), 2) if wins else None,
        "avg_loss": round(sum(float(t["net_rub"]) for t in losses) / len(losses), 2) if losses else None,
        "worst": round(min(nets), 2) if nets else None,
        "best": round(max(nets), 2) if nets else None,
        "top3_share": round(sum(top) / net, 3) if net > 0 and top else None,
        "median_hold_h": _median(holds),
        "median_hold_win_h": _median(win_holds),
        "median_hold_loss_h": _median(loss_holds),
        "median_mae_rub": _median(maes),
        "median_mfe_rub": _median(mfes),
        "median_giveback_rub": _median(givebacks),
        "green_then_loss": len(green_then_loss),
        "median_slip": _median(slips),
        "with_path": sum(1 for t in trades if t.get("mae_rub") is not None),
    }


def _findings(closed: list[dict[str, Any]], open_cards: list[dict[str, Any]], skips: list[dict[str, Any]], by_ticker: dict[str, Any]) -> list[dict[str, str]]:
    findings = []
    n = len(closed)
    if n < 8:
        findings.append(
            {
                "title": "Выборка ещё короткая",
                "text": f"Закрытых карточек {n}. Этого мало, чтобы менять вход, выход или размер. Правила остаются текущими.",
            }
        )
    path_n = sum(1 for t in closed if t.get("mae_rub") is not None)
    if closed and path_n < n:
        findings.append(
            {
                "title": "Часть сделок без хода цены",
                "text": f"Ход цены внутри сделки есть у {path_n} из {n} закрытых карточек. Старые исполнения paper хранят только цену входа и выхода.",
            }
        )
    green_loss = [t for t in closed if t.get("mfe_rub") is not None and float(t.get("mfe_rub") or 0) > 0 and float(t.get("net_rub") or 0) <= 0]
    if green_loss:
        findings.append(
            {
                "title": "Сделки успели быть в плюсе и закрылись в минус",
                "text": (
                    f"Таких карточек {len(green_loss)}. Гипотеза: проверить на обучении более ранний выход. "
                    "На проверке правило можно ставить только если выросли и доход, и запас по просадке."
                ),
            }
        )
    give = [float(t["giveback_rub"]) for t in closed if t.get("giveback_rub") is not None and float(t.get("mfe_rub") or 0) > 0]
    if give and median(give) > 0:
        findings.append(
            {
                "title": "После лучшей точки часть прибыли отдана",
                "text": (
                    f"Медиана отданной прибыли {median(give):.0f} ₽ по карточкам, которые успели быть в плюсе. "
                    "Это повод проверить выход, а не готовая замена текущего правила."
                ),
            }
        )
    for ticker, stats in by_ticker.items():
        win_h = stats.get("median_hold_win_h")
        loss_h = stats.get("median_hold_loss_h")
        if win_h and loss_h and stats.get("n", 0) >= 4 and loss_h * 2 < win_h:
            findings.append(
                {
                    "title": f"{ticker}: убыточные закрываются быстрее прибыльных",
                    "text": (
                        f"Медиана удержания прибыльных {win_h} ч, убыточных {loss_h} ч. "
                        "Ранний выход из минуса нужно проверить отдельно: он может срезать сделки, которые потом выходят в плюс."
                    ),
                }
            )
        share = stats.get("top3_share")
        if share is not None and share >= 0.6 and stats.get("n", 0) >= 4:
            findings.append(
                {
                    "title": f"{ticker}: прибыль сидит в нескольких сделках",
                    "text": f"Три лучшие сделки дают {round(share * 100)}% чистого результата. Правило нельзя оценивать по одной худшей сделке.",
                }
            )
    margin_skips = [s for s in skips if "ГО" in str(s.get("reason") or "")]
    if margin_skips:
        findings.append(
            {
                "title": "Входы пропускались из‑за ГО",
                "text": f"Таких пропусков {len(margin_skips)}. Общий счёт иногда не даёт взять сигнал, даже если правило входа сработало.",
            }
        )
    if open_cards:
        findings.append(
            {
                "title": "Открытые позиции уже пишут ход цены",
                "text": f"Сейчас открыто карточек: {len(open_cards)}. Пока позиция жива, журнал обновляет худшую и лучшую точку.",
            }
        )
    if not findings:
        findings.append(
            {
                "title": "Отклонений для новой гипотезы пока нет",
                "text": "Журнал пишет карточки. Правило меняется только после обучения и проверки.",
            }
        )
    return findings


def build_report(account: dict[str, Any] | None = None) -> dict[str, Any]:
    account = account or paper_book.load_account()
    trade_journal.seed_legacy(account)
    events = trade_journal.load_events()
    closed = _closed_trades(events)
    legacy = _legacy_fills(account, events)
    # Legacy rows fill the gap until the journal has its own closed cards.
    journal_keys = {(t.get("secid"), t.get("entry_ts"), t.get("exit_ts")) for t in closed}
    for row in legacy:
        key = (row.get("secid"), row.get("entry_ts"), row.get("exit_ts"))
        if key not in journal_keys:
            closed.append(row)
    closed.sort(key=lambda row: str(row.get("exit_ts") or ""))
    skips = _skips(events)
    opened = list(trade_journal.load_open().values())
    by_ticker = {}
    grouped: dict[str, list] = defaultdict(list)
    for trade in closed:
        grouped[str(trade.get("ticker") or "?")].append(trade)
    for ticker, rows in grouped.items():
        by_ticker[ticker] = _bucket(rows)
    return {
        "ok": True,
        "mode": "paper",
        "live_orders": False,
        "rules_changed": False,
        "closed": len(closed),
        "open": len(opened),
        "skips": len(skips),
        "summary": _bucket(closed),
        "by_ticker": by_ticker,
        "findings": _findings(closed, opened, skips, by_ticker),
        "trades": closed[-40:],
        "open_trades": opened,
        "skip_rows": skips[-20:],
        "note": "Разбор paper-сделок. Правила входа и выхода этим отчётом не меняются.",
    }
