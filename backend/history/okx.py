"""OKX history: the deposits and withdrawals its key serves, the money put into the account.

`GET /api/v5/asset/deposit-history` and `GET /api/v5/asset/withdrawal-history` list newest first, 100 a page, each
page asking for the records older than the last one's time (`after`). Rows are keyed by OKX's own ids (`depId`,
`wdId`), so reading them again never stores one twice. OKX keeps its trades for about three months only, so
nothing else of its past is read: put in and worth now are all its profit needs (`backend.flows`).
"""
from __future__ import annotations

import time
from typing import Callable, Optional

from backend.database import SQLiteRepository
from backend.history.engine import CursorDataset, DatasetResult, Pacer, run_dataset, with_rate_limit_retry

SOURCE = "okx"
DEPOSIT_HISTORY = "/api/v5/asset/deposit-history"
WITHDRAWAL_HISTORY = "/api/v5/asset/withdrawal-history"
HISTORY_PATHS = frozenset({DEPOSIT_HISTORY, WITHDRAWAL_HISTORY})
DEPOSITS, WITHDRAWALS = "deposits", "withdrawals"
PAGE = 100
MIN_INTERVAL = 0.5

Get = Callable[[str, str], list]


def _listing(get: Get, name: str, path: str, id_field: str) -> CursorDataset:
    def fetch(cursor: Optional[str]) -> list[dict]:
        return get(path, f"limit={PAGE}" + (f"&after={cursor}" if cursor else ""))

    return CursorDataset(SOURCE, name, fetch, lambda row: row["ts"], lambda row: row[id_field], lambda row: row["ts"], PAGE)


def refresh(repo: SQLiteRepository, get: Get, sleep: Callable[[float], None] = time.sleep) -> list[DatasetResult]:
    """Store every deposit and withdrawal OKX serves that is not stored yet."""
    pacer = Pacer(MIN_INTERVAL, sleep=sleep)

    def paced(path: str, query: str) -> list:
        pacer.wait()
        return with_rate_limit_retry(lambda: get(path, query), sleep=sleep)

    return [run_dataset(repo, ds) for ds in (_listing(paced, DEPOSITS, DEPOSIT_HISTORY, "depId"),
                                             _listing(paced, WITHDRAWALS, WITHDRAWAL_HISTORY, "wdId"))]
