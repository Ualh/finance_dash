"""IBKR history: every Flex report since the account opened, kept as raw records.

IBKR serves an Activity Flex report for any range of up to 366 days (`fd`/`td` on SendRequest).
It has no statement for a range that ends on a past day without one (a weekend, a holiday), nor
for days wholly before the account opened: a range is retried ending a day earlier, up to a week,
before it counts as before the account. The first run walks back from today a year at a time until
a report starts on a day the account held nothing, or IBKR has no statement; later runs read from
the last day read (less a few days, for late bookings) to today. Each report is cut into one dataset per section:

| dataset           | Flex section                          | what it is for                          |
|-------------------|---------------------------------------|-----------------------------------------|
| nav               | Net Asset Value (NAV) in Base, by day | the account's value on every day        |
| cash_transactions | Cash Transactions (detail rows)       | money put in and taken out              |
| trades            | Trades (executions)                   | each stock's quantity and cost        |
| prior_positions   | Prior Period Positions                | each stock's price at every day's end |
| transfers         | Transfers                             | shares moved in or out from elsewhere   |

Rows are keyed by IBKR's own ids (by account and day for NAV and prices), so re-reading a
range never stores a row twice. The read position moves only once the walk is done, so an
interrupted first run starts over and loses nothing.
"""
from __future__ import annotations

import hashlib
import json
import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable, Optional

from backend.database import SQLiteRepository
from backend.history.engine import DatasetResult

logger = logging.getLogger(__name__)

SOURCE = "ibkr"
CURSOR = "ibkr.statements"
# IBKR refuses a range over 366 days; 365 keeps a leap year inside the limit.
WINDOW_DAYS = 365
# Re-read this much before the last day read, so bookings IBKR adds late are picked up and the
# range always holds a business day to end on (a second sync the day after a holiday Monday).
OVERLAP_DAYS = 7
# A range ending on a day without a statement is retried ending this many days earlier at most:
# a weekend next to a holiday week is the longest run of days without one.
DAYS_WITHOUT_STATEMENT = 7

DEPOSITS_WITHDRAWALS = frozenset({"Deposits/Withdrawals", "Deposits & Withdrawals"})


class StatementUnavailable(RuntimeError):
    """IBKR has no statement for the days asked: they are all before the account opened."""


def flex_day(value: Optional[str]) -> Optional[str]:
    """A Flex date or date-time ("20220209", "20220209;214233", "2022-02-09") as "2022-02-09"."""
    digits = "".join(ch for ch in (value or "").split(";")[0].split(",")[0] if ch.isdigit())
    if len(digits) < 8:
        return None
    return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"


# A total smaller than this is an empty account, not money.
EMPTY = 0.005


def trade_day(row: dict) -> Optional[str]:
    """The day a trade was made."""
    return flex_day(row.get("dateTime") or row.get("tradeDate"))


def _digest(row: dict) -> str:
    return hashlib.sha1(json.dumps(row, sort_keys=True).encode()).hexdigest()


def _transaction_id(row: dict) -> str:
    return row.get("transactionID") or row.get("tradeID") or _digest(row)


@dataclass(frozen=True)
class Section:
    tag: str
    record_id: Callable[[dict], str]
    occurred_at: Callable[[dict], Optional[str]]
    # Flex repeats some rows as summaries next to the detail; only one level is kept.
    level: Optional[str] = None


SECTIONS: dict[str, Section] = {
    "nav": Section("EquitySummaryByReportDateInBase", lambda r: f"{r.get('accountId', '')}:{r['reportDate']}",
                   lambda r: flex_day(r.get("reportDate"))),
    "cash_transactions": Section("CashTransaction", _transaction_id,
                                 lambda r: flex_day(r.get("dateTime") or r.get("reportDate")), level="DETAIL"),
    "trades": Section("Trade", _transaction_id, lambda r: trade_day(r), level="EXECUTION"),
    "prior_positions": Section("PriorPeriodPosition",
                               lambda r: f"{r.get('accountId', '')}:{r.get('conid') or r.get('symbol')}:{r['date']}",
                               lambda r: flex_day(r.get("date"))),
    "transfers": Section("Transfer", _transaction_id, lambda r: flex_day(r.get("dateTime") or r.get("date"))),
}


def statement_records(report: ET.Element) -> dict[str, list[dict]]:
    """Every row of the history sections in a Flex report, as history records by dataset."""
    records: dict[str, list[dict]] = {}
    for dataset, section in SECTIONS.items():
        rows = [dict(e.attrib) for e in report.iter(section.tag)]
        if section.level is not None:
            rows = [r for r in rows if r.get("levelOfDetail", section.level) == section.level]
        records[dataset] = [
            {"record_id": section.record_id(r), "occurred_at": section.occurred_at(r),
             "payload": json.dumps(r, sort_keys=True, separators=(",", ":"))}
            for r in rows
        ]
    return records


Fetch = Callable[[tuple[date, date]], ET.Element]


@dataclass
class HistoryRun:
    result: DatasetResult
    latest: Optional[ET.Element]  # the report that reaches today


