"""Bitget: every account a read-only API key can see, valued in CHF.

`GET /api/v2/account/all-account-balance` (signed) lists the accounts Bitget holds for the key (spot,
funding, futures, earn, bots, margin), each valued by Bitget in USDT. Spot and Funding are read coin by
coin (`/api/v2/spot/account/assets`, `/api/v2/account/funding-assets`) and valued at Bitget's public
ticker prices, one line per coin; every other account is one line, at Bitget's own valuation.
Docs: https://www.bitget.com/api-doc/common/account/All-Account-Balance

A coin no Bitget pair quotes is left out of its account and named in the app log (its ticker only).

Bitget serves only the last 90 days of its activity, so no past can be rebuilt: the app's record of
Bitget starts the day it is first read (`history.reconstruct.bitget_reconstruction` says so as a gap).
"""
from __future__ import annotations

import base64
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
from backend.history.reconstruct import rebuild_bitget
from backend.sources.binance import usd_price

logger = logging.getLogger(__name__)

BITGET_API_BASE = "https://api.bitget.com"
SOURCE = "bitget"
LABEL = "Bitget"
USER_AGENT = "finance-dash"
SUCCESS = "00000"
# Bitget answers a bad key, signature, passphrase, permission or IP with one of these codes.
KEY_REFUSED_CODES = frozenset({"40006", "40009", "40012", "40014", "40018", "40037"})

ACCOUNT_BALANCES = "/api/v2/account/all-account-balance"
TICKERS = "/api/v2/spot/market/tickers"
# The accounts read coin by coin, and where each lists its coins.
COIN_ACCOUNTS = {"spot": "/api/v2/spot/account/assets", "funding": "/api/v2/account/funding-assets"}
HELD_FIELDS = ("available", "frozen", "locked")


class KeyRefused(requests.HTTPError):
    """Bitget refused the key: wrong key, secret or passphrase, missing permission, or an address it does not allow."""


def _credentials() -> tuple[str, str, str]:
    # Read at call time so keys from .env / the systemd EnvironmentFile are always seen.
    def read(name: str) -> str:
        return os.environ.get(name, "").strip()

    return read("BITGET_API_KEY"), read("BITGET_API_SECRET"), read("BITGET_API_PASSPHRASE")


def is_configured() -> bool:
    return all(_credentials())


def _signed_headers(request_path: str) -> dict[str, str]:
    key, secret, passphrase = _credentials()
    timestamp = str(int(time.time() * 1000))
    message = f"{timestamp}GET{request_path}"
    signature = base64.b64encode(hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).digest())
    return {
        "ACCESS-KEY": key,
        "ACCESS-SIGN": signature.decode("ascii"),
        "ACCESS-TIMESTAMP": timestamp,
        "ACCESS-PASSPHRASE": passphrase,
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }


def _data(response: requests.Response) -> list[dict]:
    """The `data` of a Bitget answer; a refused key and any other failure are raised, never returned."""
    try:
        body = response.json()
    except ValueError:
        body = {}
    code = str(body.get("code", "")) if isinstance(body, dict) else ""
    if code in KEY_REFUSED_CODES:
        raise KeyRefused("Bitget refused the API key", response=response)
    response.raise_for_status()
    if code != SUCCESS:
        raise requests.HTTPError(f"Bitget answered with code {code or 'none'}", response=response)
    return body["data"]


def _signed_request(endpoint: str) -> list[dict]:
    if not is_configured():
        raise RuntimeError("BITGET_API_KEY, BITGET_API_SECRET and BITGET_API_PASSPHRASE must be set in environment")
    response = requests.get(f"{BITGET_API_BASE}{endpoint}", headers=_signed_headers(endpoint), timeout=15)
    return _data(response)


def _public_request(endpoint: str, params: Optional[dict] = None) -> list[dict]:
    response = requests.get(f"{BITGET_API_BASE}{endpoint}", params=params, headers={"User-Agent": USER_AGENT}, timeout=15)
    return _data(response)


def get_account_valuations() -> dict[str, float]:
    """Each account Bitget holds for the key, by type, valued in USDT by Bitget."""
    return {row["accountType"]: float(row.get("usdtBalance") or 0) for row in _signed_request(ACCOUNT_BALANCES)}


def get_coin_quantities(account: str) -> dict[str, float]:
    """Every coin held in a coin account (`COIN_ACCOUNTS`), whether free, in an order or locked."""
    held: dict[str, float] = {}
    for row in _signed_request(COIN_ACCOUNTS[account]):
        quantity = sum(float(row.get(field) or 0) for field in HELD_FIELDS)
        if quantity > 0:
            held[row["coin"].upper()] = quantity
    return held


def get_tickers() -> dict[str, float]:
    """The latest price of every Bitget spot pair, by symbol ("SOLUSDT"); a pair with no price is left out."""
    prices = {row["symbol"]: float(row.get("lastPr") or 0) for row in _public_request(TICKERS)}
    return {symbol: price for symbol, price in prices.items() if price > 0}


def _account_label(account: str) -> str:
    return f"{LABEL} {account.title()}"


def _holding(label: str, value_chf: float, amount: float, currency: str) -> dict:
    return {"label": label, "asset_class": "crypto", "value_chf": round(value_chf, 2),
            "native_amount": amount, "native_currency": currency}


def _coin_lines(account: str, usd_to_chf: float, tickers: dict[str, float]) -> list[dict]:
    lines, unpriced = [], []
    for coin, quantity in sorted(get_coin_quantities(account).items()):
        usd = usd_price(coin, tickers)
        if usd is None:
            unpriced.append(coin)
            continue
        line = _holding(f"{_account_label(account)} {coin}", quantity * usd * usd_to_chf, quantity, coin)
        if line["value_chf"] > 0:  # a few billionths of a coin left behind is not held
            lines.append(line)
    if unpriced:
        logger.warning("Bitget %s coins no pair prices, left out: %s", account, ", ".join(unpriced))
    return lines


def sync_bitget(repo: SQLiteRepository, fx_client: Optional[FrankfurterClient] = None) -> int:
    """Store every account's lines and CHF value, replacing the ones stored before; returns how many lines."""
    valuations = get_account_valuations()
    usd_to_chf = get_fx_rate(repo, "USD", "CHF", fx_client)["rate"]
    tickers = get_tickers()
    holdings: list[dict] = []
    for account, usdt in valuations.items():
        if account in COIN_ACCOUNTS:
            holdings += _coin_lines(account, usd_to_chf, tickers)
        elif usdt > 0:
            holdings.append(_holding(_account_label(account), usdt * usd_to_chf, usdt, "USDT"))
    if not holdings:
        logger.info("No Bitget account holds anything")
        holdings = [_holding(_account_label("spot"), 0.0, 0.0, "USDT")]
    repo.replace_source_holdings(SOURCE, "api", holdings)
    refresh_past(repo)
    return len(holdings)


def refresh_past(repo: SQLiteRepository) -> None:
    """Say that Bitget's past is unknown. A failure keeps the last note and never fails the sync."""
    try:
        logger.info("rebuilt %s", rebuild_bitget(repo))
    except Exception:
        logger.exception("noting Bitget's missing past failed; the last note is kept")
