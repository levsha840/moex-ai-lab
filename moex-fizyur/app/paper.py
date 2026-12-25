from __future__ import annotations

import json
from datetime import datetime, timezone
from threading import RLock
from typing import Any

from app.paths import data_file

STORE = data_file("paper.json")
_LOCK = RLock()


DEFAULT_CAPITAL = 1_000_000.0


def _empty() -> dict[str, Any]:
    return {
        "capital": DEFAULT_CAPITAL,
        "realized": 0.0,
        "fees": 0.0,
        "positions": {},
        "fills": [],
        "peak_equity": DEFAULT_CAPITAL,
    }


def reset_account(capital: float = DEFAULT_CAPITAL, store=None) -> dict[str, Any]:
    acc = _empty()
    acc["capital"] = float(capital)
    acc["peak_equity"] = float(capital)
    save_account(acc, store=store)
    return acc


def load_account(store=None) -> dict[str, Any]:
    path = store or STORE
    with _LOCK:
        if not path.exists():
            return _empty()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return _empty()
        data.setdefault("capital", DEFAULT_CAPITAL)
        data.setdefault("realized", 0.0)
        data.setdefault("fees", 0.0)
        data.setdefault("positions", {})
        data.setdefault("fills", [])
        data.setdefault("peak_equity", float(data.get("capital") or DEFAULT_CAPITAL))
        return data


def save_account(acc: dict[str, Any], store=None) -> None:
    path = store or STORE
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(acc, ensure_ascii=False, indent=2), encoding="utf-8")


def update_account(mutator, store=None) -> dict[str, Any]:
    """Load, mutate, and save one paper book under the same lock."""
    with _LOCK:
        acc = load_account(store=store)
        acc = mutator(acc)
        save_account(acc, store=store)
        return acc


def persist_peak(peak: float, store=None) -> float:
    """Keep the highest marked equity so a later pullback still shows drawdown."""
    target = round(float(peak or 0), 2)

    def mutate(acc: dict[str, Any]) -> dict[str, Any]:
        current = float(acc.get("peak_equity") or acc.get("capital") or DEFAULT_CAPITAL)
        if target > current:
            acc["peak_equity"] = target
        return acc

    saved = update_account(mutate, store=store)
    return float(saved.get("peak_equity") or target)


def own_positions(marked_or_acc: dict[str, Any], ticker: str) -> list[dict[str, Any]]:
    rows = marked_or_acc.get("positions") or []
    if isinstance(rows, dict):
        rows = list(rows.values())
    out = []
    for pos in rows:
        secid = str(pos.get("secid") or "")
        if str(pos.get("ticker") or "") == ticker or secid.startswith(ticker):
            out.append(pos)
    return out


