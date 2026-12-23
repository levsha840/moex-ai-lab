"""Seven-day market path around a paper trade. Observation only."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from app.paths import data_file
from app.timeutil import MSK

WINDOW = timedelta(days=7)
INTERVAL = 10
STORE_NAME = "trade_week.json"
REFRESH_SEC = 10 * 60
COVER_SLACK_DAYS = 3.0

_LOCK = threading.RLock()
_THREAD: threading.Thread | None = None
_STOP = threading.Event()


def store_path():
    return data_file(STORE_NAME)


def card_key(secid: str, entry_ts: str | None, exit_ts: str | None = None) -> str:
    return f"{secid}|{entry_ts or ''}|{exit_ts or 'open'}"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _read() -> dict[str, Any]:
    path = store_path()
    if not path.exists():
        return {"cards": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"cards": {}}
    if not isinstance(data, dict):
        return {"cards": {}}
    cards = data.get("cards")
    if not isinstance(cards, dict):
        data["cards"] = {}
    return data


def _write(data: dict[str, Any]) -> None:
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load_cards() -> dict[str, Any]:
    with _LOCK:
        cards = _read().get("cards") or {}
        return dict(cards)


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    raw = str(value).strip()
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = datetime.strptime(raw[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(MSK).replace(tzinfo=None)


def _bar_time(row: dict[str, Any]) -> datetime | None:
    raw = str(row.get("begin") or row.get("time") or "")[:19]
    if len(raw) < 16:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _bars(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for row in rows:
        moment = _bar_time(row)
        if moment is None:
            continue
        try:
            out.append(
                {
                    "t": moment,
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                }
            )
        except (KeyError, TypeError, ValueError):
            continue
    out.sort(key=lambda item: item["t"])
    return out


def _rub(side: str, qty: int, step: float, move: float) -> float:
    direction = 1 if side == "long" else -1
    return round(direction * abs(int(qty)) * float(move) * float(step), 2)


def _empty(note: str) -> dict[str, Any]:
    return {
        "ok": False,
        "complete": False,
        "watching": False,
        "net_rub": None,
        "best_rub": None,
        "worst_rub": None,
        "from_px": None,
        "to_px": None,
        "bars": 0,
        "cover_days": None,
        "note": note,
    }


def pre_path(
    bars: list[dict[str, Any]],
    *,
    entry_ts: str,
    entry_px: float,
    side: str,
    qty: int,
    step: float,
) -> dict[str, Any]:
    entry = _parse_ts(entry_ts)
    if entry is None:
        return _empty("время входа не разобрано")
    start = entry - WINDOW
    window = [bar for bar in bars if start <= bar["t"] < entry]
    if not window:
        return _empty("нет свечей того же контракта за 7 дней до входа")
    first = window[0]
    start_px = first["open"]
    high = max(bar["high"] for bar in window)
    low = min(bar["low"] for bar in window)
    # _rub already flips the sign for a short, so pass the raw price change.
    best = _rub(side, qty, step, (high if side == "long" else low) - start_px)
    worst = _rub(side, qty, step, (low if side == "long" else high) - start_px)
    gap_days = (first["t"] - start).total_seconds() / 86400
    cover_days = round((entry - first["t"]).total_seconds() / 86400, 2)
    complete = gap_days <= COVER_SLACK_DAYS
    note = "7 дней до входа" if complete else "окно до входа короче 7 дней: у контракта нет более ранних свечей"
    return {
        "ok": True,
        "complete": complete,
        "watching": False,
        "net_rub": _rub(side, qty, step, float(entry_px) - start_px),
        "best_rub": best,
        "worst_rub": worst,
        "from_px": start_px,
        "to_px": float(entry_px),
        "bars": len(window),
        "cover_days": cover_days,
        "from_ts": first["t"].strftime("%Y-%m-%d %H:%M:%S"),
        "to_ts": entry.strftime("%Y-%m-%d %H:%M:%S"),
        "note": note,
    }


def post_path(
    bars: list[dict[str, Any]],
    *,
    exit_ts: str,
    exit_px: float,
    side: str,
    qty: int,
    step: float,
    now: datetime | None = None,
) -> dict[str, Any]:
    exit_at = _parse_ts(exit_ts)
    if exit_at is None:
        return _empty("время выхода не разобрано")
    now_msk = (now or _now()).astimezone(MSK).replace(tzinfo=None)
    end = exit_at + WINDOW
    horizon = min(now_msk, end)
    window = [bar for bar in bars if exit_at < bar["t"] <= horizon]
    if not window:
        watching = now_msk < end
        note = "7 дней после выхода ещё наблюдаются" if watching else "нет свечей того же контракта после выхода"
        empty = _empty(note)
        empty["watching"] = watching
        return empty
    last = window[-1]
    high = max(bar["high"] for bar in window)
    low = min(bar["low"] for bar in window)
    anchor = float(exit_px)
    best = _rub(side, qty, step, (high if side == "long" else low) - anchor)
    worst = _rub(side, qty, step, (low if side == "long" else high) - anchor)
    cover_days = round((last["t"] - exit_at).total_seconds() / 86400, 2)
    watching = now_msk < end
    tail_gap = (horizon - last["t"]).total_seconds() / 86400
    ended_early = (not watching) and tail_gap > COVER_SLACK_DAYS
    complete = (not watching) and not ended_early and tail_gap <= COVER_SLACK_DAYS
    if watching:
        note = "7 дней после выхода ещё наблюдаются"
    elif ended_early:
        note = "после выхода контракт закончился раньше 7 дней"
    else:
        note = "7 дней после выхода"
    return {
        "ok": True,
        "complete": complete,
        "watching": watching,
        "net_rub": _rub(side, qty, step, last["close"] - anchor),
        "best_rub": best,
        "worst_rub": worst,
        "from_px": anchor,
        "to_px": last["close"],
        "bars": len(window),
        "cover_days": cover_days,
        "from_ts": exit_at.strftime("%Y-%m-%d %H:%M:%S"),
        "to_ts": last["t"].strftime("%Y-%m-%d %H:%M:%S"),
        "note": note,
    }


def _needs_fetch(saved: dict[str, Any] | None, *, closed: bool, now: datetime) -> bool:
    if not saved:
        return True
    if saved.get("error"):
        stamped = saved.get("updated")
        try:
            updated = datetime.fromisoformat(str(stamped))
        except (TypeError, ValueError):
            return True
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=timezone.utc)
        if (now - updated).total_seconds() < REFRESH_SEC:
            return False
        return True
    pre = saved.get("pre") or {}
    if not pre.get("ok"):
        return True
    if not closed:
        return False
    post = saved.get("post") or {}
    if post.get("complete"):
        return False
    stamped = saved.get("updated")
    if not stamped:
        return True
    try:
        updated = datetime.fromisoformat(str(stamped))
    except ValueError:
        return True
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    return (now - updated).total_seconds() >= REFRESH_SEC or not post.get("ok")


def _fetch_bars(client: Any, secid: str, start: datetime, end: datetime) -> list[dict[str, Any]]:
    from_date = (start.date() - timedelta(days=1)).isoformat()
    till_date = end.date().isoformat()
    rows = client.candles(secid, from_date, till_date, interval=INTERVAL)
    return _bars(rows or [])


def refresh(client: Any, cards: list[dict[str, Any]], *, now: datetime | None = None, force: bool = False) -> dict[str, Any]:
    """Update stored 7-day paths. A candle failure leaves the previous observation."""
    moment = now or _now()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    with _LOCK:
        data = _read()
        stored = data.setdefault("cards", {})
        by_secid: dict[str, list[dict[str, Any]]] = {}
        for card in cards:
            secid = str(card.get("secid") or "")
            if not secid or not card.get("entry_ts"):
                continue
            key = card_key(secid, card.get("entry_ts"), card.get("exit_ts"))
            saved = stored.get(key)
            if force or _needs_fetch(saved, closed=bool(card.get("exit_ts")), now=moment):
                by_secid.setdefault(secid, []).append(card)
        for secid, group in by_secid.items():
            starts = []
            for card in group:
                entry = _parse_ts(card.get("entry_ts"))
                if entry:
                    starts.append(entry - WINDOW)
                exit_at = _parse_ts(card.get("exit_ts"))
                if exit_at:
                    starts.append(exit_at)
            if not starts:
                continue
            start = min(starts)
            end = moment.astimezone(MSK).replace(tzinfo=None)
            try:
                bars = _fetch_bars(client, secid, start, end)
                error = None
            except Exception as exc:  # noqa: BLE001
                bars = []
                error = str(exc)
            for card in group:
                qty = abs(int(card.get("qty") or 0)) or 1
                step = float(card.get("stepprice") or 1) or 1.0
                side = str(card.get("side") or "long")
                key = card_key(secid, card.get("entry_ts"), card.get("exit_ts"))
                previous = stored.get(key) or {}
                if error:
                    stored[key] = {
                        **previous,
                        "secid": secid,
                        "ticker": card.get("ticker"),
                        "updated": moment.isoformat(timespec="seconds"),
                        "error": error,
                        "pre": previous.get("pre") or _empty("свечи не загрузились"),
                        "post": previous.get("post"),
                    }
                    continue
                pre = pre_path(
                    bars,
                    entry_ts=str(card.get("entry_ts")),
                    entry_px=float(card.get("entry") or 0),
                    side=side,
                    qty=qty,
                    step=step,
                )
                post = None
                if card.get("exit_ts") and card.get("exit") is not None:
                    post = post_path(
                        bars,
                        exit_ts=str(card.get("exit_ts")),
                        exit_px=float(card.get("exit") or 0),
                        side=side,
                        qty=qty,
                        step=step,
                        now=moment,
                    )
                stored[key] = {
                    "secid": secid,
                    "ticker": card.get("ticker"),
                    "side": side,
                    "entry_ts": card.get("entry_ts"),
                    "exit_ts": card.get("exit_ts"),
                    "updated": moment.isoformat(timespec="seconds"),
                    "pre": pre,
                    "post": post,
                }
        data["updated"] = moment.isoformat(timespec="seconds")
        _write(data)
        return dict(stored)


def attach(card: dict[str, Any], stored: dict[str, Any] | None = None) -> dict[str, Any]:
    row = dict(card)
    saved_all = stored if stored is not None else load_cards()
    key = card_key(str(row.get("secid") or ""), row.get("entry_ts"), row.get("exit_ts"))
    saved = saved_all.get(key)
    if not saved and not row.get("exit_ts"):
        saved = saved_all.get(card_key(str(row.get("secid") or ""), row.get("entry_ts"), None))
    if not saved and row.get("exit_ts"):
        saved = saved_all.get(card_key(str(row.get("secid") or ""), row.get("entry_ts"), None))
    if not saved:
        return row
    if saved.get("pre"):
        row["pre_week"] = saved["pre"]
    if saved.get("post"):
        row["post_week"] = saved["post"]
    return row


def observation_cards(closed: list[dict[str, Any]], opened: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for card in opened:
        rows.append(
            {
                "ticker": card.get("ticker"),
                "secid": card.get("secid"),
                "side": card.get("side"),
                "qty": card.get("qty"),
                "entry": card.get("entry"),
                "entry_ts": card.get("entry_ts"),
                "stepprice": card.get("stepprice"),
            }
        )
    for card in closed:
        rows.append(
            {
                "ticker": card.get("ticker"),
                "secid": card.get("secid"),
                "side": card.get("side"),
                "qty": card.get("qty"),
                "entry": card.get("entry"),
                "exit": card.get("exit"),
                "entry_ts": card.get("entry_ts"),
                "exit_ts": card.get("exit_ts"),
                "stepprice": card.get("stepprice"),
            }
        )
    return rows


def _loop() -> None:
    from app.main import get_client
    from app import trade_analysis

    while not _STOP.is_set():
        try:
            client = get_client()
            trade_analysis.refresh_week(client)
            trade_analysis.trade_journal.rebuild_paths(client)
        except Exception:  # noqa: BLE001
            pass
        _STOP.wait(REFRESH_SEC)


def start_background() -> None:
    global _THREAD
    if _THREAD and _THREAD.is_alive():
        return
    _STOP.clear()
    _THREAD = threading.Thread(target=_loop, name="trade-week", daemon=True)
    _THREAD.start()


def stop_background() -> None:
    _STOP.set()
