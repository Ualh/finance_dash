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

from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from openpyxl import load_workbook

from backend.database import SQLiteRepository
from backend.history.balances import Entry, check_balances, entries_of, records_of

SOURCE = "coinex"
DATASET = "balance_history"
COLUMNS = ("Time", "Account", "Operation", "Coin", "Asset change", "Balance")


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


def store(repo: SQLiteRepository, entries: list[Entry]) -> None:
    """Make `entries` the whole stored export, dropping the one stored before."""
    repo.replace_history_groups(SOURCE, DATASET, {"export": records_of(entries)})


def stored_entries(repo: SQLiteRepository) -> list[Entry]:
    """The stored export, oldest first."""
    return entries_of(repo.list_history_records(SOURCE, DATASET))
