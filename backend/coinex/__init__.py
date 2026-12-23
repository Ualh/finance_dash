"""CoinEx: what it holds, imported from the balance history CoinEx exports.

    python -m backend.coinex coinex_balance_history.xlsx

CoinEx turns this machine's API calls away, so its holdings are read from its export (`backend.history.coinex`).
It is an exported account (`backend.exported_account`): importing stores the export whole, values each coin held at
its end on Binance and rebuilds CoinEx's past (`history.reconstruct.coinex_reconstruction`). Holdings are one line
per account and coin.

Nothing is stored when the file is not a complete CoinEx export or today's prices cannot be read.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from backend.database import SQLiteRepository
from backend.exported_account import ExportedAccount, Imported
from backend.fx.service import FrankfurterClient
from backend.history import coinex as coinex_history
from backend.history.reconstruct import PriceBook, rebuild_coinex
from backend.sources import binance
from backend.sources.coingecko import CoinGecko

SOURCE = coinex_history.SOURCE


def _shown_account(name: str) -> str:
    """CoinEx's account name as the page shows it: "Spot Account" is "Spot"."""
    return name.removesuffix(" Account")


ACCOUNT = ExportedAccount(
    source=SOURCE, label="CoinEx", ledger="balance history export", store=coinex_history.store,
    stored=coinex_history.stored_entries, rebuild=rebuild_coinex,
    empty_account="Spot", shown_account=_shown_account,
)


def import_export(repo: SQLiteRepository, path: Path, fx_client: Optional[FrankfurterClient] = None,
                  tickers: Callable[[], dict[str, float]] = binance.latest_tickers,
                  prices: Optional[PriceBook] = None, gecko: Optional[CoinGecko] = None) -> Imported:
    """Store the export at `path` as everything CoinEx holds, value it and rebuild its past.

    Raises before storing anything when the file is refused (ValueError, OSError) or Binance cannot be reached.
    """
    return ACCOUNT.import_entries(repo, coinex_history.read_export(path), fx_client, tickers, prices, gecko)


coin_lines = ACCOUNT.coin_lines
note = ACCOUNT.note
