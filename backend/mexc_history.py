"""Count MEXC's past from its Spot Statement: python -m backend.mexc_history <Spot-Spot_Statement-<from>-<to>.xlsx>

MEXC gives no balance history, but its Spot Statement export (Wallets, Spot, Spot Statement, Export) lists every
movement of the spot account over a period. A statement with no movement row proves nothing changed over that period,
so the coins the app reads now were held, in the same quantities, from its first day to its last. The period is in the
file's name only. The command refuses a statement with movement (replaying rows is not done), one with other headings,
and one whose period cannot be read.

The statement is stored with the coins of MEXC's spot account as the last sync read them (so sync MEXC first), and
MEXC's past is rebuilt from it (`history.reconstruct.mexc_reconstruction`): each month-end from the statement's first
day until the app first recorded MEXC counts those coins at MEXC's own month-end closes (`GET /api/v3/klines`, public).
A coin with no price in a month is named in the output and left out of that month. The time before the statement's
first day stays a gap, with its date. Every later sync rebuilds the past from the stored statement.

Uses the same database (FINANCE_DASH_DB_FILE) as the app and sends GET requests only, without the key. Exits 1 when
nothing was stored or the past could not be rebuilt.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Optional

import requests

from backend.config import load_config
from backend.database import SQLiteRepository
from backend.history import mexc as statement_history
from backend.history.reconstruct import PriceBook, PriceUnavailable, rebuild_mexc
from backend.sources import mexc

SPOT_LABEL = f"{mexc.LABEL} {mexc.SPOT_ACCOUNT}"


@dataclass(frozen=True)
class Imported:
    statement: statement_history.Statement
    past: str  # what the rebuild of the past says, or why it failed
    past_rebuilt: bool

    def lines(self) -> list[str]:
        coins = ", ".join(sorted(self.statement.coins))
        return [f"no movement from {self.statement.start} to {self.statement.end}; held throughout: {coins}",
                f"past: {self.past}"]


def spot_coins(repo: SQLiteRepository) -> dict[str, Decimal]:
    """Every coin of the spot account the last sync stored, with its quantity; ValueError when it stored none."""
    lines = [h for h in repo.list_holdings() if h["source"] == mexc.SOURCE and h["label"].startswith(SPOT_LABEL)]
    if not lines:
        raise ValueError("the app has not read MEXC's spot account yet: sync MEXC first, so there are coins to count")
    coins: dict[str, Decimal] = {}
    for line in lines:
        if line["native_amount"]:
            coin = line["native_currency"].upper()
            coins[coin] = coins.get(coin, Decimal(0)) + Decimal(repr(line["native_amount"]))
    if not coins:
        raise ValueError("MEXC's spot account holds nothing, so there are no coins to count")
    return coins


def import_statement(repo: SQLiteRepository, path: Path, prices: Optional[PriceBook] = None,
                     today: Optional[date] = None) -> Imported:
    """Store the statement at `path` as MEXC's spot account over its period and rebuild MEXC's past from it.

    Raises before storing anything when the file is refused or MEXC's spot account is unknown (ValueError, OSError).
    """
    statement = statement_history.read_statement(path, spot_coins(repo))
    statement_history.store(repo, statement)
    try:
        return Imported(statement, rebuild_mexc(repo, prices, today), past_rebuilt=True)
    except (PriceUnavailable, requests.RequestException) as exc:  # the statement is stored; only the past waits
        past = f"not rebuilt ({exc}); run python -m backend.history --reconstruct-only"
        return Imported(statement, past, past_rebuilt=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.mexc_history", description=__doc__.splitlines()[0])
    parser.add_argument("file", type=Path, help="the Spot Statement spreadsheet MEXC exported (.xlsx), with its name")
    args = parser.parse_args(argv)
    repo = SQLiteRepository(load_config().database_file)
    repo.initialise_schema()
    try:
        imported = import_statement(repo, args.file)
    except (OSError, ValueError, requests.RequestException) as exc:
        print(f"not stored: {exc}", file=sys.stderr)
        return 1
    finally:
        repo.close()
    for line in imported.lines():
        print(line)
    return 0 if imported.past_rebuilt else 1


if __name__ == "__main__":
    sys.exit(main())
