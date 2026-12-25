from __future__ import annotations

import os
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Form, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.indicator import (
    backtest_conflict,
    backtest_conflict_straddle,
    build_analysis,
    build_signals,
    build_terminal_layers,
    cluster_levels,
    cot_from_history,
    pearson,
    pivot_futoi_snapshots,
    session_markers,
    summarize_daily,
)
from app.live import build_quote, forming_bar, today_from
from app.moex_client import MoexClient
from app import paper as paper_book
from app import trade_analysis
from app import trade_journal
from app import trade_week
from app.options import (
    ConstructionIn,
    as_vol,
    asset_code_for,
    iss_option_asset,
    chain_rows,
    construction_payload,
    option_mid,
    years_to_expiry,
)
from app.signal import live_signal, load_ideas, save_idea
from app.timeutil import msk_now, msk_wall_now, wall_ts
from app import crisis as crisis_audit
from app.combo import EQUITY_DEFAULT
from app.fiz_fade import build_plan, live_payload, signal_marks
from app import combo_trader
from app import btc_trader
from app import sv_trader
from app import br_trader
from app import ri_trader
from app import sr_trader
from app import follow_trader
from app.follow_fade import build_plan as follow_build_plan
from app.follow_fade import spec_for as follow_spec
from app.btc_fade import build_plan as btc_build_plan
from app.btc_fade import live_payload as btc_live_payload, signal_marks as btc_signal_marks
from app.sv_fade import build_plan as sv_build_plan
from app.sv_fade import live_payload as sv_live_payload, signal_marks as sv_signal_marks
from app.br_fade import build_plan as br_build_plan
from app.br_fade import live_payload as br_live_payload, signal_marks as br_signal_marks
from app.ri_fade import build_plan as ri_build_plan
from app.ri_fade import live_payload as ri_live_payload, signal_marks as ri_signal_marks
from app.sr_fade import build_plan as sr_build_plan
from app.sr_fade import live_payload as sr_live_payload, signal_marks as sr_signal_marks
from app import telegram_notify
from app.patterns import backtest_playbook, live_pattern_hits
from app.yur_follow import follow_large_player

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(ENV_PATH)


def hosted_mode() -> bool:
    return os.getenv("MOEX_HOSTED", "").strip().lower() in {"1", "true", "yes"}


def require_setup_write() -> None:
    """Hosted deploys take MOEX secrets from the host environment, not from a public form."""
    if hosted_mode():
        raise HTTPException(403, "на хостинге token задаётся в переменных окружения")


def save_env(login: str, password: str, token: str = "") -> None:
    lines = []
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            if line.startswith(("MOEX_LOGIN=", "MOEX_PASSWORD=", "MOEX_ALGOPACK_TOKEN=")):
                continue
            if line.strip():
                lines.append(line)
    if login.strip():
        lines.append(f"MOEX_LOGIN={login.strip()}")
    if password.strip():
        lines.append(f"MOEX_PASSWORD={password.strip()}")
    if token.strip():
        lines.append(f"MOEX_ALGOPACK_TOKEN={token.strip()}")
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if login.strip():
        os.environ["MOEX_LOGIN"] = login.strip()
    if password.strip():
        os.environ["MOEX_PASSWORD"] = password.strip()
    if token.strip():
        os.environ["MOEX_ALGOPACK_TOKEN"] = token.strip()
    reset_client()


def _setup_html(title: str, body: str) -> str:
    return f"""<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8"><title>{title}</title>
<style>body{{font-family:system-ui;max-width:560px;margin:2rem auto;padding:1rem;background:#0e1512;color:#e7f3eb;line-height:1.5}}
.ok{{color:#3dd68c}} .warn{{color:#fbbf24}} .err{{color:#ff6b6b}}
a{{color:#7dd3fc}} button,a.btn{{display:inline-block;margin-top:1rem;padding:.7rem 1rem;background:#3dd68c;color:#062214;border-radius:8px;text-decoration:none;font-weight:700}}</style></head>
<body>{body}<p><a href="/setup">← назад</a> · <a href="/">терминал</a></p></body></html>"""


app = FastAPI(title="MOEX · торговля ФИЗ/ЮР", version="1.3.9")


@app.on_event("startup")
def _start_combo_trader() -> None:
    combo_trader.start_background()
    btc_trader.start_background()
    sv_trader.start_background()
    br_trader.start_background()
    ri_trader.start_background()
    sr_trader.start_background()
    for ticker in ("OJ", "FF", "GD"):
        follow_trader.trader_for(ticker).start_background()
    trade_week.start_background()
    trade_analysis.publish_review()


@app.on_event("shutdown")
def _stop_combo_trader() -> None:
    combo_trader.stop_background()
    btc_trader.stop_background()
    sv_trader.stop_background()
    br_trader.stop_background()
    ri_trader.stop_background()
    sr_trader.stop_background()
    for ticker in ("OJ", "FF", "GD"):
        follow_trader.trader_for(ticker).stop_background()
    trade_week.stop_background()


def _oi_asset(ticker: str) -> str:
    if ticker == "BT":
        return "BTC"
    if ticker == "SV":
        return "SILV"
    if ticker == "RI":
        return "RTS"
    if ticker == "SR":
        return "SBRF"
    if ticker == "OJ":
        return "ORANGE"
    if ticker == "FF":
        return "TTF"
    if ticker == "GD":
        return "GOLD"
    return ticker


def _tradable_secid(client: MoexClient, ticker: str) -> str:
    if ticker == "BT":
        return btc_trader.tradable_contract(client)
    if ticker == "SV":
        return sv_trader.tradable_contract(client)
    if ticker == "BR":
        return br_trader.tradable_contract(client)
    if ticker == "RI":
        return ri_trader.tradable_contract(client)
    if ticker == "SR":
        return sr_trader.tradable_contract(client)
    if ticker in follow_trader.TRADERS:
        return follow_trader.trader_for(ticker).tradable_contract(client)
    return client.front_contract(ticker)


def _paper_step(ticker: str, sec: dict[str, Any]) -> float:
    step = float(sec.get("STEPPRICE") or 1) or 1.0
    if ticker == "SV":
        return sv_trader.ruble_step(step, float(sec.get("MINSTEP") or 0))
    if ticker == "BR":
        return br_trader.ruble_step(step, float(sec.get("MINSTEP") or 0))
    if ticker == "RI":
        return ri_trader.ruble_step(step, float(sec.get("MINSTEP") or 0))
    if ticker == "SR":
        return sr_trader.ruble_step(step, float(sec.get("MINSTEP") or 0))
    if ticker in follow_trader.TRADERS:
        return follow_trader.trader_for(ticker).ruble_step(step, float(sec.get("MINSTEP") or 0))
    return step


STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

TIMEFRAMES: dict[str, dict[str, int | str]] = {
    "1": {"minutes": 1, "label": "1m"},
    "5": {"minutes": 5, "label": "5m"},
    "15": {"minutes": 15, "label": "15m"},
    "30": {"minutes": 30, "label": "30m"},
    "60": {"minutes": 60, "label": "1h"},
    "240": {"minutes": 240, "label": "4h"},
    "D": {"minutes": 1440, "label": "1D"},
}
DEFAULT_HISTORY_DAYS: dict[str, int] = {
    "1": 2,
    "5": 5,
    "15": 7,
    "30": 10,
    "60": 14,
    "240": 30,
    "D": 120,
}
# ISS FORTS reliably serves 1 / 60 / 24; finer TF are aggregated from these.
_TF_SOURCE_INTERVAL: dict[str, int] = {
    "1": 1,
    "5": 1,
    "15": 1,
    "30": 1,
    "60": 60,
    "240": 60,
    "D": 24,
}
_MAX_1M_HISTORY_DAYS = 7
SPOT_MAP: dict[str, tuple[str, float]] = {
    "Si": ("USD000UTSTOM", 1000.0),
    "USDRUBF": ("USD000UTSTOM", 1.0),
    "Eu": ("EUR_RUB__TOM", 1000.0),
    "EURRUBF": ("EUR_RUB__TOM", 1.0),
}

TRADED_TICKERS = ("Si", "BT", "SV", "BR", "RI", "SR", "OJ", "FF", "GD")
TRADED_NAMES = {
    "Si": "USD/RUB",
    "BT": "Bitcoin",
    "SV": "Silver",
    "BR": "Brent",
    "RI": "RTS Index",
    "SR": "Sber",
    "OJ": "Orange",
    "FF": "TTF",
    "GD": "Gold",
}
TRADED_FALLBACK_SECID = {
    "Si": "SiH7",
    "BT": "BTF7",
    "SV": "SVH7",
    "BR": "BRF7",
    "RI": "RIH7",
    "SR": "SRH7",
    "OJ": "OJF7",
    "FF": "FFF7",
    "GD": "GDH7",
}
WATCHLIST_CORE = list(TRADED_TICKERS)
CORR_TICKERS = ["Si", "Eu", "BR", "GD"]
_LIVE_CACHE: dict[str, tuple[float, Any]] = {}
_CLIENT: MoexClient | None = None


def get_client() -> MoexClient:
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = MoexClient()
    return _CLIENT


def reset_client() -> None:
    global _CLIENT
    if _CLIENT is not None:
        try:
            _CLIENT.close()
        except Exception:  # noqa: BLE001
            pass
        _CLIENT = None


def _cached(key: str, ttl: float, fn):
    now = time.monotonic()
    hit = _LIVE_CACHE.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    val = fn()
    _LIVE_CACHE[key] = (now, val)
    return val


class PaperOrderIn(BaseModel):
    ticker: str = "Si"
    secid: str | None = None
    side: str
    qty: int = Field(default=1, ge=1, le=200)
    tif: str = "market"


