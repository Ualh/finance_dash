"""Import a CoinEx balance history export: python -m backend.coinex <file.xlsx>.

Uses the same database (FINANCE_DASH_DB_FILE) as the app. Prints what was counted, the coins no price reaches and
how the past was rebuilt; exits 1 when nothing was stored or the past could not be rebuilt.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import requests

from backend.coinex import import_export
from backend.config import load_config
from backend.database import SQLiteRepository


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.coinex", description=__doc__.splitlines()[0])
    parser.add_argument("file", type=Path, help="the balance history spreadsheet CoinEx exported (.xlsx)")
    args = parser.parse_args(argv)
    repo = SQLiteRepository(load_config().database_file)
    repo.initialise_schema()
    try:
        imported = import_export(repo, args.file)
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
