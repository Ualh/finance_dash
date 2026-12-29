"""Crypto.com's app export: what was bought there, what it cost in francs, and where it went.

The app exports its crypto wallet as a CSV, newest first, one row per movement, with what it was worth in the owner's
currency and, for a withdrawal, its chain transaction. Two kinds of row are read: a **purchase** (the francs in `Native
Amount` are what was paid, the app's margin included) and a **withdrawal** (its amount includes the fee, which the
export does not split out). Any other kind is refused with its row number rather than guessed at.

No row gives a balance, so each coin's is its rows added up from the account's first day; an export that starts later
takes a coin below zero and is refused. The rows are kept in `history_records` (source `crypto-com`, dataset
`app_export`), a later export replacing the earlier one whole.

Coins are kept at average cost, as everywhere (`backend.coins`): `withdrawn_costs` says what each withdrawal took out,
fee included, for the deposit elsewhere that records the same transaction.
"""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional

from backend.database import SQLiteRepository
from backend.history.balances import Entry, check_balances

SOURCE = "crypto-com"
DATASET = "app_export"
ACCOUNT = "Crypto Wallet"
TIME, COIN, AMOUNT = "Timestamp (UTC)", "Currency", "Amount"
PAID_IN, PAID, KIND, TRANSACTION = "Native Currency", "Native Amount", "Transaction Kind", "Transaction Hash"
COLUMNS = (TIME, COIN, AMOUNT, PAID_IN, PAID, KIND, TRANSACTION)
PURCHASE, WITHDRAWAL = "crypto_purchase", "crypto_withdrawal"


@dataclass(frozen=True)
class Movement(Entry):
    """A purchase or a withdrawal: a change to a coin's balance, with the francs paid or the chain transaction."""

    paid_chf: Optional[Decimal] = None
    transaction: Optional[str] = None


def _number(row: dict, column: str, number: int) -> Decimal:
    text = (row[column] or "").strip()
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"row {number}: {column} {text!r} is not a number") from None
    if not value.is_finite():
        raise ValueError(f"row {number}: {column} {text!r} is not a number")
    return value


def _movement(row: dict, number: int, balances: dict[str, Decimal]) -> Movement:
    kind, coin, at = ((row[column] or "").strip() for column in (KIND, COIN, TIME))
    try:
        datetime.strptime(at, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        raise ValueError(f"row {number}: {at!r} is not a time (YYYY-MM-DD HH:MM:SS)") from None
    if not coin:
        raise ValueError(f"row {number}: the coin is required")
    change = _number(row, AMOUNT, number)
    paid = None
    if kind == PURCHASE and change > 0:
        if row[PAID_IN] != "CHF":
            raise ValueError(f"row {number}: a purchase paid in {row[PAID_IN]!r}, not CHF, cannot be read")
        paid = _number(row, PAID, number)
    elif not (kind == WITHDRAWAL and change < 0):
        raise ValueError(f"row {number}: a {kind!r} row of {change:+f} {coin} is not one this reader knows")
    balances[coin.upper()] += change
    return Movement(at, ACCOUNT, kind, coin.upper(), change, balances[coin.upper()], paid,
                    (row[TRANSACTION] or "").strip() or None)


def read_export(path: Path) -> list[Movement]:
    """The export's rows, oldest first; ValueError when the file is not a Crypto.com export or is incomplete."""
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        rows = list(enumerate(reader, start=2))
    if not set(COLUMNS) <= set(reader.fieldnames or ()):
        raise ValueError(f"{path.name} is not a Crypto.com app export: its columns should include {', '.join(COLUMNS)}")
    if rows and rows[0][1][TIME] >= rows[-1][1][TIME]:
        rows.reverse()  # the app lists the newest first, and rows of the same second newest first too
    balances: dict[str, Decimal] = defaultdict(Decimal)
    movements = [_movement(row, number, balances) for number, row in rows]
    try:
        check_balances(movements)
    except ValueError as exc:
        raise ValueError(f"{exc}; export again from the account's first day") from None
    return movements


def store(repo: SQLiteRepository, movements: list[Movement]) -> None:
    """Make `movements` the whole stored export, dropping the one stored before."""
    records = [{"record_id": f"export:{index:06d}", "occurred_at": movement.at,
                "payload": json.dumps({key: str(value) if isinstance(value, Decimal) else value
                                       for key, value in asdict(movement).items()})}
               for index, movement in enumerate(movements)]
    repo.replace_history_groups(SOURCE, DATASET, {"export": records})


def stored_movements(repo: SQLiteRepository) -> list[Movement]:
    """The stored export, oldest first."""
    movements = []
    for record in repo.list_history_records(SOURCE, DATASET):
        row = json.loads(record["payload"])
        row |= {"change": Decimal(row["change"]), "balance": Decimal(row["balance"]),
                "paid_chf": None if row["paid_chf"] is None else Decimal(row["paid_chf"])}
        movements.append(Movement(**row))
    return movements


def withdrawn_costs(movements: list[Movement]) -> dict[tuple[str, str], float]:
    """What each withdrawal took out of its coin's average cost, in CHF, by its transaction and coin."""
    held: dict[str, Decimal] = defaultdict(Decimal)
    cost: dict[str, Decimal] = defaultdict(Decimal)
    taken: dict[tuple[str, str], float] = {}
    for move in movements:
        if move.paid_chf is not None:
            cost[move.coin] += move.paid_chf
        else:
            share = cost[move.coin] * -move.change / held[move.coin]
            cost[move.coin] -= share
            if move.transaction:
                key = (move.transaction, move.coin)
                taken[key] = taken.get(key, 0.0) + float(share)
        held[move.coin] += move.change
    return taken
