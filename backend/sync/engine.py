from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

import requests

from backend.coins import rebuild_coins
from backend.database import SQLiteRepository
from backend.fx import RateMissing
from backend.place_cost import rebuild_place_costs
from backend.repricing import reprice_imported_accounts
from backend.snapshots import record_snapshot
from backend.sources import binance, bitcoin_wallets, bitget, blofin, bybit, ibkr, kucoin, mexc, okx, wise

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AutomaticSource:
    """A source the daily sync can refresh on its own, given credentials in the environment."""

    name: str
    is_configured: Callable[[SQLiteRepository], bool]
    sync: Callable[[SQLiteRepository], object]
    where_to_look: str = "keys in .env, sync log"


AUTOMATIC_SOURCES: list[AutomaticSource] = [
    AutomaticSource("binance", lambda repo: binance.is_configured(), lambda repo: binance.sync_binance(repo)),
    AutomaticSource(bitget.SOURCE, lambda repo: bitget.is_configured(), lambda repo: bitget.sync_bitget(repo)),
    AutomaticSource(bybit.SOURCE, lambda repo: bybit.is_configured(), lambda repo: bybit.sync_bybit(repo)),
    AutomaticSource(kucoin.SOURCE, lambda repo: kucoin.is_configured(), lambda repo: kucoin.sync_kucoin(repo)),
    AutomaticSource(okx.SOURCE, lambda repo: okx.is_configured(), lambda repo: okx.sync_okx(repo)),
    AutomaticSource(mexc.SOURCE, lambda repo: mexc.is_configured(), lambda repo: mexc.sync_mexc(repo)),
    AutomaticSource(blofin.SOURCE, lambda repo: blofin.is_configured(), lambda repo: blofin.sync_blofin(repo)),
    AutomaticSource("wise", lambda repo: wise.is_configured(), lambda repo: wise.sync_wise(repo)),
    AutomaticSource("ibkr", lambda repo: ibkr.is_configured(), lambda repo: ibkr.sync_ibkr(repo)),
    AutomaticSource(bitcoin_wallets.SOURCE, bitcoin_wallets.is_configured, bitcoin_wallets.sync_bitcoin_wallets,
                    where_to_look="sync log"),
]


NO_CONNECTION = "could not connect (no network?)"
TIMED_OUT = "took too long to answer"
KEY_REFUSED = "refused the API key"
RATE_LIMITED = "asked to slow down"
SERVICE_ERROR = "had a problem on its side"
STATEMENT_NOT_READY = "did not have its statement ready yet"
NO_RATE = "found no exchange rate for one of its currencies"
UNEXPECTED_FAILURE = "failed unexpectedly (see the app log)"
SYNC_FAILURE_REASONS = (NO_CONNECTION, TIMED_OUT, KEY_REFUSED, RATE_LIMITED, SERVICE_ERROR,
                        STATEMENT_NOT_READY, NO_RATE, UNEXPECTED_FAILURE)


def sync_failure_reason(exc: Exception) -> str:
    """Why a source's sync failed, in words the dashboard can show.

    The raw error stays in the app log: it can carry a signed request URL.
    """
    if isinstance(exc, (bitget.KeyRefused, blofin.KeyRefused, bybit.KeyRefused, kucoin.KeyRefused, mexc.KeyRefused, okx.KeyRefused)):
        return KEY_REFUSED
    if isinstance(exc, ibkr.StatementNotReady):
        return STATEMENT_NOT_READY
    if isinstance(exc, RateMissing):
        return NO_RATE
    if isinstance(exc, requests.Timeout):
        return TIMED_OUT
    if isinstance(exc, requests.ConnectionError):
        return NO_CONNECTION
    status = exc.response.status_code if isinstance(exc, requests.HTTPError) and exc.response is not None else None
    if status in (401, 403):
        return KEY_REFUSED
    if status == 429:
        return RATE_LIMITED
    if status is not None and status >= 500:
        return SERVICE_ERROR
    return UNEXPECTED_FAILURE


def shown_failure_reason(message: str | None) -> str:
    """A logged failure message as the dashboard may show it: one of the plain reasons, never a raw error."""
    return message if message in SYNC_FAILURE_REASONS else UNEXPECTED_FAILURE


def get_syncable_sources(repo: SQLiteRepository) -> list[AutomaticSource]:
    """Every automatic source whose credentials are set, whether or not it has holdings yet.

    Selecting by existing holdings meant a fresh source (no row yet) was never synced,
    so it could never get its first row.
    """
    return [s for s in AUTOMATIC_SOURCES if s.is_configured(repo)]


def run_sync_all(repo: SQLiteRepository) -> dict[str, list[str]]:
    """Sync every configured source, value the accounts read from a file at today's prices, and record the day.

    The result names the sources synced only: an imported account is not synced, so it neither fails the run nor hides
    that every source did.
    """
    ok_sources: list[str] = []
    error_sources: list[str] = []

    for source in get_syncable_sources(repo):
        started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        repo.log_sync_start(source.name, started_at)
        try:
            source.sync(repo)
            repo.log_sync_end(source.name, "ok", "sync completed", started_at)
            ok_sources.append(source.name)
        except Exception as exc:
            logger.exception("sync failed for %s", source.name)
            repo.log_sync_end(source.name, "error", sync_failure_reason(exc), started_at)
            error_sources.append(source.name)

    reprice_imported_accounts(repo)
    refresh_coin_months(repo)
    record_snapshot(repo)
    return {"ok": ok_sources, "error": error_sources}


def refresh_coin_months(repo: SQLiteRepository) -> None:
    """Rebuild each coin's story and month ends from the stored Binance history, then the cost of the coins held at
    the other places (`backend.place_cost`), which takes over what Binance's withdrawals took out of its cost.

    The coin profit-and-loss line reads those month ends, and a new month end appears every month,
    so every sync rebuilds them. It reads only stored rows; prices come from the `fx_rates` cache,
    and only a month not yet cached reaches the public market. A failure keeps the last rebuild
    and never fails the sync.
    """
    try:
        logger.info("rebuilt %s", rebuild_coins(repo))
    except Exception:
        logger.exception("rebuilding the coin month ends failed; the last rebuild is kept")
    try:
        logger.info("rebuilt %s", rebuild_place_costs(repo))
    except Exception:
        logger.exception("rebuilding the cost of the coins at other places failed; the last rebuild is kept")
