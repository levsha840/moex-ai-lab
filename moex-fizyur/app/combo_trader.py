"""Paper trader for the Si FIZ-fade rule. Never sends exchange orders."""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta
from typing import Any

from app.fiz_fade import build_plan, live_payload
from app.indicator import pivot_futoi_snapshots
from app.timeutil import msk_now
from app import paper as paper_book
from app import telegram_notify
from app import trade_journal
from app.paths import data_file

STATE_PATH = data_file("combo_trader.json")
_LOCK = threading.Lock()
_THREAD: threading.Thread | None = None
_STOP = threading.Event()
_MARKET: dict[str, Any] = {"at": 0.0, "data": None}

POLL_SEC = 25
TICKER = "Si"
FRESH_SEC = 15 * 60
MARKET_TTL = 15.0
FEE_FALLBACK = 3.93
GO_FALLBACK = 13218.0


def _empty_state() -> dict[str, Any]:
    return {
        "enabled": True,
        "last_signal_time": "",
        "open": None,
        "plan": None,
        "last_action": "старт виртуального счёта",
        "last_error": None,
        "updated": None,
        "log": [],
        "tg_sent": [],
        "tg_pending": [],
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


def _notify_once(key: str, text: str) -> None:
    """Queue a trade signal once. A Telegram failure must not undo the paper fill."""
    if not key or not text or not telegram_notify.configured():
        return
    state = load_state()
    sent = [str(item) for item in (state.get("tg_sent") or [])]
    pending = [item for item in (state.get("tg_pending") or []) if isinstance(item, dict)]
    if key in sent or any(str(item.get("key") or "") == key for item in pending):
        _flush_notify()
        return
    pending.append({"key": key, "text": text})
    state["tg_pending"] = pending[-20:]
    save_state(state)
    _flush_notify()


def _flush_notify() -> None:
    if not telegram_notify.configured():
        return
    state = load_state()
    sent = [str(item) for item in (state.get("tg_sent") or [])]
    pending = [item for item in (state.get("tg_pending") or []) if isinstance(item, dict)]
    remain: list[dict[str, Any]] = []
    changed = False
    for item in pending:
        key = str(item.get("key") or "")
        text = str(item.get("text") or "")
        if not key or key in sent:
            changed = True
            continue
        if telegram_notify.send(text):
            sent.append(key)
            changed = True
        else:
            remain.append(item)
    if not changed and remain == pending:
        return
    state["tg_sent"] = sent[-40:]
    state["tg_pending"] = remain[-20:]
    save_state(state)


def _log(state: dict[str, Any], msg: str) -> None:
    state["last_action"] = msg
    state["updated"] = msk_now().strftime("%Y-%m-%d %H:%M:%S")
    log = list(state.get("log") or [])
    log.append({"ts": state["updated"], "msg": msg})
    state["log"] = log[-40:]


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
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    def mutate(acc: dict[str, Any]) -> dict[str, Any]:
        return paper_book.apply_fill(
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

    acc = paper_book.update_account(mutate)
    fill = (acc.get("fills") or [{}])[-1]
    trade_journal.record_fill(
        ticker=TICKER,
        secid=secid,
        side=side,
        qty=qty,
        price=price,
        fee=fee,
        stepprice=1.0,
        realized=float(fill.get("realized") or 0),
        context=context,
    )
    return acc


def _expiry(sec: dict[str, Any]) -> str | None:
    raw = str(sec.get("LASTTRADEDATE") or "")[:10]
    return raw or None


def _snapshot_fresh(signal_time: str) -> bool:
    if not signal_time:
        return False
    try:
        stamp = datetime.strptime(signal_time[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    age = (msk_now().replace(tzinfo=None) - stamp).total_seconds()
    return 0 <= age <= FRESH_SEC


def _open_side(state: dict[str, Any], positions: list[dict[str, Any]]) -> str | None:
    if not positions:
        return None
    qty = int(positions[0].get("qty") or 0)
    if qty > 0:
        return "long"
    if qty < 0:
        return "short"
    open_pos = state.get("open") or {}
    side = str(open_pos.get("side") or "")
    return side if side in ("long", "short") else None


def market(client: Any, *, force: bool = False) -> dict[str, Any]:
    now = time.monotonic()
    cached = _MARKET.get("data")
    if not force and cached and now - float(_MARKET.get("at") or 0) < MARKET_TTL:
        return cached

    secid = client.front_contract(TICKER)
    snap = client.contract_snapshot(secid)
    md = snap.get("marketdata") or {}
    sec = snap.get("security") or {}
    last = float(md.get("LAST") or 0)
    bid = float(md.get("BID") or 0) or None
    offer = float(md.get("OFFER") or 0) or None
    go = float(sec.get("INITIALMARGIN") or 0) or GO_FALLBACK
    fee_one = float(sec.get("BUYSELLFEE") or 0) or FEE_FALLBACK
    till = msk_now().date()
    # Need ~12 FUTOI snaps (~60m). Prefer today; add the previous calendar day only if short.
    futoi = client.futoi(ticker=TICKER, from_date=till.isoformat(), till_date=till.isoformat())
    snaps = pivot_futoi_snapshots(futoi)
    if len(snaps) < 14:
        prev = (till - timedelta(days=1)).isoformat()
        older = client.futoi(ticker=TICKER, from_date=prev, till_date=prev)
        snaps = pivot_futoi_snapshots(older + futoi)
    data = {
        "secid": secid,
        "last": last or None,
        "bid": bid,
        "offer": offer,
        "go": go,
        "fee_one": fee_one,
        "expiry": _expiry(sec),
        "today": till,
        "snaps": snaps,
    }
    _MARKET["at"] = now
    _MARKET["data"] = data
    return data


def _marked(client: Any, mkt: dict[str, Any]) -> dict[str, Any]:
    acc = paper_book.load_account()
    return paper_book.mark_account(acc, paper_book.quote_marks(client, acc, _marks(mkt)))


def _marks(mkt: dict[str, Any]) -> dict[str, Any]:
    return {
        mkt["secid"]: {
            "last": mkt.get("last"),
            "bid": mkt.get("bid"),
            "offer": mkt.get("offer"),
            "stepprice": 1.0,
            "initial_margin": mkt.get("go"),
        }
    }


def plan_now(client: Any, *, force: bool = False) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    state = load_state()
    acc = paper_book.load_account()
    mkt = market(client, force=force)
    marked = paper_book.mark_account(acc, paper_book.quote_marks(client, acc, _marks(mkt)))
    positions = paper_book.own_positions(marked, TICKER)
    plan = build_plan(
        mkt["snaps"],
        today=mkt["today"],
        expiry=mkt.get("expiry"),
        equity=float(marked["equity"]),
        go=float(mkt["go"]),
        open_side=_open_side(state, positions),
        free=float(marked.get("free") or 0),
    )
    plan["secid"] = mkt["secid"]
    plan["last"] = mkt.get("last")
    plan["bid"] = mkt.get("bid")
    plan["offer"] = mkt.get("offer")
    plan["fee_one"] = mkt.get("fee_one")
    state["plan"] = plan
    save_state(state)
    return plan, mkt, marked


def _close_all(client: Any, reason: str, fee_one: float, context: dict[str, Any] | None = None) -> str:
    acc = paper_book.load_account()
    notes = []
    for secid, pos in list((acc.get("positions") or {}).items()):
        if str(pos.get("ticker") or "") != TICKER and not str(secid).startswith(TICKER):
            continue
        qty = abs(int(pos.get("qty") or 0))
        if qty <= 0:
            continue
        side = "sell" if int(pos["qty"]) > 0 else "buy"
        snap = client.contract_snapshot(secid)
        md = snap.get("marketdata") or {}
        bid = float(md.get("BID") or 0) or None
        offer = float(md.get("OFFER") or 0) or None
        last = float(md.get("LAST") or pos.get("avg") or 0) or None
        px = _fill_price(side, bid, offer, last)
        if not px:
            notes.append(f"{secid}: нет цены")
            continue
        fill_ctx = dict(context or {})
        fill_ctx.update({"reason": reason, "bid": bid, "offer": offer, "last": last, "source": fill_ctx.get("source") or "auto"})
        fill_ctx["mid"] = trade_journal.market_context({}, {"bid": bid, "offer": offer, "last": last}, reason=reason, source="auto").get("mid")
        _paper_fill(secid=secid, side=side, qty=qty, price=float(px), fee=fee_one * qty, kind="future", context=fill_ctx)
        notes.append(f"{side} {qty} {secid} @ {px:.0f}")
    return reason + (": " + ", ".join(notes) if notes else "")


def _enter(state: dict[str, Any], plan: dict[str, Any], mkt: dict[str, Any], equity: float, free: float) -> str | None:
    signal_time = str(plan.get("systime") or plan.get("snapshot_time") or "")
    if plan.get("action") not in ("long", "short"):
        return None
    if not signal_time or signal_time == str(state.get("last_signal_time") or ""):
        return None
    if not _snapshot_fresh(signal_time):
        return "сигнал устарел"
    if not (mkt.get("bid") and mkt.get("offer")):
        return "сигнал есть, сессия без bid/ask"
    fut_side = "buy" if plan["action"] == "long" else "sell"
    px = _fill_price(fut_side, mkt.get("bid"), mkt.get("offer"), mkt.get("last"))
    lots = int(plan.get("planned_lots") or 0)
    go = float(mkt.get("go") or 0)
    if not px or lots <= 0:
        return "сигнал есть, но нет bid/ask или лотов"
    if lots * go > free:
        return f"ГО {lots * go:.0f} больше свободного equity {free:.0f}"
    fee_one = float(mkt.get("fee_one") or FEE_FALLBACK)
    _paper_fill(
        secid=str(mkt["secid"]),
        side=fut_side,
        qty=lots,
        price=float(px),
        fee=fee_one * lots,
        margin=go,
        kind="future",
        context=trade_journal.market_context(plan, mkt, reason=str(plan.get("reason") or "вход"), source="auto", equity=equity, free=free),
    )
    state["open"] = {
        "side": plan["action"],
        "entry": px,
        "lots": lots,
        "signal_time": signal_time,
        "entry_ts": int(time.time()),
        "secid": mkt["secid"],
    }
    state["last_signal_time"] = signal_time
    return f"{plan['action']} {lots} {mkt['secid']} @ {px:.0f} · {plan.get('reason')}"


def step(client: Any) -> dict[str, Any]:
    state = load_state()
    plan, mkt, marked = plan_now(client, force=True)
    state = load_state()
    positions = paper_book.own_positions(marked, TICKER)
    open_pos = state.get("open")
    if positions:
        held = positions[0]
        trade_journal.watch_price(
            ticker=TICKER,
            secid=str(held.get("secid") or mkt.get("secid") or ""),
            price=float(held.get("last") or mkt.get("last") or 0) or None,
            stepprice=float(held.get("stepprice") or 1),
        )

    if not state.get("enabled"):
        return status_payload(client, state, plan=plan, marked=marked)

    held_secid = str((open_pos or {}).get("secid") or (positions[0].get("secid") if positions else "") or "")
    exit_ctx = trade_journal.market_context(plan, mkt, reason="выход", source="auto")
    if positions and held_secid and held_secid != str(mkt["secid"]):
        held_side = str((open_pos or {}).get("side") or "")
        msg = _close_all(client, "смена контракта", float(mkt.get("fee_one") or FEE_FALLBACK), exit_ctx)
        state["open"] = None
        state["last_signal_time"] = str(plan.get("systime") or plan.get("snapshot_time") or state.get("last_signal_time") or "")
        _log(state, msg)
        save_state(state)
        _notify_once(
            f"exit:{held_secid}:{state['last_signal_time']}:roll",
            telegram_notify.exit_text(msg, secid=held_secid, side=held_side),
        )
        return status_payload(client, state, plan=plan, marked=_marked(client, mkt))

    if positions and plan.get("action") == "exit":
        held_side = str((open_pos or {}).get("side") or _open_side(state, positions) or "")
        msg = _close_all(client, str(plan.get("reason") or "выход"), float(mkt.get("fee_one") or FEE_FALLBACK), exit_ctx)
        state["open"] = None
        state["last_signal_time"] = str(plan.get("systime") or plan.get("snapshot_time") or state.get("last_signal_time") or "")
        _log(state, msg)
        save_state(state)
        _notify_once(
            f"exit:{held_secid}:{state['last_signal_time']}",
            telegram_notify.exit_text(msg, secid=held_secid or str(mkt.get("secid") or ""), side=held_side),
        )
        return status_payload(client, state, plan=plan, marked=_marked(client, mkt))

    if positions:
        if not open_pos:
            side = _open_side(state, positions)
            state["open"] = {
                "side": side,
                "entry": positions[0].get("avg"),
                "lots": abs(int(positions[0].get("qty") or 0)),
                "secid": positions[0].get("secid") or mkt["secid"],
                "signal_time": state.get("last_signal_time") or "",
            }
        state["updated"] = msk_now().strftime("%Y-%m-%d %H:%M:%S")
        save_state(state)
        return status_payload(client, state, plan=plan, marked=marked)

    entered = _enter(state, plan, mkt, float(marked["equity"]), float(marked.get("free") or marked["equity"]))
    opened_now = bool(entered and entered.startswith(("long", "short")))
    if opened_now:
        _log(state, entered)
    else:
        if entered and plan.get("action") in ("long", "short"):
            trade_journal.note_skip(
                ticker=TICKER,
                signal_time=str(plan.get("systime") or plan.get("snapshot_time") or ""),
                reason=entered,
                plan=plan,
            )
        wait_msg = entered or str(plan.get("reason") or "жду закрытие физиков")
        if state.get("last_action") != wait_msg:
            _log(state, wait_msg)
        else:
            state["updated"] = msk_now().strftime("%Y-%m-%d %H:%M:%S")
    save_state(state)
    if opened_now:
        opened = state.get("open") or {}
        _notify_once(
            f"entry:{opened.get('signal_time') or ''}:{opened.get('side') or ''}",
            telegram_notify.entry_text(
                plan,
                lots=int(opened.get("lots") or 0),
                price=float(opened.get("entry") or 0),
                secid=str(opened.get("secid") or mkt.get("secid") or ""),
            ),
        )
    marked = _marked(client, mkt)
    return status_payload(client, state, plan=plan, marked=marked)


def take_signal(client: Any) -> dict[str, Any]:
    """Manual paper entry of the current fade signal. Still never sends a live order."""
    plan, mkt, marked = plan_now(client, force=True)
    state = load_state()
    positions = paper_book.own_positions(marked, TICKER)
    if positions:
        raise ValueError("позиция уже открыта")
    if not plan.get("can_take"):
        raise ValueError(str(plan.get("reason") or "сигнала нет"))
    entered = _enter(state, plan, mkt, float(marked["equity"]), float(marked.get("free") or marked["equity"]))
    if not entered or not entered.startswith(("long", "short")):
        raise ValueError(entered or "сигнал нельзя взять")
    _log(state, "вручную · " + entered)
    save_state(state)
    opened = state.get("open") or {}
    _notify_once(
        f"entry:{opened.get('signal_time') or ''}:{opened.get('side') or ''}",
        telegram_notify.entry_text(
            plan,
            lots=int(opened.get("lots") or 0),
            price=float(opened.get("entry") or 0),
            secid=str(opened.get("secid") or mkt.get("secid") or ""),
        ),
    )
    marked = _marked(client, mkt)
    return status_payload(client, state, plan=plan, marked=marked)


def live_signal(client: Any, ticker: str = "Si") -> dict[str, Any]:
    if ticker != TICKER:
        payload = live_payload(build_plan([]))
        payload["ok"] = True
        payload["can_take"] = False
        payload["reason"] = "правило фейда сейчас только для Si"
        payload["title"] = "только Si"
        payload["ticker"] = ticker
        return payload
    plan, _mkt, _marked = plan_now(client)
    payload = live_payload(plan)
    payload["ticker"] = ticker
    return payload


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
    if plan is None:
        plan = state.get("plan")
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
        "telegram": telegram_notify.configured(),
        "updated": state.get("updated"),
        "log": list(state.get("log") or [])[-12:],
        "note": "Общий виртуальный счёт Si, BT, SV, BR, RI, SR, OJ, FF и GD. Paper по фейду закрытия физиков. Заявка на биржу не уходит.",
    }


def _loop() -> None:
    from app.main import get_client

    while not _STOP.is_set():
        state = load_state()
        if state.get("enabled"):
            try:
                _flush_notify()
                step(get_client())
                state = load_state()
                state["last_error"] = None
                save_state(state)
            except Exception as exc:  # noqa: BLE001
                state = load_state()
                state["last_error"] = str(exc)
                _log(state, f"ошибка шага: {exc}")
                save_state(state)
        else:
            try:
                plan_now(get_client())
            except Exception as exc:  # noqa: BLE001
                state = load_state()
                state["last_error"] = str(exc)
                save_state(state)
        _STOP.wait(POLL_SEC)


def stop_background() -> None:
    _STOP.set()


def start_background() -> None:
    global _THREAD
    if _THREAD and _THREAD.is_alive():
        return
    acc = paper_book.load_account()
    if not acc.get("fills") and not acc.get("positions") and not paper_book.STORE.exists():
        paper_book.reset_account(paper_book.DEFAULT_CAPITAL)
    state = load_state()
    if not STATE_PATH.exists():
        state["enabled"] = True
        save_state(state)
    elif "enabled" not in state:
        state["enabled"] = True
        save_state(state)
    _STOP.clear()
    try:
        _flush_notify()
    except Exception:
        pass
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


def reset_forward(capital: float | None = None) -> dict[str, Any]:
    """Flat paper book + clear trader state for a clean forward window."""
    global _MARKET
    start = float(capital if capital is not None else paper_book.DEFAULT_CAPITAL)
    paper_book.reset_account(start)
    state = _empty_state()
    state["enabled"] = True
    state["last_action"] = "forward: сброс paper, правило fiz_fade_60m"
    state["updated"] = msk_now().strftime("%Y-%m-%d %H:%M:%S")
    state["log"] = [{"ts": state["updated"], "msg": state["last_action"]}]
    state["plan"] = None
    save_state(state)
    _MARKET = {"at": 0.0, "data": None}
    start_background()
    return state
