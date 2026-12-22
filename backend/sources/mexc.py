"""MEXC: the spot and futures accounts a read-only API key can see, valued in CHF.

`GET /api/v3/account` (signed) lists every coin held in the spot account, free or in an order, and
`GET /api/v1/private/account/assets` (signed, on MEXC's futures host) lists the futures account's equity per
settlement coin. Each coin is valued at MEXC's public spot prices, one line per account and coin.

A coin no MEXC pair quotes is left out of its account and named in the app log (its ticker only).
MEXC offers no endpoint for its other products (Earn, staking), so they are not read.

MEXC gives no balance history, so the app's record of MEXC starts the day it is first read. Its past before that is a
gap (`history.reconstruct.mexc_reconstruction`), unless a Spot Statement with no movement was imported
(`python -m backend.mexc_history`): then the coins read now count back to its first day, valued at MEXC's own month
closes (`get_month_closes`). Every sync rebuilds it.

The key is bound to this machine's IPv4 address, so MEXC's requests go through an IPv4-only session.
Only GET requests to the paths in `READ_ONLY_PATHS` are ever sent: a key with more than read permission
still cannot be used to trade, transfer or withdraw through this module.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Optional

import requests

from backend.database import SQLiteRepository
from backend.fx.service import FrankfurterClient, get_fx_rate
from backend.history.engine import ms_to_iso
from backend.history.reconstruct import rebuild_mexc
from backend.sources.binance import usd_price
from backend.sources.ipv4 import ipv4_session

logger = logging.getLogger(__name__)

MEXC_API_BASE = "https://api.mexc.com"
MEXC_FUTURES_API_BASE = "https://contract.mexc.com"
SOURCE = "mexc"
LABEL = "MEXC"
USER_AGENT = "finance-dash"
RECV_WINDOW_MS = 10_000
# MEXC answers an unknown key, a wrong signature, an address it does not allow or a missing permission with
# one of these codes (spot: HTTP 400 and `code`; futures: HTTP 200 and `success: false`).
SPOT_KEY_REFUSED_CODES = frozenset({"10072", "700001", "700002", "700006", "700007"})
FUTURES_KEY_REFUSED_CODES = frozenset({"602"})

ACCOUNT = "/api/v3/account"
TICKER_PRICES = "/api/v3/ticker/price"
FUTURES_ASSETS = "/api/v1/private/account/assets"
KLINES = "/api/v3/klines"
READ_ONLY_PATHS = frozenset({ACCOUNT, TICKER_PRICES, FUTURES_ASSETS, KLINES})
NO_SUCH_PAIR = "-1121"  # MEXC's answer ("Invalid symbol", HTTP 400) for klines of a pair it does not list
MAX_KLINES = 500  # the most candles MEXC serves a request
SPOT_ACCOUNT = "Spot"
FUTURES_ACCOUNT = "Futures"

_SESSION = ipv4_session()


class KeyRefused(requests.HTTPError):
    """MEXC refused the key: wrong key or secret, missing permission, or an address it does not allow."""


def _credentials() -> tuple[str, str]:
    # Read at call time so keys from .env / the systemd EnvironmentFile are always seen.
    def read(name: str) -> str:
        return os.environ.get(name, "").strip()

    return read("MEXC_API_KEY"), read("MEXC_API_SECRET")


def is_configured() -> bool:
    return all(_credentials())


def _hmac_hex(secret: str, message: str) -> str:
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def _body(response: requests.Response):
    try:
        return response.json()
    except ValueError:
        return {}


def _spot_data(response: requests.Response):
    """The answer of a spot call; a refused key and any other failure are raised, never returned."""
    body = _body(response)
    code = str(body.get("code", "")) if isinstance(body, dict) else ""
    if code in SPOT_KEY_REFUSED_CODES:
        raise KeyRefused("MEXC refused the API key", response=response)
    response.raise_for_status()
    if code:
        raise requests.HTTPError(f"MEXC answered with code {code}", response=response)
    return body


def _futures_data(response: requests.Response):
    """The `data` of a futures call; a refused key and any other failure are raised, never returned."""
    body = _body(response)
    if isinstance(body, dict) and str(body.get("code", "")) in FUTURES_KEY_REFUSED_CODES:
        raise KeyRefused("MEXC refused the API key", response=response)
    response.raise_for_status()
    if not (isinstance(body, dict) and body.get("success") is True):
        code = body.get("code", "none") if isinstance(body, dict) else "none"
        raise requests.HTTPError(f"MEXC futures answered with code {code}", response=response)
    return body["data"]


def _get(base: str, path: str, headers: dict[str, str], query: str = "") -> requests.Response:
    if path not in READ_ONLY_PATHS:
        raise ValueError(f"{path} is not a path this module may call")
    url = f"{base}{path}?{query}" if query else f"{base}{path}"
    return _SESSION.get(url, headers={**headers, "User-Agent": USER_AGENT}, timeout=15)


def _require_keys() -> tuple[str, str]:
    if not is_configured():
        raise RuntimeError("MEXC_API_KEY and MEXC_API_SECRET must be set in environment")
    return _credentials()


def _signed_spot(path: str):
    key, secret = _require_keys()
    query = f"timestamp={int(time.time() * 1000)}&recvWindow={RECV_WINDOW_MS}"
    query += f"&signature={_hmac_hex(secret, query)}"
    return _spot_data(_get(MEXC_API_BASE, path, {"X-MEXC-APIKEY": key}, query))


def _signed_futures(path: str):
    key, secret = _require_keys()
    timestamp = str(int(time.time() * 1000))
    headers = {"ApiKey": key, "Request-Time": timestamp, "Signature": _hmac_hex(secret, f"{key}{timestamp}"),
               "Content-Type": "application/json"}
    return _futures_data(_get(MEXC_FUTURES_API_BASE, path, headers))


def get_account_quantities() -> dict[str, dict[str, float]]:
    """Every coin held, by account name then coin, whether free or in an order."""
    held: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for row in _signed_spot(ACCOUNT)["balances"]:
        quantity = float(row.get("free") or 0) + float(row.get("locked") or 0)
        if quantity > 0:
            held[SPOT_ACCOUNT][row["asset"].upper()] += quantity
    for row in _signed_futures(FUTURES_ASSETS):
        equity = float(row.get("equity") or 0)
        if equity > 0:
            held[FUTURES_ACCOUNT][row["currency"].upper()] += equity
    return held


def get_tickers() -> dict[str, float]:
    """The latest price of every MEXC spot pair, by symbol ("SOLUSDT"); a pair with no price is left out."""
    prices = {row["symbol"]: float(row.get("price") or 0) for row in _spot_data(_get(MEXC_API_BASE, TICKER_PRICES, {}))}
    return {symbol: price for symbol, price in prices.items() if price > 0}


def _is_no_such_pair(error: requests.HTTPError) -> bool:
    body = _body(error.response) if error.response is not None else {}
    return isinstance(body, dict) and str(body.get("code", "")) == NO_SUCH_PAIR


def get_month_closes(coin: str, now: Optional[datetime] = None) -> dict[str, float]:
    """MEXC's close of `coin` in USDT in each month that has ended ("YYYY-MM"), from its monthly klines, read without
    the key; empty when MEXC lists no such pair."""
    try:
        klines = _spot_data(_get(MEXC_API_BASE, KLINES, {}, f"symbol={coin}USDT&interval=1M&limit={MAX_KLINES}"))
    except requests.HTTPError as exc:
        if _is_no_such_pair(exc):
            return {}
        raise
    current_month = (now or datetime.now(timezone.utc)).date().isoformat()[:7]
    closes = {ms_to_iso(int(kline[0]))[:7]: float(kline[4]) for kline in klines}
    return {month: close for month, close in closes.items() if month < current_month}


def _holding(label: str, value_chf: float, amount: float, currency: str) -> dict:
    return {"label": label, "asset_class": "crypto", "value_chf": round(value_chf, 2),
            "native_amount": amount, "native_currency": currency}


def _coin_lines(account: str, quantities: dict[str, float], usd_to_chf: float, tickers: dict[str, float]) -> list[dict]:
    lines, unpriced = [], []
    for coin, quantity in sorted(quantities.items()):
        usd = usd_price(coin, tickers)
        if usd is None:
            unpriced.append(coin)
            continue
        line = _holding(f"{LABEL} {account} {coin}", quantity * usd * usd_to_chf, quantity, coin)
        if line["value_chf"] > 0:  # a few billionths of a coin left behind is not held
            lines.append(line)
    if unpriced:
        logger.warning("MEXC %s coins no pair prices, left out: %s", account, ", ".join(unpriced))
    return lines


def sync_mexc(repo: SQLiteRepository, fx_client: Optional[FrankfurterClient] = None) -> int:
    """Store every account's lines and CHF value, replacing the ones stored before; returns how many lines."""
    quantities = get_account_quantities()
    usd_to_chf = get_fx_rate(repo, "USD", "CHF", fx_client)["rate"]
    tickers = get_tickers()
    holdings: list[dict] = []
    for account, coins in quantities.items():
        holdings += _coin_lines(account, coins, usd_to_chf, tickers)
    if not holdings:
        logger.info("No MEXC account holds anything")
        holdings = [_holding(f"{LABEL} {SPOT_ACCOUNT}", 0.0, 0.0, "USDT")]
    repo.replace_source_holdings(SOURCE, "api", holdings)
    refresh_past(repo)
    return len(holdings)


def refresh_past(repo: SQLiteRepository) -> None:
    """Rebuild MEXC's past from the stored Spot Statement, or say it is unknown when none is imported. A failure keeps
    the last past and never fails the sync."""
    try:
        logger.info("rebuilt %s", rebuild_mexc(repo))
    except Exception:
        logger.exception("rebuilding MEXC's past failed; the last one is kept")