class SignalTakeIn(BaseModel):
    ticker: str = "Si"
    score: float | None = None
    structure: str | None = None
    last: float | None = None
    iv: float | None = None
    debit: float | None = None
    reason: str | None = None
    legs: list[dict[str, Any]] = Field(default_factory=list)
    underlying: float | None = None
    expiration: str | None = None
    title: str | None = None


def _spot_basis(client: MoexClient, ticker: str, last: float | None) -> float | None:
    pair = SPOT_MAP.get(ticker)
    if not pair or not last:
        return None
    spot_secid, mult = pair
    try:
        day = msk_now().date().isoformat()
        raw = client.currency_candles(spot_secid, day, day, interval=1)
        if not raw:
            raw = client.currency_candles(spot_secid, day, day, interval=60)
        if not raw:
            return None
        spot = float(raw[-1]["close"]) * mult
        return round(last - spot, 2)
    except Exception:  # noqa: BLE001
        return None


def _live_payload(client: MoexClient, ticker: str, tf: str) -> dict[str, Any]:
    timeframe = tf if tf in TIMEFRAMES else "5"
    minutes = int(TIMEFRAMES[timeframe]["minutes"])
    secid = _cached(
        f"front:{ticker}",
        60.0,
        lambda: _tradable_secid(client, ticker),
    )
    snap = _cached(f"snap:{secid}", 1.2, lambda: client.contract_snapshot(secid))
    security = snap.get("security") or {}
    market = snap.get("marketdata") or {}
    quote = build_quote(
        ticker=ticker,
        secid=secid,
        security=security,
        market=market,
        tf_minutes=minutes,
        basis=_cached(f"basis:{ticker}", 20.0, lambda: _spot_basis(client, ticker, float(market.get("LAST") or 0) or None)),
    )
    day, _ = today_from()

    def _candles():
        return client.candles(secid, from_date=day, till_date=day, interval=1)

    raw_1m = _cached(f"c1m:{secid}:{day}", 8.0, _candles)
    agg = client.aggregate_candles(raw_1m, minutes) if raw_1m else []
    bar = forming_bar(agg, quote.get("last"), minutes, msk_wall_now())
    quote["bar"] = bar
    quote["timeframe"] = timeframe
    quote["timeframe_label"] = TIMEFRAMES[timeframe]["label"]
    quote["source"] = "iss.moex.com"
    quote["book"] = {
        "bids": [{"price": quote["bid"], "qty": None}] if quote.get("bid") else [],
        "asks": [{"price": quote["offer"], "qty": None}] if quote.get("offer") else [],
        "note": "Публичный ISS отдаёт BBO (BID/OFFER), не стакан L2.",
    }
    return quote


def _field_css() -> str:
    return """
    * { box-sizing: border-box; touch-action: manipulation; }
    body { font-family: -apple-system, system-ui, sans-serif; max-width: 520px; margin: 0 auto;
      padding: 1rem 1rem 2rem; background: #fff; color: #111; }
    h1 { font-size: 1.35rem; margin: 0 0 .5rem; }
    .card { background: #f5f5f5; border: 1px solid #ccc; border-radius: 12px; padding: 1rem; margin: 1rem 0; }
    label { display: block; margin: .75rem 0 .35rem; font-size: 1rem; font-weight: 600; }
    input, textarea { display: block; width: 100%; padding: 14px; font-size: 18px; line-height: 1.4;
      border-radius: 10px; border: 2px solid #888; background: #fff; color: #000;
      -webkit-appearance: none; appearance: none; min-height: 52px; }
    textarea { min-height: 120px; resize: vertical; font-family: ui-monospace, monospace; }
    input:focus, textarea:focus { outline: none; border-color: #007aff; box-shadow: 0 0 0 3px rgba(0,122,255,.25); }
    button { width: 100%; margin-top: 1rem; padding: 14px; font-size: 18px; font-weight: 700;
      border: none; border-radius: 10px; background: #007aff; color: #fff; cursor: pointer;
      -webkit-tap-highlight-color: transparent; }
    .warn { color: #b45309; font-size: .95rem; line-height: 1.45; }
    .ok { color: #15803d; }
    a { color: #007aff; }
    .hint { font-size: .85rem; color: #555; margin-top: .35rem; }
    .biglink { display: block; margin: .75rem 0; padding: 14px; text-align: center; font-weight: 700;
      background: #e8f4ff; border-radius: 10px; text-decoration: none; color: #007aff; }
"""


@app.get("/setup", response_class=HTMLResponse)
def setup_page() -> str:
    has_login = bool(os.getenv("MOEX_LOGIN"))
    has_token = bool(os.getenv("MOEX_ALGOPACK_TOKEN"))
    status_bits = []
    if has_login:
        status_bits.append("✓ email/пароль сохранены")
    if has_token:
        status_bits.append("✓ ALGOPACK token сохранён")
    saved = f"<p class='ok'>{' · '.join(status_bits)}</p>" if status_bits else ""
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
  <title>MOEX — настройка</title>
  <style>{_field_css()}</style>
</head>
<body>
  <h1>MOEX FUTOI</h1>
  <p class="warn">Открывай только <b>HTTPS</b>-ссылку (не bore.pub). Для cloud нужен <b>ALGOPACK token</b>.</p>
  {saved}
  <a class="biglink" href="/setup/token">→ Ввести ALGOPACK token</a>
  <a class="biglink" href="/setup/login">→ Ввести email + пароль</a>
  <p class="hint">Token: data.moex.com → ALGOPACK → API key. Login/password с cloud часто не работает.</p>
  <p><a href="/">← к терминалу</a></p>
</body>
</html>"""


@app.get("/setup/token", response_class=HTMLResponse)
def setup_token_page() -> str:
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
  <title>ALGOPACK token</title>
  <style>{_field_css()}</style>
</head>
<body>
  <h1>ALGOPACK token</h1>
  <p class="hint">Скопируй token с data.moex.com и вставь в поле ниже (долгое нажатие → Вставить).</p>
  <form method="post" action="/setup">
    <input type="hidden" name="mode" value="token">
    <label for="token">Token</label>
    <textarea id="token" name="token" rows="4" autocapitalize="off" autocorrect="off"
      spellcheck="false" autocomplete="off" placeholder="вставь token сюда"></textarea>
    <button type="submit">Сохранить token</button>
  </form>
  <p><a href="/setup">← назад</a></p>
  <script>
    const el = document.getElementById('token');
    el.addEventListener('focus', () => el.removeAttribute('readonly'));
    el.setAttribute('readonly', 'readonly');
  </script>
</body>
</html>"""


@app.get("/setup/login", response_class=HTMLResponse)
def setup_login_page() -> str:
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
  <title>MOEX login</title>
  <style>{_field_css()}</style>
</head>
<body>
  <h1>Email + пароль MOEX</h1>
  <p class="warn">С cloud-сервера login/password часто не работает. Лучше используй token.</p>
  <form method="post" action="/setup">
    <input type="hidden" name="mode" value="login">
    <label for="login">Email</label>
    <input id="login" name="login" type="email" inputmode="email" autocomplete="username"
      placeholder="you@mail.com">
    <label for="password">Пароль</label>
    <textarea id="password" name="password" rows="2" autocapitalize="off" autocorrect="off"
      spellcheck="false" autocomplete="off" placeholder="пароль MOEX"></textarea>
    <button type="submit">Сохранить</button>
  </form>
  <p><a href="/setup">← назад</a></p>
  <script>
    for (const id of ['login', 'password']) {{
      const el = document.getElementById(id);
      el.addEventListener('focus', () => el.removeAttribute('readonly'));
      el.setAttribute('readonly', 'readonly');
    }}
  </script>
</body>
</html>"""


@app.post("/api/setup/token")
def setup_token_api(token: str = Form(...)) -> dict:
    require_setup_write()
    if not token.strip():
        raise HTTPException(400, "token required")
    save_env("", "", token)
    client = MoexClient()
    ok, msg = client.test_futoi()
    return {"saved": True, "futoi_ok": ok, "message": msg}


@app.post("/setup", response_class=HTMLResponse)
def setup_save(
    mode: str = Form(""),
    login: str = Form(""),
    password: str = Form(""),
    token: str = Form(""),
) -> str:
    require_setup_write()
    if mode == "token":
        if not token.strip():
            return _setup_html("Ошибка", "<p class='err'>Вставь ALGOPACK token.</p>")
        save_env("", "", token)
    elif mode == "login":
        if not (login.strip() and password.strip()):
            return _setup_html("Ошибка", "<p class='err'>Нужны email и пароль.</p>")
        save_env(login, password, "")
    else:
        if not (login.strip() or password.strip() or token.strip()):
            return _setup_html("Ошибка", "<p class='err'>Заполни token или email+пароль.</p>")
        save_env(login, password, token)

    client = MoexClient()
    ok, msg = client.test_futoi()
    has_token = bool(os.getenv("MOEX_ALGOPACK_TOKEN"))

    if ok:
        body = f"<h1 class='ok'>✓ Подключено</h1><p>{msg}</p><a class='btn' href='/'>Открыть терминал</a>"
    elif has_token:
        body = f"<h1 class='warn'>Token сохранён</h1><p class='err'>Проверка: {msg}</p><a class='btn' href='/'>Открыть терминал</a>"
    else:
        body = f"<h1 class='warn'>Сохранено</h1><p class='err'>Проверка: {msg}</p><p class='warn'>С cloud login/password часто не работает — добавь token.</p><a class='btn' href='/setup'>Назад</a>"
    return _setup_html("Готово", body)


def _telegram_setup_html(body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
  <title>Telegram для сигналов Si</title>
  <style>{_field_css()}</style>
</head>
<body>
  <h1>Сигналы Si в Telegram</h1>
  {body}
  <p><a href="/">← к терминалу</a></p>
</body>
</html>"""


