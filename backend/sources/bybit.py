"""Bybit: every account a key can read that holds coins, valued in CHF, one line per coin.

Only reads: every request is a signed or public GET to an endpoint in `READ_ENDPOINTS`, and any other
path is refused before it is sent, so a key that can also trade or move money is never asked to.
Docs: https://bybit-exchange.github.io/docs/v5/intro

The accounts, each listing its coins:
- Unified (`/v5/account/wallet-balance`): spot, derivatives and margin in one account, at its equity;
- Funding (`/v5/asset/transfer/query-account-coins-balance`): the wallet deposits arrive in;
- Earn (`/v5/earn/position`): flexible savings and on-chain staking;
- each sub-account of the key's master account (`/v5/user/query-sub-members`): every account Bybit's
  overview of it lists (`/v5/asset/asset-overview` with its `memberId`), each coin at its equity.
Coins are valued at Bybit's public spot prices (`/v5/market/tickers`) like the Binance coins.

A coin no Bybit pair quotes is left out of its account and named in the app log (its ticker only).

Bybit has no record of past balances the app can rely on, so no past can be rebuilt: the app's record of
Bybit starts the day it is first read (`history.reconstruct.bybit_reconstruction` says so as a gap).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from typing import Optional
from urllib.parse import urlencode

import requests

from backend.database import SQLiteRepository
from backend.fx.service import FrankfurterClient, get_fx_rate
from backend.history.reconstruct import rebuild_bybit
from backend.sources.binance import usd_price

logger = logging.getLogger(__name__)

BYBIT_API_BASE = "https://api.bybit.com"
SOURCE = "bybit"
LABEL = "Bybit"
USER_AGENT = "finance-dash"
RECV_WINDOW = "5000"
SUCCESS = 0
# Bybit answers a bad key, signature, permission, expired key or address it does not allow with one of these.
KEY_REFUSED_CODES = frozenset({10003, 10004, 10005, 10010, 33004})

WALLET_BALANCE = "/v5/account/wallet-balance"
FUNDING_BALANCE = "/v5/asset/transfer/query-account-coins-balance"
EARN_POSITIONS = "/v5/earn/position"
TICKERS = "/v5/market/tickers"
SUB_MEMBERS = "/v5/user/query-sub-members"
ASSET_OVERVIEW = "/v5/asset/asset-overview"
READ_ENDPOINTS = frozenset({WALLET_BALANCE, FUNDING_BALANCE, EARN_POSITIONS, TICKERS, SUB_MEMBERS, ASSET_OVERVIEW})
# The overview's account types, by the names the master's accounts go by.
OVERVIEW_ACCOUNT_NAMES = {"FundingAccount": "Funding", "UnifiedTradingAccount": "Unified"}
EARN_CATEGORIES = ("FlexibleSaving", "OnChain")


class KeyRefused(requests.HTTPError):
    """Bybit refused the key: wrong key or secret, missing permission, expired, or an address it does not allow."""


def _credentials() -> tuple[str, str]:
    # Read at call time so keys from .env / the systemd EnvironmentFile are always seen.
    return os.environ.get("BYBIT_API_KEY", "").strip(), os.environ.get("BYBIT_API_SECRET", "").strip()


def is_configured() -> bool:
    return all(_credentials())


def _signed_headers(query: str) -> dict[str, str]:
    key, secret = _credentials()
    timestamp = str(int(time.time() * 1000))
    signature = hmac.new(secret.encode("utf-8"), f"{timestamp}{key}{RECV_WINDOW}{query}".encode("utf-8"),
                         hashlib.sha256).hexdigest()
    return {"X-BAPI-API-KEY": key, "X-BAPI-SIGN": signature, "X-BAPI-TIMESTAMP": timestamp,
            "X-BAPI-RECV-WINDOW": RECV_WINDOW, "User-Agent": USER_AGENT}


def _result(response: requests.Response) -> dict:
    """The `result` of a Bybit answer; a refused key and any other failure are raised, never returned."""
    try:
        body = response.json()
    except ValueError:
        body = {}
    code = body.get("retCode") if isinstance(body, dict) else None
    if code in KEY_REFUSED_CODES:
        raise KeyRefused("Bybit refused the API key", response=response)
    response.raise_for_status()
    if code != SUCCESS:
        raise requests.HTTPError(f"Bybit answered with code {code if code is not None else 'none'}", response=response)
    return body["result"]


def _get(endpoint: str, params: dict[str, str], signed: bool) -> dict:
    if endpoint not in READ_ENDPOINTS:
        raise ValueError(f"{endpoint} is not a Bybit read endpoint")
    # Sign exactly the query string that is sent.
    query = urlencode(params)
    headers = _signed_headers(query) if signed else {"User-Agent": USER_AGENT}
    response = requests.get(f"{BYBIT_API_BASE}{endpoint}" + (f"?{query}" if query else ""), headers=headers, timeout=15)
    return _result(response)


def _signed_get(endpoint: str, params: dict[str, str]) -> dict:
    if not is_configured():
        raise RuntimeError("BYBIT_API_KEY and BYBIT_API_SECRET must be set in environment")
    return _get(endpoint, params, signed=True)


def _held(rows: list[dict], quantity_field: str) -> dict[str, float]:
    """The coins of an account's rows that are held, by upper-case ticker, adding up a coin listed twice."""
    held: dict[str, float] = {}
    for row in rows:
        quantity = float(row.get(quantity_field) or 0)
        if quantity > 0:
            coin = row["coin"].upper()
            held[coin] = held.get(coin, 0.0) + quantity
    return held


