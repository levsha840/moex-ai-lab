"""Follow large player (YUR): futures FUTOI + options FIZ/YUR book."""
from __future__ import annotations

from typing import Any

from app.indicator import _delta_snaps, _i
from app.timeutil import msk_now


def _opt_bias(calls: dict[str, Any] | None, puts: dict[str, Any] | None) -> dict[str, Any]:
    if not calls or not puts:
        return {
            "side": "wait",
            "score": 0,
            "marks": ["нет опционной ведомости ФИЗ/ЮР"],
            "yur_put_net": None,
            "yur_call_net": None,
            "fiz_put_net": None,
            "fiz_call_net": None,
            "date": None,
        }
    y_put = _i(puts.get("yur_net"))
    y_call = _i(calls.get("yur_net"))
    f_put = _i(puts.get("fiz_net"))
    f_call = _i(calls.get("fiz_net"))
    marks: list[str] = []
    score = 0
    # YUR long puts / short calls = pressure or hedge for a lower underlying
    if y_put > 0:
        score -= 2
        marks.append(f"ЮР нетто-лонг путов {y_put:+,}")
    elif y_put < 0:
        score += 2
        marks.append(f"ЮР нетто-шорт путов {y_put:+,}")
    if y_call < 0:
        score -= 1
        marks.append(f"ЮР нетто-шорт коллов {y_call:+,}")
    elif y_call > 0:
        score += 1
        marks.append(f"ЮР нетто-лонг коллов {y_call:+,}")
    if f_put < 0 and y_put > 0:
        marks.append(f"ФИЗ продают путы юрлицам ({f_put:+,})")
    if f_call > 0 and y_call < 0:
        marks.append(f"ФИЗ покупают коллы у юрлиц ({f_call:+,})")
    if score <= -2:
        side = "short"
    elif score >= 2:
        side = "long"
    else:
        side = "wait"
    return {
        "side": side,
        "score": score,
        "marks": marks,
        "yur_put_net": y_put,
        "yur_call_net": y_call,
        "fiz_put_net": f_put,
        "fiz_call_net": f_call,
        "date": puts.get("date") or calls.get("date"),
    }


def _fut_bias(snaps: list[dict[str, Any]]) -> dict[str, Any]:
    empty = {
        "side": "wait",
        "score": 0,
        "marks": ["нет FUTOI"],
        "snapshot": None,
        "flow": None,
        "asof": None,
        "source": "none",
    }
    if not snaps:
        return empty
    deltas = _delta_snaps(snaps)
    last = deltas[-1]
    yur_net = _i(last.get("yur_net"))
    fiz_net = _i(last.get("fiz_net"))
    oi = max(_i(last.get("fiz_long")) + _i(last.get("yur_long")), 1)
    fiz_pct = round(fiz_net / oi * 100, 2)
    d_yl = _i(last.get("d_yur_long"))
    d_ys = _i(last.get("d_yur_short"))
    d_net = d_yl - d_ys  # positive = YUR becoming more long
    yur_acc_short = _i(last.get("yur_short_accounts"))
    yur_short = _i(last.get("yur_short"))
    per_acc = int(yur_short / yur_acc_short) if yur_acc_short else 0

    marks: list[str] = []
    score = 0
    if yur_net < -50_000:
        score -= 3
        marks.append(f"ЮР нетто-шорт фьючерса {yur_net:+,}")
    elif yur_net > 50_000:
        score += 3
        marks.append(f"ЮР нетто-лонг фьючерса {yur_net:+,}")
    else:
        marks.append(f"ЮР нетто почти ноль {yur_net:+,}")

    if d_net <= -5_000:
        score -= 2
        marks.append(f"поток: ЮР усиливают шорт Δnet {d_net:+,}")
    elif d_net >= 5_000:
        score += 2
        marks.append(f"поток: ЮР усиливают лонг Δnet {d_net:+,}")
    else:
        marks.append(f"поток спокойный Δnet {d_net:+,}")

    if per_acc >= 15_000 and yur_net < 0:
        score -= 1
        marks.append(f"концентрация шорта ~{per_acc:,}/счёт ({yur_acc_short} счетов)")
    elif per_acc >= 15_000 and yur_net > 0:
        score += 1
        marks.append(f"концентрация лонга ~{per_acc:,}/счёт")

    if score <= -3:
        side = "short"
    elif score >= 3:
        side = "long"
    else:
        side = "wait"

    return {
        "side": side,
        "score": score,
        "marks": marks,
        "snapshot": {
            "time": last.get("time") or last.get("tradetime"),
            "tradedate": last.get("tradedate"),
            "tradetime": last.get("tradetime"),
            "fiz_net": fiz_net,
            "yur_net": yur_net,
            "fiz_pct_oi": fiz_pct,
            "fiz_long": _i(last.get("fiz_long")),
            "fiz_short": _i(last.get("fiz_short")),
            "yur_long": _i(last.get("yur_long")),
            "yur_short": _i(last.get("yur_short")),
            "yur_long_accounts": _i(last.get("yur_long_accounts")),
            "yur_short_accounts": yur_acc_short,
            "fiz_long_accounts": _i(last.get("fiz_long_accounts")),
            "fiz_short_accounts": _i(last.get("fiz_short_accounts")),
            "oi": oi,
            "per_yur_short_acc": per_acc,
        },
        "flow": {
            "d_yur_long": d_yl,
            "d_yur_short": d_ys,
            "d_yur_net": d_net,
            "d_fiz_long": _i(last.get("d_fiz_long")),
            "d_fiz_short": _i(last.get("d_fiz_short")),
        },
        "asof": last.get("time") or f"{last.get('tradedate')} {last.get('tradetime')}",
        "source": "futoi",
    }


