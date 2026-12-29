"""SwissBorg's account statement: every movement of each coin, as the app exports it in its Excel format.

SwissBorg has no API, so its account is read from the statement its mobile app exports (Profile › Account Statement,
format "Excel File"). The sheet starts with a few lines about the account, then a header row whose columns are
`COLUMNS`, then one row per movement, oldest first. No row gives a balance: a coin's balance is the sum of its rows from
the account's first day, so a statement has to start there to be read.

How each type of row moves its coin's balance:

- Buy, Payouts and Deposit add the net amount, Sell, Subscription and Withdrawal take the gross amount. A fee charged
  on its own ("Periodic fee", "Alpha entry fee") is a Withdrawal with no gross amount and a negative net: it takes
  that net. Every fee of a withdrawal is stored as a `FEE` row of its own, so a stored Withdrawal is what was sent.
- Alpha deals are written twice, so one of the two is left out:
  - A coin bought in an Alpha deal arrives locked with its Buy. Its Redemptions only release it: they add nothing, up
    to what was bought.
  - A coin put in deals with a Subscription (USDC) leaves with it. The deals' own trades of that coin then appear as
    ordinary rows: a Sell of it within what is still unspent, its "Alpha entry fee", and a Buy of it from a coin those
    trades bought. Those rows move nothing. A Redemption brings the coin back with its net, and its gross must match
    what the deals left unspent, what they earned, or both.
- A Buy noted "Investment into N Shares" is a share purchase that an earlier "Withdrawal for investment" of the same
  amount already paid: the cash does not come back. The shares are held under `SHARES`, a name no market prices.

A row whose type or signs do not fit these rules, a redemption these rules cannot match, or a coin whose balance
falls below zero (the statement starts after it was already held) refuses the whole statement. A coin SwissBorg names
differently from Binance (`NAMES`) is read under Binance's ticker. The movements are kept in `history_records` (source
`swissborg`, dataset `account_statement`), a later statement replacing the earlier one whole.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from itertools import groupby
from pathlib import Path
from typing import NamedTuple, Optional

from openpyxl import load_workbook

from backend.database import SQLiteRepository
from backend.history.balances import ROUNDING, Entry, in_words, store_ledger, stored_ledger

SOURCE = "swissborg"
DATASET = "account_statement"
ACCOUNT = "Wallet"
COLUMNS = ("Local time", "Time in UTC", "Type", "Currency", "Gross amount", "Gross amount (CHF)", "Fee", "Fee (CHF)",
           "Net amount", "Net amount (CHF)", "Note")
ADDS_NET = frozenset({"Buy", "Payouts", "Deposit"})
TAKES_GROSS = frozenset({"Sell", "Subscription", "Withdrawal"})
REDEMPTION = "Redemption"
WITHDRAWAL = "Withdrawal"
FEE = "Fee"  # not a type of the statement: what a stored row of a fee is called
ENTRY_FEE = "Alpha entry fee"
INVESTMENT = "Withdrawal for investment"
INVESTED = re.compile(r"^Investment into ([0-9]+) Shares\b")
EXCHANGED = re.compile(r"^Exchanged (?:to|from) ([0-9.]+) ([A-Za-z0-9]+)\b")
# Shares bought through SwissBorg: held, with no market price.
SHARES = "SHARES"
# SwissBorg's name for a coin -> Binance's ticker, each checked by comparing SwissBorg's own fiat value of a trade with
# Binance's price at that hour. A name not proven that way keeps SwissBorg's name, and no price.
NAMES = {"BITTENSOR": "TAO", "ETHENA": "ENA", "HYPERLIQUID": "HYPE"}


def ticker(name: str) -> str:
    """The coin SwissBorg calls `name`, under Binance's ticker when SwissBorg names it differently."""
    coin = name.strip().upper()
    return NAMES.get(coin, coin)


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _time(value: object, row: int) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    try:
        return datetime.strptime(_text(value), "%Y-%m-%d %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        raise ValueError(f"row {row}: {_text(value)!r} is not a time in UTC (YYYY-MM-DD HH:MM:SS)") from None


def _number(value: object, row: int, column: str) -> Decimal:
    try:
        number = Decimal(_text(value))
    except InvalidOperation:
        raise ValueError(f"row {row}: {column} {_text(value)!r} is not a number") from None
    if not number.is_finite():
        raise ValueError(f"row {row}: {column} {_text(value)!r} is not a number")
    return number


class _Exchanged(NamedTuple):
    amount: Decimal
    coin: str


@dataclass(frozen=True)
class _Row:
    number: int
    kind: str
    coin: str
    gross: Decimal
    fee: Decimal
    net: Decimal
    note: str

    @property
    def is_fee(self) -> bool:
        """True for a fee charged on its own, which the statement writes as a Withdrawal."""
        return self.kind == WITHDRAWAL and self.gross == 0 and self.net < 0

    def exchanged(self) -> Optional[_Exchanged]:
        """What a Buy came from or a Sell went to, as its note gives it."""
        found = EXCHANGED.match(self.note)
        return _Exchanged(Decimal(found[1]), ticker(found[2])) if found else None

    def refused(self, why: str) -> ValueError:
        return ValueError(f"row {self.number}: {why}")


class _Deals:
    """A coin put in Alpha deals with Subscriptions, and what the deals did with it until its Redemptions."""

    def __init__(self) -> None:
        self.unspent = Decimal(0)  # subscribed, not yet traded nor returned
        self.proceeds = Decimal(0)  # traded back into the coin, not yet returned
        self.bought: dict[str, Decimal] = defaultdict(Decimal)  # what the deals hold of each other coin

    def spends(self, row: _Row) -> bool:
        """True for the deal's own trade out of the coin, or its entry fee: the Subscription already took it."""
        entry_fee = row.kind == "Withdrawal" and row.note == ENTRY_FEE
        into = row.exchanged() if row.kind == "Sell" else None
        spent = row.fee if entry_fee else row.gross
        if not (entry_fee or into) or spent > self.unspent + ROUNDING:
            return False
        if into:
            self.bought[into.coin] += into.amount
        self.unspent -= spent
        return True

    def earns(self, row: _Row) -> bool:
        """True for the deal's own trade back into the coin: its Redemption brings it."""
        source = row.exchanged() if row.kind == "Buy" else None
        if source is None or source.amount > self.bought[source.coin] + ROUNDING:
            return False
        self.bought[source.coin] -= source.amount
        self.proceeds += row.net
        return True

    def returns(self, row: _Row) -> None:
        """Account for a Redemption: it gives back what was left unspent, what the deals earned, or both."""
        for unspent, proceeds in ((self.unspent, Decimal(0)), (Decimal(0), self.proceeds), (self.unspent, self.proceeds)):
            if (unspent or proceeds) and abs(row.gross - unspent - proceeds) <= ROUNDING:
                self.unspent -= unspent
                self.proceeds -= proceeds
                return
        raise row.refused(f"a redemption of {row.gross} {row.coin} matches neither the {self.unspent} left unspent in "
                          f"its Alpha deals nor the {self.proceeds} they earned")


class _Ledger:
    """The statement's rows turned into balance changes, one row after the other."""

    def __init__(self) -> None:
        self.bought: dict[str, Decimal] = defaultdict(Decimal)
        self.released: dict[str, Decimal] = defaultdict(Decimal)
        self.deals: dict[str, _Deals] = {}
        self.invested: dict[str, list[Decimal]] = defaultdict(list)

    def changes(self, row: _Row) -> list[tuple[str, Decimal]]:
        """What the row moves, and by how much: its own coin, or the shares it bought."""
        own_fee = row.is_fee
        if row.kind not in ADDS_NET | TAKES_GROSS | {REDEMPTION}:
            raise row.refused(f"type {row.kind!r} is not one SwissBorg's statement is known to use")
        if row.fee < 0 or not (own_fee or (row.gross > 0 and row.net >= 0)):
            raise row.refused(f"a {row.kind} of {row.coin} with a gross amount of {row.gross}, a fee of {row.fee} and "
                              f"a net amount of {row.net} cannot be explained")
        deals = self.deals.get(row.coin)
        if deals and (deals.spends(row) or deals.earns(row)):
            return [(row.coin, Decimal(0))]
        if row.kind == "Subscription":
            self.deals.setdefault(row.coin, _Deals()).unspent += row.gross
            return [(row.coin, -row.gross)]
        if row.kind == REDEMPTION:
            return [(row.coin, self._redeemed(row))]
        if row.kind == "Buy" and INVESTED.match(row.note):
            return self._shares(row)
        if row.kind == "Withdrawal" and row.note == INVESTMENT:
            self.invested[row.coin].append(row.gross)
        if own_fee:
            return [(row.coin, row.net)]
        if row.kind == "Buy":
            self.bought[row.coin] += row.net
        return [(row.coin, row.net if row.kind in ADDS_NET else -row.gross)]

    def _redeemed(self, row: _Row) -> Decimal:
        if row.coin in self.deals:
            self.deals[row.coin].returns(row)
            return row.net
        locked = self.bought[row.coin] - self.released[row.coin]
        if row.net > locked + ROUNDING:
            raise row.refused(f"a redemption of {row.net} {row.coin} releases more than the {locked} {row.coin} "
                              "bought and still locked")
        self.released[row.coin] += row.net
        return Decimal(0)

    def _shares(self, row: _Row) -> list[tuple[str, Decimal]]:
        """A share purchase paid by an earlier "Withdrawal for investment" of the same amount: only the shares move."""
        paid = next((amount for amount in self.invested[row.coin] if abs(amount - row.net) <= ROUNDING), None)
        if paid is None:
            raise row.refused(f"an investment of {row.net} {row.coin} that no withdrawal for investment paid")
        self.invested[row.coin].remove(paid)
        return [(SHARES, Decimal(INVESTED.match(row.note)[1]))]


def _rows(path: Path) -> list[tuple]:
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:
        raise ValueError(f"{path.name} cannot be read as a spreadsheet ({exc})") from None
    try:
        return [tuple(cells) for cells in workbook.worksheets[0].iter_rows(values_only=True)]
    finally:
        workbook.close()


def _parts(row: _Row, change: Decimal) -> list[tuple[str, Decimal]]:
    """The row's change under its type; a withdrawal's as what was sent and the fee it paid, a fee's as a fee."""
    if row.is_fee:
        return [(FEE, change)]
    if row.kind == WITHDRAWAL and row.fee and abs(row.gross - row.fee - row.net) <= ROUNDING:
        return [(WITHDRAWAL, change + row.fee), (FEE, -row.fee)]
    return [(row.kind, change)]


def _entries(rows: list[tuple], header: int) -> list[Entry]:
    ledger, entries = _Ledger(), []
    balances: dict[str, Decimal] = defaultdict(Decimal)
    for number, cells in enumerate(rows[header + 1:], start=header + 2):
        if not any(_text(cell) for cell in cells):
            continue
        _, at, kind, name, gross, _, fee, _, net, _, note = (*cells, *[None] * len(COLUMNS))[:len(COLUMNS)]
        if not _text(name):
            raise ValueError(f"row {number}: the currency is required")
        at = _time(at, number)
        if entries and at < entries[-1].at:
            raise ValueError(f"row {number}: {at} comes before the row above it; the statement lists its rows oldest "
                             "first")
        row = _Row(number, _text(kind), ticker(_text(name)), _number(gross, number, "Gross amount"),
                   _number(fee, number, "Fee"), _number(net, number, "Net amount"), _text(note))
        for coin, change in ledger.changes(row):
            for operation, part in _parts(row, change):
                balances[coin] += part
                entries.append(Entry(at, ACCOUNT, operation, coin, part, balances[coin]))
    return entries


def _refuse_a_late_start(entries: list[Entry]) -> None:
    """Refuse a statement whose rows take a coin below zero by the end of a second: it was held before them."""
    short: set[str] = set()
    for _, moment in groupby(entries, key=lambda entry: entry.at):
        ends_with = {entry.coin: entry.balance for entry in moment}
        short.update(coin for coin, balance in ends_with.items() if balance < -ROUNDING)
    if short:
        raise ValueError(f"the statement must start earlier: it starts on {entries[0].day}, when the account already "
                         f"held {in_words(sorted(short))}, whose rows here take them below zero. Export the account statement again "
                         "from the account's first day and import that file.")


def read_export(path: Path) -> list[Entry]:
    """The statement's movements, oldest first; ValueError when the file is not a SwissBorg account statement, a row
    cannot be explained or the statement does not start from the account's first day."""
    rows = _rows(path)
    header = next((index for index, cells in enumerate(rows)
                   if tuple(_text(cell) for cell in cells[:len(COLUMNS)]) == COLUMNS), None)
    if header is None:
        raise ValueError(f"{path.name} is not a SwissBorg account statement: no row has its columns "
                         f"{', '.join(COLUMNS)}")
    entries = _entries(rows, header)
    _refuse_a_late_start(entries)
    return entries


def store(repo: SQLiteRepository, entries: list[Entry]) -> None:
    """Make `entries` the whole stored statement, dropping the one stored before."""
    store_ledger(repo, SOURCE, DATASET, entries)


def stored_entries(repo: SQLiteRepository) -> list[Entry]:
    """The stored statement, oldest first."""
    return stored_ledger(repo, SOURCE, DATASET)
