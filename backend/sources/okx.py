"""OKX: every account a read-only API key can see, valued in CHF.

Four parts of the account are read, one line per coin in each:
- Trading (`GET /api/v5/account/balance`): the equity of each coin, valued by OKX in USD.
- Funding (`GET /api/v5/asset/balances`).
- Earn (`GET /api/v5/finance/savings/balance`): Simple Earn flexible savings.
- Staking (`GET /api/v5/finance/staking-defi/orders-active`): the amount invested in each active staking or DeFi order.
Funding, Earn and Staking are valued at OKX's public spot prices. A coin no OKX pair quotes is left out of its
account and named in the app log (its ticker only). So is any part of the account that OKX's own valuation
(`GET /api/v5/asset/asset-valuation`) puts above zero while nothing was read there: nothing is dropped unsaid.

OKX's API gives no past balances (its ledger lists movements, not balances, and only for a limited time), so no
past can be rebuilt: the app's record of OKX starts the day it is first read (`history.reconstruct.okx_reconstruction`
says so as a gap).

The deposits and withdrawals OKX serves (`backend.history.okx`) are the money put into the account: its profit is
what it is worth less that (`backend.flows`). Reading them never fails the balances.

Only GET requests to the paths in `READ_ONLY_PATHS` are ever sent: a key with trade or withdraw permission still
cannot be used to trade, transfer or withdraw through this module.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
from collections import defaultdict
from datetime import datetime, timezone
from typing import NamedTuple, Optional

import requests

from backend.database import SQLiteRepository
from backend.fx.service import FrankfurterClient, get_fx_rate
from backend.history import okx as history
from backend.history.reconstruct import rebuild_okx
from backend.sources.binance import usd_price
from backend.sources.ipv4 import ipv4_session

logger = logging.getLogger(__name__)

OKX_API_BASE = "https://www.okx.com"
SOURCE = "okx"
LABEL = "OKX"
USER_AGENT = "finance-dash"  # OKX answers Python's default one with 403
SUCCESS = "0"
# OKX answers a frozen, unknown or wrongly signed key, a wrong passphrase, a missing permission or an address
# it does not allow with one of these codes.
KEY_REFUSED_CODES = frozenset({"50100", "50101", "50105", "50110", "50111", "50113", "50114", "50119", "50120"})

TRADING_BALANCE = "/api/v5/account/balance"
FUNDING_BALANCE = "/api/v5/asset/balances"
SAVINGS_BALANCE = "/api/v5/finance/savings/balance"
STAKING_ORDERS = "/api/v5/finance/staking-defi/orders-active"
ASSET_VALUATION = "/api/v5/asset/asset-valuation"
TICKERS = "/api/v5/market/tickers"
READ_ONLY_PATHS = frozenset({TRADING_BALANCE, FUNDING_BALANCE, SAVINGS_BALANCE, STAKING_ORDERS, ASSET_VALUATION, TICKERS}) | history.HISTORY_PATHS

TRADING, FUNDING, EARN, STAKING = "Trading", "Funding", "Earn", "Staking"
# The part of OKX's own valuation each account is counted in. Its "classic" part (the legacy account) is never read.
VALUATION_PART = {TRADING: "trading", FUNDING: "funding", EARN: "earn", STAKING: "earn"}

_SESSION = ipv4_session()


class KeyRefused(requests.HTTPError):
    """OKX refused the key: wrong key, secret or passphrase, missing permission, or an address it does not allow."""


class Held(NamedTuple):
    """A coin held in an account; `usd_value` is OKX's own valuation of it when it gives one."""
    account: str
    coin: str
    quantity: float
    usd_value: Optional[float] = None


def _credentials() -> tuple[str, str, str]:
    # Read at call time so keys from .env / the systemd EnvironmentFile are always seen.
    def read(name: str) -> str:
        return os.environ.get(name, "").strip()

    return read("OKX_API_KEY"), read("OKX_API_SECRET"), read("OKX_API_PASSPHRASE")


def is_configured() -> bool:
    return all(_credentials())


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _signed_headers(request_path: str) -> dict[str, str]:
    key, secret, passphrase = _credentials()
    timestamp = _timestamp()
    signature = hmac.new(secret.encode("utf-8"), f"{timestamp}GET{request_path}".encode("utf-8"), hashlib.sha256).digest()
    return {
        "OK-ACCESS-KEY": key,
        "OK-ACCESS-SIGN": base64.b64encode(signature).decode("ascii"),
        "OK-ACCESS-TIMESTAMP": timestamp,
        "OK-ACCESS-PASSPHRASE": passphrase,
        "User-Agent": USER_AGENT,
    }


def _data(response: requests.Response) -> list:
    """The `data` of an OKX answer; a refused key and any other failure are raised, never returned."""
    try:
        body = response.json()
    except ValueError:
        body = {}
    code = str(body.get("code", "")) if isinstance(body, dict) else ""
    if code in KEY_REFUSED_CODES:
        raise KeyRefused("OKX refused the API key", response=response)
    response.raise_for_status()
    if code != SUCCESS:
        raise requests.HTTPError(f"OKX answered with code {code or 'none'}", response=response)
    return body["data"]