def follow_large_player(
    snaps: list[dict[str, Any]],
    *,
    options: dict[str, Any] | None = None,
    last_price: float | None = None,
    ticker: str = "Si",
    now=None,
) -> dict[str, Any]:
    """Entry bias: side of YUR on futures confirmed by their options book."""
    now = now or msk_now()
    fut = _fut_bias(snaps)
    calls = (options or {}).get("calls")
    puts = (options or {}).get("puts")
    opt = _opt_bias(calls, puts)

    marks = list(fut["marks"]) + list(opt["marks"])
    fut_side = fut["side"]
    opt_side = opt["side"]

    if fut_side == opt_side and fut_side in ("long", "short"):
        direction = fut_side
        agree = True
        conf = "high"
        title = f"с юрлицами · {('шорт' if direction == 'short' else 'лонг')} {ticker}"
        reason = "фьючерс и опционы ЮР согласованы"
        can_enter = True
    elif fut_side in ("long", "short") and opt_side == "wait":
        direction = fut_side
        agree = False
        conf = "medium"
        title = f"с юрлицами по фьючерсу · {('шорт' if direction == 'short' else 'лонг')} {ticker}"
        reason = "опционная книга нейтральна — ждать подтверждения"
        can_enter = False
    elif fut_side == "wait" and opt_side in ("long", "short"):
        direction = opt_side
        agree = False
        conf = "low"
        title = f"опционы ЮР · {('шорт' if direction == 'short' else 'лонг')} {ticker}, фьючерс нейтрален"
        reason = "фьючерсный нетто слабый — не входить только по опционам"
        can_enter = False
    elif fut_side in ("long", "short") and opt_side in ("long", "short") and fut_side != opt_side:
        direction = "wait"
        agree = False
        conf = "conflict"
        title = f"ЮР {ticker}: фьючерс и опционы в разные стороны"
        reason = f"фьючерс {fut_side}, опционы {opt_side} — не входить"
        can_enter = False
        marks.append("расхождение книги фьючерса и опционов")
    else:
        direction = "wait"
        agree = False
        conf = "none"
        title = f"нет явной стороны юрлиц · {ticker}"
        reason = "ждать поток ЮР"
        can_enter = False

    unit = "1 фьючерс + 2 ATM пута" if direction == "short" else (
        "1 фьючерс + 2 ATM колла" if direction == "long" else "ждать"
    )

    return {
        "ok": bool(snaps),
        "ticker": ticker,
        "mode": "follow_yur",
        "direction": direction,
        "can_enter": can_enter,
        "agree": agree,
        "confidence": conf,
        "title": title,
        "reason": reason,
        "unit": unit,
        "marks": marks,
        "last_price": last_price,
        "asof_msk": now.strftime("%Y-%m-%d %H:%M:%S"),
        "futures": fut,
        "options": opt,
        "score": {
            "futures": fut["score"],
            "options": opt["score"],
            "combined": fut["score"] + opt["score"],
        },
    }


def enrich_options_payload(opt_pos: dict[str, Any] | None) -> dict[str, Any] | None:
    if not opt_pos:
        return None
    bias = _opt_bias(opt_pos.get("calls"), opt_pos.get("puts"))
    out = dict(opt_pos)
    out["yur_bias"] = bias
    if not out.get("read"):
        out["read"] = "; ".join(bias["marks"]) if bias["marks"] else "нейтрально"
    return out