@app.get("/setup/telegram", response_class=HTMLResponse)
def telegram_setup_page() -> str:
    if telegram_notify.configured():
        return _telegram_setup_html("<p class='ok'>Бот уже подключён. Сигналы входа, выхода и разбор сделок будут приходить в Telegram.</p>")
    status = "<p class='hint'>Токен в этот чат не нужен. Вставьте его только в форму ниже.</p>"
    return _telegram_setup_html(
        status
        + """
  <form method="post" action="/setup/telegram">
    <label for="code">Код подключения</label>
    <input id="code" name="code" type="text" autocapitalize="off" autocorrect="off" spellcheck="false" autocomplete="off">
    <label for="token">Токен бота</label>
    <textarea id="token" name="token" rows="3" autocapitalize="off" autocorrect="off" spellcheck="false" autocomplete="off" placeholder="токен из BotFather"></textarea>
    <button type="submit">Подключить</button>
  </form>
  <p class="hint">Сначала напишите боту /start, потом отправьте форму. Код подключения действует один раз после успешной привязки.</p>
"""
    )


@app.post("/setup/telegram", response_class=HTMLResponse)
def telegram_setup_save(code: str = Form(""), token: str = Form("")) -> str:
    if telegram_notify.setup_closed() and telegram_notify.configured():
        return _telegram_setup_html("<p class='ok'>Бот уже подключён.</p>")
    if not telegram_notify.setup_code_ok(code):
        return _telegram_setup_html("<p class='err'>Код подключения неверный.</p><p><a href='/setup/telegram'>Назад</a></p>")
    stored_token = token.strip() or telegram_notify._token()
    identity = telegram_notify.bot_identity(stored_token)
    if not identity:
        return _telegram_setup_html("<p class='err'>Telegram не принял токен. Проверьте, что токен новый и скопирован целиком.</p><p><a href='/setup/telegram'>Назад</a></p>")
    chat_id = telegram_notify.private_chat_id(stored_token)
    if not chat_id:
        telegram_notify.save_credentials(stored_token, "", str(identity.get("username") or ""))
        username = identity.get("username") or "боту"
        return _telegram_setup_html(
            f"<p class='warn'>Токен принят, бот @{username}. Напишите ему /start и нажмите «Подключить» ещё раз. Поле токена можно оставить пустым.</p>"
            "<p><a href='/setup/telegram'>Повторить</a></p>"
        )
    telegram_notify.save_credentials(stored_token, chat_id, str(identity.get("username") or ""), setup_closed=True)
    sent = telegram_notify.send(
        "Si · Telegram подключён.\nСюда будут приходить вход и выход по фейду физиков.\nБумажный счёт. Заявка на биржу не уходит."
    )
    if not sent:
        return _telegram_setup_html("<p class='warn'>Чат найден, но проверочное сообщение не ушло. Напишите боту /start и повторите.</p>")
    return _telegram_setup_html("<p class='ok'>Готово. Проверочное сообщение уже в Telegram.</p>")


@app.get("/favicon.ico")
def favicon() -> Response:
    return Response(status_code=204)


@app.get("/")
def index() -> FileResponse:
    p = STATIC_DIR / "index.html"
    if not p.exists():
        raise HTTPException(404, "UI not found")
    return FileResponse(p, headers={"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"})


@app.get("/api/health")
def health() -> dict:
    c = get_client()
    return {
        "ok": True,
        "version": app.version,
        "authenticated_mode": c.has_credentials,
        "futoi_delay_days": c.free_futoi_delay_days,
        "moex_login_set": bool(os.getenv("MOEX_LOGIN")),
        "setup_url": "/setup",
        "crisis": "/api/crisis",
        "crisis_core": "/api/crisis/core",
        "desk": "/api/desk",
        "yur_follow": "/api/yur/follow/{ticker}",
        "crisis_auth": "public ISS openpositions + ALGOPACK FUTOI when token set",
        "live": True,
        "execution": "paper",
        "hosted": hosted_mode(),
        "msk_now": msk_now().strftime("%Y-%m-%d %H:%M:%S"),
    }


@app.get("/api/live/{ticker}")
def live_quote(ticker: str = "Si", tf: str = Query(default="5")) -> dict:
    client = get_client()
    try:
        return _live_payload(client, ticker, tf)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"live quote failed: {exc}") from exc


def _futoi_today(client: MoexClient, ticker: str) -> list[dict[str, Any]]:
    day = msk_now().date().isoformat()

    def fetch() -> list[dict[str, Any]]:
        return client.futoi(ticker=ticker, from_date=day, till_date=day)

    return _cached(f"futoi:{ticker}:{day}", 25.0, fetch)


@app.get("/api/futoi/live/{ticker}")
def futoi_live(ticker: str = "Si", tf: str = Query(default="5")) -> dict:
    client = get_client()
    timeframe = tf if tf in TIMEFRAMES else "5"
    minutes = int(TIMEFRAMES[timeframe]["minutes"])
    try:
        if ticker == "BT":
            sig = btc_trader.live_signal(client)
        elif ticker == "SV":
            sig = sv_trader.live_signal(client)
        elif ticker == "BR":
            sig = br_trader.live_signal(client)
        elif ticker == "RI":
            sig = ri_trader.live_signal(client)
        elif ticker == "SR":
            sig = sr_trader.live_signal(client)
        elif ticker in follow_trader.TRADERS:
            sig = follow_trader.trader_for(ticker).live_signal(client)
        else:
            sig = combo_trader.live_signal(client, ticker)
    except Exception as exc:  # noqa: BLE001
        # Return JSON 200 so Cloudflare does not replace 502 with an HTML error page.
        if ticker == "BT":
            sig = btc_live_payload(btc_build_plan([]))
        elif ticker == "SV":
            sig = sv_live_payload(sv_build_plan([]))
        elif ticker == "BR":
            sig = br_live_payload(br_build_plan([]))
        elif ticker == "RI":
            sig = ri_live_payload(ri_build_plan([]))
        elif ticker == "SR":
            sig = sr_live_payload(sr_build_plan([]))
        elif ticker in follow_trader.TRADERS:
            sig = follow_trader.live_fallback(ticker)
        else:
            sig = live_payload(build_plan([]))
        sig["ok"] = False
        sig["reason"] = str(exc)
    sig["ticker"] = ticker
    sig["timeframe"] = timeframe
    sig["tf_minutes"] = minutes
    return sig


def _options_for_ticker(ticker: str) -> dict[str, Any]:
    asset = iss_option_asset(ticker)
    if not asset:
        return {
            "date": None,
            "asset": None,
            "calls": None,
            "puts": None,
            "read": f"нет опционов на {ticker}",
        }
    try:
        payload = _cached(
            f"crisis:opt:latest:{asset}",
            90.0,
            lambda asset=asset: crisis_audit.options_fiz_yur(asset=asset),
        )
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc), "asset": asset, "calls": None, "puts": None, "read": "опционы временно недоступны"}
    if isinstance(payload, dict):
        return {**payload, "asset": asset}
    return {"asset": asset, "calls": None, "puts": None, "read": "неполные данные"}


def _instrument_desk(ticker: str) -> dict[str, Any]:
    """Desk strip for one traded future: its front quote, FUTOI context and its own options."""
    errors: list[str] = []
    secid = None
    front: dict[str, Any] = {}
    try:
        secid = _cached(f"front:{ticker}", 60.0, lambda: _tradable_secid(get_client(), ticker))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"front: {exc}")
        secid = TRADED_FALLBACK_SECID.get(ticker)
    if secid:
        try:
            front = crisis_audit._forts_quote(secid)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"quote: {exc}")
            front = {"secid": secid}
    last = None
    try:
        last = float(front.get("last") or front.get("settle") or 0) or None
    except (TypeError, ValueError):
        last = None

    opt = _options_for_ticker(ticker)
    try:
        from app.yur_follow import enrich_options_payload

        opt = enrich_options_payload(opt) or opt
    except Exception:  # noqa: BLE001
        pass

    asset = iss_option_asset(ticker)
    board = None
    if asset:
        try:
            board = _cached(
                f"desk:board:{asset}:{int(last or 0)}",
                60.0,
                lambda asset=asset, last=last: crisis_audit.options_board_summary(asset=asset, spot=last),
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"board: {exc}")
    near = (board or {}).get("near_expiry") if board else None
    totals = (board or {}).get("totals") if board else None
    direction = (board or {}).get("direction") if board else (None if asset else f"нет опционов на {ticker}")
    return {
        "ticker": ticker,
        "asof": msk_now().strftime("%Y-%m-%d %H:%M:%S"),
        "verdict": None,
        "spot": None,
        "front": front or {"secid": secid},
        "positions": {},
        "window5d": {},
        "alerts": [],
        "checklist": [],
        "options_fiz_yur": opt,
        "pcr_oi": (totals or {}).get("pcr_oi"),
        "pcr_vol": (totals or {}).get("pcr_vol"),
        "direction": direction,
        "put_wall": (near or {}).get("put_wall") if near else None,
        "call_wall": (near or {}).get("call_wall") if near else None,
        "near_exp": (near or {}).get("exp") if near else None,
        "errors": errors,
        "partial": bool(errors),
    }


