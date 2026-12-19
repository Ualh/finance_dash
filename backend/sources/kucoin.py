"""KuCoin: every account its API key can see, valued in CHF, and the ledger KuCoin's past is rebuilt from.

`GET /api/v1/accounts` (signed) lists the coins held in each Spot-side account (main, trade, margin,
high-frequency), and the futures account is read per settlement coin
(`GET /api/v1/account-overview` on KuCoin's futures host). Each coin is valued at KuCoin's public
ticker prices, one line per account and coin.

A coin no KuCoin pair quotes is left out of its account and named in the app log (its ticker only).
Isolated margin and Earn are not read: margin trading is not enabled on the key's account, and Earn is empty.

KuCoin's past is rebuilt from its ledger (`backend.history.kucoin`, walked once by `python -m backend.kucoin_history`),
valued at KuCoin's own month-end closes (`get_month_closes`); until the ledger is loaded it is a gap
(`history.reconstruct.kucoin_reconstruction`). Every sync rebuilds it.

Only GET requests to the paths in `READ_ONLY_PATHS` are ever sent: a key with more than read permission
still cannot be used to trade, transfer or withdraw through this module.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Callable, Iterator, Optional

import requests

from backend.database import SQLiteRepository
from backend.fx.service import FrankfurterClient, get_fx_rate
from backend.history import kucoin as history
from backend.history.engine import ms_to_iso
from backend.history.reconstruct import rebuild_kucoin
from backend.sources.binance import usd_price
from backend.sources.ipv4 import ipv4_session, responses_reported

logger = logging.getLogger(__name__)

KUCOIN_API_BASE = "https://api.kucoin.com"
KUCOIN_FUTURES_API_BASE = "https://api-futures.kucoin.com"
SOURCE = "kucoin"
LABEL = "KuCoin"
USER_AGENT = "finance-dash"
SUCCESS = "200000"
# KuCoin answers a missing, unknown or wrongly signed key, a wrong passphrase, a missing permission or an
# address it does not allow with one of these codes.
KEY_REFUSED_CODES = frozenset({"400001", "400003", "400004", "400005", "400006", "400007"})

ACCOUNTS = "/api/v1/accounts"
FUTURES_OVERVIEW = "/api/v1/account-overview"
TICKERS = "/api/v1/market/allTickers"
CANDLES = "/api/v1/market/candles"
READ_ONLY_PATHS = frozenset({ACCOUNTS, FUTURES_OVERVIEW, TICKERS, CANDLES, history.LEDGERS})
NO_SUCH_PAIR = "400100"  # KuCoin's answer for candles of a pair it does not list
CANDLE_DAYS = 1500  # KuCoin serves at most 1,500 candles a request
SECONDS_PER_DAY = 86_400
FUTURES_ACCOUNT = "Futures"
# The coins a futures account is settled in, and the coin each one is valued as.
FUTURES_SETTLEMENT_COINS = {"USDT": "USDT", "USDC": "USDC", "XBT": "BTC"}


class KuCoinError(requests.HTTPError):
    """KuCoin answered with a code other than success; `code` is that code."""

    def __init__(self, message: str, code: str, response: requests.Response) -> None:
        super().__init__(message, response=response)
        self.code = code


class KeyRefused(requests.HTTPError):
    """KuCoin refused the key: wrong key, secret or passphrase, missing permission, or an address it does not allow."""


_SESSION = ipv4_session()


def _credentials() -> tuple[str, str, str]:
    # Read at call time so keys from .env / the systemd EnvironmentFile are always seen.
    def read(name: str) -> str:
        return os.environ.get(name, "").strip()

    return read("KUCOIN_API_KEY"), read("KUCOIN_API_SECRET"), read("KUCOIN_API_PASSPHRASE")


def is_configured() -> bool:
    return all(_credentials())


def _hmac_base64(secret: str, message: str) -> str:
    return base64.b64encode(hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).digest()).decode("ascii")


def _signed_headers(request_path: str) -> dict[str, str]:
    key, secret, passphrase = _credentials()
    timestamp = str(int(time.time() * 1000))
    return {
        "KC-API-KEY": key,
        "KC-API-SIGN": _hmac_base64(secret, f"{timestamp}GET{request_path}"),
        "KC-API-TIMESTAMP": timestamp,
        "KC-API-PASSPHRASE": _hmac_base64(secret, passphrase),
        "KC-API-KEY-VERSION": "2",
        "User-Agent": USER_AGENT,
    }


def _data(response: requests.Response):
    """The `data` of a KuCoin answer; a refused key and any other failure are raised, never returned."""
    try:
        body = response.json()
    except ValueError:
        body = {}
    code = str(body.get("code", "")) if isinstance(body, dict) else ""
    if code in KEY_REFUSED_CODES:
        raise KeyRefused("KuCoin refused the API key", response=response)
    response.raise_for_status()
    if code != SUCCESS:
        raise KuCoinError(f"KuCoin answered with code {code or 'none'}", code, response)
    return body["data"]


def _get(path: str, query: str = "", base: str = KUCOIN_API_BASE, signed: bool = True):
    if path not in READ_ONLY_PATHS:
        raise ValueError(f"{path} is not a path this module may call")
    if signed and not is_configured():
        raise RuntimeError("KUCOIN_API_KEY, KUCOIN_API_SECRET and KUCOIN_API_PASSPHRASE must be set in environment")
    request_path = f"{path}?{query}" if query else path
    headers = _signed_headers(request_path) if signed else {"User-Agent": USER_AGENT}
    return _data(_SESSION.get(f"{base}{request_path}", headers=headers, timeout=15))


def get_account_quantities() -> dict[str, dict[str, float]]:
    """Every coin held, by account name then coin, whether free or in an order."""
    held: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for row in _get(ACCOUNTS):
        quantity = float(row.get("balance") or 0)
        if quantity > 0:
            held[history.account_name(row["type"])][row["currency"].upper()] += quantity
    for settlement, coin in FUTURES_SETTLEMENT_COINS.items():
        equity = float(_get(FUTURES_OVERVIEW, f"currency={settlement}", KUCOIN_FUTURES_API_BASE).get("accountEquity") or 0)
        if equity > 0:
            held[FUTURES_ACCOUNT][coin] += equity
    return held


def get_tickers() -> dict[str, float]:
    """The latest price of every KuCoin spot pair, by symbol without its dash ("SOLUSDT"); a pair with no price is left out."""
    prices = {row["symbol"].replace("-", ""): float(row.get("last") or 0)
              for row in _get(TICKERS, signed=False)["ticker"]}
    return {symbol: price for symbol, price in prices.items() if price > 0}


def get_month_closes(coin: str, now: Optional[datetime] = None) -> dict[str, float]:
    """KuCoin's close of `coin` in USDT on the last day it traded in each month that has ended ("YYYY-MM"), from its
    daily candles, read without the key; empty when KuCoin lists no such pair. A month it never traded in has none."""
    now = now or datetime.now(timezone.utc)
    end_s, daily = int(now.timestamp()), {}
    while True:
        start_s = end_s - CANDLE_DAYS * SECONDS_PER_DAY
        try:
            candles = _get(CANDLES, f"symbol={coin}-USDT&type=1day&startAt={start_s}&endAt={end_s}", signed=False)
        except KuCoinError as exc:
            if exc.code == NO_SUCH_PAIR:
                return {}
            raise
        if not candles:
            break
        daily.update({ms_to_iso(int(candle[0]) * 1000)[:10]: float(candle[2]) for candle in candles})
        end_s = start_s - 1
    current_month = now.date().isoformat()[:7]
    return {day[:7]: close for day, close in sorted(daily.items()) if day[:7] < current_month}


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
        logger.warning("KuCoin %s coins no pair prices, left out: %s", account, ", ".join(unpriced))
    return lines


def sync_kucoin(repo: SQLiteRepository, fx_client: Optional[FrankfurterClient] = None) -> int:
    """Store every account's lines and CHF value, replacing the ones stored before; returns how many lines."""
    quantities = get_account_quantities()
    usd_to_chf = get_fx_rate(repo, "USD", "CHF", fx_client)["rate"]
    tickers = get_tickers()
    holdings: list[dict] = []
    for account, coins in quantities.items():
        holdings += _coin_lines(account, coins, usd_to_chf, tickers)
    if not holdings:
        logger.info("No KuCoin account holds anything")
        holdings = [_holding(f"{LABEL} {history.account_name('trade')}", 0.0, 0.0, "USDT")]
    repo.replace_source_holdings(SOURCE, "api", holdings)
    refresh_past(repo)
    return len(holdings)


@contextmanager
def answers_reported(report: Callable[[requests.Response], None]) -> Iterator[None]:
    """Call `report` with every answer to a request this module sends while inside."""
    with responses_reported(_SESSION, report):
        yield


def _usd_prices() -> Callable[[str], Optional[float]]:
    tickers = get_tickers()
    return lambda coin: usd_price(coin, tickers)


def load_ledger(repo: SQLiteRepository, since: Optional[str] = None) -> history.Loaded:
    """Walk KuCoin's ledger day by day and store it, checking it against what the accounts hold once walked."""
    return history.load_ledger(repo, _get, get_account_quantities, _usd_prices, since=since)


def refresh_past(repo: SQLiteRepository) -> None:
    """Rebuild KuCoin's past from its ledger, or say it is unknown until the ledger is loaded. A failure keeps the last
    one and never fails the sync."""
    try:
        logger.info("rebuilt %s", rebuild_kucoin(repo))
    except Exception:
        logger.exception("rebuilding KuCoin's past failed; the last one is kept")
