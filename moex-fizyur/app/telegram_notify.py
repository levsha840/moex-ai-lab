"""Send Si fade trade signals to Telegram. Missing credentials are a no-op."""
from __future__ import annotations

import os
from typing import Any

import httpx

TERMINAL_URL = "https://moex-si-terminal-production.up.railway.app/"


def _token() -> str:
    return (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()


def _chat_id() -> str:
    return (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()


def configured() -> bool:
    return bool(_token() and _chat_id())


def send(text: str) -> bool:
    """Post one message. Returns False when Telegram is unset or the send fails."""
    token = _token()
    chat_id = _chat_id()
    if not token or not chat_id or not text.strip():
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        response = httpx.post(
            url,
            json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
            timeout=8.0,
        )
        payload = response.json()
    except Exception:
        return False
    return bool(response.is_success and isinstance(payload, dict) and payload.get("ok"))


def entry_text(plan: dict[str, Any], *, lots: int, price: float, secid: str) -> str:
    side = "лонг" if plan.get("action") == "long" else "шорт"
    stamp = plan.get("systime") or plan.get("snapshot_time") or ""
    lines = [
        f"Si · вход {side}",
        f"{secid}, {lots} конт. по {price:.0f}",
        str(plan.get("reason") or "сигнал фейда"),
    ]
    if stamp:
        lines.append(f"Срез ФУТОИ {stamp} МСК")
    lines.append("Бумажный счёт. Заявка на биржу не уходит.")
    lines.append(TERMINAL_URL)
    return "\n".join(lines)


def exit_text(reason: str, *, secid: str, side: str | None) -> str:
    held = {"long": "лонг", "short": "шорт"}.get(str(side or ""), "")
    title = f"Si · выход из {held}" if held else "Si · выход"
    lines = [
        title,
        reason,
        "Бумажный счёт. Заявка на биржу не уходит.",
        TERMINAL_URL,
    ]
    if secid and secid not in reason:
        lines.insert(1, secid)
    return "\n".join(lines)
