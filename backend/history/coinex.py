"""CoinEx's balance history export: every change to each coin's balance, with the balance after it.

CoinEx turns this machine's API calls away, so its account is read from the balance history spreadsheet CoinEx
exports: one sheet whose columns are `Time`, `Account`, `Operation`, `Coin`, `Asset change`
and `Balance`, newest first. `read_export` checks that each balance follows from the one before it, so an export
with rows missing is refused rather than stored. The rows are kept in `history_records` (source `coinex`,
dataset `balance_history`), a later export replacing the earlier one whole.

A coin's balance on a day is the `Balance` of its last row by then. Before its first row it is what that row
started from: zero when the export reaches back to the coin's first deposit or trade.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional

from openpyxl import load_workbook

from backend.database import SQLiteRepository

SOURCE = "coinex"
DATASET = "balance_history"
COLUMNS = ("Time", "Account", "Operation", "Coin", "Asset change", "Balance")
# CoinEx rounds each balance to 8 decimals on its own, so one row can differ from the last by a unit there,
# and a balance of one such unit is that rounding left behind, not something held.
ROUNDING = Decimal("0.00000001")


@dataclass(frozen=True)
class Entry:
    """One row of the export: when, in which account, what happened to which coin, and its balance after."""

    at: str  # "YYYY-MM-DD HH:MM:SS", as CoinEx wrote it
    account: str
    operation: str
    coin: str
    change: Decimal
    balance: Decimal

    @property
    def day(self) -> str:
        return self.at[:10]

    @property
    def opening(self) -> Decimal:
        """The coin's balance in this account just before this row."""
        return self.balance - self.change


Held = dict[tuple[str, str], Decimal]  # (account, coin) -> quantity


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _time(value: object, row: int) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    try:
        return datetime.strptime(_text(value), "%Y-%m-%d %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        raise ValueError(f"row {row}: {_text(value)!r} is not a time (YYYY-MM-DD HH:MM:SS)") from None


def _number(value: object, row: int, column: str) -> Decimal:
    try:
        number = Decimal(_text(value).replace(",", ""))
    except InvalidOperation:
        raise ValueError(f"row {row}: {column} {_text(value)!r} is not a number") from None
    if not number.is_finite():
        raise ValueError(f"row {row}: {column} {_text(value)!r} is not a number")
    return number


def _entry(cells: tuple, row: int) -> Entry:
    at, account, operation, coin, change, balance = (*cells, *[None] * len(COLUMNS))[:len(COLUMNS)]
    if not _text(account) or not _text(coin):
        raise ValueError(f"row {row}: the account and the coin are required")
    return Entry(_time(at, row), _text(account), _text(operation), _text(coin).upper(),
                 _number(change, row, "Asset change"), _number(balance, row, "Balance"))


def check_balances(entries: list[Entry]) -> None:
    """Refuse entries (oldest first) whose balances do not follow one from the other: rows are missing."""
    last: dict[tuple[str, str], Entry] = {}
    for entry in entries:
        key = (entry.account, entry.coin)
        if entry.balance < -ROUNDING:
            raise ValueError(f"{entry.at}: {entry.coin} balance {entry.balance} is below zero")
        before = last.get(key)
        if before is not None and abs(before.balance + entry.change - entry.balance) > ROUNDING:
            raise ValueError(f"{entry.at}: {entry.coin} balance {entry.balance} does not follow from "
                             f"{before.balance} {entry.change:+}; the export is missing rows")
        last[key] = entry


def read_export(path: Path) -> list[Entry]:
    """The export's rows, oldest first; ValueError when the file is not a CoinEx balance history or is incomplete."""
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:
        raise ValueError(f"{path.name} cannot be read as a spreadsheet ({exc})") from None
    try:
        rows = list(workbook.worksheets[0].iter_rows(values_only=True))
    finally:
        workbook.close()
    header = tuple(_text(cell) for cell in rows[0][:len(COLUMNS)]) if rows else ()
    if header != COLUMNS:
        raise ValueError(f"{path.name} is not a CoinEx balance history export: its columns should be "
                         f"{', '.join(COLUMNS)}")
    entries = [_entry(tuple(cells), number)
               for number, cells in enumerate(rows[1:], start=2) if any(_text(c) for c in cells)]
    # CoinEx lists the newest first, and rows of the same second newest first too.
    oldest_first = list(reversed(entries)) if entries and entries[0].at >= entries[-1].at else entries
    check_balances(oldest_first)
    return oldest_first


def records(entries: list[Entry]) -> list[dict]:
    """The entries as history records, numbered in order: the export gives them no id of their own."""
    return [{"record_id": f"export:{index:06d}", "occurred_at": entry.at,
             "payload": json.dumps({**asdict(entry), "change": str(entry.change), "balance": str(entry.balance)})}
            for index, entry in enumerate(entries)]


def store(repo: SQLiteRepository, entries: list[Entry]) -> None:
    """Make `entries` the whole stored export, dropping the one stored before."""
    repo.replace_history_groups(SOURCE, DATASET, {"export": records(entries)})


def stored_entries(repo: SQLiteRepository) -> list[Entry]:
    """The stored export, oldest first."""
    entries = []
    for record in repo.list_history_records(SOURCE, DATASET):
        row = json.loads(record["payload"])
        entries.append(Entry(row["at"], row["account"], row["operation"], row["coin"],
                             Decimal(row["change"]), Decimal(row["balance"])))
    return entries


def held_on(entries: list[Entry], day: Optional[str] = None) -> Held:
    """What each account held of each coin at the end of `day` (default: after the last row)."""
    held: Held = {}
    for entry in entries:
        key = (entry.account, entry.coin)
        if day is None or entry.day <= day:
            held[key] = entry.balance
        elif key not in held:
            held[key] = entry.opening
    return held


def held_before_export(entries: list[Entry]) -> bool:
    """True when a coin's first row starts from a balance: the export does not reach back to the account's start."""
    first: Held = {}
    for entry in entries:
        first.setdefault((entry.account, entry.coin), entry.opening)
    return any(quantity > ROUNDING for quantity in first.values())
