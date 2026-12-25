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


def save_open_cards(cards: dict[str, dict[str, Any]]) -> None:
    """Replace stored open cards after a repair. Missing keys stay untouched."""
    with _LOCK:
        opened = load_open()
        for key, card in cards.items():
            if isinstance(card, dict):
                opened[key] = card
        _write_json(open_path(), opened)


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


def _rewrite_events(events: list[dict[str, Any]]) -> None:
    path = journal_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for event in events:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")
    tmp.replace(path)


def _fill_side_qty(fill: dict[str, Any]) -> tuple[str, int]:
    side = str(fill.get("side") or "")
    qty = abs(int(fill.get("qty") or 0))
    return side, qty


def open_entry_fill(account: dict[str, Any], secid: str) -> dict[str, Any] | None:
    """Fill that opened the position still held on this contract."""
    qty = 0
    entry = None
    for fill in account.get("fills") or []:
        if str(fill.get("secid") or "") != str(secid):
            continue
        side, size = _fill_side_qty(fill)
        signed = size if side == "buy" else -size
        if qty == 0 and signed != 0:
            entry = fill
        qty += signed
        if qty == 0:
            entry = None
    return entry


def closed_rounds(account: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    books: dict[str, list[dict[str, Any]]] = {}
    rounds = []
    for fill in account.get("fills") or []:
        secid = str(fill.get("secid") or "")
        side, qty = _fill_side_qty(fill)
        opened = books.setdefault(secid, [])
        if opened and ((opened[0].get("side") == "buy" and side == "sell") or (opened[0].get("side") == "sell" and side == "buy")):
            entry = opened.pop(0)
            rounds.append((entry, fill))
        elif qty:
            opened.append(fill)
    return rounds


def _same_px(left: Any, right: Any) -> bool:
    try:
        return abs(float(left) - float(right)) < 1e-6
    except (TypeError, ValueError):
        return False


def _match_round(trade: dict[str, Any], rounds: list[tuple[dict[str, Any], dict[str, Any]]]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    secid = str(trade.get("secid") or "")
    qty = abs(int(trade.get("qty") or 0))
    exit_side = "sell" if trade.get("side") == "long" else "buy"
    hits = []
    for entry, exit_fill in rounds:
        if str(exit_fill.get("secid") or "") != secid:
            continue
        if str(exit_fill.get("side") or "") != exit_side:
            continue
        if abs(int(exit_fill.get("qty") or 0)) != qty:
            continue
        if not _same_px(entry.get("price"), trade.get("entry")) or not _same_px(exit_fill.get("price"), trade.get("exit")):
            continue
        hits.append((entry, exit_fill))
    if not hits:
        return None
    exit_ts = str(trade.get("exit_ts") or "")
    if exit_ts:
        for entry, exit_fill in hits:
            if str(exit_fill.get("ts") or "")[:16] == exit_ts[:16]:
                return entry, exit_fill
    return hits[0]


def _apply_entry_fill(card: dict[str, Any], fill: dict[str, Any], pos: dict[str, Any] | None = None) -> bool:
    changed = False
    fill_ts = str(fill.get("ts") or "")
    if fill_ts and card.get("entry_ts") != fill_ts:
        card["entry_ts"] = fill_ts
        changed = True
    fee = round(float(fill.get("fee") or 0), 2)
    if float(card.get("entry_fee") or 0) != fee:
        card["entry_fee"] = fee
        changed = True
    if pos and pos.get("stepprice"):
        step = float(pos.get("stepprice") or 0)
        if step and float(card.get("stepprice") or 0) != step:
            card["stepprice"] = step
            changed = True
    if fill.get("price") is not None and not _same_px(card.get("entry"), fill.get("price")):
        card["entry"] = float(fill.get("price"))
        changed = True
    return changed


def seed_legacy(account: dict[str, Any]) -> None:
    """Attach already open paper positions and restore their fill time and fee."""
    try:
        with _LOCK:
            opened = load_open()
            changed = False
            positions = account.get("positions") or {}
            for secid, pos in positions.items():
                ticker = str(pos.get("ticker") or "")
                qty = int(pos.get("qty") or 0)
                if not ticker or qty == 0:
                    continue
                key = _card_key(ticker, str(secid))
                fill = open_entry_fill(account, str(secid))
                card = opened.get(key)
                if card is None:
                    side = "buy" if qty > 0 else "sell"
                    event = {
                        "ts": str((fill or {}).get("ts") or _now()),
                        "ticker": ticker,
                        "secid": str(secid),
                        "side": side,
                        "qty": abs(qty),
                        "price": float((fill or {}).get("price") or pos.get("avg") or 0),
                        "fee": round(float((fill or {}).get("fee") or 0), 2),
                        "stepprice": float(pos.get("stepprice") or 1) or 1.0,
                        "reason": "позиция уже была открыта до журнала",
                        "source": "legacy",
                        "signal_time": "",
                    }
                    card = _open_card(event)
                    card["legacy"] = True
                    opened[key] = card
                    changed = True
                elif fill and (
                    card.get("legacy")
                    or not float(card.get("entry_fee") or 0)
                    or str(card.get("entry_ts") or "") != str(fill.get("ts") or "")
                ):
                    if _apply_entry_fill(card, fill, pos):
                        card["legacy"] = True
                        opened[key] = card
                        changed = True
            if changed:
                _write_json(open_path(), opened)
            _repair_closed_locked(account)
            _materialize_legacy_rounds_locked(account)
    except Exception:  # noqa: BLE001
        return


def _materialize_legacy_rounds_locked(account: dict[str, Any]) -> None:
    """Write closed paper rounds that happened before the journal, with fill time and fees."""
    events = load_events()
    known = {
        (
            str(event.get("secid") or ""),
            str((event.get("trade") or {}).get("entry_ts") or ""),
            str((event.get("trade") or {}).get("exit_ts") or ""),
        )
        for event in events
        if event.get("kind") == "exit" and isinstance(event.get("trade"), dict)
    }
    added = False
    for entry, exit_fill in closed_rounds(account):
        key = (str(exit_fill.get("secid") or ""), str(entry.get("ts") or ""), str(exit_fill.get("ts") or ""))
        if key in known:
            continue
        side = "long" if entry.get("side") == "buy" else "short"
        qty = abs(int(exit_fill.get("qty") or entry.get("qty") or 0))
        pnl = round(float(exit_fill.get("realized") or 0), 2)
        fees = round(float(entry.get("fee") or 0) + float(exit_fill.get("fee") or 0), 2)
        trade = {
            "ticker": exit_fill.get("ticker") or entry.get("ticker"),
            "secid": exit_fill.get("secid") or entry.get("secid"),
            "side": side,
            "qty": qty,
            "entry": float(entry.get("price") or 0),
            "exit": float(exit_fill.get("price") or 0),
            "entry_ts": entry.get("ts"),
            "exit_ts": exit_fill.get("ts"),
            "hold_sec": _hold_seconds(entry.get("ts"), exit_fill.get("ts")),
            "stepprice": _infer_step({"entry": entry.get("price"), "exit": exit_fill.get("price"), "qty": qty, "pnl_rub": pnl, "side": side}),
            "pnl_rub": pnl,
            "fees": fees,
            "net_rub": round(pnl - fees, 2),
            "mae_rub": None,
            "mfe_rub": None,
            "giveback_rub": None,
            "exit_reason": "исполнение до журнала",
            "legacy": True,
        }
        events.append(
            {
                "ts": exit_fill.get("ts"),
                "kind": "exit",
                "ticker": trade["ticker"],
                "secid": trade["secid"],
                "side": exit_fill.get("side"),
                "qty": qty,
                "price": trade["exit"],
                "fee": round(float(exit_fill.get("fee") or 0), 2),
                "realized": pnl,
                "source": "legacy",
                "trade": trade,
            }
        )
        known.add(key)
        added = True
    if added:
        _rewrite_events(events)


def _repair_closed_locked(account: dict[str, Any]) -> None:
    rounds = closed_rounds(account)
    if not rounds:
        return
    events = load_events()
    changed = False
    for event in events:
        trade = event.get("trade")
        if event.get("kind") != "exit" or not isinstance(trade, dict):
            continue
        matched = _match_round(trade, rounds)
        if not matched:
            continue
        entry, exit_fill = matched
        fees = round(float(entry.get("fee") or 0) + float(exit_fill.get("fee") or 0), 2)
        pnl = float(trade.get("pnl_rub") if trade.get("pnl_rub") is not None else exit_fill.get("realized") or 0)
        entry_ts = str(entry.get("ts") or trade.get("entry_ts") or "")
        exit_ts = str(exit_fill.get("ts") or trade.get("exit_ts") or "")
        hold = _hold_seconds(entry_ts, exit_ts)
        updates = {
            "entry_ts": entry_ts,
            "exit_ts": exit_ts,
            "fees": fees,
            "pnl_rub": round(pnl, 2),
            "net_rub": round(pnl - fees, 2),
            "hold_sec": hold,
        }
        if any(trade.get(key) != value for key, value in updates.items()):
            trade.update(updates)
            event["trade"] = trade
            changed = True
    if changed:
        _rewrite_events(events)


def _msk_naive(value: Any):
    from app.trade_week import _parse_ts

    return _parse_ts(str(value) if value else None)


def path_from_bars(
    bars: list[dict[str, Any]],
    *,
    entry_ts: str,
    exit_ts: str | None,
    entry: float,
    side: str,
    qty: int,
    step: float,
) -> tuple[float, float] | None:
    start = _msk_naive(entry_ts)
    end = _msk_naive(exit_ts) if exit_ts else None
    if start is None:
        return None
    mae = 0.0
    mfe = 0.0
    seen = False
    direction = 1 if side == "long" else -1
    for bar in bars:
        moment = bar.get("t")
        if moment is None or moment < start:
            continue
        if end is not None and moment > end:
            continue
        for price in (bar.get("high"), bar.get("low"), bar.get("close")):
            if price is None:
                continue
            pnl = direction * abs(int(qty)) * (float(price) - float(entry)) * float(step)
            mae = min(mae, pnl)
            mfe = max(mfe, pnl)
            seen = True
    if not seen:
        return None
    return round(mae, 2), round(mfe, 2)


def rebuild_paths(client: Any, account: dict[str, Any] | None = None) -> None:
    """Restore MAE/MFE from contract candles when the journal started late."""
    if client is None:
        return
    try:
        from datetime import datetime, timedelta, timezone

        from app.trade_week import _bars

        account = account or {}
        with _LOCK:
            opened = load_open()
            events = load_events()
        cards: list[tuple[str, dict[str, Any]]] = []
        for key, card in opened.items():
            if card.get("path_source") == "candles" and card.get("entry_ts"):
                continue
            if card.get("legacy") or card.get("mae_rub") is None:
                cards.append(("open:" + key, card))
        for event in events:
            trade = event.get("trade")
            if event.get("kind") == "exit" and isinstance(trade, dict):
                if trade.get("path_source") == "candles":
                    continue
                if trade.get("legacy") or trade.get("mae_rub") is None:
                    cards.append(("closed", trade))
        if not cards:
            return
        by_secid: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for item in cards:
            secid = str(item[1].get("secid") or "")
            if secid and item[1].get("entry_ts"):
                by_secid.setdefault(secid, []).append(item)
        now = datetime.now(timezone.utc)
        fetched: dict[str, list[dict[str, Any]]] = {}
        for secid, group in by_secid.items():
            starts = [_msk_naive(card.get("entry_ts")) for _, card in group]
            starts = [item for item in starts if item is not None]
            if not starts:
                continue
            start = min(starts) - timedelta(days=1)
            try:
                rows = client.candles(secid, start.date().isoformat(), now.date().isoformat(), interval=10)
                fetched[secid] = _bars(rows or [])
            except Exception:  # noqa: BLE001
                fetched[secid] = []
        changed_open = False
        changed_closed = False
        with _LOCK:
            opened = load_open()
            events = load_events()
            for key, card in list(opened.items()):
                bars = fetched.get(str(card.get("secid") or ""))
                if not bars or card.get("path_source") == "candles":
                    continue
                path = path_from_bars(
                    bars,
                    entry_ts=str(card.get("entry_ts") or ""),
                    exit_ts=None,
                    entry=float(card.get("entry") or 0),
                    side=str(card.get("side") or "long"),
                    qty=abs(int(card.get("qty") or 0)),
                    step=float(card.get("stepprice") or 1) or 1.0,
                )
                if not path:
                    continue
                mae, mfe = path
                card["mae_rub"] = min(float(card.get("mae_rub") or 0), mae)
                card["mfe_rub"] = max(float(card.get("mfe_rub") or 0), mfe)
                card["path_source"] = "candles"
                opened[key] = card
                changed_open = True
            for event in events:
                trade = event.get("trade")
                if event.get("kind") != "exit" or not isinstance(trade, dict):
                    continue
                if trade.get("path_source") == "candles":
                    continue
                bars = fetched.get(str(trade.get("secid") or ""))
                if not bars:
                    continue
                step = float(trade.get("stepprice") or 0)
                if not step:
                    step = _infer_step(trade) or 1.0
                    trade["stepprice"] = step
                path = path_from_bars(
                    bars,
                    entry_ts=str(trade.get("entry_ts") or ""),
                    exit_ts=str(trade.get("exit_ts") or "") or None,
                    entry=float(trade.get("entry") or 0),
                    side=str(trade.get("side") or "long"),
                    qty=abs(int(trade.get("qty") or 0)),
                    step=step,
                )
                if not path:
                    continue
                mae, mfe = path
                pnl = float(trade.get("pnl_rub") or 0)
                trade["mae_rub"] = mae
                trade["mfe_rub"] = mfe
                trade["giveback_rub"] = round(mfe - pnl, 2) if mfe > 0 else 0.0
                trade["path_source"] = "candles"
                event["trade"] = trade
                changed_closed = True
            if changed_open:
                _write_json(open_path(), opened)
            if changed_closed:
                _rewrite_events(events)
    except Exception:  # noqa: BLE001
        return


def _infer_step(trade: dict[str, Any]) -> float | None:
    try:
        entry = float(trade.get("entry"))
        exit_px = float(trade.get("exit"))
        qty = abs(int(trade.get("qty") or 0))
        pnl = float(trade.get("pnl_rub"))
    except (TypeError, ValueError):
        return None
    move = (exit_px - entry) if trade.get("side") == "long" else (entry - exit_px)
    if not qty or abs(move) < 1e-9:
        return None
    step = abs(pnl / (qty * move))
    return step if step > 0 else None