@app.get("/api/yur/follow/{ticker}")
def yur_follow_api(ticker: str = "Si") -> dict:
    """Follow large player: live FUTOI + options FIZ/YUR openpositions."""
    client = get_client()
    auth_ok, auth_msg = client.test_futoi() if client.has_credentials else (False, "нет ALGOPACK token")
    rows: list[dict[str, Any]] = []
    futoi_err: str | None = None
    try:
        rows = _futoi_today(client, ticker)
    except Exception as exc:  # noqa: BLE001
        futoi_err = str(exc)
    snaps = pivot_futoi_snapshots(rows) if rows else []
    last_px = None
    secid = None
    try:
        secid = _cached(f"front:{ticker}", 60.0, lambda: _tradable_secid(client, ticker))
        last_px = client.futures_last(secid)
    except Exception:  # noqa: BLE001
        last_px = None
    opt = _options_for_ticker(ticker)
    out = follow_large_player(snaps, options=opt if isinstance(opt, dict) else None, last_price=last_px, ticker=ticker)
    out["secid"] = secid
    out["auth"] = {"ok": auth_ok, "message": auth_msg, "has_credentials": client.has_credentials}
    out["futoi_rows"] = len(rows)
    out["futoi_error"] = futoi_err
    out["conflict_signal"] = live_signal(snaps, last_price=last_px) if snaps else None
    return out


@app.get("/api/signals")
def signals_list() -> dict:
    ideas = load_ideas()
    return {"ideas": ideas[-40:], "count": len(ideas)}


@app.post("/api/signals")
def signals_add(body: SignalTakeIn) -> dict:
    client = get_client()
    sig = combo_trader.live_signal(client, body.ticker)
    if not sig.get("can_take"):
        raise HTTPException(409, sig.get("reason") or "сигнал нельзя взять")
    idea = save_idea(
        {
            "ticker": body.ticker,
            "score": body.score if body.score is not None else sig.get("score"),
            "structure": body.structure or sig.get("structure"),
            "title": body.title or sig.get("title"),
            "last": body.last,
            "iv": body.iv,
            "debit": body.debit,
            "reason": body.reason or sig.get("reason"),
            "legs": body.legs,
            "underlying": body.underlying,
            "expiration": body.expiration,
            "unit": sig.get("unit"),
        }
    )
    return {"saved": True, "idea": idea, "signal": sig}


@app.get("/api/quotes")
def quotes(tickers: str | None = Query(default=None)) -> dict:
    client = get_client()
    names = [t.strip() for t in (tickers or ",".join(WATCHLIST_CORE)).split(",") if t.strip()]
    names = names[:16]
    mapping: list[tuple[str, str]] = []
    for t in names:
        try:
            mapping.append((t, _cached(f"front:{t}", 60.0, lambda ticker=t: client.front_contract(ticker))))
        except Exception:  # noqa: BLE001
            continue
    secids = [s for _, s in mapping]
    try:
        rows = client.forts_quotes(secids) if secids else []
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"quotes failed: {exc}") from exc
    by_sec = {str(r.get("SECID")): r for r in rows}
    out = []
    for ticker, secid in mapping:
        md = by_sec.get(secid) or {}
        last = float(md.get("LAST") or 0) or None
        bid = float(md.get("BID") or 0) or None
        offer = float(md.get("OFFER") or 0) or None
        out.append(
            {
                "ticker": ticker,
                "secid": secid,
                "last": last,
                "bid": bid,
                "offer": offer,
                "change": float(md["LASTCHANGE"]) if md.get("LASTCHANGE") is not None else None,
                "change_pct": float(md["LASTTOPREVPRICE"]) if md.get("LASTTOPREVPRICE") is not None else None,
                "oi": float(md["OPENPOSITION"]) if md.get("OPENPOSITION") is not None else None,
                "updatetime": md.get("UPDATETIME"),
            }
        )
    return {"quotes": out, "count": len(out), "msk_now": msk_now().strftime("%H:%M:%S")}


def _paper_marks(client: MoexClient, acc: dict) -> dict[str, dict[str, Any]]:
    pos = acc.get("positions") or {}
    secids = list(pos.keys())
    if not secids:
        return {}
    rows = client.forts_quotes(secids)
    by = {str(r.get("SECID")): r for r in rows}
    marks = {}
    for secid in secids:
        md = by.get(secid) or {}
        step = float((pos[secid] or {}).get("stepprice") or 1) or 1.0
        marks[secid] = {
            "last": float(md.get("LAST") or 0) or None,
            "bid": float(md.get("BID") or 0) or None,
            "offer": float(md.get("OFFER") or 0) or None,
            "stepprice": step,
            "initial_margin": None,
        }
    return marks


def _paper_store(ticker: str | None):
    return None


@app.get("/api/trade-analysis")
def trade_analysis_report() -> dict:
    return trade_analysis.build_report(client=get_client())


@app.get("/api/paper")
def paper_account(ticker: str | None = Query(default=None)) -> dict:
    client = get_client()
    acc = paper_book.load_account(store=_paper_store(ticker))
    try:
        marks = _paper_marks(client, acc)
    except Exception:  # noqa: BLE001
        marks = {}
    marked = paper_book.mark_account(acc, marks)
    paper_book.persist_peak(float(marked.get("peak_equity") or 0), store=_paper_store(ticker))
    return marked


@app.post("/api/paper/order")
def paper_order(body: PaperOrderIn) -> dict:
    client = get_client()
    ticker = body.ticker or "Si"
    try:
        secid = body.secid or _cached(
            f"front:{ticker}",
            60.0,
            lambda: _tradable_secid(client, ticker),
        )
        snap = client.contract_snapshot(secid)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"нет котировки: {exc}") from exc
    md = snap.get("marketdata") or {}
    sec = snap.get("security") or {}
    bid = float(md.get("BID") or 0)
    offer = float(md.get("OFFER") or 0)
    last = float(md.get("LAST") or 0)
    side = body.side.lower().strip()
    if side == "buy":
        px = offer or last or bid
    elif side == "sell":
        px = bid or last or offer
    else:
        raise HTTPException(400, "side: buy или sell")
    if not px:
        raise HTTPException(409, "нет bid/ask — сессия закрыта или нет сделки")
    fee = float(sec.get("BUYSELLFEE") or 0) * body.qty
    step = _paper_step(ticker, sec)
    margin = float(sec.get("INITIALMARGIN") or 0)
    store = _paper_store(ticker)

    def mutate(acc0: dict) -> dict:
        pos0 = (acc0.get("positions") or {}).get(secid) or {}
        old_qty = int(pos0.get("qty") or 0)
        signed = body.qty if side == "buy" else -body.qty
        extra = max(abs(old_qty + signed) - abs(old_qty), 0) * margin
        used = paper_book.go_used(acc0, {secid: {"initial_margin": margin}})
        capital = float(acc0.get("capital") or paper_book.DEFAULT_CAPITAL)
        if extra and used + extra > capital:
            raise HTTPException(409, f"ГО {used + extra:.0f} ₽ больше капитала {capital:.0f} ₽")
        return paper_book.apply_fill(
            acc0,
            secid=secid,
            ticker=ticker,
            side=side,
            qty=body.qty,
            price=px,
            stepprice=step,
            fee=fee,
            initial_margin=margin,
        )

    acc = paper_book.update_account(mutate, store=store)
    fill = (acc.get("fills") or [{}])[-1]
    trade_journal.record_fill(
        ticker=ticker,
        secid=secid,
        side=side,
        qty=body.qty,
        price=float(px),
        fee=fee,
        stepprice=step,
        realized=float(fill.get("realized") or 0),
        context=trade_journal.market_context(
            {},
            {"bid": bid or None, "offer": offer or None, "last": last or None, "go": margin, "stepprice": step},
            reason="ручная paper-сделка",
            source="manual",
        ),
    )
    try:
        marks = _paper_marks(client, acc)
    except Exception:  # noqa: BLE001
        marks = {secid: {"last": last or px, "bid": bid or None, "offer": offer or None, "stepprice": step, "initial_margin": float(sec.get("INITIALMARGIN") or 0) or None}}
    marked = paper_book.mark_account(acc, marks)
    marked["fill"] = {"secid": secid, "side": side, "qty": body.qty, "price": px, "fee": round(fee, 2)}
    return marked


@app.post("/api/paper/close")
def paper_close(ticker: str | None = Query(default=None), secid: str | None = Query(default=None)) -> dict:
    client = get_client()
    acc = paper_book.load_account(store=_paper_store(ticker))
    positions = dict(acc.get("positions") or {})
    targets = []
    for sid, pos in positions.items():
        if secid and sid != secid:
            continue
        if ticker and pos.get("ticker") != ticker:
            continue
        targets.append((sid, pos))
    if not targets:
        return paper_book.mark_account(acc, {})
    for sid, pos in targets:
        qty = abs(int(pos.get("qty") or 0))
        if qty <= 0:
            continue
        side = "sell" if int(pos["qty"]) > 0 else "buy"
        paper_order(PaperOrderIn(ticker=str(pos.get("ticker") or ticker or "Si"), secid=sid, side=side, qty=qty))
        acc = paper_book.load_account(store=_paper_store(ticker))
    try:
        marks = _paper_marks(client, acc)
    except Exception:  # noqa: BLE001
        marks = {}
    return paper_book.mark_account(acc, marks)


@app.post("/api/paper/reset")
def paper_reset(capital: float = Query(default=paper_book.DEFAULT_CAPITAL, ge=10_000, le=10_000_000)) -> dict:
    acc = paper_book.reset_account(capital)
    return paper_book.mark_account(acc, {})


@app.get("/api/combo/status")
def combo_status() -> dict:
    """Fast path: return saved plan. Background trader refreshes it."""
    return combo_trader.status_payload(get_client())


@app.post("/api/combo/take")
def combo_take() -> dict:
    try:
        return combo_trader.take_signal(get_client())
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/combo/enable")
def combo_enable(enabled: bool = Query(default=True)) -> dict:
    combo_trader.set_enabled(enabled)
    return combo_trader.status_payload(get_client())


@app.post("/api/combo/reset_forward")
def combo_reset_forward(
    capital: float = Query(default=paper_book.DEFAULT_CAPITAL, ge=10_000, le=10_000_000),
) -> dict:
    """Reset paper account and trader state for a clean FIZ-fade forward window."""
    combo_trader.reset_forward(capital)
    client = get_client()
    try:
        plan, _mkt, marked = combo_trader.plan_now(client, force=True)
        return combo_trader.status_payload(client, plan=plan, marked=marked)
    except Exception as exc:  # noqa: BLE001
        payload = combo_trader.status_payload(client)
        payload["last_error"] = str(exc)
        return payload


