"""KuCoin: every account a read-only API key can see, valued in CHF.

`GET /api/v1/accounts` (signed) lists the coins held in each Spot-side account (main, trade, margin,
high-frequency), and the futures account is read per settlement coin
(`GET /api/v1/account-overview` on KuCoin's futures host). Each coin is valued at KuCoin's public
ticker prices, one line per account and coin.

A coin no KuCoin pair quotes is left out of its account and named in the app log (its ticker only).
Isolated margin and Earn are not read: margin trading is not enabled on the key's account, and Earn is empty.

KuCoin's ledger is served one day per request and gives no balance history, so no past can be rebuilt: the
app's record of KuCoin starts the day it is first read (`history.reconstruct.kucoin_reconstruction` says so
as a gap).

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
from typing import Optional

import requests
from requests.adapters import HTTPAdapter

from backend.database import SQLiteRepository
from backend.fx.service import FrankfurterClient, get_fx_rate
from backend.history.reconstruct import rebuild_kucoin
from backend.sources.binance import usd_price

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
READ_ONLY_PATHS = frozenset({ACCOUNTS, FUTURES_OVERVIEW, TICKERS})
ACCOUNT_NAMES = {"main": "Main", "trade": "Trade", "margin": "Margin", "trade_hf": "High-frequency"}
FUTURES_ACCOUNT = "Futures"
# The coins a futures account is settled in, and the coin each one is valued as.
FUTURES_SETTLEMENT_COINS = {"USDT": "USDT", "USDC": "USDC", "XBT": "BTC"}


class KeyRefused(requests.HTTPError):
    """KuCoin refused the key: wrong key, secret or passphrase, missing permission, or an address it does not allow."""


class IPv4Adapter(HTTPAdapter):
    """Connects over IPv4 only.

    The KuCoin key is bound to this machine's IPv4 address. The machine reaches KuCoin over IPv6 by default,
    with an address that changes daily, and KuCoin refuses the key from it. Binding the socket to 0.0.0.0
    makes urllib3 skip every IPv6 address of the host.
    """

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, source_address=("0.0.0.0", 0), **kwargs)


def ipv4_session() -> requests.Session:
    session = requests.Session()
    session.mount("https://", IPv4Adapter())
    return session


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
        raise requests.HTTPError(f"KuCoin answered with code {code or 'none'}", response=response)
    return body["data"]


def _get(path: str, query: str = "", base: str = KUCOIN_API_BASE, signed: bool = True):
    if path not in READ_ONLY_PATHS:
        raise ValueError(f"{path} is not a path this module may call")
    if signed and not is_configured():
        raise RuntimeError("KUCOIN_API_KEY, KUCOIN_API_SECRET and KUCOIN_API_PASSPHRASE must be set in environment")
    request_path = f"{path}?{query}" if query else path
    headers = _signed_headers(request_path) if signed else {"User-Agent": USER_AGENT}
    return _data(_SESSION.get(f"{base}{request_path}", headers=headers, timeout=15))


def _account_name(account_type: str) -> str:
    return ACCOUNT_NAMES.get(account_type, account_type.replace("_", " ").title())


def get_account_quantities() -> dict[str, dict[str, float]]:
    """Every coin held, by account name then coin, whether free or in an order."""
    held: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for row in _get(ACCOUNTS):
        quantity = float(row.get("balance") or 0)
        if quantity > 0:
            held[_account_name(row["type"])][row["currency"].upper()] += quantity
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
        holdings = [_holding(f"{LABEL} {_account_name('trade')}", 0.0, 0.0, "USDT")]
    repo.replace_source_holdings(SOURCE, "api", holdings)
    refresh_past(repo)
    return len(holdings)


def refresh_past(repo: SQLiteRepository) -> None:
    """Say that KuCoin's past is unknown. A failure keeps the last note and never fails the sync."""
    try:
        logger.info("rebuilt %s", rebuild_kucoin(repo))
    except Exception:
        logger.exception("noting KuCoin's missing past failed; the last note is kept")
