"""Bitcoin wallets the owner confirmed as theirs (`backend.crypto_places`): their balance, from a public explorer.

A wallet place's balance is the sum over its Bitcoin addresses of what the chain confirmed they received
less what they spent, read from the mempool.space REST API (no account, no key). It is valued in CHF at
Binance's public BTCUSDT price and the ECB's USD rate, like the Binance coins, and stored as one holding
per place, with the time it was read.

The explorer sees every address it is asked about. Addresses never reach the app log: a failed request is
re-raised without its URL, and nothing here logs an address.

A place that cannot be read keeps its last holding, and so its date. A sync that read some places and not
others stores the ones it read, then fails, so the dashboard says so and the sync is tried again.
"""
from __future__ import annotations

from typing import Optional
from urllib.parse import quote

import requests

from backend.database import SQLiteRepository
from backend.fx.service import FrankfurterClient, get_fx_rate
from backend.sources.binance import get_btc_usdt_price

SOURCE = "bitcoin_wallets"
EXPLORER_API = "https://mempool.space/api"
CHAINS = frozenset({"bitcoin", "btc"})
SATS_PER_BTC = 100_000_000


def _bitcoin_addresses(place: dict) -> list[str]:
    return [a["address"] for a in place["addresses"] if a["chain"].lower() in CHAINS]


def wallet_places(repo: SQLiteRepository) -> list[dict]:
    """The wallets the owner can open that hold at least one Bitcoin address."""
    return [p for p in repo.list_crypto_places()
            if p["kind"] == "wallet" and p["access"] == "open" and _bitcoin_addresses(p)]


def is_configured(repo: SQLiteRepository) -> bool:
    """Whether there is a wallet to read, or a reading left to clear after its wallet was removed."""
    return bool(wallet_places(repo)) or SOURCE in repo.list_sources()


def _without_address(exc: requests.RequestException) -> requests.RequestException:
    """The same kind of failure with a message that names no URL, so the address stays out of logs."""
    if isinstance(exc, requests.Timeout):
        return requests.Timeout("the explorer took too long to answer")
    if isinstance(exc, requests.ConnectionError):
        return requests.ConnectionError("could not reach the explorer")
    if isinstance(exc, requests.HTTPError):
        return requests.HTTPError("the explorer refused the request", response=exc.response)
    return requests.RequestException("the explorer's answer could not be read")


def _confirmed_sats(address: str) -> int:
    try:
        response = requests.get(f"{EXPLORER_API}/address/{quote(address, safe='')}", timeout=15)
        response.raise_for_status()
        stats = response.json()["chain_stats"]
    except requests.RequestException as exc:
        raise _without_address(exc) from None
    return int(stats["funded_txo_sum"]) - int(stats["spent_txo_sum"])


def place_balance_btc(place: dict) -> float:
    return sum(_confirmed_sats(address) for address in _bitcoin_addresses(place)) / SATS_PER_BTC


def sync_bitcoin_wallets(repo: SQLiteRepository, fx_client: Optional[FrankfurterClient] = None) -> int:
    """Store each wallet's balance and CHF value; returns how many wallets were read."""
    places = wallet_places(repo)
    repo.remove_holdings_except(SOURCE, "api", [p["name"] for p in places])

    balances: dict[str, float] = {}
    failure: Optional[requests.RequestException] = None
    for place in places:
        try:
            balances[place["name"]] = place_balance_btc(place)
        except requests.RequestException as exc:
            failure = failure or exc

    if balances:
        chf_per_btc = get_btc_usdt_price() * get_fx_rate(repo, "USD", "CHF", fx_client)["rate"]
        for name, btc in balances.items():
            repo.upsert_holding(SOURCE, "api", "crypto", round(btc * chf_per_btc, 2), name, btc, "BTC")
    if failure:
        raise failure
    return len(balances)