def _get(path: str, query: str = "", signed: bool = True) -> list:
    if path not in READ_ONLY_PATHS:
        raise ValueError(f"{path} is not a path this module may call")
    if signed and not is_configured():
        raise RuntimeError("OKX_API_KEY, OKX_API_SECRET and OKX_API_PASSPHRASE must be set in environment")
    request_path = f"{path}?{query}" if query else path
    headers = _signed_headers(request_path) if signed else {"User-Agent": USER_AGENT}
    return _data(_SESSION.get(f"{OKX_API_BASE}{request_path}", headers=headers, timeout=15))


def _amount(text: Optional[str]) -> float:
    return float(text) if text else 0.0


def get_held() -> list[Held]:
    """Every coin held in the trading and funding accounts, in Earn and in Staking, whether free or in an order."""
    held = [Held(TRADING, row["ccy"].upper(), _amount(row.get("eq")), _amount(row["eqUsd"]) if row.get("eqUsd") else None)
            for account in _get(TRADING_BALANCE) for row in account["details"]]
    held += [Held(FUNDING, row["ccy"].upper(), _amount(row.get("bal"))) for row in _get(FUNDING_BALANCE)]
    held += [Held(EARN, row["ccy"].upper(), _amount(row.get("amt"))) for row in _get(SAVINGS_BALANCE)]
    held += [Held(STAKING, invested["ccy"].upper(), _amount(invested.get("amt")))
             for order in _get(STAKING_ORDERS) for invested in order.get("investData", [])]
    return [coin for coin in held if coin.quantity > 0]


def get_tickers() -> dict[str, float]:
    """The latest price of every OKX spot pair, by symbol without its dash ("SOLUSDT"); a pair with no price is left out."""
    prices = {row["instId"].replace("-", ""): _amount(row.get("last")) for row in _get(TICKERS, "instType=SPOT", signed=False)}
    return {symbol: price for symbol, price in prices.items() if price > 0}


def get_valuation_usd() -> dict[str, float]:
    """OKX's own USD value of each part of the account: classic, earn, funding and trading."""
    rows = _get(ASSET_VALUATION, "ccy=USD")
    return {part: _amount(text) for part, text in rows[0]["details"].items()} if rows else {}


def _holding(label: str, value_chf: float, amount: float, currency: str) -> dict:
    return {"label": label, "asset_class": "crypto", "value_chf": round(value_chf, 2),
            "native_amount": amount, "native_currency": currency}


def _usd_value(coin: Held, tickers: dict[str, float]) -> Optional[float]:
    if coin.usd_value is not None:
        return coin.usd_value
    price = usd_price(coin.coin, tickers)
    return None if price is None else coin.quantity * price


def _coin_lines(held: list[Held], usd_to_chf: float, tickers: dict[str, float]) -> list[dict]:
    totals: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0.0, 0.0])  # quantity and USD value
    unpriced: dict[str, list[str]] = defaultdict(list)
    for coin in held:
        usd = _usd_value(coin, tickers)
        if usd is None:
            unpriced[coin.account].append(coin.coin)
            continue
        totals[(coin.account, coin.coin)][0] += coin.quantity
        totals[(coin.account, coin.coin)][1] += usd
    for account, coins in unpriced.items():
        logger.warning("OKX %s coins no pair prices, left out: %s", account, ", ".join(sorted(coins)))
    lines = [_holding(f"{LABEL} {account} {coin}", usd * usd_to_chf, quantity, coin)
             for (account, coin), (quantity, usd) in sorted(totals.items())]
    return [line for line in lines if line["value_chf"] > 0]  # a few billionths of a coin left behind is not held


def _warn_of_unread_value(held: list[Held], valuation: dict[str, float]) -> None:
    read_parts = {VALUATION_PART[coin.account] for coin in held}
    for part, usd in sorted(valuation.items()):
        if usd > 0 and part not in read_parts:
            logger.warning("OKX values its %s account at %.2f USD, but nothing was read there", part, usd)


def sync_okx(repo: SQLiteRepository, fx_client: Optional[FrankfurterClient] = None) -> int:
    """Store every account's lines and CHF value, replacing the ones stored before; returns how many lines."""
    held = get_held()
    usd_to_chf = get_fx_rate(repo, "USD", "CHF", fx_client)["rate"]
    holdings = _coin_lines(held, usd_to_chf, get_tickers())
    _warn_of_unread_value(held, get_valuation_usd())
    if not holdings:
        logger.info("No OKX account holds anything")
        holdings = [_holding(f"{LABEL} {TRADING}", 0.0, 0.0, "USDT")]
    repo.replace_source_holdings(SOURCE, "api", holdings)
    refresh_history(repo)
    refresh_past(repo)
    return len(holdings)


def refresh_history(repo: SQLiteRepository) -> None:
    """Store the deposits and withdrawals OKX serves that are not stored yet. A failure never fails the sync."""
    try:
        for result in history.refresh(repo, _get):
            logger.info("%s", result.line())
    except Exception:
        logger.exception("reading OKX's deposits and withdrawals failed; what is stored is kept")


def refresh_past(repo: SQLiteRepository) -> None:
    """Say that OKX's past is unknown. A failure keeps the last note and never fails the sync."""
    try:
        logger.info("rebuilt %s", rebuild_okx(repo))
    except Exception:
        logger.exception("noting OKX's missing past failed; the last note is kept")
