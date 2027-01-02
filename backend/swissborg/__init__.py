"""SwissBorg: what it holds, imported from the account statement its app exports.

    python -m backend.swissborg statement.xlsx
    python -m backend.swissborg statement.xlsx --check end_balances.json
    python -m backend.swissborg --stored

SwissBorg has no API, so its holdings are read from its account statement (`backend.history.swissborg`). It is an
exported account (`backend.exported_account`): importing stores the statement whole, values each coin held at its end
on Binance, rebuilds SwissBorg's past (`history.reconstruct.swissborg_reconstruction`) and the cost of its coins
(`backend.place_cost`). Binance has no price for BORG, SwissBorg's own coin, nor for the coins only SwissBorg lists:
CoinGecko is asked for the ones proven there (`sources.coingecko.IDS`), and the rest are held but not counted.
Every sync values the stored statement at today's prices (`backend.repricing`); `--stored` does so by hand and rebuilds
the past and the costs as an import does, without the file.

The check compares the statement with the end balance of each coin the app's PDF Summary gives for the same period,
kept by the owner in a JSON file outside the repository (`{"BTC": "0.5", ...}`, under SwissBorg's names), and names
each coin whose ledger adds up to something else. It stores nothing.

Nothing is stored when the file is not a complete SwissBorg statement or today's prices cannot be read.
"""
from __future__ import annotations

import json
import logging
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Callable, Optional

from backend.database import SQLiteRepository
from backend.exported_account import ExportedAccount, Imported
from backend.fx.service import FrankfurterClient
from backend.history import swissborg as swissborg_history
from backend.history.balances import ROUNDING, held_on
from backend.history.reconstruct import PriceBook, rebuild_swissborg
from backend.place_cost import rebuild_place_costs
from backend.sources import binance
from backend.sources.coingecko import CoinGecko

logger = logging.getLogger(__name__)
SOURCE = swissborg_history.SOURCE


def _rebuild(repo: SQLiteRepository, prices: Optional[PriceBook] = None) -> str:
    """Rebuild the cost of SwissBorg's coins from the stored statement, then its past: the costs need nothing of the
    past, so a past that cannot be rebuilt still leaves them rebuilt. A cost rebuild that fails keeps the last costs and
    says so: the statement is stored and its past rebuilt all the same."""
    try:
        costs = rebuild_place_costs(repo, prices)
    except Exception as exc:
        logger.exception("rebuilding the cost of SwissBorg's coins failed; the last rebuild is kept")
        costs = f"place costs not rebuilt ({exc}); the next sync rebuilds them"
    return f"{rebuild_swissborg(repo, prices)}; {costs}"


ACCOUNT = ExportedAccount(
    source=SOURCE, label="SwissBorg", ledger="account statement", store=swissborg_history.store,
    stored=swissborg_history.stored_entries, rebuild=_rebuild, empty_account=swissborg_history.ACCOUNT,
)


def import_export(repo: SQLiteRepository, path: Path, fx_client: Optional[FrankfurterClient] = None,
                  tickers: Callable[[], dict[str, float]] = binance.latest_tickers,
                  prices: Optional[PriceBook] = None, gecko: Optional[CoinGecko] = None) -> Imported:
    """Store the statement at `path` as everything SwissBorg holds, value it and rebuild its past.

    Raises before storing anything when the file is refused (ValueError, OSError) or Binance cannot be reached.
    """
    return ACCOUNT.import_entries(repo, swissborg_history.read_export(path), fx_client, tickers, prices, gecko)


def revalue(repo: SQLiteRepository, fx_client: Optional[FrankfurterClient] = None,
            tickers: Callable[[], dict[str, float]] = binance.latest_tickers,
            prices: Optional[PriceBook] = None, gecko: Optional[CoinGecko] = None) -> Imported:
    """Value the statement already stored again at today's prices, and rebuild the past, without the file."""
    entries = ACCOUNT.stored(repo)
    if not entries:
        raise ValueError("no statement is stored")
    return ACCOUNT.import_entries(repo, entries, fx_client, tickers, prices, gecko, already_stored=True)


coin_lines = ACCOUNT.coin_lines
note = ACCOUNT.note


def _end_balances(path: Path) -> dict[str, Decimal]:
    stated = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(stated, dict):
        raise ValueError(f"{path.name} should map each coin to its end balance")
    balances: dict[str, Decimal] = defaultdict(Decimal)
    for name, amount in stated.items():
        try:
            balances[swissborg_history.ticker(name)] += Decimal(str(amount))
        except InvalidOperation:
            raise ValueError(f"{path.name}: {name}'s end balance {amount!r} is not a number") from None
    return balances


def _shown(amount: Decimal) -> str:
    return f"{amount.normalize():f}"


def differences(statement: Path, end_balances: Path) -> list[str]:
    """Each coin whose end balance in `end_balances` is not what the statement's rows add up to."""
    ledger: dict[str, Decimal] = defaultdict(Decimal)
    for (_, coin), quantity in held_on(swissborg_history.read_export(statement)).items():
        ledger[coin] += quantity
    stated = _end_balances(end_balances)
    return [f"{coin}: the statement says {_shown(stated[coin])}, the ledger adds up to {_shown(ledger[coin])}"
            for coin in sorted(set(ledger) | set(stated)) if abs(stated[coin] - ledger[coin]) > ROUNDING]
