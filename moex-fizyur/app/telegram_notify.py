"""Send Si fade trade signals to Telegram. Missing credentials are a no-op."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from typing import Any

import httpx

from app.paths import data_file

TERMINAL_URL = "https://moex-si-terminal-production.up.railway.app/"
STORE_PATH = data_file("telegram.json")


def _stored() -> dict[str, Any]:
    path = data_file("telegram.json")
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _token() -> str:
    env = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if env:
        return env
    return str(_stored().get("token") or "").strip()


def _chat_id() -> str:
    env = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    if env:
        return env
    return str(_stored().get("chat_id") or "").strip()


def setup_closed() -> bool:
    return bool(_stored().get("setup_closed"))


def save_credentials(token: str, chat_id: str, bot_username: str = "", *, setup_closed: bool = False) -> None:
    path = data_file("telegram.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "token": token.strip(),
        "chat_id": str(chat_id).strip(),
        "bot_username": bot_username.strip(),
        "setup_closed": bool(setup_closed),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    path.chmod(0o600)


def setup_code_ok(code: str) -> bool:
    expected = (os.environ.get("TELEGRAM_SETUP_SHA256") or "").strip().lower()
    if not expected or not code.strip():
        return False
    digest = hashlib.sha256(code.strip().encode("utf-8")).hexdigest()
    return hmac.compare_digest(digest, expected)


def bot_identity(token: str) -> dict[str, Any] | None:
    token = token.strip()
    if not token:
        return None
    try:
        response = httpx.get(f"https://api.telegram.org/bot{token}/getMe", timeout=8.0)
        payload = response.json()
    except Exception:
        return None
    if not response.is_success or not isinstance(payload, dict) or not payload.get("ok"):
        return None
    result = payload.get("result") or {}
    return result if isinstance(result, dict) else None


def private_chat_id(token: str) -> str | None:
    """Return the latest private chat that wrote to the bot, if Telegram still has the update."""
    token = token.strip()
    if not token:
        return None
    try:
        httpx.post(f"https://api.telegram.org/bot{token}/deleteWebhook", timeout=8.0)
        response = httpx.get(
            f"https://api.telegram.org/bot{token}/getUpdates",
            params={"limit": 20, "timeout": 0},
            timeout=8.0,
        )
        payload = response.json()
    except Exception:
        return None
    if not isinstance(payload, dict) or not payload.get("ok"):
        return None
    chat_id = None
    for item in payload.get("result") or []:
        if not isinstance(item, dict):
            continue
        message = item.get("message") or item.get("edited_message") or {}
        chat = message.get("chat") or {}
        if chat.get("type") == "private" and chat.get("id") is not None:
            chat_id = str(chat["id"])
    return chat_id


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


def _px(price: float) -> str:
    if abs(price) >= 1000:
        return f"{price:.0f}"
    return f"{price:.2f}"


def entry_text(plan: dict[str, Any], *, lots: int, price: float, secid: str, label: str = "Si") -> str:
    side = "лонг" if plan.get("action") == "long" else "шорт"
    stamp = plan.get("systime") or plan.get("snapshot_time") or ""
    lines = [
        f"{label} · вход {side}",
        f"{secid}, {lots} конт. по {_px(price)}",
        str(plan.get("reason") or "сигнал фейда"),
    ]
    if stamp:
        lines.append(f"Срез ФУТОИ {stamp} МСК")
    lines.append("Бумажный счёт. Заявка на биржу не уходит.")
    lines.append(TERMINAL_URL)
    return "\n".join(lines)


def exit_text(reason: str, *, secid: str, side: str | None, label: str = "Si") -> str:
    held = {"long": "лонг", "short": "шорт"}.get(str(side or ""), "")
    title = f"{label} · выход из {held}" if held else f"{label} · выход"
    lines = [
        title,
        reason,
        "Бумажный счёт. Заявка на биржу не уходит.",
        TERMINAL_URL,
    ]
    if secid and secid not in reason:
        lines.insert(1, secid)
    return "\n".join(lines)
