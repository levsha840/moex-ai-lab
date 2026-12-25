"""Paper traders for the OJ, FF and GD FIZ-follow rules. Never sends exchange orders."""
from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any

from app.fiz_fade import EXPIRY_SKIP_DAYS, trading_days_left
from app.follow_fade import build_plan, live_payload, spec_for
from app.indicator import pivot_futoi_snapshots
from app.timeutil import msk_now
from app import paper as paper_book
from app import telegram_notify
from app import trade_journal
from app.paths import data_file

POLL_SEC = 25
FRESH_SEC = 15 * 60
MARKET_TTL = 15.0
ACCOUNT_NOTE = (
    "Общий виртуальный счёт Si, BT, SV, BR, RI, SR, OJ, FF и GD. "
    "Paper по правилам терминала. Заявка на биржу не уходит."
)

TRADER_SPECS: dict[str, dict[str, Any]] = {
    "OJ": {
        "oi_asset": "ORANGE",
        "fee": 1.38,
        "go": 1958.47,
        "step": 8204.58,
        "fallback": "OJF7",
        "price_decimals": 3,
    },
    "FF": {
        "oi_asset": "TTF",
        "fee": 0.76,
        "go": 2484.81,
        "step": 87.608,
        "fallback": "FFF7",
        "price_decimals": 3,
    },
    "GD": {
        "oi_asset": "GOLD",
        "fee": 40.1,
        "go": 24044.36,
        "step": 82.0458,
        "fallback": "GDH7",
        "price_decimals": 1,
    },
}


