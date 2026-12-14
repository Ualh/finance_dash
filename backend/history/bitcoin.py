"""A Bitcoin wallet's past: the confirmed movements of its coins, each with the day its block was mined.

`backend.sources.bitcoin_wallets` stores one movement per confirmed transaction that touched a wallet,
as the satoshis it added to the wallet (negative when it took some out). The balance on any day is the
sum of the movements up to it. Nothing here names an address: a movement holds an amount and a day.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from backend.database import SQLiteRepository

SOURCE = "bitcoin_wallets"
MOVEMENTS = "movements"
SATS_PER_BTC = 100_000_000


@dataclass(frozen=True)
class Movement:
    day: str  # "2023-04-02", UTC
    sats: int


def stored_movements(repo: SQLiteRepository) -> list[Movement]:
    """Every wallet's stored movements, oldest first."""
    return [Movement(r["occurred_at"][:10], int(json.loads(r["payload"])["sats"]))
            for r in repo.list_history_records(SOURCE, MOVEMENTS)]


def balance_btc_on(movements: list[Movement], day: str) -> float:
    """What the wallets held at the end of `day` (YYYY-MM-DD): the movements of that day and before."""
    return sum(m.sats for m in movements if m.day <= day) / SATS_PER_BTC
