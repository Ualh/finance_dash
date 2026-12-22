"""MEXC's Spot Statement export, read for the one thing a statement with no movement proves: nothing changed.

MEXC's API serves 90 days of its history, so its past comes from the Spot Statement it exports (Wallets, Spot, Spot
Statement, Export). The spreadsheet has the headings `COLUMNS` and one row per movement, and its period is in its name
only: `Spot-Spot_Statement-<first day>-<last day>.xlsx`.

`read_statement` accepts a statement with no movement row. Then no coin entered or left the account over the period, so
the coins held when it was read were held, in the same quantities, from the period's first day to its last. A statement
with movement is refused: replaying its rows is not done. The coins are not in the file; the caller gives the ones the
app reads. The statement is kept in `history_records` (source `mexc`, dataset `statement`), a later one replacing it.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Optional

from openpyxl import load_workbook

from backend.database import SQLiteRepository

SOURCE = "mexc"
DATASET = "statement"
COLUMNS = ("UID", "Creation Time(UTC+01:00)", "Crypto", "Transaction Type", "Direction", "Quantity")
PERIOD_IN_NAME = re.compile(r"-(\d{4}-\d{2}-\d{2})-(\d{4}-\d{2}-\d{2})\.xlsx$")


@dataclass(frozen=True)
class Statement:
    """A period with no movement, and the coins held through all of it."""

    start: str  # "YYYY-MM-DD", the first day the statement covers
    end: str    # the last
    coins: dict[str, Decimal]


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _period(name: str) -> tuple[str, str]:
    unreadable = ValueError(f"{name}: the period cannot be read from the file's name, which should end with "
                            f"-<first day>-<last day>.xlsx, as MEXC names it (2024-10-01-2026-12-22.xlsx)")
    found = PERIOD_IN_NAME.search(name)
    if not found:
        raise unreadable
    try:
        start, end = (date.fromisoformat(day) for day in found.groups())
    except ValueError:
        raise unreadable from None
    if start > end:
        raise unreadable
    return start.isoformat(), end.isoformat()


def _movement_rows(path: Path) -> int:
    """How many rows the statement holds below its headings; ValueError when it is not a Spot Statement."""
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:
        raise ValueError(f"{path.name} cannot be read as a spreadsheet ({exc})") from None
    try:
        rows = workbook.worksheets[0].iter_rows(values_only=True)
        header = [_text(cell) for cell in next(rows, ())]
        while header and not header[-1]:
            header.pop()
        if tuple(header) != COLUMNS:
            raise ValueError(f"{path.name} is not a MEXC Spot Statement: its headings should be {', '.join(COLUMNS)}")
        return sum(1 for cells in rows if any(_text(cell) for cell in cells))
    finally:
        workbook.close()


def read_statement(path: Path, coins: dict[str, Decimal]) -> Statement:
    """The statement at `path` as a period with no movement, holding `coins` throughout.

    ValueError when its period cannot be read from its name, it has other headings, or it holds any movement.
    """
    start, end = _period(path.name)
    movements = _movement_rows(path)
    if movements:
        raise ValueError(f"{path.name} has {movements} row{'' if movements == 1 else 's'} of movement: replaying rows is "
                         f"not supported, only a statement with no movement can be imported")
    return Statement(start, end, coins)


def store(repo: SQLiteRepository, statement: Statement) -> None:
    """Make `statement` the one stored, dropping the one stored before."""
    record = {"record_id": "statement:0", "occurred_at": statement.start,
              "payload": json.dumps({"start": statement.start, "end": statement.end,
                                     "coins": {coin: str(quantity) for coin, quantity in statement.coins.items()}})}
    repo.replace_history_groups(SOURCE, DATASET, {"statement": [record]})


def stored_statement(repo: SQLiteRepository) -> Optional[Statement]:
    """The stored statement, or None when none is."""
    records = repo.list_history_records(SOURCE, DATASET)
    if not records:
        return None
    stored = json.loads(records[0]["payload"])
    return Statement(stored["start"], stored["end"], {coin: Decimal(text) for coin, text in stored["coins"].items()})
