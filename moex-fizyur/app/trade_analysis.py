"""Deep read of paper trade cards. Findings are hypotheses, not rule changes."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Any

from app import paper as paper_book
from app import telegram_notify
from app import trade_journal
from app import trade_week
from app.fiz_fade import trading_days_left
from app.indicator import pivot_futoi_snapshots
from app.paths import data_file
from app.timeutil import msk_now

MSK = timezone(timedelta(hours=3))
TG_STATE = "trade_review_tg.json"
TG_LIMIT = 3900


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
    journaled_ts = set()
    for event in events:
        if event.get("ts"):
            journaled_ts.add((str(event.get("secid") or ""), str(event.get("ts"))[:19]))
        trade = event.get("trade") if isinstance(event.get("trade"), dict) else {}
        for stamp in (trade.get("entry_ts"), trade.get("exit_ts")):
            if stamp:
                journaled_ts.add((str(trade.get("secid") or event.get("secid") or ""), str(stamp)[:19]))
    books: dict[str, list[dict[str, Any]]] = defaultdict(list)
    closed = []
    for fill in account.get("fills") or []:
        key = (
            str(fill.get("secid")),
            str(fill.get("side")),
            int(fill.get("qty") or 0),
            round(float(fill.get("price") or 0), 4),
        )
        stamp = (str(fill.get("secid") or ""), str(fill.get("ts") or "")[:19])
        if key in journaled or stamp in journaled_ts:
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


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _signal_close(trade: dict[str, Any]) -> float | None:
    closes = [abs(v) for v in (_num(trade.get("fiz_long_close")), _num(trade.get("fiz_short_close"))) if v is not None]
    if not closes:
        return None
    return max(closes)


def _enrich(trade: dict[str, Any]) -> dict[str, Any]:
    row = dict(trade)
    step = _num(row.get("stepprice")) or 1.0
    qty = abs(int(row.get("qty") or 0))
    slip = 0.0
    seen_slip = False
    for key in ("entry_slip", "exit_slip"):
        value = _num(row.get(key))
        if value is not None:
            slip += value * qty * step
            seen_slip = True
    row["slip_rub"] = round(slip, 2) if seen_slip else None
    close = _signal_close(row)
    threshold = _num(row.get("threshold"))
    row["signal_close"] = close
    row["signal_ratio"] = round(close / threshold, 3) if close is not None and threshold else None
    mfe = _num(row.get("mfe_rub"))
    give = _num(row.get("giveback_rub"))
    row["giveback_share"] = round(give / mfe, 3) if mfe and mfe > 0 and give is not None else None
    mae = _num(row.get("mae_rub"))
    net = _num(row.get("net_rub")) or 0.0
    row["went_red"] = bool(mae is not None and mae < 0)
    row["red_then_win"] = bool(mae is not None and mae < 0 and net > 0)
    row["green_then_loss"] = bool(mfe is not None and mfe > 0 and net <= 0)
    return row


def _signal_bucket(trade: dict[str, Any]) -> str:
    ratio = _num(trade.get("signal_ratio"))
    if ratio is None:
        return "нет сигнала на карточке"
    if ratio < 1.15:
        return "сигнал у порога"
    return "сигнал сильнее порога"


def _days_bucket(trade: dict[str, Any]) -> str:
    days = _num(trade.get("days_left"))
    if days is None:
        return "срок до экспирации неизвестен"
    if days <= 10:
        return "до экспирации 10 дней и меньше"
    if days <= 30:
        return "до экспирации 11–30 дней"
    return "до экспирации больше 30 дней"


def _reason_bucket(trade: dict[str, Any]) -> str:
    reason = str(trade.get("exit_reason") or "причина выхода не записана").strip()
    return reason[:80] or "причина выхода не записана"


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
    shares = [float(t["giveback_share"]) for t in trades if t.get("giveback_share") is not None]
    slips = [float(t["slip_rub"]) for t in trades if t.get("slip_rub") is not None]
    ratios = [float(t["signal_ratio"]) for t in trades if t.get("signal_ratio") is not None]
    green_then_loss = [t for t in trades if t.get("green_then_loss")]
    red_then_win = [t for t in trades if t.get("red_then_win")]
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
        "median_giveback_share": _median(shares),
        "green_then_loss": len(green_then_loss),
        "red_then_win": len(red_then_win),
        "median_slip_rub": _median(slips),
        "median_signal_ratio": _median(ratios),
        "with_path": sum(1 for t in trades if t.get("mae_rub") is not None),
        "with_signal": sum(1 for t in trades if t.get("signal_ratio") is not None),
    }


def _group(trades: list[dict[str, Any]], key_fn) -> dict[str, Any]:
    grouped: dict[str, list] = defaultdict(list)
    for trade in trades:
        grouped[str(key_fn(trade))].append(trade)
    return {name: _bucket(rows) for name, rows in sorted(grouped.items(), key=lambda item: (-len(item[1]), item[0]))}


def _skip_groups(skips: list[dict[str, Any]]) -> list[dict[str, Any]]:
    counts: dict[str, int] = defaultdict(int)
    for skip in skips:
        reason = str(skip.get("reason") or "причина не записана")
        if "ГО" in reason:
            label = "нет свободного ГО"
        elif "устарел" in reason:
            label = "сигнал устарел"
        else:
            label = reason[:80]
        counts[label] += 1
    return [{"reason": name, "n": n} for name, n in sorted(counts.items(), key=lambda item: (-item[1], item[0]))]


def _findings(
    closed: list[dict[str, Any]],
    open_cards: list[dict[str, Any]],
    skips: list[dict[str, Any]],
    by_ticker: dict[str, Any],
    by_exit: dict[str, Any],
    by_signal: dict[str, Any],
) -> list[dict[str, str]]:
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
    signal_n = sum(1 for t in closed if t.get("signal_ratio") is not None)
    if closed and signal_n < n:
        findings.append(
            {
                "title": "Сигнал ФУТОИ есть не у всех карточек",
                "text": f"Закрытие физиков и порог записаны у {signal_n} из {n} сделок. Без этих полей нельзя отделить слабый вход от обычного.",
            }
        )
    green_loss = [t for t in closed if t.get("green_then_loss")]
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
    red_win = [t for t in closed if t.get("red_then_win")]
    if red_win:
        findings.append(
            {
                "title": "Часть прибыльных сделок сначала уходила в минус",
                "text": (
                    f"Таких карточек {len(red_win)}. Ранний стоп по минусу срезал бы и эти сделки. "
                    "Гипотезу стопа можно проверять только вместе с ними, на обучении и на проверке."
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
    slips = [float(t["slip_rub"]) for t in closed if t.get("slip_rub") is not None]
    if len(slips) >= 2 and median(slips) > 0:
        findings.append(
            {
                "title": "Вход и выход платят спред",
                "text": (
                    f"Медиана отклонения от середины bid/ask {median(slips):.0f} ₽ на сделку. "
                    "Это стоимость исполнения paper, её нужно вычитать до сравнения с гипотезой нового выхода."
                ),
            }
        )
    near = by_signal.get("сигнал у порога") or {}
    strong = by_signal.get("сигнал сильнее порога") or {}
    if near.get("n", 0) >= 3 and strong.get("n", 0) >= 3 and near.get("win") is not None and strong.get("win") is not None:
        if strong["win"] - near["win"] >= 0.15:
            findings.append(
                {
                    "title": "Входы у порога слабее более сильного закрытия",
                    "text": (
                        f"Доля прибыльных у порога {round(near['win'] * 100)}%, у более сильного сигнала {round(strong['win'] * 100)}%. "
                        "Гипотеза: поднять порог входа. Менять правило можно только если обучение и проверка улучшат доход и просадку."
                    ),
                }
            )
    ranked_exits = [
        (name, stats)
        for name, stats in by_exit.items()
        if stats.get("n", 0) >= 2 and name != "исполнение до журнала"
    ]
    if ranked_exits:
        worst_name, worst = min(ranked_exits, key=lambda item: item[1].get("net_rub") or 0)
        if (worst.get("net_rub") or 0) < 0:
            findings.append(
                {
                    "title": "Одна причина выхода собирает минус",
                    "text": (
                        f"Выход «{worst_name}»: {worst['n']} сделок, чистый результат {worst['net_rub']} ₽. "
                        "Это группа для проверки, а не основание сразу менять выход."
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
    findings.extend(_week_findings(closed))
    if not findings:
        findings.append(
            {
                "title": "Отклонений для новой гипотезы пока нет",
                "text": "Журнал пишет карточки. Правило меняется только после обучения и проверки.",
            }
        )
    return findings


def _week_value(trade: dict[str, Any], which: str, field: str = "net_rub") -> float | None:
    block = trade.get(which) or {}
    if not isinstance(block, dict) or not block.get("ok"):
        return None
    return _num(block.get(field))


def _week_summary(closed: list[dict[str, Any]]) -> dict[str, Any]:
    pre = [v for v in (_week_value(t, "pre_week") for t in closed) if v is not None]
    post_done = [
        t for t in closed
        if (t.get("post_week") or {}).get("ok") and (t.get("post_week") or {}).get("complete")
    ]
    post = [v for v in (_week_value(t, "post_week") for t in post_done) if v is not None]
    watching = sum(1 for t in closed if (t.get("post_week") or {}).get("watching"))
    wins = [t for t in closed if float(t.get("net_rub") or 0) > 0]
    losses = [t for t in closed if float(t.get("net_rub") or 0) <= 0]
    win_pre = [v for v in (_week_value(t, "pre_week") for t in wins) if v is not None]
    loss_pre = [v for v in (_week_value(t, "pre_week") for t in losses) if v is not None]
    continued = [v for v in post if v > 0]
    reversed_ = [v for v in post if v < 0]
    return {
        "pre_n": len(pre),
        "pre_complete": sum(1 for t in closed if (t.get("pre_week") or {}).get("complete")),
        "post_n": len(post),
        "post_watching": watching,
        "median_pre_net_rub": _median(pre),
        "median_post_net_rub": _median(post),
        "median_pre_win_rub": _median(win_pre),
        "median_pre_loss_rub": _median(loss_pre),
        "continued_after_exit": len(continued),
        "reversed_after_exit": len(reversed_),
    }


def _week_findings(closed: list[dict[str, Any]]) -> list[dict[str, str]]:
    findings = []
    if not closed:
        return findings
    week = _week_summary(closed)
    pre_n = int(week.get("pre_n") or 0)
    if pre_n == 0:
        findings.append(
            {
                "title": "Окно 7 дней до входа ещё не записано",
                "text": "Разбор ждёт свечи того же контракта. Правила входа и выхода от этого наблюдения не меняются.",
            }
        )
        return findings
    findings.append(
        {
            "title": "Рынок за 7 дней до входа",
            "text": (
                f"Путь до входа есть у {pre_n} из {len(closed)} закрытых карточек, полные 7 дней у {week.get('pre_complete') or 0}. "
                f"Медиана хода в сторону сделки до входа {_rub(week.get('median_pre_net_rub'))}. "
                "Это наблюдение за рынком до входа."
            ),
        }
    )
    win_pre = week.get("median_pre_win_rub")
    loss_pre = week.get("median_pre_loss_rub")
    if win_pre is not None and loss_pre is not None and len(closed) >= 4:
        findings.append(
            {
                "title": "До входа прибыльные и убыточные шли по-разному",
                "text": (
                    f"Медиана 7 дней до входа у прибыльных {_rub(win_pre)}, у убыточных {_rub(loss_pre)}. "
                    "Разницу можно проверять только на новой выборке. Текущие правила остаются."
                ),
            }
        )
    watching = int(week.get("post_watching") or 0)
    post_n = int(week.get("post_n") or 0)
    if watching:
        findings.append(
            {
                "title": "После выхода наблюдение ещё идёт",
                "text": f"У {watching} закрытых карточек 7 дней после выхода ещё не закончились. Итог этого окна появится позже.",
            }
        )
    if post_n:
        findings.append(
            {
                "title": "Рынок за 7 дней после выхода",
                "text": (
                    f"Полное окно после выхода есть у {post_n} " + ("карточки" if post_n == 1 else "карточек") + ". "
                    f"Медиана хода в сторону бывшей сделки {_rub(week.get('median_post_net_rub'))}. "
                    f"После выхода рынок продолжил сторону сделки в {week.get('continued_after_exit') or 0} случаях "
                    f"и развернулся в {week.get('reversed_after_exit') or 0}. "
                    "Это наблюдение за уже закрытой сделкой. Выход остаётся текущим."
                ),
            }
        )
    short = [
        t for t in closed
        if (t.get("pre_week") or {}).get("ok") and not (t.get("pre_week") or {}).get("complete")
    ]
    if short:
        findings.append(
            {
                "title": "У части сделок нет полных 7 дней того же контракта",
                "text": f"Таких карточек {len(short)}. Рядом с экспирацией или у нового контракта окно короче, и его нельзя сравнивать с полными 7 днями.",
            }
        )
    return findings


def refresh_week(client: Any, account: dict[str, Any] | None = None) -> None:
    """Pull same-contract candles and store the 7-day path. Does not trade."""
    account = account or paper_book.load_account()
    trade_journal.seed_legacy(account)
    events = trade_journal.load_events()
    closed = _closed_trades(events)
    legacy = _legacy_fills(account, events)
    journal_keys = {(t.get("secid"), t.get("entry_ts"), t.get("exit_ts")) for t in closed}
    for row in legacy:
        key = (row.get("secid"), row.get("entry_ts"), row.get("exit_ts"))
        if key not in journal_keys:
            closed.append(row)
    opened = list(trade_journal.load_open().values())
    trade_week.refresh(client, trade_week.observation_cards(closed, opened))


def _msk_stamp(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw[:19].replace("T", " ")
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(MSK).strftime("%Y-%m-%d %H:%M:%S")


def _trader_plan(ticker: str) -> dict[str, Any]:
    name = "combo_trader.json" if ticker == "Si" else f"{ticker.lower()}_trader.json"
    path = data_file(name)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    plan = data.get("plan") if isinstance(data, dict) else None
    return plan if isinstance(plan, dict) else {}


def _entry_event(card: dict[str, Any]) -> dict[str, Any] | None:
    secid = str(card.get("secid") or "")
    entry_ts = str(card.get("entry_ts") or "")
    found = None
    for event in trade_journal.load_events():
        if event.get("kind") != "entry" or str(event.get("secid") or "") != secid:
            continue
        if event.get("fiz_long_close") is None and event.get("fiz_short_close") is None:
            continue
        found = event
        if entry_ts and str(event.get("ts") or "")[:16] == entry_ts[:16]:
            return event
    return found


def _copy_signal(card: dict[str, Any], source: dict[str, Any]) -> bool:
    changed = False
    for key in (
        "fiz_long_close",
        "fiz_short_close",
        "d_yur_long",
        "d_yur_short",
        "threshold",
        "exit_threshold",
        "signal_time",
        "rule_id",
    ):
        if card.get(key) in (None, "") and source.get(key) not in (None, ""):
            card[key] = source.get(key)
            changed = True
    return changed


def _expiry_for(card: dict[str, Any], client: Any | None) -> str:
    expiry = str(card.get("expiry") or "")[:10]
    if expiry:
        return expiry
    plan = _trader_plan(str(card.get("ticker") or ""))
    if str(plan.get("secid") or "") == str(card.get("secid") or "") and plan.get("expiry"):
        return str(plan.get("expiry"))[:10]
    if client is None:
        return ""
    try:
        snap = client.contract_snapshot(str(card.get("secid") or ""))
    except Exception:  # noqa: BLE001
        return ""
    sec = snap.get("security") or {}
    return str(sec.get("LASTTRADEDATE") or "")[:10]


def _snaps_until(snaps: list[dict[str, Any]], stamp: str) -> list[dict[str, Any]]:
    if not stamp:
        return snaps
    return [snap for snap in snaps if str(snap.get("time") or snap.get("systime") or "")[:19] <= stamp[:19]]


def _plan_at_entry(card: dict[str, Any], client: Any, expiry: str) -> dict[str, Any] | None:
    ticker = str(card.get("ticker") or "")
    stamp = str(card.get("signal_time") or "") or _msk_stamp(card.get("entry_ts"))
    if not ticker or not stamp or client is None:
        return None
    day = stamp[:10]
    try:
        rows = client.futoi(ticker=ticker, from_date=day, till_date=day)
        snaps = _snaps_until(pivot_futoi_snapshots(rows), stamp)
        if len(snaps) < 2:
            prev = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
            older = client.futoi(ticker=ticker, from_date=prev, till_date=prev)
            snaps = _snaps_until(pivot_futoi_snapshots(list(older) + list(rows)), stamp)
    except Exception:  # noqa: BLE001
        return None
    if not snaps:
        return None
    today = date.fromisoformat(day)
    try:
        if ticker == "Si":
            from app.fiz_fade import build_plan

            return build_plan(snaps, today=today, expiry=expiry or None)
        if ticker == "BT":
            from app.btc_fade import build_plan

            prior: list[dict[str, Any]] = []
            cursor = today
            for _ in range(8):
                cursor = cursor - timedelta(days=1)
                if cursor.weekday() >= 5:
                    continue
                prior.extend(pivot_futoi_snapshots(client.futoi(ticker=ticker, from_date=cursor.isoformat(), till_date=cursor.isoformat())))
            return build_plan(snaps, prior_snaps=prior, today=today, expiry=expiry or None)
        if ticker == "SV":
            from app.sv_fade import build_plan

            return build_plan(snaps, today=today, expiry=expiry or None)
        if ticker == "BR":
            from app.br_fade import build_plan

            return build_plan(snaps, today=today, expiry=expiry or None)
        if ticker == "RI":
            from app.ri_fade import build_plan

            return build_plan(snaps, today=today, expiry=expiry or None)
        if ticker == "SR":
            from app.sr_fade import build_plan

            return build_plan(snaps, today=today, expiry=expiry or None)
        if ticker in ("OJ", "FF", "GD"):
            from app.follow_fade import build_plan, spec_for

            return build_plan(spec_for(ticker), snaps, today=today, expiry=expiry or None)
    except Exception:  # noqa: BLE001
        return None
    return None


def repair_open_cards(client: Any | None = None) -> list[dict[str, Any]]:
    """Fill missing entry signal and show days left as of today, not the entry day."""
    opened = trade_journal.load_open()
    changed: dict[str, dict[str, Any]] = {}
    today = msk_now().date()
    for key, card in opened.items():
        if not isinstance(card, dict):
            continue
        dirty = False
        if card.get("fiz_long_close") is None and card.get("fiz_short_close") is None:
            event = _entry_event(card)
            if event and _copy_signal(card, event):
                dirty = True
        expiry = _expiry_for(card, client)
        if expiry and card.get("expiry") != expiry:
            card["expiry"] = expiry
            dirty = True
        if expiry:
            try:
                left = trading_days_left(today, date.fromisoformat(expiry))
            except ValueError:
                left = None
            if left is not None and card.get("days_left") != left:
                card["days_left"] = left
                dirty = True
        if (card.get("fiz_long_close") is None and card.get("fiz_short_close") is None) and client is not None:
            plan = _plan_at_entry(card, client, expiry)
            if plan and _copy_signal(card, plan):
                dirty = True
        if dirty:
            opened[key] = card
            changed[key] = card
    if changed:
        trade_journal.save_open_cards(changed)
    return list(opened.values())


def build_report(account: dict[str, Any] | None = None, client: Any | None = None) -> dict[str, Any]:
    account = account or paper_book.load_account()
    trade_journal.seed_legacy(account)
    if client is not None:
        try:
            refresh_week(client, account)
        except Exception:  # noqa: BLE001
            pass
        try:
            trade_journal.rebuild_paths(client, account)
        except Exception:  # noqa: BLE001
            pass
    events = trade_journal.load_events()
    closed = [_enrich(row) for row in _closed_trades(events)]
    legacy = _legacy_fills(account, events)
    # Legacy rows fill the gap until the journal has its own closed cards.
    journal_keys = {(t.get("secid"), t.get("entry_ts"), t.get("exit_ts")) for t in closed}
    for row in legacy:
        key = (row.get("secid"), row.get("entry_ts"), row.get("exit_ts"))
        if key not in journal_keys:
            closed.append(_enrich(row))
    closed.sort(key=lambda row: str(row.get("exit_ts") or ""))
    skips = _skips(events)
    opened = repair_open_cards(client)
    stored = trade_week.load_cards()
    closed = [trade_week.attach(row, stored) for row in closed]
    opened = [trade_week.attach(row, stored) for row in opened]
    by_ticker = _group(closed, lambda trade: trade.get("ticker") or "?")
    by_exit = _group(closed, _reason_bucket)
    by_signal = _group(closed, _signal_bucket)
    by_days = _group(closed, _days_bucket)
    by_side = _group(closed, lambda trade: trade.get("side") or "?")
    week = _week_summary(closed)
    return {
        "ok": True,
        "mode": "paper",
        "live_orders": False,
        "rules_changed": False,
        "closed": len(closed),
        "open": len(opened),
        "skips": len(skips),
        "summary": _bucket(closed),
        "week": week,
        "by_ticker": by_ticker,
        "by_exit": by_exit,
        "by_signal": by_signal,
        "by_days": by_days,
        "by_side": by_side,
        "skip_groups": _skip_groups(skips),
        "findings": _findings(closed, opened, skips, by_ticker, by_exit, by_signal),
        "trades": closed[-40:],
        "open_trades": opened,
        "skip_rows": skips[-20:],
        "note": "Разбор paper-сделок: вход, ход внутри сделки, выход и наблюдение 7 дней до входа и 7 дней после выхода. Правила входа и выхода этим отчётом не меняются.",
    }


def _rub(value: Any) -> str:
    if value is None or value == "":
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    sign = "+" if number > 0 else ""
    return f"{sign}{number:.0f} ₽"


def _week_lines(card: dict[str, Any]) -> list[str]:
    lines = []
    pre = card.get("pre_week") or {}
    post = card.get("post_week") or {}
    if pre.get("ok"):
        lines.append(
            f"7 дней до входа: {_rub(pre.get('net_rub'))} · лучшая {_rub(pre.get('best_rub'))} · худшая {_rub(pre.get('worst_rub'))}"
            + ("" if pre.get("complete") else " · окно неполное")
        )
    elif card.get("entry_ts"):
        lines.append(str(pre.get("note") or "7 дней до входа пока нет"))
    if post.get("ok"):
        tail = " · наблюдение ещё идёт" if post.get("watching") else ""
        lines.append(
            f"7 дней после выхода: {_rub(post.get('net_rub'))} · лучшая {_rub(post.get('best_rub'))} · худшая {_rub(post.get('worst_rub'))}{tail}"
        )
    elif card.get("exit_ts"):
        lines.append("7 дней после выхода ещё наблюдаются")
    return lines


def _client():
    from app.main import get_client

    return get_client()


def review_text(report: dict[str, Any] | None = None, closed: dict[str, Any] | None = None) -> str:
    report = report or build_report()
    summary = report.get("summary") or {}
    lines = [
        "Разбор сделок",
        "Правила входа и выхода не меняются.",
        "",
    ]
    if closed:
        side = "лонг" if closed.get("side") == "long" else "шорт" if closed.get("side") == "short" else str(closed.get("side") or "")
        lines.append(f"Закрыта {closed.get('ticker') or ''} {side} {closed.get('secid') or ''}".strip())
        lines.append(
            f"итог {_rub(closed.get('net_rub'))} · худшая {_rub(closed.get('mae_rub'))} · лучшая {_rub(closed.get('mfe_rub'))} · откат {_rub(closed.get('giveback_rub'))}"
        )
        if closed.get("exit_reason"):
            lines.append(f"выход: {closed.get('exit_reason')}")
        signal = closed.get("signal_close")
        threshold = closed.get("threshold")
        if signal is not None:
            lines.append(f"ФУТОИ на входе {signal}" + (f" / порог {threshold}" if threshold is not None else ""))
        lines.extend(_week_lines(closed))
        lines.append("")
    lines.append(
        f"Закрыто {report.get('closed') or 0} · открыто {report.get('open') or 0} · пропусков {report.get('skips') or 0}"
    )
    lines.append(f"чистый результат закрытых {_rub(summary.get('net_rub') or 0)}")
    week = report.get("week") or {}
    if week.get("pre_n"):
        lines.append(
            f"7 дней до входа: медиана {_rub(week.get('median_pre_net_rub'))} по {week.get('pre_n')} карточкам"
        )
    if week.get("post_n"):
        lines.append(
            f"7 дней после выхода: медиана {_rub(week.get('median_post_net_rub'))} по {week.get('post_n')} карточкам"
        )
    elif week.get("post_watching"):
        lines.append(f"7 дней после выхода ещё наблюдаются у {week.get('post_watching')} карточек")
    for finding in report.get("findings") or []:
        title = str(finding.get("title") or "").strip()
        text = str(finding.get("text") or "").strip()
        if title:
            lines.append("")
            lines.append(title)
        if text:
            lines.append(text)
    by_ticker = report.get("by_ticker") or {}
    if by_ticker:
        lines.append("")
        lines.append("По бумагам")
        for ticker, stats in by_ticker.items():
            lines.append(f"{ticker}: {stats.get('n') or 0} сделок, {_rub(stats.get('net_rub'))}")
    for card in report.get("open_trades") or []:
        side = "лонг" if card.get("side") == "long" else "шорт" if card.get("side") == "short" else str(card.get("side") or "")
        lines.append(
            f"открыта {card.get('ticker') or ''} {card.get('secid') or ''} {side}: худшая {_rub(card.get('mae_rub'))}, лучшая {_rub(card.get('mfe_rub'))}"
        )
    lines.append("")
    lines.append("Бумажный счёт. Заявка на биржу не уходит.")
    lines.append(telegram_notify.TERMINAL_URL)
    text = "\n".join(lines).strip()
    if len(text) > TG_LIMIT:
        text = text[: TG_LIMIT - 1].rstrip() + "…"
    return text


def _tg_state() -> dict[str, Any]:
    path = data_file(TG_STATE)
    if not path.exists():
        return {"sent": [], "pending": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"sent": [], "pending": []}
    if not isinstance(data, dict):
        return {"sent": [], "pending": []}
    data.setdefault("sent", [])
    data.setdefault("pending", [])
    return data


def _save_tg_state(state: dict[str, Any]) -> None:
    path = data_file(TG_STATE)
    path.parent.mkdir(parents=True, exist_ok=True)
    state["sent"] = list(state.get("sent") or [])[-80:]
    state["pending"] = list(state.get("pending") or [])[-20:]
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _deliver(key: str, text: str) -> bool:
    state = _tg_state()
    sent = [str(item) for item in state.get("sent") or []]
    pending = [item for item in state.get("pending") or [] if isinstance(item, dict)]
    if key in sent:
        return True
    if not telegram_notify.configured():
        return False
    ok = telegram_notify.send(text)
    pending = [item for item in pending if str(item.get("key") or "") != key]
    if ok:
        sent.append(key)
    else:
        pending.append({"key": key, "text": text})
    state["sent"] = sent
    state["pending"] = pending
    _save_tg_state(state)
    return ok


def flush_review() -> None:
    state = _tg_state()
    pending = [item for item in state.get("pending") or [] if isinstance(item, dict)]
    for item in pending:
        key = str(item.get("key") or "")
        text = str(item.get("text") or "")
        if key and text:
            _deliver(key, text)


def notify_closed(trade: dict[str, Any]) -> None:
    """Send the same review the terminal shows, after a paper trade closes."""
    try:
        flush_review()
        try:
            refresh_week(_client())
        except Exception:  # noqa: BLE001
            pass
        report = build_report()
        shown = trade
        for row in report.get("trades") or []:
            if row.get("secid") == trade.get("secid") and row.get("entry_ts") == trade.get("entry_ts") and row.get("exit_ts") == trade.get("exit_ts"):
                shown = row
                break
        key = f"exit:{trade.get('secid')}:{trade.get('entry_ts')}:{trade.get('exit_ts')}"
        _deliver(key, review_text(report, closed=shown))
    except Exception:  # noqa: BLE001
        return


def publish_review() -> None:
    """Send the current review once per Moscow day, and retry a failed send."""
    try:
        flush_review()
        try:
            refresh_week(_client())
        except Exception:  # noqa: BLE001
            pass
        day = datetime.now(MSK).date().isoformat()
        _deliver(f"review-day:{day}", review_text())
    except Exception:  # noqa: BLE001
        return
