"""Binance: total value of every wallet (Spot, Funding, Earn, ...) from a read-only API key.

Uses `GET /sapi/v1/asset/wallet/balance` (USER_DATA, signed), which returns one
valuation per wallet in BTC, then the public BTCUSDT price to reach USD, then CHF.
Docs: https://developers.binance.com/docs/wallet/asset/query-user-wallet-balance

Each sync also stores every coin held, for the coins page: Spot balances (`/api/v3/account`)
plus Simple Earn positions (flexible and locked), valued at the latest public price. Spot also
lists flexible Earn as "LD" coins, without the interest earned since: those are skipped, the
Earn position has the full amount. A failure there is logged and never fails the wallet sync.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from collections import defaultdict
from typing import Optional
from urllib.parse import urlencode

import requests

from backend.database import SQLiteRepository
from backend.fx.service import FrankfurterClient, RateMissing, get_fx_rate
from backend.assets import USD_STABLECOINS, binance_asset, is_earn_ticker

logger = logging.getLogger(__name__)

BINANCE_API_BASE = "https://api.binance.com"
SOURCE = "binance"


def _credentials() -> tuple[str, str]:
    # Read at call time so keys from .env / the systemd EnvironmentFile are always seen.
    return os.environ.get("BINANCE_API_KEY", "").strip(), os.environ.get("BINANCE_API_SECRET", "").strip()


def is_configured() -> bool:
    key, secret = _credentials()
    return bool(key and secret)


def _signed_request(endpoint: str, params: dict | None = None, base_url: str = BINANCE_API_BASE):
    key, secret = _credentials()
    if not key or not secret:
        raise RuntimeError("BINANCE_API_KEY and BINANCE_API_SECRET must be set in environment")

    params = dict(params or {})
    params["timestamp"] = int(time.time() * 1000)
    # Sign exactly the query string that is sent.
    query_string = urlencode(params)
    signature = hmac.new(secret.encode("utf-8"), query_string.encode("utf-8"), hashlib.sha256).hexdigest()
    url = f"{base_url}{endpoint}?{query_string}&signature={signature}"
    resp = requests.get(url, headers={"X-MBX-APIKEY": key}, timeout=15)
    resp.raise_for_status()
    return resp.json()


def _public_request(endpoint: str, params: dict | None = None, base_url: str = BINANCE_API_BASE):
    resp = requests.get(f"{base_url}{endpoint}", params=params, timeout=15)
    resp.raise_for_status()
    return resp.json()


def get_wallet_balances() -> list[dict]:
    """Non-empty wallets as `{"wallet": name, "btc": value}`."""
    data = _signed_request("/sapi/v1/asset/wallet/balance", {"quoteAsset": "BTC"})
    wallets: list[dict] = []
    for wallet in data:
        value = float(wallet.get("balance") or 0)
        if value > 0:
            wallets.append({"wallet": wallet.get("walletName") or "Wallet", "btc": value})
    return wallets


def get_btc_usdt_price() -> float:
    data = _public_request("/api/v3/ticker/price", {"symbol": "BTCUSDT"})
    return float(data["price"])


EARN_PAGE = 100
# Quotes tried in turn for a coin's USD price; BTC goes through BTCUSDT.
PRICE_QUOTES = ("USDT", "USDC", "FDUSD", "BTC")


def _earn_positions(endpoint: str, amount_key: str) -> dict[str, float]:
    held: dict[str, float] = defaultdict(float)
    page = 1
    while True:
        data = _signed_request(endpoint, {"current": page, "size": EARN_PAGE})
        rows = data.get("rows") or []
        for row in rows:
            held[row["asset"]] += float(row.get(amount_key) or 0)
        if len(rows) < EARN_PAGE:
            return held
        page += 1


def get_coin_quantities() -> dict[str, float]:
    """Every coin held in Spot and Earn, by asset (renamed tickers and Earn "LD" coins merged)."""
    held: dict[str, float] = defaultdict(float)
    account = _signed_request("/api/v3/account", {"omitZeroBalances": "true"})
    for bal in account.get("balances", []):
        asset = bal["asset"]
        if is_earn_ticker(asset):
            continue  # flexible Earn, read in full below
        held[binance_asset(asset)] += float(bal.get("free") or 0) + float(bal.get("locked") or 0)
    for endpoint, key in (("/sapi/v1/simple-earn/flexible/position", "totalAmount"),
                          ("/sapi/v1/simple-earn/locked/position", "amount")):
        for asset, qty in _earn_positions(endpoint, key).items():
            held[binance_asset(asset)] += qty
    return {asset: qty for asset, qty in held.items() if qty > 0}


def latest_tickers() -> dict[str, float]:
    """The latest price of every Binance spot pair, by symbol ("SOLUSDT")."""
    return {t["symbol"]: float(t["price"]) for t in _public_request("/api/v3/ticker/price")}


def usd_price(asset: str, tickers: dict[str, float]) -> Optional[float]:
    """A coin's latest USD price from Binance's tickers, or None when no pair quotes it."""
    if asset in USD_STABLECOINS:
        return 1.0
    for quote in PRICE_QUOTES:
        price = tickers.get(f"{asset}{quote}")
        if price is None:
            continue
        if quote != "BTC":
            return price
        btc = tickers.get("BTCUSDT")
        return price * btc if btc is not None else None
    return None


def _fiat_in_chf(repo: SQLiteRepository, currency: str, qty: float,
                 fx_client: Optional[FrankfurterClient]) -> Optional[float]:
    """A fiat balance (EUR, GBP, ...) at the ECB rate; None for a currency with no rate."""
    if len(currency) != 3:
        return None
    try:
        return round(qty * get_fx_rate(repo, currency, "CHF", fx_client)["rate"], 2)
    except RateMissing:
        return None


def sync_coins(repo: SQLiteRepository, fx_client: Optional[FrankfurterClient] = None) -> int:
    """Store every coin held now with its CHF value; a coin no pair or ECB rate prices has no value."""
    quantities = get_coin_quantities()
    tickers = latest_tickers()
    usd_to_chf = get_fx_rate(repo, "USD", "CHF", fx_client)["rate"]
    balances = []
    for asset, qty in sorted(quantities.items()):
        usd = usd_price(asset, tickers)
        if usd is not None:
            value: Optional[float] = round(qty * usd * usd_to_chf, 2)
        elif asset == "CHF":
            value = round(qty, 2)
        else:
            value = _fiat_in_chf(repo, asset, qty, fx_client)
        balances.append({"asset": asset, "quantity": qty, "value_chf": value})
    repo.replace_coin_balances(balances)
    return len(balances)


def sync_binance(repo: SQLiteRepository, fx_client: Optional[FrankfurterClient] = None) -> int:
    wallets = get_wallet_balances()
    holdings: list[dict] = []
    if wallets:
        usd_to_chf = get_fx_rate(repo, "USD", "CHF", fx_client)["rate"]
        btc_usdt = get_btc_usdt_price()
        for w in wallets:
            holdings.append({
                "label": f"Binance {w['wallet']}",
                "asset_class": "crypto",
                "value_chf": round(w["btc"] * btc_usdt * usd_to_chf, 2),
                "native_amount": w["btc"],
                "native_currency": "BTC",
            })
    else:
        logger.info("No non-zero Binance wallet found")
    repo.replace_source_holdings(SOURCE, "api", holdings)
    try:
        sync_coins(repo, fx_client)
    except Exception:  # the wallet totals above are stored; the coins page keeps its last good read
        logger.exception("could not read Binance coin balances")
    return len(holdings)
