"""Import a SwissBorg account statement: python -m backend.swissborg <file.xlsx> [--check <end_balances.json>].

With --stored it values the statement already stored again at today's prices instead of reading a file.

Uses the same database (FINANCE_DASH_DB_FILE) as the app. Prints what was counted, the coins no price reaches and
how the past was rebuilt; exits 1 when nothing was stored or the past could not be rebuilt. With --check it stores
nothing: it prints each coin whose end balance differs from the statement's rows and exits 1 when any does.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import requests

from backend.config import load_config
from backend.database import SQLiteRepository
from backend.swissborg import differences, import_export, revalue


def _check(statement: Path, end_balances: Path) -> int:
    try:
        differing = differences(statement, end_balances)
    except (OSError, ValueError) as exc:
        print(f"not checked: {exc}", file=sys.stderr)
        return 1
    for line in differing:
        print(line)
    if not differing:
        print("every coin agrees with the end balances")
    return 1 if differing else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.swissborg", description=__doc__.splitlines()[0])
    parser.add_argument("file", type=Path, nargs="?", help="the account statement SwissBorg's app exported (.xlsx)")
    parser.add_argument("--stored", action="store_true",
                        help="value the stored statement again at today's prices, reading no file")
    parser.add_argument("--check", type=Path, metavar="END_BALANCES",
                        help="a JSON file of each coin's end balance from the PDF Summary; compare, store nothing")
    args = parser.parse_args(argv)
    if bool(args.file) == args.stored or (args.stored and args.check):
        parser.error("give a statement file, or --stored alone")
    if args.check:
        return _check(args.file, args.check)
    repo = SQLiteRepository(load_config().database_file)
    repo.initialise_schema()
    try:
        imported = revalue(repo) if args.stored else import_export(repo, args.file)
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
