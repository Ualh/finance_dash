"""Capital.com's history, read from the statement files the owner downloads: any API key Capital.com makes can trade.

Capital.com's statement export is three CSV files, told apart by their columns:

| dataset | file                     | one row per                                             | keyed by  |
|---------|--------------------------|---------------------------------------------------------|-----------|
| funds   | funds history            | movement of the account's money, with the balance after | `Id`      |
| trades  | leveraged trades history | deal: opened, closed, swap, dividend, modified          | `Exec Id` |
| orders  | leveraged orders history | order event: created, modified, filled, cancelled       | `Exec Id` |

Every row is kept in `history_records` as the file gave it, under Capital.com's own id, so a file loaded twice or two
statements that overlap never store a row twice, and every one is flagged as trading.

The **funds** history is the account's ledger, in the account's currency: a movement's `Amount` (signed) is what it
did to `Balance`. Only a `PROCESSED` movement happened; a declined deposit moved nothing. A deposit or a withdrawal
is money put in or taken out (`backend.flows`); every other type is what the trading made: a closed deal's realised
profit or loss, a correction of one, a dividend adjustment, an overnight swap, a rebate. The ledger is complete only
when it starts from an empty account and each processed movement moves the balance by exactly its amount: `check`
says where it does not, and nothing is stored then. A movement of a type not listed here is refused, never guessed.
The trades and orders histories explain the deals; only the trades history is read (how many deals were closed and
how many of them Capital.com closed out).
"""
from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

from backend.database import SQLiteRepository

SOURCE = "capital_com"
FUNDS, TRADES, ORDERS = "funds", "trades", "orders"

DEPOSIT, WITHDRAWAL, TRADE = "DEPOSIT", "WITHDRAWAL", "TRADE"
# What each type of movement is, beside the money put in or taken out: a TRADE is one closed deal.
REALISED = frozenset({TRADE, "TRADE_CORRECTION", "CORPORATE_ACTION"})
FUNDING = frozenset({"SWAP"})
FEES = frozenset({"REBATE"})
FLOWS = frozenset({DEPOSIT, WITHDRAWAL})
MADE_BY_TRADING = REALISED | FUNDING | FEES
TYPES = FLOWS | MADE_BY_TRADING
PROCESSED = "PROCESSED"
# The trades history's states of a deal, and the source of a close Capital.com made itself (a margin close-out); a
# deal's overnight swap and dividend have rows of their own there too.
OPENED, CLOSED, CLOSE_OUT = "OPENED", "CLOSED", "CLOSE_OUT"
OVERNIGHT_SWAP, DIVIDEND = "SWAP", "DIVIDEND"
# A balance is given to the cent.
CENT = 0.005


@dataclass(frozen=True)
class Layout:
    """How one of the three files is recognised, and where its id and time are."""

    dataset: str
    columns: frozenset[str]
    record_id: str
    occurred_at: str


LAYOUTS = (
    Layout(FUNDS, frozenset({"Id", "Balance", "Amount", "Currency", "Type", "Status", "Modified (UTC)"}),
           "Id", "Modified (UTC)"),
    Layout(TRADES, frozenset({"Trade Id", "Exec Id", "Status", "Source", "Quantity", "rpl", "Rpl Converted",
                              "Timestamp (UTC)"}), "Exec Id", "Timestamp (UTC)"),
    Layout(ORDERS, frozenset({"Order Id", "Exec Id", "Status", "Order Price", "Timestamp (UTC)"}),
           "Exec Id", "Timestamp (UTC)"),
)


class StatementError(ValueError):
    """A file that is not a Capital.com statement, or a ledger that does not hold together: nothing is stored."""


@dataclass(frozen=True)
class Statement:
    dataset: str
    rows: list[dict]


@dataclass(frozen=True)
class Movement:
    """One processed movement of the account's money."""

    id: str
    at: str  # ISO time, UTC
    type: str
    amount: float
    balance: float
    currency: str

    @property
    def day(self) -> str:
        return self.at[:10]


