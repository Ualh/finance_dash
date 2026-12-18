"""Load a Capital.com statement: its deposits, withdrawals and what the trading made, its worth and its past.

Capital.com has no read-only API key, so its history comes from the statement files the owner downloads
(`backend.history.capital_com`). On the machine that holds the database:

    python -m backend.capital_com funds_history.csv leveraged_trades_history.csv leveraged_orders_history.csv

Every row is stored under Capital.com's own id and flagged as trading, so loading a file again or a later statement
that overlaps never counts a row twice. Nothing is stored when a file is not a Capital.com statement or the ledger
does not hold together. Then Capital.com's worth is the ledger's last balance, at today's rate, its past is rebuilt
from the ledger, and the summary says what was put in, what was taken out, what the trading made, and what was not
counted.
"""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

from backend.config import load_config
from backend.database import SOURCE_CLASS, SQLiteRepository
from backend.freshness import LABELS
from backend.history import capital_com as history
from backend.history.reconstruct import MarketPrices, PriceBook, PriceUnavailable, rebuild_capital_com
from backend.snapshots import record_snapshot

DATASET_NAMES = {history.FUNDS: "funds history", history.TRADES: "trades history", history.ORDERS: "orders history"}


def _merged_ledger(repo: SQLiteRepository, statements: list[history.Statement]) -> list[history.Movement]:
    """The ledger as it will be once the statements are stored: the stored movements and the new ones, by id."""
    rows = {row["Id"]: row for row in history.stored_rows(repo, history.FUNDS)}
    for statement in statements:
        if statement.dataset == history.FUNDS:
            rows.update({row["Id"]: row for row in statement.rows})
    ledger = history.movements(rows.values())
    if not ledger:
        raise history.StatementError("no processed movement in a funds history: Capital.com's worth would be unknown")
    history.check(ledger)
    return ledger


def _money(amount: float, currency: str) -> str:
    return f"{amount:,.2f} {currency}"


def _summary(ledger: list[history.Movement], not_processed: list[dict]) -> list[str]:
    currency = ledger[-1].currency
    by_type: dict[str, float] = defaultdict(float)
    for movement in ledger:
        by_type[movement.type] += movement.amount
    made = sum(amount for kind, amount in by_type.items() if kind not in (history.DEPOSIT, history.WITHDRAWAL))
    parts = ", ".join(f"{kind} {amount:+,.2f}" for kind, amount in sorted(by_type.items())
                      if kind not in (history.DEPOSIT, history.WITHDRAWAL))
    lines = [
        f"Ledger: {len(ledger)} movements from an empty account to {_money(ledger[-1].balance, currency)}, "
        "each explaining its balance",
        f"Put in: {_money(by_type[history.DEPOSIT], currency)} deposited, "
        f"{_money(abs(by_type[history.WITHDRAWAL]), currency)} withdrawn",
        f"What the trading made: {made:+,.2f} {currency} ({parts})",
    ]
    for row in not_processed:
        lines.append(f"Not counted: {row['Type']} {row['Status']} {row['Amount']} {row['Currency']} "
                     f"on {row['Modified (UTC)'][:10]} (only a processed movement moved money)")
    return lines


def load(repo: SQLiteRepository, texts: list[str], prices: PriceBook, today: Optional[date] = None) -> list[str]:
    """Store the statement files' rows, Capital.com's worth and its past; one line each of what was done and found."""
    today = today or datetime.now(timezone.utc).date()
    statements = [history.read_statement(text) for text in texts]
    prepared = [(statement, history.records(statement)) for statement in statements]
    ledger = _merged_ledger(repo, statements)
    last = ledger[-1]
    rate = prices.chf_rate(last.currency, today)
    if rate is None:
        raise PriceUnavailable(f"no {last.currency}/CHF rate for {today}: Capital.com's worth would be unknown")

    lines = []
    for statement, records in prepared:
        new = repo.save_history_batch(history.SOURCE, statement.dataset, records, trading=True)
        read = "kept, not read" if statement.dataset == history.ORDERS else "stored"
        lines.append(f"{DATASET_NAMES[statement.dataset]}: {len(statement.rows)} rows {read}, {new} new")
    repo.upsert_holding(history.SOURCE, "statement", SOURCE_CLASS[history.SOURCE], round(last.balance * rate, 2),
                        label=LABELS[history.SOURCE], native_amount=last.balance, native_currency=last.currency)
    record_snapshot(repo)
    not_processed = [row for row in history.stored_rows(repo, history.FUNDS) if row["Status"] != history.PROCESSED]
    lines += _summary(ledger, not_processed)
    lines.append(f"Worth: {_money(last.balance, last.currency)} = {last.balance * rate:,.2f} CHF")
    lines.append(rebuild_capital_com(repo, prices, today))
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.capital_com", description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="+", type=Path, help="the statement's CSV files (funds, trades, orders history)")
    args = parser.parse_args(argv)
    repo = SQLiteRepository(load_config().database_file)
    repo.initialise_schema()
    try:
        lines = load(repo, [path.read_text(encoding="utf-8") for path in args.files], MarketPrices(repo))
    except (OSError, history.StatementError, PriceUnavailable) as exc:
        print(f"not loaded: {exc}", file=sys.stderr)
        return 1
    finally:
        repo.close()
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
