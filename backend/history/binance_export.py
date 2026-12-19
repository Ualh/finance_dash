"""Binance's Transaction History export: every movement of every wallet since the account opened.

The read-only API does not serve all of the account's past: no trades on pairs Binance has delisted, no rewards
before April 2023, no futures, P2P or Binance Pay. The Transaction History export Binance lets the owner download
(Orders, Transaction History, Export) lists them all: one CSV (or several parts of one) whose columns are
`User ID`, `Time`, `Account`, `Operation`, `Coin`, `Change` and `Remark`, oldest first, its times in the offset its
file name gives ("...(UTC+1)-part1-of1.csv").

Only the time, wallet, operation, coin and change of each row are stored, in `history_records` (source `binance`,
dataset `transaction_history`); an import replaces the export stored before, whole. The account id and the remarks
are not kept.

What a row means for what the account holds:

- A move between the account's own wallets (Spot, Funding, futures) changes where a coin is, not what is held:
  it is left out.
- Putting a coin into Simple Earn or staking, and taking it out, is such a move too. Binance credits some Earn
  rewards inside the position, with no row of their own, so a redemption can take out more than ever went in. That
  excess is real: it is counted from the redemption, the first moment a row shows it, and kept as an
  `UndatedReward`, since when it was earned is not known (stablecoins count as one, as Binance swapped them inside
  Earn without a row).
- Every other row (a deposit, a withdrawal, a trade, a Convert, a card buy, a reward, a fee, a futures result, a token
  swap) changes what is held by its `Change`.
"""
from __future__ import annotations

import csv
import io
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, Optional

from backend.assets import USD_STABLECOINS, binance_asset
from backend.database import SQLiteRepository

SOURCE = "binance"
DATASET = "transaction_history"
COLUMNS = ("User ID", "Time", "Account", "Operation", "Coin", "Change", "Remark")
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
# "Binance-Transaction-History-202612191226(UTC+1)-part1-of1.csv": the offset of the times inside.
OFFSET_IN_NAME = re.compile(r"\(UTC(?:([+-])(\d{1,2})(?::?(\d{2}))?)?\)")
WALLET_MOVES = frozenset({
    "Transfer Between Spot and Funding",
    "Transfer Between Spot and UM Futures",
    "Transfer Between Spot and CM Futures",
    "Consolidation to Spot Wallet",
})
EARN_MOVES = frozenset({
    "Simple Earn Flexible Subscription",
    "Simple Earn Flexible Redemption",
    "Simple Earn Locked Subscription",
    "Simple Earn Locked Redemption",
    "Staking Purchase",
    "Staking Redemption",
})
# Less than this left in, or taken out beyond, an Earn position is rounding.
DUST = Decimal("0.000000001")
STABLECOINS = "USD stablecoins"


class ExportError(ValueError):
    """The file is not a Binance Transaction History export, or not one this account's history can use."""


@dataclass(frozen=True)
class Row:
    """One movement: when (UTC, ISO), in which wallet, what kind, which coin and by how much."""

    at: str
    account: str
    operation: str
    coin: str
    change: Decimal

    @property
    def day(self) -> str:
        return self.at[:10]


@dataclass(frozen=True)
class UndatedReward:
    """Coins an Earn position paid out beyond what went in: earned at some point while it was open."""

    coin: str  # a coin, or STABLECOINS for the USD stablecoins together
    amount: float
    opened: str  # when the position last started from empty (UTC, ISO)
    redeemed: str  # the redemption that showed the excess (UTC, ISO)


@dataclass(frozen=True)
class Ledger:
    """What the export says the account's holdings did, oldest first."""

    changes: list[tuple[str, dict[str, float]]]  # (UTC ISO time, coin -> quantity change)
    undated: list[UndatedReward]

    @property
    def last_day(self) -> Optional[str]:
        return self.changes[-1][0][:10] if self.changes else None


def utc_offset(name: str) -> timedelta:
    """The offset of the times in an export, from its file name; ExportError when the name does not say."""
    match = OFFSET_IN_NAME.search(name)
    if match is None:
        raise ExportError(f"{name} does not say its time zone (Binance names the file '...(UTC+1)...'); "
                          "give it with --utc-offset")
    sign, hours, minutes = match.groups()
    if sign is None:
        return timedelta(0)
    offset = timedelta(hours=int(hours), minutes=int(minutes or 0))
    return offset if sign == "+" else -offset


def _utc(value: str, offset: timedelta, line: int) -> str:
    try:
        local = datetime.strptime(value.strip(), TIME_FORMAT)
    except ValueError:
        raise ExportError(f"line {line}: {value!r} is not a time (YYYY-MM-DD HH:MM:SS)") from None
    return (local - offset).replace(tzinfo=timezone.utc).isoformat()