def utc_time(value: str) -> str:
    """Capital.com's "2025-05-01 13:54:11.923347 +00:00" as an ISO time in UTC."""
    try:
        moment = datetime.fromisoformat(value.strip().replace(" +", "+").replace(" -", "-"))
    except ValueError as exc:
        raise StatementError(f"{value!r} is not a time") from exc
    if moment.tzinfo is None:
        raise StatementError(f"{value!r} has no time zone")
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


def read_statement(text: str) -> Statement:
    """One of the three files, recognised by its columns; every row needs its id and its time."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    columns = set(reader.fieldnames or ())
    layout = next((layout for layout in LAYOUTS if layout.columns <= columns), None)
    if layout is None:
        raise StatementError("not a Capital.com funds, trades or orders history: its columns are not known")
    rows = list(reader)
    for number, row in enumerate(rows, start=2):
        if not row[layout.record_id] or not row[layout.occurred_at]:
            raise StatementError(f"{layout.dataset} history, line {number}: no {layout.record_id} or time")
    return Statement(layout.dataset, rows)


def _layout(dataset: str) -> Layout:
    return next(layout for layout in LAYOUTS if layout.dataset == dataset)


def records(statement: Statement) -> list[dict]:
    """The rows as `history_records` keeps them."""
    layout = _layout(statement.dataset)
    return [{"record_id": row[layout.record_id], "occurred_at": utc_time(row[layout.occurred_at]),
             "payload": json.dumps(row, sort_keys=True)} for row in statement.rows]


def _number(row: dict, field: str) -> float:
    try:
        return float(row[field])
    except (TypeError, ValueError) as exc:
        raise StatementError(f"funds history, movement {row['Id']}: {field} {row[field]!r} is not a number") from exc


def movements(rows: Iterable[dict]) -> list[Movement]:
    """The processed movements of funds history rows, oldest first (Capital.com's ids rise with time)."""
    moved = []
    for row in rows:
        if row["Status"] != PROCESSED:
            continue
        if row["Type"] not in TYPES:
            raise StatementError(f"funds history, movement {row['Id']}: type {row['Type']} is not known, "
                                 "so what it did to the profit cannot be told")
        moved.append(Movement(row["Id"], utc_time(row["Modified (UTC)"]), row["Type"], _number(row, "Amount"),
                              _number(row, "Balance"), row["Currency"]))
    return sorted(moved, key=lambda m: (m.at, int(m.id) if m.id.isdigit() else 0, m.id))


def check(ledger: list[Movement]) -> None:
    """Refuse a ledger that does not start from an empty account or that a movement does not explain."""
    currencies = sorted({m.currency for m in ledger})
    if len(currencies) > 1:
        raise StatementError(f"the funds history mixes currencies ({', '.join(currencies)}): one account at a time")
    balance = 0.0
    for movement in ledger:
        if abs(balance + movement.amount - movement.balance) > CENT:
            before = "an empty account" if balance == 0 else f"a balance of {balance:.2f}"
            raise StatementError(
                f"funds history, movement {movement.id} on {movement.day}: {movement.amount:+.2f} from {before} "
                f"does not make its balance of {movement.balance:.2f}; a movement is missing, so nothing is stored")
        balance = movement.balance


def stored_ledger(repo: SQLiteRepository) -> list[Movement]:
    return movements(json.loads(r["payload"]) for r in repo.list_history_records(SOURCE, FUNDS))


def stored_rows(repo: SQLiteRepository, dataset: str) -> list[dict]:
    return [json.loads(r["payload"]) for r in repo.list_history_records(SOURCE, dataset)]


def balance_on(ledger: list[Movement], day: str) -> Movement:
    """The last movement on or before `day` (not before the first), which carries the balance at the end of it."""
    return [m for m in ledger if m.day <= day][-1]