def get_unified_quantities() -> dict[str, float]:
    """Every coin of the unified account at its equity: what it holds plus what its open positions have gained."""
    accounts = _signed_get(WALLET_BALANCE, {"accountType": "UNIFIED"})["list"]
    return _held([coin for account in accounts for coin in account.get("coin", [])], "equity")


def get_funding_quantities() -> dict[str, float]:
    """Every coin of the funding account, whether free or tied up."""
    return _held(_signed_get(FUNDING_BALANCE, {"accountType": "FUND"})["balance"], "walletBalance")


def get_earn_quantities() -> dict[str, float]:
    """Every coin staked in an earn product, each category read in turn."""
    positions = [row for category in EARN_CATEGORIES for row in _signed_get(EARN_POSITIONS, {"category": category})["list"]]
    return _held(positions, "amount")


ACCOUNTS = {"Unified": get_unified_quantities, "Funding": get_funding_quantities, "Earn": get_earn_quantities}


def get_sub_accounts() -> list[dict]:
    """Every sub-account of the key's master account, each with its `uid` and `username`."""
    return _signed_get(SUB_MEMBERS, {})["subMembers"]


def get_sub_account_quantities() -> dict[str, dict[str, float]]:
    """Every account of every sub-account at its coins' equity, by account name ("degenm Funding")."""
    quantities: dict[str, dict[str, float]] = {}
    for sub in get_sub_accounts():
        for account in _signed_get(ASSET_OVERVIEW, {"memberId": str(sub["uid"])})["list"]:
            name = OVERVIEW_ACCOUNT_NAMES.get(account["accountType"], account["accountType"])
            quantities[f"{sub['username']} {name}"] = _held(account.get("coinDetail") or [], "equity")
    return quantities


def get_tickers() -> dict[str, float]:
    """The latest price of every Bybit spot pair, by symbol ("SOLUSDT"); a pair with no price is left out."""
    prices = {row["symbol"]: float(row.get("lastPrice") or 0) for row in _get(TICKERS, {"category": "spot"}, signed=False)["list"]}
    return {symbol: price for symbol, price in prices.items() if price > 0}


def _account_label(account: str) -> str:
    return f"{LABEL} {account}"


def _coin_lines(account: str, quantities: dict[str, float], usd_to_chf: float, tickers: dict[str, float]) -> list[dict]:
    lines, unpriced = [], []
    for coin, quantity in sorted(quantities.items()):
        usd = usd_price(coin, tickers)
        if usd is None:
            unpriced.append(coin)
            continue
        value_chf = round(quantity * usd * usd_to_chf, 2)
        if value_chf > 0:  # a few billionths of a coin left behind is not held
            lines.append({"label": f"{_account_label(account)} {coin}", "asset_class": "crypto", "value_chf": value_chf,
                          "native_amount": quantity, "native_currency": coin})
    if unpriced:
        logger.warning("Bybit %s coins no pair prices, left out: %s", account, ", ".join(unpriced))
    return lines


def sync_bybit(repo: SQLiteRepository, fx_client: Optional[FrankfurterClient] = None) -> int:
    """Store every account's coin lines and CHF value, replacing the ones stored before; returns how many lines."""
    quantities = {account: read() for account, read in ACCOUNTS.items()} | get_sub_account_quantities()
    usd_to_chf = get_fx_rate(repo, "USD", "CHF", fx_client)["rate"]
    tickers = get_tickers()
    holdings = [line for account, held in quantities.items() for line in _coin_lines(account, held, usd_to_chf, tickers)]
    if not holdings:
        logger.info("No Bybit account holds anything")
        holdings = [{"label": _account_label("Unified"), "asset_class": "crypto", "value_chf": 0.0,
                     "native_amount": 0.0, "native_currency": "USDT"}]
    repo.replace_source_holdings(SOURCE, "api", holdings)
    refresh_past(repo)
    return len(holdings)


def refresh_past(repo: SQLiteRepository) -> None:
    """Say that Bybit's past is unknown. A failure keeps the last note and never fails the sync."""
    try:
        logger.info("rebuilt %s", rebuild_bybit(repo))
    except Exception:
        logger.exception("noting Bybit's missing past failed; the last note is kept")