def _fetch_until(fetch: Fetch, start: date, end: date) -> tuple[ET.Element, date]:
    """The report from `start` to `end`, or to the latest day before it IBKR has a statement for.

    Returns the report and the day it ends; raises StatementUnavailable when no day in the last
    `DAYS_WITHOUT_STATEMENT` has one.
    """
    for back in range(DAYS_WITHOUT_STATEMENT):
        last = end - timedelta(days=back)
        if last < start:
            break
        try:
            return fetch((start, last)), last
        except StatementUnavailable:
            continue
    raise StatementUnavailable(f"IBKR has no statement from {start} to {end}")


def _starts_empty(report: ET.Element) -> bool:
    """True when the report's first day finds the account holding nothing: it opened during the report."""
    days = sorted(report.iter(SECTIONS["nav"].tag), key=lambda e: e.get("reportDate", ""))
    return bool(days) and abs(float(days[0].get("total") or 0)) < EMPTY


def _save(repo: SQLiteRepository, report: ET.Element, result: DatasetResult) -> None:
    for dataset, records in statement_records(report).items():
        result.new += repo.save_history_batch(SOURCE, dataset, records)
        result.fetched += len(records)
    result.batches += 1


def fetch_history(repo: SQLiteRepository, fetch: Fetch, today: date, since: Optional[date] = None,
                  restart: bool = False) -> HistoryRun:
    """Read every report not stored yet; returns the run's counts and the report that reaches today.

    With no read position (or `restart`), walks back from today until a report starts with the account
    empty, IBKR has no statement, or `since` is reached. Otherwise reads from the last day read, less `OVERLAP_DAYS`, to today.
    """
    result = DatasetResult(CURSOR)
    cursor = None if restart else repo.get_history_cursor(CURSOR)
    latest: Optional[ET.Element] = None
    if cursor and cursor.get("position"):
        start = date.fromisoformat(cursor["position"]) - timedelta(days=OVERLAP_DAYS)
        if since is not None:
            start = max(start, since)
        while start <= today:
            try:
                latest, end = _fetch_until(fetch, start, min(start + timedelta(days=WINDOW_DAYS - 1), today))
            except StatementUnavailable:
                if latest is None:
                    raise
                break  # the days left have no statement yet (a weekend)
            _save(repo, latest, result)
            logger.info("%s %s..%s read", CURSOR, start, end)
            start = end + timedelta(days=1)
    else:
        end = today
        while since is None or end >= since:
            start = end - timedelta(days=WINDOW_DAYS - 1)
            if since is not None:
                start = max(start, since)
            try:
                report, end = _fetch_until(fetch, start, end)
            except StatementUnavailable:
                if latest is None:
                    raise
                logger.warning("%s: IBKR has no statement up to %s although the account held money then; "
                               "the history before it is not stored (run the history CLI with --restart to "
                               "try again)", CURSOR, end)
                break
            latest = latest if latest is not None else report
            _save(repo, report, result)
            logger.info("%s %s..%s read", CURSOR, start, end)
            if _starts_empty(report):
                break
            end = start - timedelta(days=1)
    repo.move_history_cursor(CURSOR, today.isoformat())
    return HistoryRun(result, latest)


# --- Reading the stored records -------------------------------------------------------------

def stored(repo: SQLiteRepository, dataset: str) -> list[dict]:
    """One stored dataset's rows, oldest first."""
    return [json.loads(r["payload"]) for r in repo.list_history_records(SOURCE, dataset)]


@dataclass(frozen=True)
class NavDay:
    day: str  # "2026-11-30"
    value: float  # in `currency`, the account's base currency
    currency: str


def nav_days(rows: list[dict]) -> list[NavDay]:
    """The account's value on every reported day, summed across accounts (they share one base currency).

    Oldest first; days before the account held anything (a zero total) are left out.
    """
    totals: dict[str, float] = {}
    currency: dict[str, str] = {}
    for row in rows:
        day = flex_day(row.get("reportDate"))
        if day is None or not row.get("total"):
            continue
        totals[day] = totals.get(day, 0.0) + float(row["total"])
        currency[day] = row.get("currency") or currency.get(day) or ""
    return [NavDay(d, totals[d], currency[d]) for d in sorted(totals) if abs(totals[d]) >= EMPTY]


def value_on(nav: list[NavDay], day: str) -> NavDay:
    """The last value IBKR reported on or before `day`, which must not be before the first."""
    return next(n for n in reversed(nav) if n.day <= day)


@dataclass(frozen=True)
class Deposit:
    day: str
    amount: float  # in the account's base currency; negative: taken out


def deposits(cash_rows: list[dict]) -> list[Deposit]:
    """Money put into the account or taken out of it, oldest first."""
    found = []
    for row in cash_rows:
        if row.get("type") not in DEPOSITS_WITHDRAWALS:
            continue
        day = flex_day(row.get("dateTime") or row.get("reportDate"))
        if day is None:
            continue
        found.append(Deposit(day, float(row.get("amount") or 0) * float(row.get("fxRateToBase") or 1)))
    return sorted(found, key=lambda d: d.day)