@app.get("/api/btc/status")
def btc_status() -> dict:
    return btc_trader.status_payload()


@app.post("/api/btc/take")
def btc_take() -> dict:
    try:
        return btc_trader.take_signal(get_client())
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/btc/enable")
def btc_enable(enabled: bool = Query(default=True)) -> dict:
    btc_trader.set_enabled(enabled)
    return btc_trader.status_payload()


@app.get("/api/sv/status")
def sv_status() -> dict:
    return sv_trader.status_payload()


@app.post("/api/sv/take")
def sv_take() -> dict:
    try:
        return sv_trader.take_signal(get_client())
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/sv/enable")
def sv_enable(enabled: bool = Query(default=True)) -> dict:
    sv_trader.set_enabled(enabled)
    return sv_trader.status_payload()


@app.get("/api/br/status")
def br_status() -> dict:
    return br_trader.status_payload()


@app.post("/api/br/take")
def br_take() -> dict:
    try:
        return br_trader.take_signal(get_client())
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/br/enable")
def br_enable(enabled: bool = Query(default=True)) -> dict:
    br_trader.set_enabled(enabled)
    return br_trader.status_payload()


@app.get("/api/ri/status")
def ri_status() -> dict:
    return ri_trader.status_payload()


@app.post("/api/ri/take")
def ri_take() -> dict:
    try:
        return ri_trader.take_signal(get_client())
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/ri/enable")
def ri_enable(enabled: bool = Query(default=True)) -> dict:
    ri_trader.set_enabled(enabled)
    return ri_trader.status_payload()


@app.get("/api/sr/status")
def sr_status() -> dict:
    return sr_trader.status_payload()


@app.post("/api/sr/take")
def sr_take() -> dict:
    try:
        return sr_trader.take_signal(get_client())
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/sr/enable")
def sr_enable(enabled: bool = Query(default=True)) -> dict:
    sr_trader.set_enabled(enabled)
    return sr_trader.status_payload()


def _follow_status(ticker: str) -> dict:
    return follow_trader.trader_for(ticker).status_payload()


def _follow_take(ticker: str) -> dict:
    try:
        return follow_trader.trader_for(ticker).take_signal(get_client())
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


def _follow_enable(ticker: str, enabled: bool) -> dict:
    follow_trader.trader_for(ticker).set_enabled(enabled)
    return follow_trader.trader_for(ticker).status_payload()


@app.get("/api/oj/status")
def oj_status() -> dict:
    return _follow_status("OJ")


@app.post("/api/oj/take")
def oj_take() -> dict:
    return _follow_take("OJ")


@app.post("/api/oj/enable")
def oj_enable(enabled: bool = Query(default=True)) -> dict:
    return _follow_enable("OJ", enabled)


@app.get("/api/ff/status")
def ff_status() -> dict:
    return _follow_status("FF")


@app.post("/api/ff/take")
def ff_take() -> dict:
    return _follow_take("FF")


@app.post("/api/ff/enable")
def ff_enable(enabled: bool = Query(default=True)) -> dict:
    return _follow_enable("FF", enabled)


@app.get("/api/gd/status")
def gd_status() -> dict:
    return _follow_status("GD")


@app.post("/api/gd/take")
def gd_take() -> dict:
    return _follow_take("GD")


@app.post("/api/gd/enable")
def gd_enable(enabled: bool = Query(default=True)) -> dict:
    return _follow_enable("GD", enabled)


def _traded_item(ticker: str, secid: str) -> dict[str, str]:
    name = TRADED_NAMES[ticker]
    return {"ticker": ticker, "name": name, "label": f"{name} ({ticker})", "secid": secid}


def _traded_secid(client: MoexClient, ticker: str, fallback: str) -> str:
    try:
        if ticker == "Si":
            return client.front_contract("Si")
        return _tradable_secid(client, ticker)
    except Exception:  # noqa: BLE001
        return fallback


def traded_instruments(client: MoexClient, found: dict[str, str] | None = None) -> list[dict[str, str]]:
    """Picker list: only the instruments the terminal trades."""
    found = found or {}
    items = []
    for ticker in TRADED_TICKERS:
        fallback = found.get(ticker) or TRADED_FALLBACK_SECID[ticker]
        items.append(_traded_item(ticker, _traded_secid(client, ticker, fallback)))
    return items


@app.get("/api/instruments")
def instruments() -> dict:
    items = traded_instruments(get_client())
    return {"instruments": items, "count": len(items)}


@app.get("/api/timeframes")
def timeframes() -> dict:
    return {"timeframes": [{"id": k, **v} for k, v in TIMEFRAMES.items()]}


def _bars_from_raw(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "time": str(r.get("begin") or r.get("time") or "")[:19],
            "open": float(r["open"]),
            "high": float(r["high"]),
            "low": float(r["low"]),
            "close": float(r["close"]),
            "volume": int(r.get("volume") or 0),
        }
        for r in raw
        if r.get("begin") or r.get("time")
    ]


def _to_ts(value: str) -> int | None:
    return wall_ts(value)


def _fetch_bars(
    client: MoexClient, ticker: str, secid: str, till_date: str, tf: str, days: int
) -> tuple[list[dict[str, Any]], str, str, list[dict[str, str]]]:
    """Fetch bars for TF using native ISS intervals (1/60/24), then aggregate.

    Previously every intraday TF pulled continuous 1m history — that timed out on
    15m/60m/4h switches, so the UI kept the previous chart and looked "stuck".
    """
    spec = TIMEFRAMES.get(tf, TIMEFRAMES["5"])
    minutes = int(spec["minutes"])
    src_interval = _TF_SOURCE_INTERVAL.get(tf, 1)
    hist_days = max(int(days), 1)
    if src_interval == 1:
        hist_days = min(hist_days, _MAX_1M_HISTORY_DAYS)

    till = date.fromisoformat(till_date)
    from_date = (till - timedelta(days=max(hist_days - 1, 0))).isoformat()
    rolls: list[dict[str, str]] = []

    def _finalize(raw: list[dict[str, Any]], start: str) -> tuple[list[dict[str, Any]], str, str, list[dict[str, str]]]:
        if not raw:
            return [], start, till_date, rolls
        if src_interval == minutes or (tf == "D" and src_interval == 24):
            return _bars_from_raw(raw), start, till_date, rolls
        return client.aggregate_candles(raw, minutes), start, till_date, rolls

    # Daily: prefer continuous stitch (cheap at interval=24).
    if tf == "D" or src_interval == 24:
        hist_start = (till - timedelta(days=hist_days)).isoformat()
        try:
            raw, rolls = client.candles_continuous(ticker, hist_start, till_date, interval=24)
            if raw:
                return _finalize(raw, hist_start)
        except Exception:  # noqa: BLE001
            rolls = []
        raw = client.candles(secid, from_date=hist_start, till_date=till_date, interval=24)
        return _finalize(raw, hist_start)

    # Intraday: single front contract first (fast path).
    raw = client.candles(secid, from_date=from_date, till_date=till_date, interval=src_interval)
    if raw:
        return _finalize(raw, from_date)

    # Fallback: continuous at the same native interval (never force 1m for 60/240).
    try:
        raw, rolls = client.candles_continuous(ticker, from_date, till_date, interval=src_interval)
    except Exception:  # noqa: BLE001
        rolls = []
        raw = []
    if raw:
        return _finalize(raw, from_date)

    # Last resort for sub-hour TF: shorter 1m window on front only.
    if src_interval != 1 and minutes < 60:
        short_from = (till - timedelta(days=2)).isoformat()
        raw = client.candles(secid, from_date=short_from, till_date=till_date, interval=1)
        if raw:
            return client.aggregate_candles(raw, minutes), short_from, till_date, rolls

    return [], from_date, till_date, rolls


