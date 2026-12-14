"""Bitcoin wallets the owner confirmed as theirs (`backend.crypto_places`): their balance, from a public explorer.

A wallet place's balance is the sum over its Bitcoin addresses of what the chain confirmed they received
less what they spent, read from the mempool.space REST API (no account, no key). It is valued in CHF at
Binance's public BTCUSDT price and the ECB's USD rate, like the Binance coins, and stored as one holding
per place, with the time it was read.

The same explorer lists each address's confirmed transactions with the day their block was mined. What each
one added to a place (or took out of it) is stored as a movement (`backend.history.bitcoin`), so the past
months can be valued from the day the coins arrived (`rebuild_bitcoin_wallets`).

The explorer sees every address it is asked about. Addresses never reach the app log: a failed request is
re-raised without its URL, and nothing here logs an address.

A place that cannot be read keeps its last holding, and so its date. A sync that read some places and not
others stores the ones it read, then fails, so the dashboard says so and the sync is tried again.
"""
from __future__ import annotations

import json
import logging
from typing import Optional
from urllib.parse import quote

import requests

from backend.database import SQLiteRepository
from backend.fx.service import FrankfurterClient, get_fx_rate
from backend.history.bitcoin import MOVEMENTS, SATS_PER_BTC, SOURCE
from backend.history.engine import ms_to_iso
from backend.history.reconstruct import rebuild_bitcoin_wallets
from backend.sources.binance import get_btc_usdt_price

logger = logging.getLogger(__name__)

EXPLORER_API = "https://mempool.space/api"
CHAINS = frozenset({"bitcoin", "btc"})
CONFIRMED_PAGE = 25  # the explorer lists confirmed transactions 25 at a time, newest first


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


def _explorer_json(path: str):
    try:
        response = requests.get(f"{EXPLORER_API}{path}", timeout=15)
        response.raise_for_status()
        return response.json()
    except requests.RequestException as exc:
        raise _without_address(exc) from None


def _confirmed_sats(address: str) -> int:
    stats = _explorer_json(f"/address/{quote(address, safe='')}")["chain_stats"]
    return int(stats["funded_txo_sum"]) - int(stats["spent_txo_sum"])


def _confirmed_transactions(address: str) -> list[dict]:
    """Every confirmed transaction that touched the address, page after page."""
    transactions: list[dict] = []
    after = ""
    while True:
        page = _explorer_json(f"/address/{quote(address, safe='')}/txs/chain{after}")
        transactions += page
        if len(page) < CONFIRMED_PAGE:
            return transactions
        after = f"/{quote(page[-1]['txid'], safe='')}"


def _sats_added(transaction: dict, addresses: set[str]) -> int:
    """What the transaction added to the addresses' coins: its outputs paid to them less its inputs they spent."""
    received = sum(o["value"] for o in transaction["vout"] if o.get("scriptpubkey_address") in addresses)
    spent = sum(i["prevout"]["value"] for i in transaction["vin"]
                if i.get("prevout") and i["prevout"].get("scriptpubkey_address") in addresses)
    return received - spent


def place_movements(place: dict) -> list[dict]:
    """The place's confirmed movements as history records, one per transaction, dated by its block."""
    addresses = set(_bitcoin_addresses(place))
    transactions = {tx["txid"]: tx for address in addresses for tx in _confirmed_transactions(address)}
    return [{"record_id": f"{place['key']}:{txid}",
             "occurred_at": ms_to_iso(int(tx["status"]["block_time"]) * 1000),
             "payload": json.dumps({"sats": _sats_added(tx, addresses)}, separators=(",", ":"))}
            for txid, tx in transactions.items()]


def place_balance_btc(place: dict) -> float:
    return sum(_confirmed_sats(address) for address in _bitcoin_addresses(place)) / SATS_PER_BTC


def sync_bitcoin_wallets(repo: SQLiteRepository, fx_client: Optional[FrankfurterClient] = None) -> int:
    """Store each wallet's balance, CHF value and past movements; returns how many wallets were read."""
    places = wallet_places(repo)
    repo.remove_holdings_except(SOURCE, "api", [p["name"] for p in places])

    balances: dict[str, float] = {}
    movements: dict[str, list[dict]] = {}
    failure: Optional[requests.RequestException] = None
    for place in places:
        try:
            balances[place["name"]] = place_balance_btc(place)
            movements[place["key"]] = place_movements(place)
        except requests.RequestException as exc:
            balances.pop(place["name"], None)
            failure = failure or exc

    repo.replace_history_groups(SOURCE, MOVEMENTS, movements, kept=[p["key"] for p in places])
    refresh_past(repo)

    if balances:
        chf_per_btc = get_btc_usdt_price() * get_fx_rate(repo, "USD", "CHF", fx_client)["rate"]
        for name, btc in balances.items():
            repo.upsert_holding(SOURCE, "api", "crypto", round(btc * chf_per_btc, 2), name, btc, "BTC")
    if failure:
        raise failure
    return len(balances)


def refresh_past(repo: SQLiteRepository) -> None:
    """Value the wallets' past month-ends from the stored movements.

    A failure keeps the last rebuild and never fails the sync: the wallet's balance is already stored.
    """
    try:
        logger.info("rebuilt %s", rebuild_bitcoin_wallets(repo))
    except Exception:
        logger.exception("rebuilding the Bitcoin wallets' past month ends failed; the last rebuild is kept")
