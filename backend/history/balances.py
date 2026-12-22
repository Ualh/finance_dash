"""A ledger whose every row gives the balance after it: CoinEx's export, OKX's bills.

`check_balances` checks that each balance follows from the one before it, so a ledger with rows missing is refused
rather than stored. A coin's balance on a day is the balance of its last row by then; before its first row it is what
that row started from: zero when the ledger reaches back to the coin's first deposit or trade.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Optional

from backend.database import SQLiteRepository

# Exchanges round each balance to 8 decimals on their own (CoinEx does), so one row can differ from the last by a
# unit there, and a balance of one such unit is that rounding left behind, not something held.
ROUNDING = Decimal("0.00000001")


@dataclass(frozen=True)
class Entry:
    """One change to a coin's balance: when, in which account, what happened, and the balance after it."""

    at: str  # a time whose first ten characters are its day, "YYYY-MM-DD"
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


def _records(entries: list[Entry]) -> list[dict]:
    """The entries as history records, numbered in order: an exported ledger gives them no id of their own."""
    return [{"record_id": f"export:{index:06d}", "occurred_at": entry.at,
             "payload": json.dumps({**asdict(entry), "change": str(entry.change), "balance": str(entry.balance)})}
            for index, entry in enumerate(entries)]


def store_ledger(repo: SQLiteRepository, source: str, dataset: str, entries: list[Entry]) -> None:
    """Make `entries` the whole ledger stored for `source`, dropping the one stored before."""
    repo.replace_history_groups(source, dataset, {"export": _records(entries)})


def stored_ledger(repo: SQLiteRepository, source: str, dataset: str) -> list[Entry]:
    """The ledger stored for `source`, in the order it was stored."""
    entries = []
    for record in repo.list_history_records(source, dataset):
        row = json.loads(record["payload"])
        entries.append(Entry(row["at"], row["account"], row["operation"], row["coin"],
                             Decimal(row["change"]), Decimal(row["balance"])))
    return entries


def in_words(names: list[str]) -> str:
    """Names as a sentence lists them: "A", "A and B", "A, B and C"."""
    return ", ".join(names[:-1]) + f" and {names[-1]}" if len(names) > 1 else names[0]


def check_balances(entries: list[Entry], ledger: str = "the export") -> None:
    """Refuse entries (oldest first) whose balances do not follow one from the other: `ledger` is missing rows."""
    last: dict[tuple[str, str], Entry] = {}
    for entry in entries:
        key = (entry.account, entry.coin)
        if entry.balance < -ROUNDING:
            raise ValueError(f"{entry.at}: {entry.coin} balance {entry.balance} is below zero")
        before = last.get(key)
        if before is not None and abs(before.balance + entry.change - entry.balance) > ROUNDING:
            raise ValueError(f"{entry.at}: {entry.coin} balance {entry.balance} does not follow from "
                             f"{before.balance} {entry.change:+}; {ledger} is missing rows")
        last[key] = entry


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
    """True when a coin's first row starts from a balance: the rows do not reach back to the account's start."""
    first: Held = {}
    for entry in entries:
        first.setdefault((entry.account, entry.coin), entry.opening)
    return any(quantity > ROUNDING for quantity in first.values())
