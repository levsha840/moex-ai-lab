#!/usr/bin/env python3
"""Snapshot Railway paper state for FIZ-fade forward validation."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_URL = "https://moex-si-terminal-production.up.railway.app"
ROOT = Path(__file__).resolve().parents[1]
LOCAL_LOG = ROOT / "data" / "forward_validation.jsonl"
ARTIFACT = Path("/opt/cursor/artifacts/fiz_fade_forward.jsonl")


def _get(base: str, path: str, timeout: float = 45.0) -> dict:
    req = urllib.request.Request(base.rstrip("/") + path, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def snapshot(base: str) -> dict:
    health = _get(base, "/api/health")
    combo = _get(base, "/api/combo/status")
    try:
        sig = _get(base, "/api/futoi/live/Si")
    except Exception as exc:  # noqa: BLE001
        sig = {"ok": False, "error": str(exc)}
    plan = combo.get("plan") or {}
    acc = combo.get("account") or {}
    open_pos = combo.get("open")
    return {
        "ts_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "msk_now": health.get("msk_now"),
        "host": base,
        "version": health.get("version"),
        "execution": health.get("execution"),
        "live_orders": combo.get("live_orders"),
        "enabled": combo.get("enabled"),
        "equity": acc.get("equity"),
        "capital": acc.get("capital"),
        "free": acc.get("free"),
        "drawdown": acc.get("drawdown"),
        "realized": acc.get("realized"),
        "unrealized": acc.get("unrealized"),
        "n_positions": len(acc.get("positions") or []),
        "n_fills": len(acc.get("fills") or []),
        "open": open_pos,
        "plan_id": plan.get("id"),
        "plan_action": plan.get("action"),
        "plan_reason": plan.get("reason"),
        "fiz_long_close": plan.get("fiz_long_close"),
        "fiz_short_close": plan.get("fiz_short_close"),
        "planned_lots": plan.get("planned_lots"),
        "days_left": plan.get("days_left"),
        "signal_structure": sig.get("structure"),
        "signal_can_take": sig.get("can_take"),
        "signal_reason": sig.get("reason"),
        "last_action": combo.get("last_action"),
        "last_error": combo.get("last_error"),
    }


def append_jsonl(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def summarize(path: Path) -> dict:
    if not path.exists():
        return {"n": 0}
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not rows:
        return {"n": 0}
    first, last = rows[0], rows[-1]
    return {
        "n": len(rows),
        "first_ts": first.get("ts_utc"),
        "last_ts": last.get("ts_utc"),
        "start_equity": first.get("equity"),
        "equity": last.get("equity"),
        "pnl": None
        if first.get("equity") is None or last.get("equity") is None
        else round(float(last["equity"]) - float(first["equity"]), 2),
        "n_fills": last.get("n_fills"),
        "open": last.get("open"),
        "plan_action": last.get("plan_action"),
        "max_dd_seen": max((float(r.get("drawdown") or 0) for r in rows), default=0.0),
    }


def main() -> int:
    base = (os.getenv("MOEX_TERMINAL_URL") or DEFAULT_URL).rstrip("/")
    try:
        row = snapshot(base)
    except urllib.error.URLError as exc:
        print(f"ERROR fetch {base}: {exc}")
        return 1
    append_jsonl(LOCAL_LOG, row)
    try:
        append_jsonl(ARTIFACT, row)
    except OSError:
        pass
    summary = summarize(LOCAL_LOG)
    print(json.dumps({"snapshot": row, "summary": summary}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
