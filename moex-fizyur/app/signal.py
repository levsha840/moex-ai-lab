from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any

from app.indicator import _conflict_fields, _delta_snaps, _f, _i, _tf_scale
from app.timeutil import msk_now, wall_ts

STORE = Path(__file__).resolve().parent.parent / "data" / "signals.json"
_LOCK = Lock()

SESSION = (10, 18)
SCORE_BEAR = 35.0
SCORE_BULL = 65.0


def _empty_log() -> dict[str, Any]:
    return {"ideas": []}


def load_ideas() -> list[dict[str, Any]]:
    with _LOCK:
        if not STORE.exists():
            return []
        try:
            data = json.loads(STORE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        return list(data.get("ideas") or [])


def save_idea(idea: dict[str, Any]) -> dict[str, Any]:
    row = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **idea,
    }
    with _LOCK:
        STORE.parent.mkdir(parents=True, exist_ok=True)
        ideas = []
        if STORE.exists():
            try:
                ideas = list((json.loads(STORE.read_text(encoding="utf-8")) or {}).get("ideas") or [])
            except (OSError, json.JSONDecodeError):
                ideas = []
        ideas.append(row)
        STORE.write_text(json.dumps({"ideas": ideas[-80:]}, ensure_ascii=False, indent=2), encoding="utf-8")
    return row


def _cluster_from_delta(last: dict[str, Any], price: float | None, tf_minutes: int) -> dict[str, Any] | None:
    if not price:
        return None
    scale = _tf_scale(tf_minutes)
    ctr_th = int(round(3000 * scale))
    fiz_cap = int(round(80 * _tf_scale(tf_minutes, 0.5)))
    yur_cap = int(round(40 * _tf_scale(tf_minutes, 0.5)))
    t = str(last.get("time") or "")
    d_fl, d_fs = _i(last.get("d_fiz_long")), _i(last.get("d_fiz_short"))
    d_yl, d_ys = _i(last.get("d_yur_long")), _i(last.get("d_yur_short"))
    d_fl_a, d_fs_a = _i(last.get("d_fiz_long_accounts")), _i(last.get("d_fiz_short_accounts"))
    d_yl_a, d_ys_a = _i(last.get("d_yur_long_accounts")), _i(last.get("d_yur_short_accounts"))
    cand = None
    if d_ys >= ctr_th and d_ys_a <= yur_cap:
        cand = {"kind": "cluster_u_short", "label": "U шорт", "who": "Ю", "side": "short", "contracts": d_ys, "accounts": d_ys_a}
    elif d_yl >= ctr_th and d_yl_a <= yur_cap:
        cand = {"kind": "cluster_u_long", "label": "U лонг", "who": "Ю", "side": "long", "contracts": d_yl, "accounts": d_yl_a}
    elif d_fs >= ctr_th and d_fs_a <= fiz_cap:
        cand = {"kind": "cluster_f_short", "label": "F шорт", "who": "Ф", "side": "short", "contracts": d_fs, "accounts": d_fs_a}
    elif d_fl >= ctr_th and d_fl_a <= fiz_cap:
        cand = {"kind": "cluster_f_long", "label": "F лонг", "who": "Ф", "side": "long", "contracts": d_fl, "accounts": d_fl_a}
    if not cand:
        return None
    ts = wall_ts(t)
    cand.update({"time": ts, "time_str": t, "price": price})
    return cand


def live_signal(
    snaps: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    last_price: float | None = None,
    tf_minutes: int = 5,
) -> dict[str, Any]:
    """Conflict F/U from the latest FUTOI snaps. Take = strong conflict in 10:00–18:00 MSK."""
    now = now or msk_now()
    hour = now.hour
    in_window = SESSION[0] <= hour < SESSION[1]
    empty = {
        "ok": False,
        "can_take": False,
        "strong": False,
        "conflict": False,
        "in_session": in_window,
        "reason": "нет ФУТОИ",
        "score": None,
        "structure": "none",
        "direction": "wait",
        "title": "нет данных ФУТОИ",
        "unit": "1 фьючерс + 2 ATM пута",
        "session": f"{SESSION[0]:02d}:00–{SESSION[1]:02d}:00",
        "marker": None,
        "snapshot": None,
    }
    if not snaps:
        return empty
    deltas = _delta_snaps(snaps)
    last = deltas[-1]
    cf = _conflict_fields(last)
    structure = str(cf.get("conflict_structure") or "aligned")
    score = _f(cf.get("conflict_score"))
    conflict = structure in ("crowd_long_yur_short", "crowd_short_yur_long")
    strong_bear = structure == "crowd_long_yur_short" and score <= SCORE_BEAR
    strong_bull = structure == "crowd_short_yur_long" and score >= SCORE_BULL
    strong = strong_bear or strong_bull
    if structure == "crowd_long_yur_short":
        direction, title = "short", "толпа лонг, юрики шорт"
    elif structure == "crowd_short_yur_long":
        direction, title = "long", "толпа шорт, юрики лонг"
    else:
        direction, title = "wait", "нет конфликта Ф/Ю"

    if not in_window:
        reason = "вне основной сессии 10:00–18:00"
        can_take = False
    elif not conflict:
        reason = "нет конфликта Ф/Ю — сигнал не берём"
        can_take = False
    elif not strong:
        reason = "конфликт есть, но слабый — ждать"
        can_take = False
    else:
        reason = "сильный конфликт · лонг волатильность: 1 фьючерс + 2 ATM пута"
        can_take = True

    snap = {
        "time": last.get("time"),
        "fiz_net": _i(last.get("fiz_net")),
        "yur_net": _i(last.get("yur_net")),
        "fiz_long": _i(last.get("fiz_long")),
        "fiz_short": _i(last.get("fiz_short")),
        "yur_long": _i(last.get("yur_long")),
        "yur_short": _i(last.get("yur_short")),
        "d_fiz_long": _i(last.get("d_fiz_long")),
        "d_fiz_short": _i(last.get("d_fiz_short")),
        "d_yur_long": _i(last.get("d_yur_long")),
        "d_yur_short": _i(last.get("d_yur_short")),
        "fiz_long_accounts": _i(last.get("fiz_long_accounts")),
        "fiz_short_accounts": _i(last.get("fiz_short_accounts")),
        "yur_long_accounts": _i(last.get("yur_long_accounts")),
        "yur_short_accounts": _i(last.get("yur_short_accounts")),
    }
    return {
        "ok": True,
        "can_take": can_take,
        "strong": strong,
        "conflict": conflict,
        "in_session": in_window,
        "reason": reason,
        "score": score,
        "structure": structure,
        "direction": direction,
        "title": title,
        "unit": "1 фьючерс + 2 ATM пута",
        "session": f"{SESSION[0]:02d}:00–{SESSION[1]:02d}:00",
        "marker": _cluster_from_delta(last, last_price, tf_minutes),
        "snapshot": snap,
    }
