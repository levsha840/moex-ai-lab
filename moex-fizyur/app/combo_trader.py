"""Paper combo trader on live MOEX Si data. Never sends exchange orders."""
from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.combo import STOP_PTS, build_combo_plan
from app.indicator import build_terminal_layers, pivot_futoi_snapshots
from app.options import asset_code_for, chain_rows
from app.patterns import live_pattern_hits
from app.timeutil import msk_now, wall_ts
from app import paper as paper_book

STATE_PATH = Path(__file__).resolve().parent.parent / "data" / "combo_trader.json"
_LOCK = threading.Lock()
_THREAD: threading.Thread | None = None
_STOP = threading.Event()

HOLD_HOURS = 8
POLL_SEC = 25
TICKER = "Si"


def _empty_state() -> dict[str, Any]:
    return {
        "enabled": True,
        "last_signal_time": 0,
        "open": None,
        "last_action": "старт виртуального счёта",
        "last_error": None,
        "updated": None,
        "log": [],
    }


def load_state() -> dict[str, Any]:
    with _LOCK:
        if not STATE_PATH.exists():
            return _empty_state()
        try:
            data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return _empty_state()
        base = _empty_state()
        base.update(data)
        return base


def save_state(state: dict[str, Any]) -> None:
    with _LOCK:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _log(state: dict[str, Any], msg: str) -> None:
    state["last_action"] = msg
    state["updated"] = msk_now().strftime("%Y-%m-%d %H:%M:%S")
    log = list(state.get("log") or [])
    log.append({"ts": state["updated"], "msg": msg})
    state["log"] = log[-40:]


