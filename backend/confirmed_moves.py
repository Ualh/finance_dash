"""The owner's money movements no stored record holds, or whose price paid no record gives.

Some accounts serve no history (Bybit), some are closed, and some coins passed through a wallet nothing reads. What the
owner knows of them, or confirmed from another record (a bank order, an exchange's export, the chain), lives in a JSON
file outside the repository, which is public; `load` stores it, replacing the file stored before:

    python -m backend.confirmed_moves moves.json

    {"accounts": [{"key": "bybit", "name": "Bybit", "assumed": "..."}],
     "moves": [{"account": "bybit", "day": "2020-01-31", "coin": "USDT", "amount": 50, "transaction": "..."}],
     "values": [{"account": "binance", "day": "2020-02-03", "coin": "USDT", "amount": 100, "value_chf": 97.5}]}

- A **move** is a deposit (positive) or a withdrawal (negative). `backend.flows` adds it to its account's flows, where
  it links to the other side of a transfer like any other. `transaction` and `value_chf` are optional. A move a stored
  record already holds (same account, coin and amount, within a day) is not counted twice: the record stands.
- A **value** is the francs a stored deposit or withdrawal really was, where the record gives only its coins. It never
  adds a move: one that matches no record changes nothing.
- An **account** names each account with moves or values. One with no holding is closed or emptied: it is worth nothing now.
  `assumed` says, in a sentence the Overview shows, what of the account is taken as true and not proven.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Optional

from backend.config import load_config
from backend.database import SQLiteRepository

SOURCE = "confirmed"
ACCOUNTS, MOVES, VALUES = "accounts", "moves", "values"


@dataclass(frozen=True)
class Move:
    account: str
    day: str
    coin: str
    amount: float  # positive in, negative out
    transaction: Optional[str] = None
    value_chf: Optional[float] = None


@dataclass(frozen=True)
class Account:
    key: str
    name: str
    assumed: Optional[str] = None


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _account(row: object) -> Account:
    if not isinstance(row, dict) or not row.get("key") or not row.get("name"):
        raise ValueError("every account needs a key and a name")
    return Account(row["key"], row["name"], row.get("assumed"))


def _move(kind: str, number: int, row: object, accounts: set[str]) -> Move:
    name = f"{kind} {number}"
    if not isinstance(row, dict) or row.get("account") not in accounts:
        raise ValueError(f"{name}: its account is not in the accounts listed")
    try:
        day = date.fromisoformat(str(row.get("day"))).isoformat()
    except ValueError:
        raise ValueError(f"{name}: day must be a date (YYYY-MM-DD)") from None
    if not row.get("coin") or not _number(row.get("amount")) or row["amount"] == 0:
        raise ValueError(f"{name}: it needs a coin and an amount other than zero")
    value = row.get("value_chf")
    if value is None and kind == "value":
        raise ValueError(f"{name}: value_chf is required")
    if value is not None and not (_number(value) and value >= 0):
        raise ValueError(f"{name}: value_chf must be an amount in francs, never negative")
    return Move(row["account"], day, str(row["coin"]).upper(), float(row["amount"]), row.get("transaction"),
                None if value is None else float(value))


def parse(content: object) -> tuple[list[Account], list[Move], list[Move]]:
    """The accounts, moves and values of a file's content; ValueError names the first one that cannot be used."""
    if not isinstance(content, dict) or not all(isinstance(content.get(part), list) for part in (ACCOUNTS, MOVES, VALUES)):
        raise ValueError("the file must hold a list of accounts, a list of moves and a list of values")
    accounts = [_account(row) for row in content[ACCOUNTS]]
    keys = {account.key for account in accounts}
    if len(keys) < len(accounts):
        raise ValueError("an account is listed twice")
    return (accounts, [_move("move", number, row, keys) for number, row in enumerate(content[MOVES], start=1)],
            [_move("value", number, row, keys) for number, row in enumerate(content[VALUES], start=1)])


def _records(rows: list[dict]) -> dict[str, list[dict]]:
    return {"file": [{"record_id": f"file:{index:06d}", "occurred_at": row.get("day"), "payload": json.dumps(row)}
                     for index, row in enumerate(rows)]}


def load(repo: SQLiteRepository, path: Path) -> tuple[int, int]:
    """Store the file at `path` in place of the one before; nothing is stored when any part of it is invalid.
    Returns how many moves and values it holds."""
    accounts, moves, values = parse(json.loads(path.read_text(encoding="utf-8")))
    repo.replace_history_groups(SOURCE, ACCOUNTS, _records([vars(account) for account in accounts]))
    repo.replace_history_groups(SOURCE, MOVES, _records([vars(move) for move in moves]))
    repo.replace_history_groups(SOURCE, VALUES, _records([vars(value) for value in values]))
    return len(moves), len(values)


def stored_accounts(repo: SQLiteRepository) -> list[Account]:
    return [Account(**json.loads(record["payload"])) for record in repo.list_history_records(SOURCE, ACCOUNTS)]


def stored_moves(repo: SQLiteRepository) -> list[Move]:
    return [Move(**json.loads(record["payload"])) for record in repo.list_history_records(SOURCE, MOVES)]


def stored_values(repo: SQLiteRepository) -> list[Move]:
    return [Move(**json.loads(record["payload"])) for record in repo.list_history_records(SOURCE, VALUES)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.confirmed_moves", description=__doc__.splitlines()[0])
    parser.add_argument("file", type=Path, help="JSON file of the accounts and moves the owner confirmed")
    args = parser.parse_args(argv)
    repo = SQLiteRepository(load_config().database_file)
    repo.initialise_schema()
    try:
        moves, values = load(repo, args.file)
    except (OSError, ValueError) as exc:
        print(f"not stored: {exc}", file=sys.stderr)
        return 1
    finally:
        repo.close()
    print(f"{moves} moves and {values} values stored")
    return 0


if __name__ == "__main__":
    sys.exit(main())