class FollowTrader:
    def __init__(self, ticker: str) -> None:
        self.ticker = ticker
        self.rule = spec_for(ticker)
        cfg = TRADER_SPECS[ticker]
        self.oi_asset = str(cfg["oi_asset"])
        self.fee_fallback = float(cfg["fee"])
        self.go_fallback = float(cfg["go"])
        self.step_fallback = float(cfg["step"])
        self.fallback_secid = str(cfg["fallback"])
        self.price_decimals = int(cfg["price_decimals"])
        self.state_path = data_file(f"{ticker.lower()}_trader.json")
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.stop = threading.Event()
        self.market_cache: dict[str, Any] = {"at": 0.0, "data": None}

    def ruble_step(self, stepprice: float, minstep: float) -> float:
        step = float(stepprice or 0)
        tick = float(minstep or 0)
        if step <= 0 or tick <= 0:
            return self.step_fallback
        return step / tick

    def _empty_state(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "last_signal_time": "",
            "open": None,
            "plan": None,
            "last_action": f"старт виртуального счёта {self.ticker}",
            "last_error": None,
            "updated": None,
            "log": [],
            "tg_sent": [],
            "tg_pending": [],
        }

    def load_state(self) -> dict[str, Any]:
        with self.lock:
            if not self.state_path.exists():
                return self._empty_state()
            try:
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return self._empty_state()
            base = self._empty_state()
            base.update(data)
            return base

    def save_state(self, state: dict[str, Any]) -> None:
        with self.lock:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    def load_account(self) -> dict[str, Any]:
        return paper_book.load_account()

    def tradable_contract(self, client: Any, on_date: str | None = None) -> str:
        day = on_date or msk_now().date().isoformat()
        today = msk_now().date() if on_date is None else date.fromisoformat(day)
        chosen = None
        for row in client.list_contracts(self.ticker):
            secid = str(row.get("SECID") or "")
            if len(secid) != 4 or not secid.startswith(self.ticker):
                continue
            last = str(row.get("LASTTRADEDATE") or "")[:10]
            if not last:
                continue
            try:
                expiry = date.fromisoformat(last)
            except ValueError:
                continue
            if trading_days_left(today, expiry) > EXPIRY_SKIP_DAYS:
                chosen = secid
                break
        if not chosen:
            raise RuntimeError(f"нет контракта {self.ticker} дальше 5 торговых дней")
        return chosen

    def _notify_once(self, key: str, text: str) -> None:
        if not key or not text or not telegram_notify.configured():
            return
        state = self.load_state()
        sent = [str(item) for item in (state.get("tg_sent") or [])]
        pending = [item for item in (state.get("tg_pending") or []) if isinstance(item, dict)]
        if key in sent or any(str(item.get("key") or "") == key for item in pending):
            self._flush_notify()
            return
        pending.append({"key": key, "text": text})
        state["tg_pending"] = pending[-20:]
        self.save_state(state)
        self._flush_notify()

    def _flush_notify(self) -> None:
        state = self.load_state()
        pending = [item for item in (state.get("tg_pending") or []) if isinstance(item, dict)]
        if not pending:
            return
        sent = [str(item) for item in (state.get("tg_sent") or [])]
        left = []
        for item in pending:
            key = str(item.get("key") or "")
            text = str(item.get("text") or "")
            if not key or key in sent:
                continue
            if telegram_notify.send(text):
                sent.append(key)
            else:
                left.append(item)
        state["tg_sent"] = sent[-40:]
        state["tg_pending"] = left[-20:]
        self.save_state(state)

    def _log(self, state: dict[str, Any], msg: str) -> None:
        log = list(state.get("log") or [])
        log.append({"ts": msk_now().strftime("%Y-%m-%d %H:%M:%S"), "msg": msg})
        state["log"] = log[-40:]
        state["last_action"] = msg
        state["updated"] = msk_now().strftime("%Y-%m-%d %H:%M:%S")

    def _fill_price(self, side: str, bid: float | None, offer: float | None, last: float | None) -> float | None:
        if side == "buy":
            return offer or last or bid
        return bid or last or offer

    def _px(self, price: float) -> str:
        return f"{float(price):.{self.price_decimals}f}"

    def _paper_fill(
        self,
        *,
        secid: str,
        side: str,
        qty: int,
        price: float,
        fee: float,
        margin: float,
        stepprice: float,
        context: dict[str, Any] | None = None,
    ) -> None:
        def mutate(acc: dict[str, Any]) -> dict[str, Any]:
            return paper_book.apply_fill(
                acc,
                secid=secid,
                ticker=self.ticker,
                side=side,
                qty=qty,
                price=price,
                stepprice=stepprice,
                fee=fee,
                initial_margin=margin,
                kind="future",
            )

        acc = paper_book.update_account(mutate)
        fill = (acc.get("fills") or [{}])[-1]
        trade_journal.record_fill(
            ticker=self.ticker,
            secid=secid,
            side=side,
            qty=qty,
            price=price,
            fee=fee,
            stepprice=stepprice,
            realized=float(fill.get("realized") or 0),
            context=context,
        )

    def _expiry(self, sec: dict[str, Any]) -> str | None:
        raw = str(sec.get("LASTTRADEDATE") or "")[:10]
        return raw or None

    def _snapshot_fresh(self, signal_time: str) -> bool:
        if not signal_time:
            return False
        try:
            stamp = datetime.strptime(signal_time[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return False
        age = (msk_now().replace(tzinfo=None) - stamp).total_seconds()
        return 0 <= age <= FRESH_SEC

    def _open_side(self, state: dict[str, Any], positions: list[dict[str, Any]]) -> str | None:
        if not positions:
            return None
        qty = int(positions[0].get("qty") or 0)
        if qty > 0:
            return "long"
        if qty < 0:
            return "short"
        side = str((state.get("open") or {}).get("side") or "")
        return side if side in ("long", "short") else None

    def market(self, client: Any, *, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        cached = self.market_cache.get("data")
        if not force and cached and now - float(self.market_cache.get("at") or 0) < MARKET_TTL:
            return cached
        till = msk_now().date()
        secid = self.tradable_contract(client, till.isoformat())
        snap = client.contract_snapshot(secid)
        md = snap.get("marketdata") or {}
        sec = snap.get("security") or {}
        last = float(md.get("LAST") or 0)
        bid = float(md.get("BID") or 0) or None
        offer = float(md.get("OFFER") or 0) or None
        go = float(sec.get("INITIALMARGIN") or 0) or self.go_fallback
        fee_one = float(sec.get("BUYSELLFEE") or 0) or self.fee_fallback
        step = self.ruble_step(float(sec.get("STEPPRICE") or 0), float(sec.get("MINSTEP") or 0))
        futoi = client.futoi(ticker=self.ticker, from_date=till.isoformat(), till_date=till.isoformat())
        snaps = pivot_futoi_snapshots(futoi)
        if len(snaps) < 14:
            prev = (till - timedelta(days=1)).isoformat()
            older = client.futoi(ticker=self.ticker, from_date=prev, till_date=prev)
            snaps = pivot_futoi_snapshots(older + futoi)
        data = {
            "secid": secid,
            "last": last or None,
            "bid": bid,
            "offer": offer,
            "go": go,
            "fee_one": fee_one,
            "stepprice": step,
            "expiry": self._expiry(sec),
            "today": till,
            "snaps": snaps,
        }
        self.market_cache["at"] = now
        self.market_cache["data"] = data
        return data

    def _marks(self, mkt: dict[str, Any]) -> dict[str, Any]:
        return {
            mkt["secid"]: {
                "last": mkt.get("last"),
                "bid": mkt.get("bid"),
                "offer": mkt.get("offer"),
                "stepprice": mkt.get("stepprice") or self.step_fallback,
                "initial_margin": mkt.get("go"),
            }
        }

    def _marked(self, client: Any, mkt: dict[str, Any]) -> dict[str, Any]:
        acc = self.load_account()
        return paper_book.mark_account(acc, paper_book.quote_marks(client, acc, self._marks(mkt)))

    def _outright_positions(self, marked: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            pos
            for pos in paper_book.own_positions(marked, self.ticker)
            if len(str(pos.get("secid") or "")) == 4
        ]

    def plan_now(self, client: Any, *, force: bool = False) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        state = self.load_state()
        mkt = self.market(client, force=force)
        marked = self._marked(client, mkt)
        positions = self._outright_positions(marked)
        plan = build_plan(
            self.rule,
            mkt["snaps"],
            today=mkt["today"],
            expiry=mkt.get("expiry"),
            equity=float(marked["equity"]),
            go=float(mkt["go"]),
            open_side=self._open_side(state, positions),
            free=float(marked.get("free") or 0),
        )
        plan["secid"] = mkt["secid"]
        plan["last"] = mkt.get("last")
        plan["bid"] = mkt.get("bid")
        plan["offer"] = mkt.get("offer")
        plan["fee_one"] = mkt.get("fee_one")
        plan["stepprice"] = mkt.get("stepprice")
        state["plan"] = plan
        self.save_state(state)
        return plan, mkt, marked

    def _close_all(
        self,
        client: Any,
        reason: str,
        fee_one: float,
        stepprice: float,
        context: dict[str, Any] | None = None,
    ) -> str:
        acc = self.load_account()
        notes = []
        for secid, pos in list((acc.get("positions") or {}).items()):
            outright = len(str(secid)) == 4 and str(secid).startswith(self.ticker)
            if str(pos.get("ticker") or "") != self.ticker and not outright:
                continue
            if len(str(secid)) != 4:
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
            px = self._fill_price(side, bid, offer, last)
            if not px:
                notes.append(f"{secid}: нет цены")
                continue
            fill_ctx = dict(context or {})
            fill_ctx.update({"reason": reason, "bid": bid, "offer": offer, "last": last, "source": "auto"})
            self._paper_fill(
                secid=secid,
                side=side,
                qty=qty,
                price=float(px),
                fee=fee_one * qty,
                margin=0,
                stepprice=stepprice,
                context=fill_ctx,
            )
            notes.append(f"{side} {qty} {secid} @ {self._px(px)}")
        return reason + (": " + ", ".join(notes) if notes else "")

    def _enter(
        self,
        state: dict[str, Any],
        plan: dict[str, Any],
        mkt: dict[str, Any],
        equity: float,
        free: float,
    ) -> str | None:
        signal_time = str(plan.get("systime") or plan.get("snapshot_time") or "")
        if plan.get("action") not in ("long", "short"):
            return None
        if not signal_time or signal_time == str(state.get("last_signal_time") or ""):
            return None
        if not self._snapshot_fresh(signal_time):
            return "сигнал устарел"
        if not (mkt.get("bid") and mkt.get("offer")):
            return "сигнал есть, сессия без bid/ask"
        fut_side = "buy" if plan["action"] == "long" else "sell"
        px = self._fill_price(fut_side, mkt.get("bid"), mkt.get("offer"), mkt.get("last"))
        lots = int(plan.get("planned_lots") or 0)
        go = float(mkt.get("go") or 0)
        if not px or lots <= 0:
            return "сигнал есть, но нет bid/ask или лотов"
        if lots * go > free:
            return f"ГО {lots * go:.0f} больше свободного equity {free:.0f}"
        fee_one = float(mkt.get("fee_one") or self.fee_fallback)
        step = float(mkt.get("stepprice") or self.step_fallback)
        self._paper_fill(
            secid=str(mkt["secid"]),
            side=fut_side,
            qty=lots,
            price=float(px),
            fee=fee_one * lots,
            margin=go,
            stepprice=step,
            context=trade_journal.market_context(
                plan, mkt, reason=str(plan.get("reason") or "вход"), source="auto", equity=equity, free=free
            ),
        )
        state["open"] = {
            "side": plan["action"],
            "entry": px,
            "lots": lots,
            "signal_time": signal_time,
            "snapshot_time": str(plan.get("snapshot_time") or ""),
            "entry_ts": int(time.time()),
            "secid": mkt["secid"],
        }
        state["last_signal_time"] = signal_time
        return f"{plan['action']} {lots} {mkt['secid']} @ {self._px(px)} · {plan.get('reason')}"

    def status_payload(
        self,
        state: dict[str, Any] | None = None,
        plan: dict[str, Any] | None = None,
        marked: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        state = state or self.load_state()
        if marked is None:
            marked = paper_book.mark_account(self.load_account(), {})
        if plan is None:
            plan = state.get("plan")
        return {
            "ok": True,
            "enabled": bool(state.get("enabled")),
            "mode": "paper",
            "live_orders": False,
            "ticker": self.ticker,
            "account": marked,
            "open": state.get("open"),
            "plan": plan,
            "last_action": state.get("last_action"),
            "last_error": state.get("last_error"),
            "telegram": telegram_notify.configured(),
            "updated": state.get("updated"),
            "log": list(state.get("log") or [])[-12:],
            "note": ACCOUNT_NOTE,
        }

    def step(self, client: Any) -> dict[str, Any]:
        plan, mkt, marked = self.plan_now(client, force=True)
        state = self.load_state()
        positions = self._outright_positions(marked)
        open_pos = state.get("open")
        if positions:
            held = positions[0]
            trade_journal.watch_price(
                ticker=self.ticker,
                secid=str(held.get("secid") or mkt.get("secid") or ""),
                price=float(held.get("last") or mkt.get("last") or 0) or None,
                stepprice=float(held.get("stepprice") or mkt.get("stepprice") or self.step_fallback),
            )
        if not state.get("enabled"):
            return self.status_payload(state, plan=plan, marked=marked)

        held_secid = str((open_pos or {}).get("secid") or (positions[0].get("secid") if positions else "") or "")
        step_rub = float(mkt.get("stepprice") or self.step_fallback)
        fee = float(mkt.get("fee_one") or self.fee_fallback)
        exit_ctx = trade_journal.market_context(plan, mkt, reason="выход", source="auto")
        prefix = self.ticker.lower()
        if positions and held_secid and held_secid != str(mkt["secid"]):
            held_side = str((open_pos or {}).get("side") or "")
            msg = self._close_all(client, "смена контракта", fee, step_rub, exit_ctx)
            state["open"] = None
            state["last_signal_time"] = str(plan.get("systime") or plan.get("snapshot_time") or state.get("last_signal_time") or "")
            self._log(state, msg)
            self.save_state(state)
            self._notify_once(
                f"{prefix}-exit:{held_secid}:{state['last_signal_time']}:roll",
                telegram_notify.exit_text(msg, secid=held_secid, side=held_side, label=self.ticker),
            )
            return self.status_payload(state, plan=plan, marked=self._marked(client, mkt))

        if positions and plan.get("action") == "exit":
            held_side = str((open_pos or {}).get("side") or self._open_side(state, positions) or "")
            msg = self._close_all(client, str(plan.get("reason") or "выход"), fee, step_rub, exit_ctx)
            state["open"] = None
            state["last_signal_time"] = str(plan.get("systime") or plan.get("snapshot_time") or state.get("last_signal_time") or "")
            self._log(state, msg)
            self.save_state(state)
            self._notify_once(
                f"{prefix}-exit:{held_secid}:{state['last_signal_time']}",
                telegram_notify.exit_text(
                    msg,
                    secid=held_secid or str(mkt.get("secid") or ""),
                    side=held_side,
                    label=self.ticker,
                ),
            )
            return self.status_payload(state, plan=plan, marked=self._marked(client, mkt))

        if positions:
            state["updated"] = msk_now().strftime("%Y-%m-%d %H:%M:%S")
            self.save_state(state)
            return self.status_payload(state, plan=plan, marked=marked)

        entered = self._enter(state, plan, mkt, float(marked["equity"]), float(marked.get("free") or marked["equity"]))
        opened_now = bool(entered and entered.startswith(("long", "short")))
        if opened_now:
            self._log(state, entered)
        else:
            if entered and plan.get("action") in ("long", "short"):
                trade_journal.note_skip(
                    ticker=self.ticker,
                    signal_time=str(plan.get("systime") or plan.get("snapshot_time") or ""),
                    reason=entered,
                    plan=plan,
                )
            wait_msg = entered or str(plan.get("reason") or "жду закрытие физиков")
            if state.get("last_action") != wait_msg:
                self._log(state, wait_msg)
            else:
                state["updated"] = msk_now().strftime("%Y-%m-%d %H:%M:%S")
        self.save_state(state)
        if opened_now:
            opened = state.get("open") or {}
            self._notify_once(
                f"{prefix}-entry:{opened.get('signal_time') or ''}:{opened.get('side') or ''}",
                telegram_notify.entry_text(
                    plan,
                    lots=int(opened.get("lots") or 0),
                    price=float(opened.get("entry") or 0),
                    secid=str(opened.get("secid") or mkt.get("secid") or ""),
                    label=self.ticker,
                ),
            )
        marked = self._marked(client, mkt)
        return self.status_payload(state, plan=plan, marked=marked)

    def take_signal(self, client: Any) -> dict[str, Any]:
        plan, mkt, marked = self.plan_now(client, force=True)
        state = self.load_state()
        if self._outright_positions(marked):
            raise ValueError("позиция уже открыта")
        if not plan.get("can_take"):
            raise ValueError(str(plan.get("reason") or "сигнала нет"))
        entered = self._enter(state, plan, mkt, float(marked["equity"]), float(marked.get("free") or marked["equity"]))
        if not entered or not entered.startswith(("long", "short")):
            raise ValueError(entered or "сигнал нельзя взять")
        self._log(state, "вручную · " + entered)
        self.save_state(state)
        opened = state.get("open") or {}
        self._notify_once(
            f"{self.ticker.lower()}-entry:{opened.get('signal_time') or ''}:{opened.get('side') or ''}",
            telegram_notify.entry_text(
                plan,
                lots=int(opened.get("lots") or 0),
                price=float(opened.get("entry") or 0),
                secid=str(opened.get("secid") or mkt.get("secid") or ""),
                label=self.ticker,
            ),
        )
        marked = self._marked(client, mkt)
        return self.status_payload(state, plan=plan, marked=marked)

    def live_signal(self, client: Any) -> dict[str, Any]:
        plan, _mkt, _marked_acc = self.plan_now(client)
        payload = live_payload(self.rule, plan)
        payload["ticker"] = self.ticker
        return payload

    def _loop(self) -> None:
        from app.main import get_client

        while not self.stop.is_set():
            state = self.load_state()
            if state.get("enabled"):
                try:
                    self._flush_notify()
                    self.step(get_client())
                    state = self.load_state()
                    state["last_error"] = None
                    self.save_state(state)
                except Exception as exc:  # noqa: BLE001
                    state = self.load_state()
                    state["last_error"] = str(exc)
                    self._log(state, f"ошибка шага: {exc}")
                    self.save_state(state)
            else:
                try:
                    self.plan_now(get_client())
                except Exception as exc:  # noqa: BLE001
                    state = self.load_state()
                    state["last_error"] = str(exc)
                    self.save_state(state)
            self.stop.wait(POLL_SEC)

    def start_background(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        acc = self.load_account()
        if not acc.get("fills") and not acc.get("positions") and not paper_book.STORE.exists():
            paper_book.reset_account(paper_book.DEFAULT_CAPITAL)
        state = self.load_state()
        if not self.state_path.exists() or "enabled" not in state:
            state["enabled"] = True
            self.save_state(state)
        self.stop.clear()
        self.thread = threading.Thread(target=self._loop, name=f"{self.ticker.lower()}-trader", daemon=True)
        self.thread.start()

    def stop_background(self) -> None:
        self.stop.set()

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        state = self.load_state()
        state["enabled"] = bool(enabled)
        self._log(state, f"автоторговля {self.ticker} включена" if enabled else f"автоторговля {self.ticker} на паузе")
        self.save_state(state)
        if enabled:
            self.start_background()
        return state


TRADERS = {ticker: FollowTrader(ticker) for ticker in ("OJ", "FF", "GD")}


def trader_for(ticker: str) -> FollowTrader:
    trader = TRADERS.get(ticker)
    if trader is None:
        raise KeyError(ticker)
    return trader


def empty_plan(ticker: str) -> dict[str, Any]:
    return build_plan(spec_for(ticker), [])


def marks_for(ticker: str, snaps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from app.follow_fade import signal_marks

    return signal_marks(spec_for(ticker), snaps)


def live_fallback(ticker: str) -> dict[str, Any]:
    return live_payload(spec_for(ticker), empty_plan(ticker))