def _bars_from_raw(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for b in raw:
        t = str(b.get("begin") or b.get("time") or "")[:19]
        ts = wall_ts(t)
        if ts is None:
            continue
        out.append(
            {
                "time": ts,
                "open": float(b["open"]),
                "high": float(b["high"]),
                "low": float(b["low"]),
                "close": float(b["close"]),
                "volume": float(b.get("volume") or 0),
                "clock": t,
            }
        )
    out.sort(key=lambda x: x["time"])
    return out


def _clusters_unix(layers: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for m in layers.get("clusters") or []:
        ts = wall_ts(str(m.get("time") or "")[:19])
        if ts is None:
            continue
        out.append({**m, "time": ts})
    return out


def _quote_option(client: Any, kind: str, strike: float) -> dict[str, Any] | None:
    asset = asset_code_for(TICKER)
    series = client.option_series(asset)
    weekly = [s for s in series if str(s.get("series_type") or "").upper() == "W"]
    pool = weekly or list(series)
    pool.sort(key=lambda s: str(s.get("expiration_date") or ""))
    if not pool:
        return None
    chosen = pool[0]
    board = client.option_board(asset, str(chosen["optionseries_code"]), rows=20)
    rows = chain_rows(board, chosen.get("central_strike"), None)
    if not rows:
        return None
    row = min(rows, key=lambda r: abs(float(r["strike"]) - float(strike)))
    leg = row.get(kind) or {}
    secid = str(leg.get("secid") or "")
    if not secid:
        return None
    bid = float(leg.get("bid") or 0) or None
    offer = float(leg.get("offer") or leg.get("offer_price") or 0) or None
    last = float(leg.get("last") or leg.get("settleprice") or leg.get("theorprice") or 0) or None
    return {
        "secid": secid,
        "kind": kind,
        "strike": float(row["strike"]),
        "bid": bid,
        "offer": offer,
        "last": last,
        "expiration": chosen.get("expiration_date"),
        "series": chosen.get("optionseries_code"),
    }


def _fill_price(side: str, bid: float | None, offer: float | None, last: float | None) -> float | None:
    if side == "buy":
        return offer or last or bid
    return bid or last or offer


def _paper_fill(
    *,
    secid: str,
    side: str,
    qty: int,
    price: float,
    fee: float = 0.0,
    margin: float = 0.0,
    kind: str = "future",
) -> dict[str, Any]:
    acc = paper_book.load_account()
    acc = paper_book.apply_fill(
        acc,
        secid=secid,
        ticker=TICKER,
        side=side,
        qty=qty,
        price=price,
        stepprice=1.0,
        fee=fee,
        initial_margin=margin,
        kind=kind,
    )
    paper_book.save_account(acc)
    return acc


def _close_all(client: Any, reason: str) -> str:
    acc = paper_book.load_account()
    notes = []
    for secid, pos in list((acc.get("positions") or {}).items()):
        qty = abs(int(pos.get("qty") or 0))
        if qty <= 0:
            continue
        side = "sell" if int(pos["qty"]) > 0 else "buy"
        kind = str(pos.get("kind") or "future")
        px = None
        if kind == "option":
            try:
                q = client.option_quote(asset_code_for(TICKER), secid)
            except Exception:  # noqa: BLE001
                q = {}
            px = _fill_price(
                side,
                float(q.get("bid") or 0) or None,
                float(q.get("offer") or 0) or None,
                float(q.get("last") or q.get("theorprice") or pos.get("avg") or 0) or None,
            )
        else:
            snap = client.contract_snapshot(secid)
            md = snap.get("marketdata") or {}
            px = _fill_price(
                side,
                float(md.get("BID") or 0) or None,
                float(md.get("OFFER") or 0) or None,
                float(md.get("LAST") or pos.get("avg") or 0) or None,
            )
        if not px:
            notes.append(f"{secid}: нет цены")
            continue
        _paper_fill(secid=secid, side=side, qty=qty, price=float(px), kind=kind)
        notes.append(f"{side} {qty} {secid} @ {px:.0f}")
    return reason + (": " + ", ".join(notes) if notes else "")


def _opposite_yur(clusters: list[dict[str, Any]], side: str, after_ts: int) -> bool:
    want = "short" if side == "long" else "long"
    for c in clusters:
        if int(c.get("time") or 0) <= after_ts:
            continue
        if str(c.get("who")) == "yur" and str(c.get("action") or "open") == "open" and str(c.get("side")) == want:
            if abs(int(float(c.get("contracts") or 0))) >= 5000:
                return True
    return False


def step(client: Any) -> dict[str, Any]:
    state = load_state()
    if not state.get("enabled"):
        return status_payload(client, state)

    acc = paper_book.load_account()
    if not acc.get("fills") and float(acc.get("capital") or 0) != paper_book.DEFAULT_CAPITAL:
        acc = paper_book.reset_account(paper_book.DEFAULT_CAPITAL)

    secid = client.front_contract(TICKER)
    snap = client.contract_snapshot(secid)
    md = snap.get("marketdata") or {}
    sec = snap.get("security") or {}
    last = float(md.get("LAST") or 0)
    bid = float(md.get("BID") or 0) or None
    offer = float(md.get("OFFER") or 0) or None
    go = float(sec.get("INITIALMARGIN") or 0) or 13218.0
    fee_one = float(sec.get("BUYSELLFEE") or 0)

    till = date.today()
    frm = (till - timedelta(days=3)).isoformat()
    raw = client.candles(secid, frm, till.isoformat(), interval=60)
    bars = _bars_from_raw(raw)
    futoi = client.futoi(ticker=TICKER, from_date=frm, till_date=till.isoformat())
    snaps = pivot_futoi_snapshots(futoi)
    clock_bars = [
        {
            "time": b["clock"],
            "open": b["open"],
            "high": b["high"],
            "low": b["low"],
            "close": b["close"],
            "volume": b["volume"],
        }
        for b in bars
    ]
    layers = build_terminal_layers(snaps, clock_bars, bar_minutes=60) if snaps and clock_bars else {"clusters": []}
    clusters = _clusters_unix(layers)
    hits = live_pattern_hits(clusters, bars, lookback_bars=2)

    marks = {secid: {"last": last or None, "bid": bid, "offer": offer, "stepprice": 1.0, "initial_margin": go}}
    for sid, pos in (acc.get("positions") or {}).items():
        if str(pos.get("kind")) == "option":
            try:
                q = client.option_quote(asset_code_for(TICKER), sid)
            except Exception:  # noqa: BLE001
                q = {}
            marks[sid] = {
                "last": float(q.get("last") or q.get("theorprice") or pos.get("avg") or 0) or None,
                "bid": float(q.get("bid") or 0) or None,
                "offer": float(q.get("offer") or 0) or None,
                "stepprice": 1.0,
                "initial_margin": 0.0,
            }
    marked = paper_book.mark_account(acc, marks)
    equity = float(marked["equity"])
    peak = max(float(acc.get("peak_equity") or equity), equity)
    if peak != float(acc.get("peak_equity") or 0):
        acc["peak_equity"] = peak
        paper_book.save_account(acc)
    dd = max(0.0, (peak - equity) / peak) if peak else 0.0

    plan = build_combo_plan(bars, hits, equity=equity, go=go, drawdown=dd)
    open_pos = state.get("open")
    positions = marked.get("positions") or []

    # Manage open trade
    if open_pos and positions:
        side = str(open_pos.get("side"))
        entry = float(open_pos.get("entry") or 0)
        stop = float(open_pos.get("stop") or 0)
        entry_ts = int(open_pos.get("entry_ts") or 0)
        reason = None
        if last and stop:
            if side == "long" and last <= stop:
                reason = f"стоп {STOP_PTS}"
            if side == "short" and last >= stop:
                reason = f"стоп {STOP_PTS}"
        if reason is None and entry_ts and (time.time() - entry_ts) >= HOLD_HOURS * 3600:
            # wall clock; also count chart hours if possible
            reason = "время 8ч"
        if reason is None and _opposite_yur(clusters, side, int(open_pos.get("signal_time") or 0)):
            reason = "встречное Ю open"
        if reason:
            msg = _close_all(client, reason)
            state["open"] = None
            _log(state, msg)
            save_state(state)
            return status_payload(client, state, plan=plan, marked=paper_book.mark_account(paper_book.load_account(), marks))

    # Entry
    hit = plan.get("hit") or {}
    signal_time = int(hit.get("time") or 0)
    now_wall = wall_ts(msk_now().strftime("%Y-%m-%d %H:%M:%S")) or 0
    fresh = bool(signal_time and now_wall and 0 <= now_wall - signal_time <= 2 * 3600)
    session_live = bool(bid and offer)
    if (
        not positions
        and plan.get("action") in ("long", "short")
        and signal_time
        and signal_time > int(state.get("last_signal_time") or 0)
        and fresh
        and session_live
    ):
        fut_side = "buy" if plan["action"] == "long" else "sell"
        px = _fill_price(fut_side, bid, offer, last or None)
        lots = int(plan.get("planned_lots") or 0)
        if not px or lots <= 0:
            _log(state, "сигнал есть, но нет bid/ask или лотов — жду сессию")
        elif lots * go > equity:
            _log(state, f"ГО {lots * go:.0f} больше equity {equity:.0f}")
        else:
            _paper_fill(
                secid=secid,
                side=fut_side,
                qty=lots,
                price=float(px),
                fee=fee_one * lots,
                margin=go,
                kind="future",
            )
            opt_note = "без опционов"
            overlay = plan.get("option")
            if overlay:
                try:
                    oq = _quote_option(client, str(overlay["kind"]), float(overlay["strike"]))
                except Exception as exc:  # noqa: BLE001
                    oq = None
                    opt_note = f"опцион недоступен: {exc}"
                if oq:
                    opx = _fill_price("buy", oq.get("bid"), oq.get("offer"), oq.get("last"))
                    qty = int(overlay.get("qty") or 0)
                    if opx and qty > 0 and opx * qty <= max(equity - lots * go, 0):
                        _paper_fill(
                            secid=str(oq["secid"]),
                            side="buy",
                            qty=qty,
                            price=float(opx),
                            kind="option",
                        )
                        opt_note = f"{oq['kind']} {oq['secid']} ×{qty} @ {opx:.0f}"
                    else:
                        opt_note = "опцион без цены или не хватает free"
            stop = float(px) - STOP_PTS if plan["action"] == "long" else float(px) + STOP_PTS
            state["open"] = {
                "side": plan["action"],
                "entry": px,
                "stop": stop,
                "lots": lots,
                "signal_time": signal_time,
                "entry_ts": int(time.time()),
                "secid": secid,
            }
            state["last_signal_time"] = signal_time
            _log(state, f"{plan['action']} {lots} {secid} @ {px:.0f} · {opt_note} · стоп {stop:.0f}")
    else:
        wait_msg = plan.get("title") or "жду core 1h"
        if plan.get("regime"):
            wait_msg += f" · {plan['regime'].get('why')}"
        if not fresh and plan.get("action") in ("long", "short"):
            wait_msg = "сигнал устарел или сессия закрыта"
        if state.get("last_action") != wait_msg:
            _log(state, wait_msg)
        else:
            state["updated"] = msk_now().strftime("%Y-%m-%d %H:%M:%S")

    save_state(state)
    marked = paper_book.mark_account(paper_book.load_account(), marks)
    return status_payload(client, state, plan=plan, marked=marked)


def status_payload(
    client: Any | None = None,
    state: dict[str, Any] | None = None,
    plan: dict[str, Any] | None = None,
    marked: dict[str, Any] | None = None,
) -> dict[str, Any]:
    state = state or load_state()
    if marked is None:
        acc = paper_book.load_account()
        marked = paper_book.mark_account(acc, {})
    return {
        "ok": True,
        "enabled": bool(state.get("enabled")),
        "mode": "paper",
        "live_orders": False,
        "account": marked,
        "open": state.get("open"),
        "plan": plan,
        "last_action": state.get("last_action"),
        "last_error": state.get("last_error"),
        "updated": state.get("updated"),
        "log": list(state.get("log") or [])[-12:],
        "note": "Виртуальный счёт 100 000 ₽. Торговля только paper по живым данным MOEX.",
    }


def _loop() -> None:
    from app.main import get_client

    while not _STOP.is_set():
        state = load_state()
        if state.get("enabled"):
            try:
                step(get_client())
                state = load_state()
                state["last_error"] = None
                save_state(state)
            except Exception as exc:  # noqa: BLE001
                state = load_state()
                state["last_error"] = str(exc)
                _log(state, f"ошибка шага: {exc}")
                save_state(state)
        _STOP.wait(POLL_SEC)


def stop_background() -> None:
    _STOP.set()


def start_background() -> None:
    global _THREAD
    if _THREAD and _THREAD.is_alive():
        return
    # First launch: empty 1M legacy book -> 100k virtual account.
    acc = paper_book.load_account()
    if not acc.get("fills") and not acc.get("positions"):
        paper_book.reset_account(paper_book.DEFAULT_CAPITAL)
    state = load_state()
    if not STATE_PATH.exists():
        state["enabled"] = True
        save_state(state)
    elif "enabled" not in state:
        state["enabled"] = True
        save_state(state)
    _STOP.clear()
    _THREAD = threading.Thread(target=_loop, name="combo-trader", daemon=True)
    _THREAD.start()


def set_enabled(enabled: bool) -> dict[str, Any]:
    state = load_state()
    state["enabled"] = bool(enabled)
    _log(state, "автоторговля включена" if enabled else "автоторговля на паузе")
    save_state(state)
    if enabled:
        start_background()
    return state
