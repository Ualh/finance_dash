"""The accounts read from a file, valued at today's prices by every sync, from what their last import stored.

An exported account (`backend.exported_account`: CoinEx, Crypto.com, SwissBorg) holds the coins of its stored ledger, and
Capital.com the money its statement ends with. Both stay as imported until the owner imports a newer file; only what they
are worth today is worked out again. The past, the costs and the money put in are not touched. What has no price today
keeps its last value and the day of it, and one account that cannot be priced never stops the others. A coin's dollar
price of today counts at the last USD/CHF rate saved when the ECB's of today is not to be had, as at every exchange.
"""
from __future__ import annotations

import logging
from functools import partial

from backend.database import SQLiteRepository
from backend.fx.service import get_fx_rate
from backend.history.capital_com import SOURCE as CAPITAL_COM
from backend.overview import EXPORTED_ACCOUNTS
from backend.sources import binance, coingecko

logger = logging.getLogger(__name__)


def _reprice_capital_com(repo: SQLiteRepository) -> str:
    """Value the money left in the account at today's rate; a rate of an earlier day changes nothing."""
    for line in repo.list_holdings():
        if line["source"] != CAPITAL_COM:
            continue
        rate = get_fx_rate(repo, line["native_currency"], "CHF")
        if rate["stale"]:
            return f"Capital.com: no {line['native_currency']}/CHF rate today"
        repo.update_holding_value(line["id"], round(line["native_amount"] * rate["rate"], 2))
    return "Capital.com: priced"


def reprice_imported_accounts(repo: SQLiteRepository) -> None:
    gecko = coingecko.CoinGecko()
    accounts = {source: partial(account.reprice, repo, None, binance.latest_tickers, gecko)
                for source, account in EXPORTED_ACCOUNTS.items()}
    for source, reprice in {**accounts, CAPITAL_COM: partial(_reprice_capital_com, repo)}.items():
        try:
            logger.info("priced again: %s", reprice())
        except Exception:
            logger.exception("pricing %s again failed; its last values and their day are kept", source)