def quote_marks(client: Any, acc: dict[str, Any], base: dict[str, dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
    marks = dict(base or {})
    positions = acc.get("positions") or {}
    missing = [secid for secid in positions if not (marks.get(secid) or {}).get("last")]
    if missing and client is not None:
        try:
            rows = client.forts_quotes(missing)
        except Exception:  # noqa: BLE001
            rows = []
        by = {str(row.get("SECID")): row for row in rows}
        for secid in missing:
            md = by.get(secid) or {}
            pos = positions.get(secid) or {}
            marks[secid] = {
                "last": float(md.get("LAST") or 0) or None,
                "bid": float(md.get("BID") or 0) or None,
                "offer": float(md.get("OFFER") or 0) or None,
                "stepprice": float(pos.get("stepprice") or 1) or 1.0,
                "initial_margin": float(pos.get("initial_margin") or 0) or None,
            }
    return marks


def go_used(acc: dict[str, Any], marks: dict[str, dict[str, Any]] | None = None) -> float:
    total = 0.0
    marks = marks or {}
    for secid, pos in (acc.get("positions") or {}).items():
        qty = abs(int(pos.get("qty") or 0))
        margin = float((marks.get(secid) or {}).get("initial_margin") or pos.get("initial_margin") or 0)
        total += qty * margin
    return total


def apply_fill(
    acc: dict[str, Any],
    *,
    secid: str,
    ticker: str,
    side: str,
    qty: int,
    price: float,
    stepprice: float = 1.0,
    fee: float = 0.0,
    initial_margin: float = 0.0,
    kind: str = "future",
) -> dict[str, Any]:
    qty = abs(int(qty))
    if qty <= 0 or price <= 0:
        raise ValueError("нужны qty и цена")
    side = side.lower().strip()
    if side not in ("buy", "sell"):
        raise ValueError("side: buy или sell")
    signed = qty if side == "buy" else -qty
    pos = dict(acc.get("positions") or {}).get(secid) or {
        "secid": secid,
        "ticker": ticker,
        "qty": 0,
        "avg": 0.0,
        "stepprice": stepprice,
        "initial_margin": initial_margin,
        "kind": kind or "future",
    }
    old = int(pos.get("qty") or 0)
    avg = float(pos.get("avg") or 0)
    step = float(pos.get("stepprice") or stepprice or 1) or 1.0
    realized = 0.0
    new = old + signed
    if old == 0 or old * signed > 0:
        pos["avg"] = (abs(old) * avg + qty * price) / abs(new) if new else 0.0
        pos["qty"] = new
    else:
        close_qty = min(abs(old), qty)
        direction = 1 if old > 0 else -1
        realized = direction * close_qty * (price - avg) * step
        if abs(signed) > abs(old):
            pos["qty"] = new
            pos["avg"] = price
        else:
            pos["qty"] = new
            if new == 0:
                pos["avg"] = 0.0
    pos["secid"] = secid
    pos["ticker"] = ticker
    pos["stepprice"] = step
    pos["kind"] = kind or pos.get("kind") or "future"
    if initial_margin:
        pos["initial_margin"] = initial_margin
    positions = dict(acc.get("positions") or {})
    if int(pos["qty"]) == 0:
        positions.pop(secid, None)
    else:
        positions[secid] = pos
    fills = list(acc.get("fills") or [])
    fills.append(
        {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "secid": secid,
            "ticker": ticker,
            "side": side,
            "qty": qty,
            "price": price,
            "realized": round(realized, 2),
            "fee": round(fee, 2),
            "kind": kind or "future",
        }
    )
    return {
        "capital": float(acc.get("capital") or DEFAULT_CAPITAL),
        "realized": round(float(acc.get("realized") or 0) + realized, 2),
        "fees": round(float(acc.get("fees") or 0) + fee, 2),
        "positions": positions,
        "fills": fills[-80:],
    }


def mark_account(acc: dict[str, Any], marks: dict[str, dict[str, Any]]) -> dict[str, Any]:
    positions = []
    unrealized = 0.0
    for secid, pos in (acc.get("positions") or {}).items():
        mark = marks.get(secid) or {}
        last = float(mark.get("last") or 0)
        qty = int(pos.get("qty") or 0)
        avg = float(pos.get("avg") or 0)
        step = float(pos.get("stepprice") or mark.get("stepprice") or 1) or 1.0
        upnl = qty * (last - avg) * step if last else 0.0
        unrealized += upnl
        positions.append(
            {
                **pos,
                "last": last or None,
                "bid": mark.get("bid"),
                "offer": mark.get("offer"),
                "upnl": round(upnl, 2),
                "upnl_pts": round(qty * (last - avg), 2) if last else 0.0,
                "go": (abs(qty) * float(mark.get("initial_margin") or pos.get("initial_margin") or 0)) or None,
            }
        )
    capital = float(acc.get("capital") or DEFAULT_CAPITAL)
    go = go_used(acc, marks)
    equity = round(capital + float(acc.get("realized") or 0) + unrealized - float(acc.get("fees") or 0), 2)
    peak = max(float(acc.get("peak_equity") or capital), equity)
    return {
        "capital": capital,
        "realized": acc.get("realized") or 0,
        "fees": acc.get("fees") or 0,
        "unrealized": round(unrealized, 2),
        "equity": equity,
        "peak_equity": round(peak, 2),
        "drawdown": round(max(0.0, (peak - equity) / peak) if peak else 0.0, 4),
        "go": round(go, 2),
        "free": round(max(equity - go, 0.0), 2),
        "positions": positions,
        "fills": list(acc.get("fills") or [])[-40:],
        "note": "Виртуальный счёт. Сделки по реальным ISS bid/ask, заявка на биржу не уходит.",
    }
