"""BloFin: every account a read-only API key can see, valued in CHF, and the account's whole history.

Five parts of the account are read, one line per coin in each:
- Futures (`GET /api/v1/account/balance`): the equity of each coin, valued by BloFin in USD.
- Spot, Funding, Earn and Copy trading (`GET /api/v1/asset/balances?accountType=...`): every coin with a balance.
Spot, Funding, Earn and Copy trading are valued at BloFin's public prices (`/api/v1/market/tickers`). A coin no
BloFin pair quotes is left out of its account and named in the app log (its ticker only).

The history is the account's own record (`backend.history.blofin`): deposits and withdrawals (the money put in,
`backend.flows`), closed positions, fills and funding fees (what explains the profit). A failure to read it never
fails the balances.

BloFin's API gives no past balances, so no past can be rebuilt: the app's record of BloFin starts the day it is first
read (`history.reconstruct.blofin_reconstruction` says so as a gap).

Only GET requests to the paths in `READ_ENDPOINTS` are ever sent, so a key that can do more than read is never
asked to.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import time
import uuid
from collections import defaultdict
from typing import NamedTuple, Optional

import requests

from backend.database import SQLiteRepository
from backend.fx.service import FrankfurterClient, get_fx_rate
from backend.history import blofin as history
from backend.history.engine import DatasetResult
from backend.history.reconstruct import rebuild_blofin
from backend.sources.binance import usd_price
from backend.sources.ipv4 import ipv4_session

logger = logging.getLogger(__name__)

BLOFIN_API_BASE = "https://openapi.blofin.com"
SOURCE = "blofin"
LABEL = "BloFin"
USER_AGENT = "finance-dash"
SUCCESS = "0"
# BloFin answers HTTP 200 with one of these codes for an unknown key, a wrong passphrase or a wrong signature.
KEY_REFUSED_CODES = frozenset({"401", "152401", "152408", "152409"})

FUTURES_BALANCE = "/api/v1/account/balance"
ASSET_BALANCES = "/api/v1/asset/balances"
TICKERS = "/api/v1/market/tickers"
READ_ENDPOINTS = frozenset({FUTURES_BALANCE, ASSET_BALANCES, TICKERS}) | history.HISTORY_PATHS

FUTURES, SPOT, FUNDING, EARN, COPY_TRADING = "Futures", "Spot", "Funding", "Earn", "Copy trading"
ASSET_ACCOUNTS = {SPOT: "spot", FUNDING: "funding", EARN: "earn", COPY_TRADING: "copy_trading"}

_SESSION = ipv4_session()


class KeyRefused(requests.HTTPError):
    """BloFin refused the key: wrong key, secret or passphrase."""


class Held(NamedTuple):
    """A coin held in an account; `usd_value` is BloFin's own valuation of it when it gives one."""
    account: str
    coin: str
    quantity: float
    usd_value: Optional[float] = None


def _credentials() -> tuple[str, str, str]:
    # Read at call time so keys from .env / the systemd EnvironmentFile are always seen.
    def read(name: str) -> str:
        return os.environ.get(name, "").strip()

    return read("BLOFIN_API_KEY"), read("BLOFIN_API_SECRET"), read("BLOFIN_API_PASSPHRASE")


def is_configured() -> bool:
    return all(_credentials())


def _signed_headers(request_path: str) -> dict[str, str]:
    """BloFin signs path, method, timestamp, nonce and body; the signature is the hex HMAC, base64-encoded."""
    key, secret, passphrase = _credentials()
    timestamp, nonce = str(int(time.time() * 1000)), str(uuid.uuid4())
    hex_digest = hmac.new(secret.encode("utf-8"), f"{request_path}GET{timestamp}{nonce}".encode("utf-8"),
                          hashlib.sha256).hexdigest()
    return {
        "ACCESS-KEY": key,
        "ACCESS-SIGN": base64.b64encode(hex_digest.encode("ascii")).decode("ascii"),
        "ACCESS-TIMESTAMP": timestamp,
        "ACCESS-NONCE": nonce,
        "ACCESS-PASSPHRASE": passphrase,
        "User-Agent": USER_AGENT,
    }