def _change(value: str, line: int) -> Decimal:
    try:
        number = Decimal(value.strip())
    except InvalidOperation:
        raise ExportError(f"line {line}: Change {value!r} is not a number") from None
    if not number.is_finite():
        raise ExportError(f"line {line}: Change {value!r} is not a number")
    return number


def read_export(text: str, offset: timedelta) -> tuple[str, list[Row]]:
    """The account id and the rows of one export file, in the file's order; ExportError when it is not one."""
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")))
    header = tuple(cell.strip() for cell in next(reader, ()))
    if header[:len(COLUMNS)] != COLUMNS:
        raise ExportError(f"not a Binance Transaction History export: its columns should be {', '.join(COLUMNS)}")
    accounts: set[str] = set()
    rows = []
    for line, cells in enumerate(reader, start=2):
        if not any(cell.strip() for cell in cells):
            continue
        user, at, account, operation, coin, change = (cell.strip() for cell in (*cells, *[""] * 6)[:6])
        if not account or not operation or not coin:
            raise ExportError(f"line {line}: the account, the operation and the coin are required")
        accounts.add(user)
        rows.append(Row(_utc(at, offset, line), account, operation, coin.upper(), _change(change, line)))
    if not rows:
        raise ExportError("the export holds no movement")
    if len(accounts) > 1:
        raise ExportError("the export mixes several Binance accounts; export one account at a time")
    return accounts.pop(), rows


def read_exports(files: Iterable[tuple[str, str]], offset: Optional[timedelta] = None) -> list[Row]:
    """Every row of the parts of one export, oldest first: (file name, text) each, the offset from each name
    unless given."""
    accounts: set[str] = set()
    rows: list[Row] = []
    for name, text in files:
        account, part = read_export(text, offset if offset is not None else utc_offset(name))
        accounts.add(account)
        rows += part
    if len(accounts) > 1:
        raise ExportError("the files come from different Binance accounts")
    return sorted(rows, key=lambda row: row.at)


def check_reaches_start(rows: list[Row], first_recorded_day: Optional[str]) -> None:
    """Refuse an export that starts after the account's first stored movement: it would miss what came before."""
    if first_recorded_day is not None and first_recorded_day < rows[0].day:
        raise ExportError(f"the export starts on {rows[0].day}, but Binance's records start on {first_recorded_day}: "
                          "export from the day the account opened")


def records(rows: list[Row]) -> list[dict]:
    """The rows as history records, numbered in order: the export gives them no id of its own."""
    return [{"record_id": f"export:{index:06d}", "occurred_at": row.at,
             "payload": json.dumps({"account": row.account, "operation": row.operation, "coin": row.coin,
                                    "change": str(row.change)})}
            for index, row in enumerate(rows)]


def store(repo: SQLiteRepository, rows: list[Row]) -> None:
    """Make `rows` the whole stored export, dropping the one stored before."""
    repo.replace_history_groups(SOURCE, DATASET, {"export": records(rows)})


def stored_rows(repo: SQLiteRepository) -> list[Row]:
    """The stored export, oldest first."""
    rows = []
    for record in repo.list_history_records(SOURCE, DATASET):
        row = json.loads(record["payload"])
        rows.append(Row(record["occurred_at"], row["account"], row["operation"], row["coin"], Decimal(row["change"])))
    return rows


def _position_coin(coin: str) -> str:
    asset = binance_asset(coin)
    return STABLECOINS if asset in USD_STABLECOINS else asset


def ledger(rows: list[Row]) -> Ledger:
    """How the export's rows changed what the account holds, and the Earn rewards it shows but does not date."""
    changes: list[tuple[str, dict[str, float]]] = []
    undated: list[UndatedReward] = []
    in_earn: dict[str, Decimal] = defaultdict(Decimal)
    opened: dict[str, str] = {}
    for row in rows:
        if row.operation in WALLET_MOVES:
            continue
        if row.operation not in EARN_MOVES:
            changes.append((row.at, {row.coin: float(row.change)}))
            continue
        coin = _position_coin(row.coin)
        if in_earn[coin] <= DUST < in_earn[coin] - row.change:
            opened[coin] = row.at
        in_earn[coin] -= row.change
        if in_earn[coin] < -DUST:
            excess = -in_earn[coin]
            changes.append((row.at, {row.coin: float(excess)}))
            undated.append(UndatedReward(coin, float(excess), opened.get(coin, rows[0].at), row.at))
            in_earn[coin] = Decimal(0)
    return Ledger(changes, undated)