@app.get("/api/terminal/{ticker}")
def terminal(
    ticker: str = "Si",
    day: str | None = Query(default=None),
    tf: str = Query(default="5"),
    days: int | None = Query(default=None, ge=1, le=365),
) -> dict:
    client = get_client()
    requested_till = day or date.today().isoformat()
    timeframe = tf if tf in TIMEFRAMES else "5"
    history_days = days or DEFAULT_HISTORY_DAYS.get(timeframe, 7)
    # Free ISS FUTOI lags ~14–15 calendar days; keep that anchor for unauth / 401 fallback.
    # When live ALGOPACK token works (delay=0), do NOT inflate the window — large FUTOI
    # ranges are multi-minute and freeze the chart at «загрузка 60…».
    free_delay = 15 if client.free_futoi_delay_days == 0 else client.free_futoi_delay_days
    last_free_futoi_day = (date.today() - timedelta(days=free_delay)).isoformat()
    # Hour+ free-only: expand candles so one fetch covers the delayed FUTOI window.
    if (not client.has_credentials) and _TF_SOURCE_INTERVAL.get(timeframe, 1) != 1:
        lag_days = max(0, (date.fromisoformat(requested_till) - date.fromisoformat(last_free_futoi_day)).days)
        history_days = max(history_days, lag_days + DEFAULT_HISTORY_DAYS.get(timeframe, 7))
    # Cap authenticated FUTOI/candle window — ALGOPACK slows hard past ~7–8 days.
    if client.has_credentials and days is None:
        history_days = min(history_days, 7)
    # Candles always go to requested day (live chart). FUTOI may need clamp / fallback.
    till_date = requested_till
    free_futoi_only = False
    futoi_till = till_date
    if not client.has_credentials and till_date > last_free_futoi_day:
        futoi_till = last_free_futoi_day
        free_futoi_only = True
    rolls: list[dict[str, str]] = []

    try:
        secid = _tradable_secid(client, ticker)
        bars, from_date, chart_till, rolls = _fetch_bars(
            client, ticker, secid, till_date, timeframe, history_days
        )

        daily = summarize_daily(client.daily_open_positions(asset=_oi_asset(ticker)))
        futoi_rows: list = []
        futoi_error: str | None = None
        futoi_from = from_date

        def _load_futoi(start: str, end: str) -> list:
            return client.futoi(ticker=ticker, from_date=start, till_date=end)

        try:
            if free_futoi_only and futoi_till < from_date:
                futoi_rows = []
            else:
                if free_futoi_only and futoi_till < chart_till:
                    futoi_from = (
                        date.fromisoformat(futoi_till) - timedelta(days=max(history_days - 1, 0))
                    ).isoformat()
                futoi_rows = _load_futoi(futoi_from, futoi_till)
        except Exception as exc:  # noqa: BLE001
            futoi_error = str(exc)
            futoi_rows = []

        # Saved login/token present but rejected → fall back to free FUTOI window for markers.
        if not futoi_rows and client.has_credentials and chart_till > last_free_futoi_day:
            try:
                futoi_till = last_free_futoi_day
                futoi_from = (
                    date.fromisoformat(futoi_till) - timedelta(days=max(history_days - 1, 0))
                ).isoformat()
                futoi_rows = _load_futoi(futoi_from, futoi_till)
                free_futoi_only = True
                if futoi_error:
                    futoi_error = f"{futoi_error} · fallback free до {futoi_till}"
                else:
                    futoi_error = f"auth FUTOI недоступен · fallback free до {futoi_till}"
            except Exception as exc:  # noqa: BLE001
                futoi_error = f"{futoi_error or ''} · free fallback: {exc}".strip(" ·")

        snaps = pivot_futoi_snapshots(futoi_rows) if futoi_rows else []
        bar_minutes = int(TIMEFRAMES[timeframe]["minutes"])
        if snaps and bars:
            layers = build_terminal_layers(snaps, bars, bar_minutes=bar_minutes)
            mode = "live" if client.has_credentials and not free_futoi_only else "live_price_free_futoi"
            futoi_available = True
        else:
            layers = {
                "physic_long": [], "physic_short": [], "yur_long": [], "yur_short": [],
                "clusters": [], "stops": [], "timeline": [],
            }
            mode = "live_price" if not futoi_error else "live_price_futoi_error"
            futoi_available = False
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"Terminal build failed: {exc}") from exc

    if not bars:
        raise HTTPException(404, f"No candles for {secid} from {from_date} to {chart_till}")

    chart_candles = []
    for b in bars:
        ts = wall_ts(b["time"][:19])
        if ts is None:
            continue
        chart_candles.append(
            {"time": ts, "open": b["open"], "high": b["high"], "low": b["low"], "close": b["close"], "volume": b["volume"]}
        )

    def _markers(items: list[dict]) -> list[dict]:
        out = []
        for m in items:
            ts = wall_ts(m["time"][:19])
            if ts is None:
                continue
            out.append({**m, "time": ts})
        return out

    banner = None
    if free_futoi_only:
        banner = (
            f"Цена live до {chart_till}. Метки Ф/Ю free ISS только до {futoi_till}. "
            f"Сохранённый MOEX доступ не принимает FUTOI (401) — обновите token на /setup."
        )
    elif not futoi_available:
        if not client.has_credentials:
            banner = (
                f"График live {from_date} → {chart_till}, но FUTOI пуст. "
                f"Token на /setup или free окно до {last_free_futoi_day}."
            )
        else:
            banner = f"FUTOI {from_date} → {chart_till} пустой или ошибка: {futoi_error}"

    futoi_snapshot = None
    if snaps:
        last = snaps[-1]
        fiz_l, fiz_s = int(last.get("fiz_long") or 0), int(last.get("fiz_short") or 0)
        yur_l, yur_s = int(last.get("yur_long") or 0), int(last.get("yur_short") or 0)
        futoi_snapshot = {
            "time": last.get("time"),
            "fiz_long": fiz_l,
            "fiz_short": fiz_s,
            "fiz_net": fiz_l - fiz_s,
            "yur_long": yur_l,
            "yur_short": yur_s,
            "yur_net": yur_l - yur_s,
            "fiz_long_accounts": last.get("fiz_long_accounts"),
            "fiz_short_accounts": last.get("fiz_short_accounts"),
            "yur_long_accounts": last.get("yur_long_accounts"),
            "yur_short_accounts": last.get("yur_short_accounts"),
        }

    extra_series: dict[str, list] = {"fiz_net": [], "yur_net": [], "conflict": [], "delta": [], "oi": [], "hi2": [], "basis": []}
    levels = cluster_levels(layers.get("clusters") or [])
    sessions_out = []
    for s in session_markers(from_date, chart_till):
        ts = _to_ts(s["time"])
        if ts is not None:
            sessions_out.append({**s, "time": ts})
    cot = {"series": [], "last": None, "delta_week": None}
    market: dict[str, Any] = {}
    security: dict[str, Any] = {}
    backtest = {"trades": 0}
    spot_info: dict[str, Any] = {}
    hi2_latest: dict[str, Any] | None = None

    try:
        snap = client.contract_snapshot(secid)
        market = snap.get("marketdata") or {}
        security = snap.get("security") or {}
    except Exception:  # noqa: BLE001
        market = {}
        security = {}

    # COT history is optional and was freezing the chart (ISS openpositions-by-date stalls).
    # Skip in the hot path; desk/crisis can still compute it elsewhere if needed.
    cot = {"series": [], "last": None, "delta_week": None}

    timeline = layers.get("timeline") or []
    for row in timeline:
        ts = _to_ts(str(row.get("time") or ""))
        if ts is None:
            continue
        extra_series["fiz_net"].append({"time": ts, "value": row.get("fiz_net") or 0})
        extra_series["yur_net"].append({"time": ts, "value": row.get("yur_net") or 0})
        extra_series["conflict"].append({"time": ts, "value": row.get("conflict_score") or 50})

    # tradestats / hi2 / spot-basis намеренно не в hot-path terminal:
    # ALGOPACK/ISS на них часто висит 30–60s и оставляет UI на «загрузка 60…».
    # Метки Ф/Ю идут из FUTOI; дельту/базис можно вернуть отдельным лёгким poll.
    spot_pair = SPOT_MAP.get(ticker)
    if spot_pair:
        spot_info = {"secid": spot_pair[0], "last": None, "mult": spot_pair[1], "basis": None}

    try:
        backtest = backtest_conflict(timeline, bars)
    except Exception:  # noqa: BLE001
        backtest = {"trades": 0, "error": "backtest failed"}
    try:
        strategy = backtest_conflict_straddle(timeline, bars)
    except Exception:  # noqa: BLE001
        strategy = {"id": "conflict_straddle", "trades": 0, "error": "strategy failed"}

    try:
        cluster_marks = _markers(layers.get("clusters") or [])
        playbook = backtest_playbook(cluster_marks, chart_candles)
        playbook["live_hits"] = live_pattern_hits(cluster_marks, chart_candles)
        go = float(security.get("INITIALMARGIN") or 0) or None
        try:
            paper_marked = paper_book.mark_account(paper_book.load_account(), {})
            equity = float(paper_marked.get("equity") or EQUITY_DEFAULT)
        except Exception:  # noqa: BLE001
            equity = EQUITY_DEFAULT
        if ticker == "BT":
            fade_plan = btc_trader.load_state().get("plan") or None
            if not fade_plan:
                fade_plan = btc_build_plan([], equity=equity, go=float(go or 0))
            playbook["combo"] = fade_plan
            playbook["combo_trader"] = btc_trader.status_payload(plan=fade_plan)
        elif ticker == "SV":
            fade_plan = sv_trader.load_state().get("plan") or None
            if not fade_plan:
                fade_plan = sv_build_plan([], equity=equity, go=float(go or 0))
            playbook["combo"] = fade_plan
            playbook["combo_trader"] = sv_trader.status_payload(plan=fade_plan)
        elif ticker == "BR":
            fade_plan = br_trader.load_state().get("plan") or None
            if not fade_plan:
                fade_plan = br_build_plan([], equity=equity, go=float(go or 0))
            playbook["combo"] = fade_plan
            playbook["combo_trader"] = br_trader.status_payload(plan=fade_plan)
        elif ticker == "RI":
            fade_plan = ri_trader.load_state().get("plan") or None
            if not fade_plan:
                fade_plan = ri_build_plan([], equity=equity, go=float(go or 0))
            playbook["combo"] = fade_plan
            playbook["combo_trader"] = ri_trader.status_payload(plan=fade_plan)
        elif ticker == "SR":
            fade_plan = sr_trader.load_state().get("plan") or None
            if not fade_plan:
                fade_plan = sr_build_plan([], equity=equity, go=float(go or 0))
            playbook["combo"] = fade_plan
            playbook["combo_trader"] = sr_trader.status_payload(plan=fade_plan)
        elif ticker in follow_trader.TRADERS:
            trader = follow_trader.trader_for(ticker)
            fade_plan = trader.load_state().get("plan") or None
            if not fade_plan:
                fade_plan = follow_build_plan(follow_spec(ticker), [], equity=equity, go=float(go or 0))
            playbook["combo"] = fade_plan
            playbook["combo_trader"] = trader.status_payload(plan=fade_plan)
        else:
            fade_plan = (combo_trader.load_state().get("plan") or None)
            if not fade_plan:
                fade_plan = build_plan([], equity=equity, go=float(go or 0))
            playbook["combo"] = fade_plan
            playbook["combo_trader"] = combo_trader.status_payload(plan=fade_plan)
    except Exception as exc:  # noqa: BLE001
        playbook = {"patterns": [], "working": [], "best": None, "error": str(exc)}

    last_price = chart_candles[-1]["close"] if chart_candles else None
    delta_last = extra_series["delta"][-1]["value"] if extra_series["delta"] else None
    analysis = build_analysis(
        ticker=ticker,
        name=MoexClient._INSTRUMENT_NAMES.get(ticker, ticker),
        daily=daily if isinstance(daily, dict) else {},
        snapshot=futoi_snapshot,
        timeline=timeline,
        levels=levels,
        spot=spot_info,
        backtest=backtest,
        last_price=last_price,
        delta_last=delta_last,
        hi2_latest=hi2_latest,
    )

    return {
        "ticker": ticker,
        "secid": secid,
        "day": chart_till,
        "from_date": from_date,
        "till_date": chart_till,
        "history_days": history_days,
        "timeframe": timeframe,
        "timeframe_label": TIMEFRAMES[timeframe]["label"],
        "last_free_futoi_day": last_free_futoi_day,
        "futoi_till": futoi_till,
        "free_futoi_only": free_futoi_only,
        "live_chart": True,
        "futoi_available": futoi_available,
        "futoi_error": futoi_error,
        "mode": mode,
        "delay_days": client.free_futoi_delay_days,
        "candles": chart_candles,
        "layers": {
            k: _markers(layers.get(k) or [])
            for k in ("physic_long", "physic_short", "yur_long", "yur_short", "clusters", "stops")
        },
        "timeline": [
            {**row, "time": _to_ts(str(row.get("time") or ""))}
            for row in (layers.get("timeline") or [])
            if _to_ts(str(row.get("time") or ""))
        ],
        "daily": daily,
        "futoi_snapshot": futoi_snapshot,
        "signal_marks": [
            {**row, "time": _to_ts(str(row.get("time") or ""))}
            for row in (
                btc_signal_marks(snaps)
                if ticker == "BT"
                else sv_signal_marks(snaps)
                if ticker == "SV"
                else br_signal_marks(snaps)
                if ticker == "BR"
                else ri_signal_marks(snaps)
                if ticker == "RI"
                else sr_signal_marks(snaps)
                if ticker == "SR"
                else follow_trader.marks_for(ticker, snaps)
                if ticker in follow_trader.TRADERS
                else signal_marks(snaps)
            )
            if _to_ts(str(row.get("time") or ""))
        ],
        "stats": {
            "bars": len(chart_candles),
            "futoi_points": len(snaps),
            "physic_long_events": len(layers.get("physic_long") or []),
            "physic_short_events": len(layers.get("physic_short") or []),
            "yur_long_events": len(layers.get("yur_long") or []),
            "yur_short_events": len(layers.get("yur_short") or []),
            "clusters": len(layers.get("clusters") or []),
            "stops": len(layers.get("stops") or []),
        },
        "banner": banner,
        "setup_url": "/setup",
        "rolls": rolls,
        "series": extra_series,
        "levels": levels,
        "sessions": sessions_out,
        "cot": cot,
        "market": market,
        "backtest": backtest,
        "playbook": playbook,
        "strategy": {
            **{k: v for k, v in strategy.items() if k not in ("trades_all", "trades")},
            "n": int(strategy.get("trades") or 0) if not isinstance(strategy.get("trades"), list) else len(strategy.get("trades") or []),
            "trades": [
                {
                    **tr,
                    "time": _to_ts(str(tr.get("time") or "")) or tr.get("time"),
                    "exit_time": _to_ts(str(tr.get("exit_time") or "")) or tr.get("exit_time"),
                }
                for tr in (strategy.get("trades_all") or [])
                if tr
            ],
            "fade": backtest,
        },
        "spot": spot_info,
        "hi2_latest": hi2_latest,
        "analysis": analysis,
        "cluster_threshold": layers.get("cluster_threshold"),
        "tf_minutes": layers.get("tf_minutes") or int(TIMEFRAMES[timeframe]["minutes"]),
        "live": build_quote(
            ticker=ticker,
            secid=secid,
            security=security,
            market=market,
            tf_minutes=int(TIMEFRAMES[timeframe]["minutes"]),
            basis=(spot_info or {}).get("basis"),
        ) if market else None,
    }


