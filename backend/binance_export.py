"""Import Binance's Transaction History export, so Binance's past is rebuilt from every movement.

    python -m backend.binance_export "Binance-Transaction-History-202612191226(UTC+1)-part1-of1.csv" [part2.csv ...]

Download it on binance.com (Orders, Transaction History, Export) for all accounts and types, from the day the account
opened; give every part of one export at once. The times inside are in the offset the file name gives ("(UTC+1)");
`--utc-offset +01:00` gives it for a renamed file. Uses the same database (FINANCE_DASH_DB_FILE) as the app.

Nothing is stored when a file is not such an export, mixes accounts, or starts after the first movement Binance's API
recorded. Otherwise the export replaces the one imported before, whole (`backend.history.binance_export`), and
Binance's past is rebuilt from it (`history.reconstruct.rebuild_binance`), which needs Binance's public prices and
Frankfurter. Exits 1 when nothing was stored or the past could not be rebuilt (then
`python -m backend.history --reconstruct-only` rebuilds it later).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional

import requests

from backend.config import load_config
from backend.database import SQLiteRepository
from backend.history import binance_export
from backend.history.reconstruct import (
    PriceBook,
    PriceUnavailable,
    binance_events,
    binance_history,
    rebuild_binance,
)


def import_export(repo: SQLiteRepository, files: list[tuple[str, str]], offset: Optional[str] = None,
                  prices: Optional[PriceBook] = None) -> tuple[list[str], bool]:
    """Store the export's parts, (file name, text) each, and rebuild Binance's past from them.

    Returns what was done, one line each, and whether the past was rebuilt. Raises ExportError before storing
    anything when the files are refused.
    """
    rows = binance_export.read_exports(files, binance_export.utc_offset(f"(UTC{offset})") if offset else None)
    recorded = binance_events(binance_history(repo))
    binance_export.check_reaches_start(rows, recorded[0][0] if recorded else None)
    binance_export.store(repo, rows)
    undated = binance_export.ledger(rows).undated
    lines = [f"{len(rows)} rows stored, {rows[0].day} to {rows[-1].day}"]
    if undated:
        coins = sorted({reward.coin for reward in undated})
        lines.append(f"Earn paid out more than went in, with no row saying when it was earned: {', '.join(coins)}")
    try:
        return [*lines, f"past: {rebuild_binance(repo, prices)}"], True
    except (PriceUnavailable, requests.RequestException) as exc:  # the export is stored; only the past waits
        return [*lines, f"past: not rebuilt ({exc}); run python -m backend.history --reconstruct-only"], False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.binance_export", description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="+", type=Path, help="every part of one Transaction History export (.csv)")
    parser.add_argument("--utc-offset", help="the offset of the times inside, such as +01:00, when the file name "
                                             "does not give it")
    args = parser.parse_args(argv)
    repo = SQLiteRepository(load_config().database_file)
    repo.initialise_schema()
    try:
        files = [(path.name, path.read_text(encoding="utf-8")) for path in args.files]
        lines, rebuilt = import_export(repo, files, args.utc_offset)
    except (OSError, binance_export.ExportError) as exc:
        print(f"not stored: {exc}", file=sys.stderr)
        return 1
    finally:
        repo.close()
    print("\n".join(lines))
    return 0 if rebuilt else 1


if __name__ == "__main__":
    sys.exit(main())
