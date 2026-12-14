"""BloFin history: everything the read-only key serves, as far back as the account goes.

| dataset         | endpoint (GET)                       | how it is read                                   |
|-----------------|--------------------------------------|--------------------------------------------------|
| deposits        | /api/v1/asset/deposit-history        | newest first, 100 a page, `after` the last id    |
| withdrawals     | /api/v1/asset/withdrawal-history     | the same                                         |
| positions       | /api/v1/account/positions-history    | the same: closed positions with their realised PnL |
| fills           | /api/v1/trade/fills-history          | the same: each fill with its PnL and fee         |
| funding_fees    | /api/v1/account/funding-fees         | `begin` and `end` are required: 7-day windows    |

BloFin's docs say funding fees reach back seven days; in practice they are served back to the account's
first trade. The first run walks from a week before the first deposit; a window that returns a full page is
split, so no row is lost. Rows are keyed by BloFin's own ids (`depositId`, `withdrawId`, `historyId`,
`tradeId`, `billId`), so reading a range again never stores a row twice.

Deposits and withdrawals are the account's flows (`backend.flows`); the other three are only the explanation
of its profit (`backend.flows.blofin_explanation`), never part of it.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Callable, Optional

from backend.database import SQLiteRepository
from backend.history.engine import (
    MS_PER_DAY,
    CursorDataset,
    DatasetResult,
    Pacer,
    WindowedDataset,
    run_dataset,
    with_rate_limit_retry,
)

SOURCE = "blofin"
DEPOSIT_HISTORY = "/api/v1/asset/deposit-history"
WITHDRAWAL_HISTORY = "/api/v1/asset/withdrawal-history"
POSITIONS_HISTORY = "/api/v1/account/positions-history"
FILLS_HISTORY = "/api/v1/trade/fills-history"
FUNDING_FEES = "/api/v1/account/funding-fees"
HISTORY_PATHS = frozenset({DEPOSIT_HISTORY, WITHDRAWAL_HISTORY, POSITIONS_HISTORY, FILLS_HISTORY, FUNDING_FEES})

DEPOSITS, WITHDRAWALS, POSITIONS, FILLS, FUNDING = "deposits", "withdrawals", "positions", "fills", "funding_fees"
PAGE = 100
FUNDING_WINDOW_MS = 7 * MS_PER_DAY
# BloFin allows a few requests a second on these endpoints; this keeps well under it.
MIN_INTERVAL = 0.5

Get = Callable[[str, str], list]


def _listing(get: Get, name: str, path: str, id_field: str, time_field: str) -> CursorDataset:
    def fetch(cursor: Optional[str]) -> list[dict]:
        return get(path, f"limit={PAGE}" + (f"&after={cursor}" if cursor else ""))

    return CursorDataset(SOURCE, name, fetch, lambda row: row[id_field], lambda row: row[id_field],
                         lambda row: row[time_field], PAGE)


def listings(get: Get) -> list[CursorDataset]:
    return [
        _listing(get, DEPOSITS, DEPOSIT_HISTORY, "depositId", "ts"),
        _listing(get, WITHDRAWALS, WITHDRAWAL_HISTORY, "withdrawId", "ts"),
        _listing(get, POSITIONS, POSITIONS_HISTORY, "historyId", "updateTime"),
        _listing(get, FILLS, FILLS_HISTORY, "tradeId", "ts"),
    ]


def funding_fees(get: Get, earliest_ms: int) -> WindowedDataset:
    return WindowedDataset(
        SOURCE, FUNDING,
        fetch=lambda start, end: get(FUNDING_FEES, f"begin={start}&end={end}&limit={PAGE}"),
        record_id=lambda row: row["billId"], occurred_at=lambda row: row["ts"],
        window_ms=FUNDING_WINDOW_MS, earliest_ms=earliest_ms, page_size=PAGE,
    )


def _first_deposit_ms(repo: SQLiteRepository) -> Optional[int]:
    deposits = [r["occurred_at"] for r in repo.list_history_records(SOURCE, DEPOSITS) if r["occurred_at"]]
    return int(datetime.fromisoformat(min(deposits)).timestamp() * 1000) if deposits else None


def refresh(repo: SQLiteRepository, get: Get, since_ms: Optional[int] = None, restart: bool = False,
            sleep: Callable[[float], None] = time.sleep, now_ms: Optional[int] = None) -> list[DatasetResult]:
    """Store every record BloFin serves that is not stored yet; a dataset that fails keeps its position.

    Funding fees need a start: a week before the first deposit, since nothing is funded before money arrives.
    An account with no deposit has no funding fees to read.
    """
    pacer = Pacer(MIN_INTERVAL, sleep=sleep)

    def paced(path: str, query: str) -> list:
        pacer.wait()
        return with_rate_limit_retry(lambda: get(path, query), sleep=sleep)

    results = [run_dataset(repo, ds, now_ms, since_ms, restart) for ds in listings(paced)]
    first = _first_deposit_ms(repo)
    if first is not None:
        results.append(run_dataset(repo, funding_fees(paced, first - FUNDING_WINDOW_MS), now_ms, since_ms, restart))
    return results
