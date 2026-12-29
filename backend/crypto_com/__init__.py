"""Crypto.com: what was bought there, imported from the CSV its app exports.

    python -m backend.crypto_com crypto_transactions_record.csv

It is an exported account (`backend.exported_account`): importing stores the export whole (`backend.history.crypto_com`),
values what is still held and rebuilds its past. Its withdrawals hand their cost to the Binance deposits that record the
same transaction, so an import also rebuilds the cost of Binance's coins (`backend.coins`) and of the coins Binance sent on
(`backend.place_cost`).

Nothing is stored when the file is not a complete Crypto.com export or today's prices cannot be read.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable, Optional

from backend.coins import rebuild_coins
from backend.database import SQLiteRepository
from backend.exported_account import ExportedAccount, Imported
from backend.fx.service import FrankfurterClient
from backend.history import crypto_com as crypto_com_history
from backend.history.reconstruct import PriceBook, rebuild_crypto_com
from backend.place_cost import rebuild_place_costs
from backend.sources import binance

logger = logging.getLogger(__name__)
SOURCE = crypto_com_history.SOURCE


def _rebuild(repo: SQLiteRepository, prices: Optional[PriceBook] = None) -> str:
    """Rebuild the costs this export's withdrawals carry on, then its past. A cost rebuild that fails keeps the last
    costs and says so: the next sync rebuilds them."""
    try:
        costs = f"{rebuild_coins(repo, prices)}; {rebuild_place_costs(repo, prices)}"
    except Exception as exc:
        logger.exception("rebuilding the cost of the coins Crypto.com sent failed; the last rebuild is kept")
        costs = f"costs not rebuilt ({exc}); the next sync rebuilds them"
    return f"{rebuild_crypto_com(repo, prices)}; {costs}"


ACCOUNT = ExportedAccount(
    source=SOURCE, label="Crypto.com", ledger="app export", store=crypto_com_history.store,
    stored=crypto_com_history.stored_movements, rebuild=_rebuild, empty_account=crypto_com_history.ACCOUNT,
)


def import_export(repo: SQLiteRepository, path: Path, fx_client: Optional[FrankfurterClient] = None,
                  tickers: Callable[[], dict[str, float]] = binance.latest_tickers,
                  prices: Optional[PriceBook] = None) -> Imported:
    """Store the export at `path` as everything Crypto.com held, value it and rebuild its past.

    Raises before storing anything when the file is refused (ValueError, OSError) or Binance cannot be reached.
    """
    return ACCOUNT.import_entries(repo, crypto_com_history.read_export(path), fx_client, tickers, prices)
