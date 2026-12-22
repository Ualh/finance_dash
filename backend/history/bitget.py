"""Bitget's account statement and first deposit, the two dates that bound the coins the past counts.

Bitget's API serves 90 days of its history, and the exports it offers can hold no transaction. What is known is one
deposit, and one statement that gives the account's total value in USD on its report date, with no coin and no
transaction. When the coins the app reads are worth that total on the report date, and were worth the deposit on the
day it arrived, the deposit is read as spent on those coins at once and left untouched since. That is worked out, not
recorded: no ledger proves the days between.

The statement is kept in `history_records` (source `bitget`, dataset `statement`), with the coins held when it was
recorded, a later one replacing it. `backend.bitget_history` checks and records it.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from backend.database import SQLiteRepository

SOURCE = "bitget"
DATASET = "statement"


@dataclass(frozen=True)
class Statement:
    """The coins held, read as bought with the deposit of `start` and held since, to the statement's total."""

    start: str  # "YYYY-MM-DD", the day of the deposit: the first day the coins are counted
    report_date: str
    total_usd: Decimal
    coins: dict[str, Decimal]


def store(repo: SQLiteRepository, statement: Statement) -> None:
    """Make `statement` the one stored, dropping the one stored before."""
    record = {"record_id": "statement:0", "occurred_at": statement.start,
              "payload": json.dumps({"start": statement.start, "report_date": statement.report_date,
                                     "total_usd": str(statement.total_usd),
                                     "coins": {coin: str(quantity) for coin, quantity in statement.coins.items()}})}
    repo.replace_history_groups(SOURCE, DATASET, {"statement": [record]})


def stored_statement(repo: SQLiteRepository) -> Optional[Statement]:
    """The stored statement, or None when none is."""
    records = repo.list_history_records(SOURCE, DATASET)
    if not records:
        return None
    stored = json.loads(records[0]["payload"])
    return Statement(stored["start"], stored["report_date"], Decimal(stored["total_usd"]),
                     {coin: Decimal(text) for coin, text in stored["coins"].items()})