def _data(response: requests.Response):
    """The `data` of a BloFin answer; a refused key and any other failure are raised, never returned."""
    try:
        body = response.json()
    except ValueError:
        body = {}
    code = str(body.get("code", "")) if isinstance(body, dict) else ""
    if code in KEY_REFUSED_CODES:
        raise KeyRefused("BloFin refused the API key", response=response)
    response.raise_for_status()
    if code != SUCCESS:
        raise requests.HTTPError(f"BloFin answered with code {code or 'none'}", response=response)
    return body["data"]


def _get(path: str, query: str = "", signed: bool = True):
    if path not in READ_ENDPOINTS:
        raise ValueError(f"{path} is not a path this module may call")
    if signed and not is_configured():
        raise RuntimeError("BLOFIN_API_KEY, BLOFIN_API_SECRET and BLOFIN_API_PASSPHRASE must be set in environment")
    request_path = f"{path}?{query}" if query else path
    headers = _signed_headers(request_path) if signed else {"User-Agent": USER_AGENT}
    return _data(_SESSION.get(f"{BLOFIN_API_BASE}{request_path}", headers=headers, timeout=15))


def _amount(text: Optional[str]) -> float:
    return float(text) if text else 0.0


def get_held() -> list[Held]:
    """Every coin held in the futures account and the asset accounts."""
    held = [Held(FUTURES, row["currency"].upper(), _amount(row.get("equity")),
                 _amount(row["equityUsd"]) if row.get("equityUsd") else None)
            for row in _get(FUTURES_BALANCE)["details"]]
    for account, account_type in ASSET_ACCOUNTS.items():
        held += [Held(account, row["currency"].upper(), _amount(row.get("balance")))
                 for row in _get(ASSET_BALANCES, f"accountType={account_type}")]
    return [coin for coin in held if coin.quantity > 0]


def get_tickers() -> dict[str, float]:
    """The latest price of every BloFin pair, by symbol without its dash ("SOLUSDT"); a pair with no price is left out."""
    prices = {row["instId"].replace("-", ""): _amount(row.get("last")) for row in _get(TICKERS, signed=False)}
    return {symbol: price for symbol, price in prices.items() if price > 0}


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
        logger.warning("BloFin %s coins no pair prices, left out: %s", account, ", ".join(sorted(coins)))
    lines = [_holding(f"{LABEL} {account} {coin}", usd * usd_to_chf, quantity, coin)
             for (account, coin), (quantity, usd) in sorted(totals.items())]
    return [line for line in lines if line["value_chf"] > 0]  # a few billionths of a coin left behind is not held


def sync_blofin(repo: SQLiteRepository, fx_client: Optional[FrankfurterClient] = None) -> int:
    """Store every account's lines and CHF value, replacing the ones stored before; returns how many lines."""
    held = get_held()
    usd_to_chf = get_fx_rate(repo, "USD", "CHF", fx_client)["rate"]
    holdings = _coin_lines(held, usd_to_chf, get_tickers())
    if not holdings:
        logger.info("No BloFin account holds anything")
        holdings = [_holding(f"{LABEL} {FUTURES}", 0.0, 0.0, "USDT")]
    repo.replace_source_holdings(SOURCE, "api", holdings)
    refresh_history(repo)
    refresh_past(repo)
    return len(holdings)


def backfill_blofin(repo: SQLiteRepository, since_ms: Optional[int] = None, restart: bool = False) -> list[DatasetResult]:
    """Store BloFin's history, for the history CLI (`python -m backend.history --source blofin`)."""
    return history.refresh(repo, _get, since_ms=since_ms, restart=restart)


def refresh_history(repo: SQLiteRepository) -> None:
    """Store the history BloFin serves that is not stored yet. A failure keeps what is stored and never fails the sync."""
    try:
        for result in history.refresh(repo, _get):
            logger.info("%s", result.line())
    except Exception:
        logger.exception("reading BloFin's history failed; what is stored is kept")


def refresh_past(repo: SQLiteRepository) -> None:
    """Say that BloFin's past is unknown. A failure keeps the last note and never fails the sync."""
    try:
        logger.info("rebuilt %s", rebuild_blofin(repo))
    except Exception:
        logger.exception("noting BloFin's missing past failed; the last note is kept")
