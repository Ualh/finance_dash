"""Wallets and exchange accounts the owner confirmed as theirs, kept apart from the Binance coins.

A **place** is a self-custody wallet or an exchange account other than Binance. The owner's
answers live in a JSON file outside the repository (addresses tie a person to their coins, and
the repository is public); `load_places` stores them, replacing the set stored before:

    python -m backend.crypto_places places.json

A place's `holding` is what the answer said, not a measure: `held_unmeasured` is money known to
be there with no reader to put a figure on it (never zero), `empty` is a confirmed zero, and
`negligible` is a place that was checked and holds next to nothing, so it is not worth a reader and the
Overview does not list it as not connected. `access` is `lost` for a wallet the owner can no longer
open, which stays out of the spendable balance.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from backend.config import load_config
from backend.database import SQLiteRepository

KINDS = ("wallet", "exchange")
ACCESS = ("open", "lost")
HOLDINGS = ("held_unmeasured", "empty", "negligible")


def validate_places(places: object) -> list[dict]:
    if not isinstance(places, list):
        raise ValueError("places must be a list")
    keys: set[str] = set()
    for place in places:
        key = place.get("key") if isinstance(place, dict) else None
        if not key or not isinstance(key, str):
            raise ValueError("every place needs a key")
        if key in keys:
            raise ValueError(f"{key}: listed twice")
        keys.add(key)
        for field, allowed in (("kind", KINDS), ("access", ACCESS), ("holding", HOLDINGS)):
            if place.get(field) not in allowed:
                raise ValueError(f"{key}: {field} must be one of {', '.join(allowed)}")
        if not place.get("name"):
            raise ValueError(f"{key}: name is required")
        if any(not isinstance(a, dict) or not a.get("chain") or not a.get("address")
               for a in place.get("addresses", [])):
            raise ValueError(f"{key}: an address needs its chain and address")
        if any(not isinstance(c, dict) or c.get("transfer") is None or c.get("coin") is None
               or not isinstance(c.get("amount"), (int, float)) or not isinstance(c.get("credited"), bool)
               for c in place.get("credits", [])):
            raise ValueError(f"{key}: a credit needs transfer, coin, amount and credited (true or false)")
    return places


def load_places(repo: SQLiteRepository, path: Path) -> int:
    """Store the places in the JSON file at `path`; nothing is stored when any of them is invalid."""
    places = validate_places(json.loads(path.read_text(encoding="utf-8")))
    repo.replace_crypto_places(places)
    return len(places)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.crypto_places", description=__doc__.splitlines()[0])
    parser.add_argument("file", type=Path, help="JSON file listing the confirmed places")
    args = parser.parse_args(argv)
    repo = SQLiteRepository(load_config().database_file)
    repo.initialise_schema()
    try:
        count = load_places(repo, args.file)
    except (OSError, ValueError) as exc:
        print(f"not stored: {exc}", file=sys.stderr)
        return 1
    finally:
        repo.close()
    print(f"{count} places stored")
    return 0


if __name__ == "__main__":
    sys.exit(main())
