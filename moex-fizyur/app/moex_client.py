from __future__ import annotations

import os
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any

import httpx

ISS_BASE = "https://iss.moex.com/iss"
PASSPORT_AUTH = "https://passport.moex.com/authenticate"
ALGOPACK_BASE = "https://apim.moex.com/iss"


class MoexClient:
    """MOEX ISS client: daily OI, FUTOI (fiz/yur), candles, front contract."""

    def __init__(
        self,
        login: str | None = None,
        password: str | None = None,
        algopack_token: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.login = (login or os.getenv("MOEX_LOGIN") or "").strip() or None
        self.password = (password or os.getenv("MOEX_PASSWORD") or "").strip() or None
        raw_tok = algopack_token if algopack_token is not None else os.getenv("MOEX_ALGOPACK_TOKEN")
        self.algopack_token = self._clean_token(raw_tok)
        self.timeout = float(timeout)
        self._timeout_cfg = httpx.Timeout(timeout, connect=25.0)
        self._local = threading.local()
        self._sessions: list[dict[str, Any]] = []
        self._sessions_lock = threading.Lock()

    def _session(self) -> dict[str, Any]:
        session = getattr(self._local, "session", None)
        if session is None or session.get("closed"):
            session = {
                "secure": httpx.Client(timeout=self._timeout_cfg, follow_redirects=True),
                "insecure": httpx.Client(timeout=self._timeout_cfg, follow_redirects=True, verify=False),
                "authed": False,
                "closed": False,
            }
            self._local.session = session
            with self._sessions_lock:
                self._sessions.append(session)
        return session

    @property
    def _client(self) -> httpx.Client:
        return self._session()["secure"]

    @property
    def _insecure_client(self) -> httpx.Client:
        return self._session()["insecure"]

    @property
    def _authed(self) -> bool:
        return bool(self._session().get("authed"))

    @_authed.setter
    def _authed(self, value: bool) -> None:
        self._session()["authed"] = bool(value)

    def _drop_session(self) -> None:
        session = getattr(self._local, "session", None)
        if not session:
            return
        session["closed"] = True
        for key in ("secure", "insecure"):
            try:
                session[key].close()
            except Exception:  # noqa: BLE001
                pass
        self._local.session = None

    def _http_get(self, client: httpx.Client, url: str, **kwargs) -> httpx.Response:
        """Bound one GET. A stuck SSL read must not freeze the other traders."""
        limit = float(kwargs.get("timeout") or self.timeout)
        box: dict[str, Any] = {}

        def run() -> None:
            try:
                box["resp"] = client.get(url, **kwargs)
            except Exception as exc:  # noqa: BLE001
                box["err"] = exc

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(limit + 2.0)
        if worker.is_alive():
            self._drop_session()
            raise httpx.TimeoutException(f"ISS не ответил за {limit:.0f} с")
        if "err" in box:
            raise box["err"]
        return box["resp"]

    def close(self) -> None:
        with self._sessions_lock:
            sessions = list(self._sessions)
            self._sessions.clear()
        for session in sessions:
            session["closed"] = True
            for key in ("secure", "insecure"):
                try:
                    session[key].close()
                except Exception:  # noqa: BLE001
                    pass

    @property
    def has_credentials(self) -> bool:
        return bool(self.login and self.password) or bool(self.algopack_token)

    @property
    def free_futoi_delay_days(self) -> int:
        return 0 if self.has_credentials else 15

    @staticmethod
    def _clean_token(token: str | None) -> str | None:
        if not token:
            return None
        t = token.strip().strip('"').strip("'")
        if t.lower().startswith("bearer "):
            t = t[7:].strip()
        return t or None

    def authenticate(self) -> bool:
        if not (self.login and self.password):
            return False
        # Cloud VMs often hit MITM/self-signed on passport — try secure then insecure.
        last: Exception | None = None
        for which in ("secure", "insecure"):
            client = self._client if which == "secure" else self._insecure_client
            try:
                resp = self._http_get(client, PASSPORT_AUTH, auth=(self.login, self.password), timeout=25.0)
                resp.raise_for_status()
                # copy cookies to both clients
                for k, v in client.cookies.items():
                    self._client.cookies.set(k, v)
                    self._insecure_client.cookies.set(k, v)
                self._authed = "MicexPassportCert" in self._client.cookies or "MicexPassportCert" in self._insecure_client.cookies
                if self._authed:
                    return True
            except Exception as exc:  # noqa: BLE001
                last = exc
                continue
        if last:
            raise last
        return False

    def test_futoi(self) -> tuple[bool, str]:
        """Try to fetch latest FUTOI slice; return (ok, message)."""
        errors: list[str] = []
        token = self._clean_token(self.algopack_token)
        # 1) ALGOPACK bearer
        if token:
            try:
                url = f"{ALGOPACK_BASE}/analyticalproducts/futoi/securities/si.json"
                resp = self._http_get(
                    self._insecure_client,
                    url,
                    params={"latest": 1, "iss.meta": "off", "iss.only": "futoi"},
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=25.0,
                )
                if resp.status_code == 401:
                    errors.append("ALGOPACK token: 401 Unauthorized (просрочен/отозван)")
                else:
                    resp.raise_for_status()
                    payload = resp.json()
                    block = payload.get("futoi") or {}
                    if block.get("columns") == ["ERROR_MESSAGE"]:
                        errors.append(str((block.get("data") or [["unknown"]])[0][0]))
                    elif not block.get("data"):
                        errors.append("ALGOPACK: пустой FUTOI")
                    else:
                        return True, f"OK ALGOPACK, строк: {len(block['data'])}"
            except httpx.TimeoutException:
                errors.append("ALGOPACK: timeout")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"ALGOPACK: {exc}")
        # 2) passport → ISS
        if self.login and self.password:
            try:
                self.authenticate()
                url = f"{ISS_BASE}/analyticalproducts/futoi/securities/si.json"
                resp = self._http_get(
                    self._insecure_client,
                    url,
                    params={"latest": 1, "iss.meta": "off", "iss.only": "futoi"},
                    timeout=25.0,
                )
                resp.raise_for_status()
                payload = resp.json()
                block = payload.get("futoi") or {}
                if block.get("columns") == ["ERROR_MESSAGE"]:
                    errors.append(str((block.get("data") or [["unknown"]])[0][0]))
                elif not block.get("data"):
                    errors.append("passport/ISS: пустой FUTOI")
                else:
                    return True, f"OK passport, строк: {len(block['data'])}"
            except httpx.TimeoutException:
                errors.append("passport.moex.com: timeout с cloud")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"passport: {exc}")
        if not errors:
            return False, "Нет MOEX_LOGIN/PASSWORD и ALGOPACK token"
        return False, " · ".join(errors)

    def _ensure_auth(self) -> None:
        if self.login and self.password and not self._authed:
            self.authenticate()

    def _get_json(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        tries: int = 4,
        request_timeout: float | None = None,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {}
        token = self._clean_token(self.algopack_token)
        # Prefer passport/ISS when we have login (ALGOPACK token may be stale).
        use_algo = bool(token) and not (self.login and self.password)
        if "apim.moex.com" in url and token:
            use_algo = True
        # Cloud Agent / MITM proxies break default TLS verify — always use insecure client.
        req_url = url
        if use_algo:
            if ISS_BASE in req_url:
                req_url = req_url.replace(ISS_BASE, ALGOPACK_BASE)
            headers["Authorization"] = f"Bearer {token}"
        elif self.login and self.password:
            self._ensure_auth()
        last: Exception | None = None
        for i in range(max(1, tries)):
            try:
                resp = self._http_get(
                    self._insecure_client,
                    req_url,
                    params=params,
                    headers=headers,
                    timeout=request_timeout if request_timeout is not None else self.timeout,
                )
                # Stale ALGOPACK → fall back to passport once
                if resp.status_code == 401 and use_algo and self.login and self.password:
                    self._ensure_auth()
                    req_url = url.replace(ALGOPACK_BASE, ISS_BASE) if ALGOPACK_BASE in url else url
                    headers = {}
                    use_algo = False
                    continue
                resp.raise_for_status()
                try:
                    payload = resp.json()
                except ValueError as exc:
                    raise ValueError(f"ISS вернул не JSON ({resp.status_code})") from exc
                if not isinstance(payload, dict):
                    raise ValueError("ISS вернул пустой ответ")
                return payload
            except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError, ValueError) as exc:
                last = exc
                if isinstance(exc, httpx.HTTPStatusError):
                    code = exc.response.status_code
                    if code < 500 and code != 429:
                        raise
                time.sleep(0.8 * (i + 1))
        raise RuntimeError(f"ISS request failed after {tries} tries: {last}") from last

    @staticmethod
    def _table(payload: dict[str, Any], name: str) -> list[dict[str, Any]]:
        block = payload.get(name) or {}
        cols = block.get("columns") or []
        rows = block.get("data") or []
        if cols == ["ERROR_MESSAGE"] and rows:
            raise RuntimeError(str(rows[0][0]))
        return [dict(zip(cols, row)) for row in rows]

    def _forts_securities(self) -> list[dict[str, Any]]:
        cached = getattr(self, "_forts_cache", None)
        if cached is not None:
            return cached
        url = f"{ISS_BASE}/engines/futures/markets/forts/securities.json"
        payload = self._get_json(
            url,
            {
                "iss.meta": "off",
                "iss.only": "securities",
                "securities.columns": "SECID,LASTTRADEDATE,ASSETCODE,PREVOPENPOSITION,OPENPOSITION",
            },
        )
        self._forts_cache = self._table(payload, "securities")
        return self._forts_cache

    def list_contracts(self, asset: str = "Si") -> list[dict[str, Any]]:
        asset_u = asset.upper()
        rows = []
        for row in self._forts_securities():
            secid = str(row.get("SECID") or "")
            asset_code = str(row.get("ASSETCODE") or "")
            if asset_code.upper() == asset_u or (secid.startswith(asset) and len(secid) == len(asset) + 2):
                rows.append(row)
        rows.sort(key=lambda r: str(r.get("LASTTRADEDATE") or ""))
        return rows

    def front_contract(self, asset: str = "Si", on_date: str | None = None) -> str:
        day = on_date or date.today().isoformat()
        candidates: list[tuple[str, str]] = []
        for row in self.list_contracts(asset):
            last = str(row.get("LASTTRADEDATE") or "")
            if last >= day:
                candidates.append((last, str(row.get("SECID"))))
        if not candidates:
            return f"{asset}U6" if asset == "Si" else asset
        candidates.sort()
        return candidates[0][1]

    _MD_COLS = (
        "SECID,LAST,BID,OFFER,SPREAD,OPEN,HIGH,LOW,OPENPOSITION,VOLTODAY,NUMTRADES,"
        "UPDATETIME,TIME,LASTCHANGE,LASTTOPREVPRICE,OICHANGE,SETTLEPRICE,SYSTIME"
    )
    _SEC_COLS = (
        "SECID,SHORTNAME,LASTTRADEDATE,MINSTEP,LOTVOLUME,STEPPRICE,BUYSELLFEE,"
        "INITIALMARGIN,PREVSETTLEPRICE,ASSETCODE"
    )

    def contract_snapshot(self, secid: str) -> dict[str, dict[str, Any]]:
        url = f"{ISS_BASE}/engines/futures/markets/forts/securities/{secid}.json"
        payload = self._get_json(
            url,
            {
                "iss.meta": "off",
                "iss.only": "securities,marketdata",
                "securities.columns": self._SEC_COLS,
                "marketdata.columns": self._MD_COLS,
            },
        )
        sec_rows = self._table(payload, "securities")
        md_rows = self._table(payload, "marketdata")
        return {
            "security": sec_rows[0] if sec_rows else {},
            "marketdata": md_rows[0] if md_rows else {},
        }

    def marketdata(self, secid: str) -> dict[str, Any]:
        return self.contract_snapshot(secid).get("marketdata") or {}

    def forts_quotes(self, secids: list[str]) -> list[dict[str, Any]]:
        ids = [s for s in secids if s]
        if not ids:
            return []
        url = f"{ISS_BASE}/engines/futures/markets/forts/securities.json"
        payload = self._get_json(
            url,
            {
                "iss.meta": "off",
                "iss.only": "marketdata",
                "securities": ",".join(ids),
                "marketdata.columns": self._MD_COLS,
            },
        )
        return self._table(payload, "marketdata")

    def _option_calc(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """Public ISS option-calc JSON API (do not rewrite to ALGOPACK)."""
        url = f"{ISS_BASE}/apps/option-calc/v1/{path.lstrip('/')}"
        # Same ISS path as the rest of the terminal: the verified client can hang on this VM.
        resp = self._http_get(
            self._insecure_client,
            url,
            params=params,
            headers={"Accept": "application/json"},
            timeout=30.0,
        )
        resp.raise_for_status()
        return resp.json()

    def option_series(self, asset: str) -> list[dict[str, Any]]:
        data = self._option_calc(f"assets/{asset}/optionseries")
        return data if isinstance(data, list) else []

    def option_board(self, asset: str, series: str, rows: int = 16) -> dict[str, Any]:
        data = self._option_calc(
            f"assets/{asset}/optionseries/{series}/optionboard",
            {"rows": max(4, min(int(rows), 40))},
        )
        return data if isinstance(data, dict) else {"call": [], "put": []}

    def option_quote(self, asset: str, secid: str) -> dict[str, Any]:
        data = self._option_calc(f"assets/{asset}/options/{secid}")
        return data if isinstance(data, dict) else {}

    def option_futures(self, asset: str) -> list[dict[str, Any]]:
        data = self._option_calc(f"assets/{asset}/futures")
        return data if isinstance(data, list) else []

    def futures_last(self, secid: str) -> float | None:
        try:
            md = self.marketdata(secid)
        except Exception:  # noqa: BLE001
            md = {}
        for key in ("LAST", "last", "BID", "OFFER"):
            try:
                val = float(md.get(key) or 0)
            except (TypeError, ValueError):
                continue
            if val > 0:
                return val
        return None

    def _algopack_table(self, path: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        url = f"{ALGOPACK_BASE}{path}"
        all_rows: list[dict[str, Any]] = []
        start = 0
        while True:
            page = dict(params or {})
            page.setdefault("iss.meta", "off")
            page["start"] = start
            payload = self._get_json(url, page)
            rows = self._table(payload, "data")
            if not rows:
                break
            all_rows.extend(rows)
            cursor = payload.get("data.cursor") or {}
            total = 0
            if cursor.get("data"):
                total = int(cursor["data"][0][1] or 0)
            if len(rows) < 1000 or (total and start + len(rows) >= total):
                break
            start += len(rows)
            if start > 80000:
                break
        return all_rows

    def tradestats(self, secid: str, from_date: str, till_date: str) -> list[dict[str, Any]]:
        return self._algopack_table(
            f"/datashop/algopack/fo/tradestats/{secid}.json",
            {"from": from_date, "till": till_date},
        )

    def hi2(self, secid: str, from_date: str, till_date: str) -> list[dict[str, Any]]:
        return self._algopack_table(
            f"/datashop/algopack/fo/hi2/{secid}.json",
            {"from": from_date, "till": till_date},
        )

    def currency_candles(
        self,
        secid: str,
        from_date: str,
        till_date: str,
        interval: int = 60,
        request_timeout: float | None = None,
    ) -> list[dict[str, Any]]:
        url = f"{ISS_BASE}/engines/currency/markets/selt/boards/CETS/securities/{secid}/candles.json"
        payload = self._get_json(
            url,
            {"iss.meta": "off", "from": from_date, "till": till_date, "interval": interval},
            tries=1 if request_timeout is not None else 4,
            request_timeout=request_timeout,
        )
        return self._table(payload, "candles")

    def daily_open_positions_history(self, asset: str, from_date: str, till_date: str) -> list[dict[str, Any]]:
        start = date.fromisoformat(from_date)
        end = date.fromisoformat(till_date)
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        cur = start
        while cur <= end:
            # Skip weekends — ISS openpositions by date often stalls on non-sessions.
            if cur.weekday() < 5:
                try:
                    rows = self.daily_open_positions(
                        asset, trade_date=cur.isoformat(), request_timeout=4.0
                    )
                except Exception:  # noqa: BLE001
                    rows = []
                for row in rows:
                    key = f"{row.get('tradedate')}-{row.get('group')}"
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append(row)
            cur += timedelta(days=1)
            if len(seen) > 80:
                break
        return out

    def futoi_latest_all(self) -> list[dict[str, Any]]:
        url = f"{ISS_BASE}/analyticalproducts/futoi/securities.json"
        params: dict[str, Any] = {"iss.meta": "off", "iss.only": "futoi", "latest": 1}
        if self.algopack_token:
            url = f"{ALGOPACK_BASE}/analyticalproducts/futoi/securities.json"
        payload = self._get_json(url, params)
        return self._table(payload, "futoi")

    def daily_open_positions(
        self,
        asset: str = "Si",
        trade_date: str | None = None,
        request_timeout: float | None = None,
    ) -> list[dict[str, Any]]:
        url = f"{ISS_BASE}/statistics/engines/futures/markets/forts/openpositions/{asset}.json"
        params: dict[str, Any] = {"iss.meta": "off"}
        if trade_date:
            params["date"] = trade_date
        payload = self._get_json(
            url,
            params,
            tries=1 if request_timeout is not None else 4,
            request_timeout=request_timeout,
        )
        rows = self._table(payload, "open_positions")
        for row in rows:
            row["group"] = "FIZ" if int(row.get("is_fiz") or 0) == 1 else "YUR"
        return rows

    def _futoi_fetch(self, ticker_l: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        url = f"{ISS_BASE}/analyticalproducts/futoi/securities/{ticker_l}.json"
        if self.algopack_token:
            url = f"{ALGOPACK_BASE}/analyticalproducts/futoi/securities/{ticker_l}.json"

        all_rows: list[dict[str, Any]] = []
        start = 0
        seen: set[tuple[Any, ...]] = set()
        while True:
            page_params = dict(params)
            page_params["start"] = start
            payload = self._get_json(url, page_params)
            rows = self._table(payload, "futoi")
            if not rows:
                break
            new_rows = []
            for row in rows:
                key = (row.get("tradedate"), row.get("tradetime"), row.get("clgroup"), row.get("seqnum"))
                if key in seen:
                    continue
                seen.add(key)
                new_rows.append(row)
            if not new_rows:
                break
            all_rows.extend(new_rows)
            if len(rows) < 1000:
                break
            start += len(rows)
            if start > 150000:
                break
        return all_rows

    def futoi(
        self,
        ticker: str = "Si",
        from_date: str | None = None,
        till_date: str | None = None,
        latest: bool = False,
    ) -> list[dict[str, Any]]:
        ticker_l = ticker.lower()
        params: dict[str, Any] = {"iss.meta": "off", "iss.only": "futoi"}
        if latest:
            params["latest"] = 1
            return self._futoi_fetch(ticker_l, params)

        if from_date and till_date and from_date != till_date:
            start_d = date.fromisoformat(from_date)
            end_d = date.fromisoformat(till_date)
            all_rows: list[dict[str, Any]] = []
            cur = start_d
            while cur <= end_d:
                day_params = dict(params)
                day_params["from"] = cur.isoformat()
                day_params["till"] = cur.isoformat()
                all_rows.extend(self._futoi_fetch(ticker_l, day_params))
                cur += timedelta(days=1)
            return all_rows

        if from_date:
            params["from"] = from_date
        if till_date:
            params["till"] = till_date
        if not from_date and not till_date:
            end = date.today() - timedelta(days=self.free_futoi_delay_days)
            start = end - timedelta(days=2)
            params["from"] = start.isoformat()
            params["till"] = end.isoformat()
        return self._futoi_fetch(ticker_l, params)

    def futoi_available_range(self, ticker: str = "Si") -> dict[str, str] | None:
        ticker_l = ticker.lower()
        url = f"{ISS_BASE}/analyticalproducts/futoi/securities/{ticker_l}.json"
        payload = self._get_json(url, {"iss.meta": "off", "iss.only": "futoi.dates"})
        rows = self._table(payload, "futoi.dates")
        return rows[0] if rows else None

    def candles_continuous(
        self,
        asset: str,
        from_date: str,
        till_date: str,
        interval: int = 1,
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """Stitch front-month candles across expiries, backward-adjusted at rolls."""
        contracts = [c for c in self.list_contracts(asset) if str(c.get("LASTTRADEDATE") or "") >= from_date]
        if not contracts:
            contracts = self.list_contracts(asset)[-1:]
        rolls: list[dict[str, str]] = []
        pieces: list[list[dict[str, Any]]] = []
        window_start = from_date
        for i, row in enumerate(contracts):
            secid = str(row.get("SECID"))
            last = str(row.get("LASTTRADEDATE") or till_date)
            window_end = min(last, till_date)
            if window_end < window_start:
                continue
            raw = self.candles(secid, window_start, window_end, interval)
            if raw:
                pieces.append(raw)
                if i > 0:
                    rolls.append({"secid": secid, "from": window_start, "till": window_end})
            window_start = last
            if last >= till_date:
                break
        if not pieces:
            return [], rolls
        merged: list[dict[str, Any]] = list(pieces[-1])
        for idx in range(len(pieces) - 2, -1, -1):
            older = pieces[idx]
            newer = pieces[idx + 1]
            if not older or not newer:
                continue
            old_close = float(older[-1]["close"])
            new_open = float(newer[0]["open"] or newer[0]["close"])
            factor = (new_open / old_close) if old_close else 1.0
            adjusted = []
            for c in older:
                adjusted.append(
                    {
                        **c,
                        "open": float(c["open"]) * factor,
                        "high": float(c["high"]) * factor,
                        "low": float(c["low"]) * factor,
                        "close": float(c["close"]) * factor,
                    }
                )
            if rolls:
                rolls[max(0, len(rolls) - (len(pieces) - 1 - idx))]["factor"] = f"{factor:.6f}"
            cutoff = str(newer[0].get("begin") or "")
            adjusted = [c for c in adjusted if str(c.get("begin") or "") < cutoff]
            merged = adjusted + merged
        return merged, rolls

    def candles(self, secid: str, from_date: str, till_date: str, interval: int = 1) -> list[dict[str, Any]]:
        url = f"{ISS_BASE}/engines/futures/markets/forts/securities/{secid}/candles.json"
        all_rows: list[dict[str, Any]] = []
        start = 0
        while True:
            payload = self._get_json(
                url,
                {
                    "iss.meta": "off",
                    "from": from_date,
                    "till": till_date,
                    "interval": interval,
                    "start": start,
                },
            )
            rows = self._table(payload, "candles")
            if not rows:
                break
            all_rows.extend(rows)
            if len(rows) < 500:
                break
            start += len(rows)
            if start > 50000:
                break
        return all_rows

    @staticmethod
    def aggregate_candles(candles_1m: list[dict[str, Any]], minutes: int) -> list[dict[str, Any]]:
        if minutes <= 1:
            return [
                {
                    "time": str(c.get("begin") or "")[:19],
                    "open": float(c["open"]),
                    "high": float(c["high"]),
                    "low": float(c["low"]),
                    "close": float(c["close"]),
                    "volume": int(c.get("volume") or 0),
                }
                for c in candles_1m
                if str(c.get("begin") or "")
            ]
        buckets: dict[str, dict[str, Any]] = {}
        for c in candles_1m:
            begin = str(c.get("begin") or "")
            if len(begin) < 16:
                continue
            dt = datetime.strptime(begin[:19], "%Y-%m-%d %H:%M:%S")
            if minutes >= 1440:
                key_dt = dt.replace(hour=0, minute=0, second=0)
            elif minutes >= 60:
                total_min = (dt.hour * 60 + dt.minute) // minutes * minutes
                key_dt = dt.replace(hour=total_min // 60, minute=total_min % 60, second=0)
            else:
                minute = (dt.minute // minutes) * minutes
                key_dt = dt.replace(minute=minute, second=0)
            key = key_dt.strftime("%Y-%m-%d %H:%M:%S")
            o = float(c["open"])
            h = float(c["high"])
            low = float(c["low"])
            cl = float(c["close"])
            vol = int(c.get("volume") or 0)
            b = buckets.get(key)
            if not b:
                buckets[key] = {"time": key, "open": o, "high": h, "low": low, "close": cl, "volume": vol}
            else:
                b["high"] = max(b["high"], h)
                b["low"] = min(b["low"], low)
                b["close"] = cl
                b["volume"] += vol
        out = list(buckets.values())
        out.sort(key=lambda x: x["time"])
        return out

    @staticmethod
    def aggregate_to_5m(candles_1m: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return MoexClient.aggregate_candles(candles_1m, 5)

    _INSTRUMENT_NAMES: dict[str, str] = {
        "Si": "USD/RUB",
        "Eu": "EUR/RUB",
        "ED": "EUR/USD",
        "CNY": "CNY/RUB",
        "CNYRUBF": "CNY/RUB (perp)",
        "EURRUBF": "EUR/RUB (perp)",
        "USDRUBF": "USD/RUB (perp)",
        "GLDRUBF": "GOLD/RUB (perp)",
        "GAZPF": "GAZPROM (perp)",
        "SBERF": "SBER (perp)",
        "IMOEXF": "IMOEX (perp)",
        "BR": "Brent",
        "GD": "Gold",
        "OJ": "Orange",
        "FF": "TTF",
        "SV": "Silver",
        "MX": "MOEX Index",
        "RI": "RTS Index",
        "SR": "Sber",
        "GZ": "GAZPROM",
        "LK": "LUKOIL",
        "MM": "MMK",
        "RN": "ROSNEFT",
        "AF": "AFLT",
        "AL": "ALRS",
        "MG": "MAGNIT",
        "VB": "VTB",
        "HY": "HEAD",
        "X5": "X5",
        "NA": "NORNICKEL",
        "SN": "SNGR",
        "TN": "TATN",
        "MC": "MOEX",
        "SS": "SMLT",
        "SF": "SPYF",
        "DX": "DAX",
        "HS": "HANG SENG",
        "IB": "IBIT/BTC",
        "BT": "Bitcoin",
    }

    def list_futoi_instruments(self) -> list[dict[str, str]]:
        url = f"{ISS_BASE}/analyticalproducts/futoi/securities.json"
        headers: dict[str, str] = {}
        client = self._client
        if self.algopack_token:
            url = f"{ALGOPACK_BASE}/analyticalproducts/futoi/securities.json"
            headers["Authorization"] = f"Bearer {self.algopack_token}"
            client = self._insecure_client
            params: dict[str, Any] = {"iss.meta": "off", "latest": 1, "iss.only": "futoi"}
        else:
            end = date.today() - timedelta(days=self.free_futoi_delay_days)
            params = {"iss.meta": "off", "from": end.isoformat(), "till": end.isoformat(), "iss.only": "futoi"}

        payload = self._http_get(client, url, params=params, headers=headers).json()
        block = payload.get("futoi") or {}
        cols = block.get("columns") or []
        rows = block.get("data") or []
        if cols == ["ERROR_MESSAGE"] and rows:
            raise RuntimeError(str(rows[0][0]))
        tickers = sorted({str(row[cols.index("ticker")]) for row in rows if "ticker" in cols})
        out: list[dict[str, str]] = []
        for ticker in tickers:
            name = self._INSTRUMENT_NAMES.get(ticker, ticker)
            try:
                secid = self.front_contract(ticker)
            except Exception:  # noqa: BLE001
                secid = ticker
            out.append({"ticker": ticker, "name": name, "label": f"{name} ({ticker})", "secid": secid})
        out.sort(key=lambda x: x["label"])
        return out