@app.get("/api/signal/{ticker}")
def signal(ticker: str = "Si") -> dict:
    client = get_client()
    daily = summarize_daily(client.daily_open_positions(asset=_oi_asset(ticker)))
    futoi_part = None
    futoi_error = None
    try:
        rows = client.futoi(ticker=ticker, latest=True) if client.has_credentials else client.futoi(ticker=ticker)
        signals = build_signals(rows)
        futoi_part = signals[-1] if signals else None
    except Exception as exc:  # noqa: BLE001
        futoi_error = str(exc)
    return {"ticker": ticker, "daily": daily, "futoi_latest": futoi_part, "futoi_error": futoi_error}


@app.get("/api/watchlist")
def watchlist() -> dict:
    client = get_client()
    try:
        rows = client.futoi_latest_all()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"watchlist failed: {exc}") from exc
    snaps = pivot_futoi_snapshots(rows)
    by_ticker: dict[str, dict[str, Any]] = {}
    for snap in snaps:
        ticker = str(snap.get("ticker") or "")
        if not ticker:
            continue
        fiz_net = int(snap.get("fiz_long") or 0) - int(snap.get("fiz_short") or 0)
        yur_net = int(snap.get("yur_long") or 0) - int(snap.get("yur_short") or 0)
        if fiz_net > 0 and yur_net < 0:
            conflict = "crowd_long_yur_short"
            tone = "bear"
        elif fiz_net < 0 and yur_net > 0:
            conflict = "crowd_short_yur_long"
            tone = "bull"
        else:
            conflict = "aligned"
            tone = "neutral"
        by_ticker[ticker] = {
            "ticker": ticker,
            "name": client._INSTRUMENT_NAMES.get(ticker, ticker),
            "fiz_net": fiz_net,
            "yur_net": yur_net,
            "fiz_long_accounts": snap.get("fiz_long_accounts"),
            "fiz_short_accounts": snap.get("fiz_short_accounts"),
            "yur_long_accounts": snap.get("yur_long_accounts"),
            "yur_short_accounts": snap.get("yur_short_accounts"),
            "conflict": conflict,
            "tone": tone,
            "title_ru": (
                f"физ {fiz_net:+d} · юр {yur_net:+d} · "
                + (
                    "толпа лонг, юрики шорт" if tone == "bear"
                    else "толпа шорт, юрики лонг" if tone == "bull"
                    else "нет конфликта"
                )
            ),
            "time": snap.get("time"),
        }
    items = [item for item in by_ticker.values() if item["ticker"] in TRADED_TICKERS]
    items.sort(key=lambda x: abs(int(x.get("yur_net") or 0)), reverse=True)
    core = [i for i in items if i["ticker"] in WATCHLIST_CORE]
    return {"count": len(items), "core": core, "all": items}


@app.get("/api/correlation")
def correlation(days: int = Query(default=7, ge=3, le=30)) -> dict:
    client = get_client()
    till = date.today().isoformat()
    start = (date.today() - timedelta(days=days)).isoformat()
    nets: dict[str, list[float]] = {}
    series: dict[str, list[dict[str, Any]]] = {}
    for ticker in CORR_TICKERS:
        try:
            rows = client.futoi(ticker=ticker, from_date=start, till_date=till)
            snaps = pivot_futoi_snapshots(rows)
            pts = []
            for s in snaps:
                ts = _to_ts(str(s.get("time") or ""))
                if ts is None:
                    continue
                ynet = int(s.get("yur_long") or 0) - int(s.get("yur_short") or 0)
                pts.append({"time": ts, "value": ynet})
            series[ticker] = pts
            nets[ticker] = [p["value"] for p in pts]
        except Exception:  # noqa: BLE001
            series[ticker] = []
            nets[ticker] = []
    matrix: dict[str, dict[str, float | None]] = {}
    for a in CORR_TICKERS:
        matrix[a] = {}
        for b in CORR_TICKERS:
            matrix[a][b] = 1.0 if a == b else pearson(nets.get(a) or [], nets.get(b) or [])
    return {"tickers": CORR_TICKERS, "days": days, "matrix": matrix, "series": series}


def _nearest_series(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not items:
        return None
    weekly = [s for s in items if str(s.get("series_type") or "").upper() == "W"]
    pool = weekly or list(items)
    pool.sort(key=lambda s: str(s.get("expiration_date") or ""))
    return pool[0]


def _index_board(board: dict[str, Any]) -> tuple[dict[str, tuple[str, dict]], dict[tuple[str, float], dict]]:
    by_secid: dict[str, tuple[str, dict]] = {}
    by_key: dict[tuple[str, float], dict] = {}
    for side in ("call", "put"):
        for row in board.get(side) or []:
            secid = str(row.get("secid") or "")
            try:
                strike = float(row.get("strike") or 0)
            except (TypeError, ValueError):
                strike = 0.0
            if secid:
                by_secid[secid] = (side, row)
            if strike > 0:
                by_key[(side, strike)] = row
    return by_secid, by_key


def _series_public(row: dict[str, Any]) -> dict[str, Any]:
    call = row.get("call") or {}
    put = row.get("put") or {}
    return {
        "code": row.get("optionseries_code"),
        "type": row.get("series_type"),
        "expiration": row.get("expiration_date"),
        "central_strike": row.get("central_strike"),
        "futures_code": row.get("futures_code"),
        "call_oi": call.get("openposition"),
        "put_oi": put.get("openposition"),
        "call_volume": call.get("volume_contracts"),
        "put_volume": put.get("volume_contracts"),
    }


def _futures_price(client: MoexClient, asset: str, fut_code: str | None, board: dict[str, Any] | None = None) -> float | None:
    if fut_code:
        last = client.futures_last(str(fut_code))
        if last:
            return last
    sample = None
    if board:
        sample = (board.get("call") or board.get("put") or [None])[0]
    if sample and sample.get("secid"):
        try:
            quote = client.option_quote(asset, str(sample["secid"]))
        except Exception:  # noqa: BLE001
            quote = {}
        for key in ("underlying_price", "lastprice", "settleprice"):
            try:
                val = float(quote.get(key) or 0)
            except (TypeError, ValueError):
                continue
            if val > 0:
                return val
    return None


@app.get("/api/options/{ticker}/series")
def option_series(ticker: str = "Si") -> dict:
    client = get_client()
    asset = asset_code_for(ticker)
    try:
        raw = client.option_series(asset)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            return {"ticker": ticker, "asset": asset, "series": [], "error": "no_options"}
        raise HTTPException(502, f"option series failed: {exc}") from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"option series failed: {exc}") from exc
    items = [_series_public(row) for row in raw]
    nearest = _nearest_series(raw)
    fut_code = (nearest or {}).get("futures_code")
    underlying = _futures_price(client, asset, fut_code)
    return {
        "ticker": ticker,
        "asset": asset,
        "series": items,
        "nearest": _series_public(nearest) if nearest else None,
        "futures_code": fut_code,
        "underlying": underlying,
    }


