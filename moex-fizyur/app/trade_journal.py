"""Append-only paper trade cards. A journal failure must not undo a fill."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from threading import RLock
from typing import Any

from app.paths import data_file

_LOCK = RLock()
JOURNAL_NAME = "trade_journal.jsonl"
OPEN_NAME = "trade_open.json"
SKIP_NAME = "trade_skips.json"


def journal_path():
    return data_file(JOURNAL_NAME)


def open_path():
    return data_file(OPEN_NAME)


def skip_path():
    return data_file(SKIP_NAME)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read_json(path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _append(event: dict[str, Any]) -> None:
    path = journal_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")


def load_events() -> list[dict[str, Any]]:
    path = journal_path()
    if not path.exists():
        return []
    rows = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def load_open() -> dict[str, Any]:
    data = _read_json(open_path(), {})
    return data if isinstance(data, dict) else {}


def _card_key(ticker: str, secid: str) -> str:
    return f"{ticker}:{secid}"


def _mid(bid, offer, last):
    try:
        bid_f = float(bid) if bid else None
        offer_f = float(offer) if offer else None
        last_f = float(last) if last else None
    except (TypeError, ValueError):
        return None
    if bid_f and offer_f:
        return round((bid_f + offer_f) / 2, 6)
    return last_f


def _slip(side: str, price: float, mid) -> float | None:
    if mid is None:
        return None
    # Buy pays the offer, sell hits the bid. Positive means worse than mid.
    if side == "buy":
        return round(float(price) - float(mid), 6)
    return round(float(mid) - float(price), 6)


def market_context(plan: dict[str, Any] | None, mkt: dict[str, Any] | None, *, reason: str, source: str, equity=None, free=None) -> dict[str, Any]:
    plan = plan or {}
    mkt = mkt or {}
    bid = mkt.get("bid", plan.get("bid"))
    offer = mkt.get("offer", plan.get("offer"))
    last = mkt.get("last", plan.get("last"))
    return {
        "reason": reason,
        "source": source,
        "bid": bid,
        "offer": offer,
        "last": last,
        "mid": _mid(bid, offer, last),
        "go": mkt.get("go", plan.get("go")),
        "stepprice": mkt.get("stepprice", plan.get("stepprice")),
        "equity": equity if equity is not None else plan.get("equity"),
        "free": free,
        "signal_time": plan.get("systime") or plan.get("snapshot_time") or "",
        "plan_reason": plan.get("reason"),
        "planned_lots": plan.get("planned_lots"),
        "fiz_long_close": plan.get("fiz_long_close"),
        "fiz_short_close": plan.get("fiz_short_close"),
        "d_yur_long": plan.get("d_yur_long"),
        "d_yur_short": plan.get("d_yur_short"),
        "threshold": plan.get("threshold"),
        "exit_threshold": plan.get("exit_threshold"),
        "days_left": plan.get("days_left"),
        "rule_id": plan.get("id"),
    }


def record_fill(
    *,
    ticker: str,
    secid: str,
    side: str,
    qty: int,
    price: float,
    fee: float = 0.0,
    stepprice: float = 1.0,
    realized: float = 0.0,
    context: dict[str, Any] | None = None,
) -> None:
    """Record an entry or an exit. Safe to call after the paper fill is saved."""
    closed = None
    try:
        closed = _record_fill(
            ticker=ticker,
            secid=secid,
            side=side,
            qty=qty,
            price=price,
            fee=fee,
            stepprice=stepprice,
            realized=realized,
            context=context or {},
        )
    except Exception:  # noqa: BLE001
        return
    if closed:
        try:
            from app import trade_analysis

            trade_analysis.notify_closed(closed)
        except Exception:  # noqa: BLE001
            return


def _record_fill(**kwargs) -> None:
    context = dict(kwargs["context"] or {})
    ticker = str(kwargs["ticker"])
    secid = str(kwargs["secid"])
    side = str(kwargs["side"])
    qty = abs(int(kwargs["qty"]))
    price = float(kwargs["price"])
    step = float(kwargs["stepprice"] or context.get("stepprice") or 1) or 1.0
    key = _card_key(ticker, secid)
    with _LOCK:
        opened = load_open()
        card = opened.get(key)
        closing = bool(card) and (
            (card.get("side") == "long" and side == "sell")
            or (card.get("side") == "short" and side == "buy")
        )
        event = {
            "ts": _now(),
            "ticker": ticker,
            "secid": secid,
            "side": side,
            "qty": qty,
            "price": price,
            "fee": round(float(kwargs["fee"] or 0), 2),
            "stepprice": step,
            "realized": round(float(kwargs["realized"] or 0), 2),
            "bid": context.get("bid"),
            "offer": context.get("offer"),
            "last": context.get("last"),
            "mid": context.get("mid") if context.get("mid") is not None else _mid(context.get("bid"), context.get("offer"), context.get("last")),
            "reason": context.get("reason") or context.get("plan_reason"),
            "source": context.get("source") or "paper",
            "signal_time": context.get("signal_time") or "",
            "fiz_long_close": context.get("fiz_long_close"),
            "fiz_short_close": context.get("fiz_short_close"),
            "d_yur_long": context.get("d_yur_long"),
            "d_yur_short": context.get("d_yur_short"),
            "threshold": context.get("threshold"),
            "exit_threshold": context.get("exit_threshold"),
            "planned_lots": context.get("planned_lots"),
            "equity": context.get("equity"),
            "free": context.get("free"),
            "go": context.get("go"),
            "days_left": context.get("days_left"),
            "rule_id": context.get("rule_id"),
        }
        event["slip_vs_mid"] = _slip(side, price, event["mid"])
        if closing:
            event["kind"] = "exit"
            event["trade"] = _close_card(card, event)
            opened.pop(key, None)
        else:
            event["kind"] = "entry"
            opened[key] = _open_card(event)
        _append(event)
        _write_json(open_path(), opened)
        return event.get("trade") if closing else None


def _open_card(event: dict[str, Any]) -> dict[str, Any]:
    side = "long" if event["side"] == "buy" else "short"
    return {
        "ticker": event["ticker"],
        "secid": event["secid"],
        "side": side,
        "qty": event["qty"],
        "entry": event["price"],
        "entry_ts": event["ts"],
        "entry_fee": event["fee"],
        "stepprice": event["stepprice"],
        "entry_bid": event.get("bid"),
        "entry_offer": event.get("offer"),
        "entry_last": event.get("last"),
        "entry_mid": event.get("mid"),
        "entry_slip": event.get("slip_vs_mid"),
        "entry_reason": event.get("reason"),
        "signal_time": event.get("signal_time"),
        "fiz_long_close": event.get("fiz_long_close"),
        "fiz_short_close": event.get("fiz_short_close"),
        "d_yur_long": event.get("d_yur_long"),
        "d_yur_short": event.get("d_yur_short"),
        "threshold": event.get("threshold"),
        "exit_threshold": event.get("exit_threshold"),
        "days_left": event.get("days_left"),
        "rule_id": event.get("rule_id"),
        "planned_lots": event.get("planned_lots"),
        "equity": event.get("equity"),
        "free": event.get("free"),
        "go": event.get("go"),
        "mae_rub": 0.0,
        "mfe_rub": 0.0,
        "mae_px": event["price"],
        "mfe_px": event["price"],
        "marks": 1,
        "last_mark": event["price"],
        "source": event.get("source"),
    }


def _pnl(card: dict[str, Any], price: float) -> float:
    direction = 1 if card.get("side") == "long" else -1
    qty = abs(int(card.get("qty") or 0))
    step = float(card.get("stepprice") or 1) or 1.0
    return direction * qty * (float(price) - float(card.get("entry") or 0)) * step


def _close_card(card: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
    exit_px = float(event["price"])
    pnl = _pnl(card, exit_px)
    fees = float(card.get("entry_fee") or 0) + float(event.get("fee") or 0)
    mfe = float(card.get("mfe_rub") or 0)
    mae = float(card.get("mae_rub") or 0)
    hold_sec = _hold_seconds(card.get("entry_ts"), event.get("ts"))
    giveback = round(mfe - pnl, 2) if mfe > 0 else 0.0
    return {
        "ticker": card.get("ticker"),
        "secid": card.get("secid"),
        "side": card.get("side"),
        "qty": card.get("qty"),
        "entry": card.get("entry"),
        "exit": exit_px,
        "entry_ts": card.get("entry_ts"),
        "exit_ts": event.get("ts"),
        "hold_sec": hold_sec,
        "stepprice": card.get("stepprice"),
        "pnl_rub": round(pnl, 2),
        "fees": round(fees, 2),
        "net_rub": round(pnl - fees, 2),
        "mae_rub": round(mae, 2),
        "mfe_rub": round(mfe, 2),
        "giveback_rub": giveback,
        "was_green": mfe > 0,
        "entry_reason": card.get("entry_reason"),
        "exit_reason": event.get("reason"),
        "entry_bid": card.get("entry_bid"),
        "entry_offer": card.get("entry_offer"),
        "entry_last": card.get("entry_last"),
        "entry_mid": card.get("entry_mid"),
        "entry_slip": card.get("entry_slip"),
        "exit_bid": event.get("bid"),
        "exit_offer": event.get("offer"),
        "exit_last": event.get("last"),
        "exit_mid": event.get("mid"),
        "exit_slip": event.get("slip_vs_mid"),
        "signal_time": card.get("signal_time"),
        "exit_signal_time": event.get("signal_time"),
        "fiz_long_close": card.get("fiz_long_close"),
        "fiz_short_close": card.get("fiz_short_close"),
        "d_yur_long": card.get("d_yur_long"),
        "d_yur_short": card.get("d_yur_short"),
        "exit_fiz_long_close": event.get("fiz_long_close"),
        "exit_fiz_short_close": event.get("fiz_short_close"),
        "exit_d_yur_long": event.get("d_yur_long"),
        "exit_d_yur_short": event.get("d_yur_short"),
        "threshold": card.get("threshold"),
        "exit_threshold": card.get("exit_threshold") if card.get("exit_threshold") is not None else event.get("exit_threshold"),
        "days_left": card.get("days_left"),
        "rule_id": card.get("rule_id"),
        "planned_lots": card.get("planned_lots"),
        "equity": card.get("equity"),
        "free": card.get("free"),
        "go": card.get("go"),
        "marks": card.get("marks") or 0,
        "source": card.get("source"),
        "exit_source": event.get("source"),
        "legacy": bool(card.get("legacy")),
    }


def _hold_seconds(start, end) -> int | None:
    if not start or not end:
        return None
    try:
        a = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
        b = datetime.fromisoformat(str(end).replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0, int((b - a).total_seconds()))


def watch_price(
    *,
    ticker: str,
    secid: str,
    price: float | None,
    stepprice: float | None = None,
) -> None:
    if not price:
        return
    try:
        with _LOCK:
            opened = load_open()
            key = _card_key(ticker, secid)
            card = opened.get(key)
            if not card:
                return
            if stepprice:
                card["stepprice"] = float(stepprice)
            pnl = _pnl(card, float(price))
            changed = False
            if pnl < float(card.get("mae_rub") or 0):
                card["mae_rub"] = round(pnl, 2)
                card["mae_px"] = float(price)
                changed = True
            if pnl > float(card.get("mfe_rub") or 0):
                card["mfe_rub"] = round(pnl, 2)
                card["mfe_px"] = float(price)
                changed = True
            card["last_mark"] = float(price)
            card["marks"] = int(card.get("marks") or 0) + 1
            opened[key] = card
            _write_json(open_path(), opened)
            if changed:
                _append(
                    {
                        "ts": _now(),
                        "kind": "mark",
                        "ticker": ticker,
                        "secid": secid,
                        "price": float(price),
                        "pnl_rub": round(pnl, 2),
                        "mae_rub": card["mae_rub"],
                        "mfe_rub": card["mfe_rub"],
                    }
                )
    except Exception:  # noqa: BLE001
        return


def note_skip(*, ticker: str, signal_time: str, reason: str, plan: dict[str, Any] | None = None) -> None:
    if not reason or not signal_time:
        return
    try:
        with _LOCK:
            seen = _read_json(skip_path(), {})
            if not isinstance(seen, dict):
                seen = {}
            key = f"{ticker}:{signal_time}:{reason}"
            if key in seen:
                return
            seen[key] = _now()
            if len(seen) > 400:
                seen = dict(list(seen.items())[-300:])
            _write_json(skip_path(), seen)
            plan = plan or {}
            _append(
                {
                    "ts": _now(),
                    "kind": "skip",
                    "ticker": ticker,
                    "signal_time": signal_time,
                    "reason": reason,
                    "planned_lots": plan.get("planned_lots"),
                    "fiz_long_close": plan.get("fiz_long_close"),
                    "fiz_short_close": plan.get("fiz_short_close"),
                    "go": plan.get("go"),
                    "equity": plan.get("equity"),
                }
            )
    except Exception:  # noqa: BLE001
        return


def seed_legacy(account: dict[str, Any]) -> None:
    """Attach already open paper positions that the journal has not seen yet."""
    try:
        with _LOCK:
            opened = load_open()
            changed = False
            for secid, pos in (account.get("positions") or {}).items():
                ticker = str(pos.get("ticker") or "")
                qty = int(pos.get("qty") or 0)
                if not ticker or qty == 0:
                    continue
                key = _card_key(ticker, str(secid))
                if key in opened:
                    continue
                side = "buy" if qty > 0 else "sell"
                event = {
                    "ts": _now(),
                    "ticker": ticker,
                    "secid": str(secid),
                    "side": side,
                    "qty": abs(qty),
                    "price": float(pos.get("avg") or 0),
                    "fee": 0.0,
                    "stepprice": float(pos.get("stepprice") or 1) or 1.0,
                    "reason": "позиция уже была открыта до журнала",
                    "source": "legacy",
                    "signal_time": "",
                }
                card = _open_card(event)
                card["legacy"] = True
                opened[key] = card
                changed = True
            if changed:
                _write_json(open_path(), opened)
    except Exception:  # noqa: BLE001
        return