@app.get("/api/options/{ticker}/board")
def option_board(
    ticker: str = "Si",
    series: str | None = Query(default=None),
    rows: int = Query(default=16, ge=4, le=40),
) -> dict:
    client = get_client()
    asset = asset_code_for(ticker)
    try:
        raw_series = client.option_series(asset)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise HTTPException(404, f"Нет опционов на {ticker}") from exc
        raise HTTPException(502, f"option series failed: {exc}") from exc
    chosen = None
    if series:
        chosen = next((s for s in raw_series if s.get("optionseries_code") == series), None)
    if chosen is None:
        chosen = _nearest_series(raw_series)
    if chosen is None:
        raise HTTPException(404, f"Нет серии опционов на {ticker}")
    code = str(chosen["optionseries_code"])
    try:
        board = client.option_board(asset, code, rows=rows)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"option board failed: {exc}") from exc
    fut_code = chosen.get("futures_code")
    underlying = _futures_price(client, asset, fut_code, board)
    expiration = str(chosen.get("expiration_date") or "")
    return {
        "ticker": ticker,
        "asset": asset,
        "series": code,
        "series_type": chosen.get("series_type"),
        "expiration": expiration,
        "years": years_to_expiry(expiration),
        "central_strike": chosen.get("central_strike"),
        "futures_code": fut_code,
        "underlying": underlying,
        "rows": chain_rows(board, chosen.get("central_strike"), underlying),
    }


@app.post("/api/options/{ticker}/construction")
def option_construction(ticker: str, body: ConstructionIn) -> dict:
    client = get_client()
    asset = asset_code_for(ticker)
    try:
        raw_series = client.option_series(asset)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise HTTPException(404, f"Нет опционов на {ticker}") from exc
        raise HTTPException(502, f"option series failed: {exc}") from exc
    chosen = None
    if body.series:
        chosen = next((s for s in raw_series if s.get("optionseries_code") == body.series), None)
    if chosen is None:
        chosen = _nearest_series(raw_series)
    if chosen is None:
        raise HTTPException(404, f"Нет серии опционов на {ticker}")
    code = str(chosen["optionseries_code"])
    fut_code = chosen.get("futures_code")
    expiration = str(chosen.get("expiration_date") or "")
    try:
        board = client.option_board(asset, code, rows=24)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"option board failed: {exc}") from exc
    forward = _futures_price(client, asset, fut_code, board)
    if not forward:
        raise HTTPException(502, "нет цены фьючерса")
    by_secid, by_key = _index_board(board)
    resolved: list[dict[str, Any]] = []
    for leg in body.legs:
        kind = str(leg.kind or "").lower().strip()
        if kind in ("fut", "future", "фьючерс"):
            kind = "futures"
        if kind not in ("call", "put", "futures"):
            raise HTTPException(400, f"неизвестный kind: {leg.kind}")
        qty = float(leg.qty)
        if qty == 0:
            continue
        if kind == "futures":
            entry = float(leg.entry) if leg.entry and leg.entry > 0 else float(forward)
            secid = leg.secid or fut_code
            resolved.append(
                {
                    "kind": "futures",
                    "qty": qty,
                    "secid": secid,
                    "strike": None,
                    "entry": entry,
                    "iv": None,
                    "label": f"{qty:+.0f} {secid}",
                }
            )
            continue
        row = None
        if leg.secid and leg.secid in by_secid:
            kind, row = by_secid[leg.secid]
        elif leg.strike:
            row = by_key.get((kind, float(leg.strike)))
        if not row:
            raise HTTPException(400, f"нет опциона {kind} {leg.secid or leg.strike}")
        strike = float(row["strike"])
        entry = float(leg.entry) if leg.entry and leg.entry > 0 else option_mid(row)
        if not entry:
            raise HTTPException(400, f"нет цены входа для {row.get('secid')}")
        iv_raw = float(leg.iv) if leg.iv and leg.iv > 0 else float(row.get("volatility") or 0)
        resolved.append(
            {
                "kind": kind,
                "qty": qty,
                "secid": row.get("secid"),
                "strike": strike,
                "entry": float(entry),
                "iv": as_vol(iv_raw) * 100.0,
                "label": f"{qty:+.0f} {kind} {strike:.0f}",
                "theorprice": row.get("theorprice"),
                "delta": row.get("delta"),
            }
        )
    if not resolved:
        raise HTTPException(400, "пустая конструкция")
    payload = construction_payload(
        resolved,
        float(forward),
        years_to_expiry(expiration),
        expiration,
        points=body.points,
        spot_min=body.spot_min,
        spot_max=body.spot_max,
    )
    payload.update(
        {
            "ticker": ticker,
            "asset": asset,
            "series": code,
            "futures_code": fut_code,
        }
    )
    return payload


# --- Si crisis audit (public ISS openpositions — no ALGOPACK/SSO) ---

@app.get("/api/crisis")
def crisis_dashboard() -> dict:
    """Full Si crisis dashboard: FIZ/YUR futures+options, board PCR/walls, alerts."""
    try:
        return _cached("crisis:dashboard", 90.0, crisis_audit.build_dashboard)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"crisis dashboard failed: {exc}") from exc


@app.get("/api/crisis/core")
def crisis_core(days: int = Query(default=18, ge=5, le=60)) -> dict:
    """Fast core: quotes + futures FIZ/YUR + alerts (no options board)."""
    try:
        return _cached(f"crisis:core:{days}", 60.0, lambda: crisis_audit.build_core(days))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"crisis core failed: {exc}") from exc


@app.get("/api/desk")
def analysis_desk(ticker: str = Query(default="Si")) -> dict:
    """One-screen analysis strip for the selected future, plus live YUR follow."""
    name = (ticker or "Si").strip() or "Si"
    try:
        if name == "Si":
            desk = {**_cached("crisis:desk", 75.0, crisis_audit.build_desk), "ticker": "Si"}
        else:
            desk = _cached(f"desk:instrument:{name}", 75.0, lambda name=name: _instrument_desk(name))
            desk = {**desk, "ticker": name}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"desk failed: {exc}") from exc
    try:
        follow = yur_follow_api(name)
        desk = {**desk, "yur_follow": follow}
    except Exception as exc:  # noqa: BLE001
        desk = {**desk, "yur_follow": {"ok": False, "reason": str(exc), "direction": "wait", "ticker": name}}
    return desk


@app.get("/api/crisis/siz6")
def crisis_siz6() -> dict:
    try:
        return _cached("crisis:siz6", 15.0, crisis_audit.fetch_siz6)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"SiZ6 failed: {exc}") from exc


@app.get("/api/crisis/futures")
def crisis_futures(days: int = Query(default=18, ge=5, le=40)) -> dict:
    try:
        core = _cached(f"crisis:core:{days}", 60.0, lambda: crisis_audit.build_core(days))
        return {
            "history": core.get("history") or [],
            "latest": core.get("positions"),
            "alerts": core.get("alerts") or [],
            "checklist": core.get("checklist") or [],
            "verdict": core.get("verdict"),
            "siz6": core.get("siz6"),
            "sih7": core.get("sih7"),
            "spot": core.get("spot"),
            "window5d": core.get("window5d"),
            "thresholds": core.get("thresholds") or {},
            "errors": core.get("errors") or [],
        }
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"futures openpositions failed: {exc}") from exc


@app.get("/api/crisis/options")
def crisis_options(day: str | None = Query(default=None)) -> dict:
    try:
        key = f"crisis:opt:{day or 'latest'}"
        return _cached(key, 120.0, lambda: crisis_audit.options_fiz_yur(day))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"options openpositions failed: {exc}") from exc


@app.get("/api/crisis/board")
def crisis_board() -> dict:
    try:
        return _cached("crisis:board", 60.0, crisis_audit.options_board_summary)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"options board failed: {exc}") from exc


@app.get("/api/crisis/alerts")
def crisis_alerts() -> dict:
    try:
        core = _cached("crisis:core:40", 60.0, lambda: crisis_audit.build_core(40))
        return {
            "asof": core.get("asof"),
            "verdict": core.get("verdict"),
            "alerts": core.get("alerts") or [],
            "checklist": core.get("checklist") or [],
            "thresholds": core.get("thresholds") or {},
            "positions": core.get("positions"),
            "siz6": core.get("siz6"),
            "window5d": core.get("window5d"),
            "errors": core.get("errors") or [],
        }
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"crisis alerts failed: {exc}") from exc
