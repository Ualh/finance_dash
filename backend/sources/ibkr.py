"""Interactive Brokers: the account read from the Flex Web Service, and the daily sync.

A Flex token is a reporting-only credential (it cannot trade or move money), created
in Client Portal under Performance & Reports > Flex Queries > Flex Web Service
Configuration, next to an Activity Flex Query. The query needs the sections "Net Asset
Value (NAV) in Base", "Open Positions", "Trades", "Prior Period Positions", "Cash
Transactions" and "Transfers" (`backend.history.ibkr` says what each is for). Two calls
fetch a report:

1. `SendRequest?t=<token>&q=<queryId>&v=3` returns a ReferenceCode. With `fd`/`td`
   (yyyyMMdd) the report covers those days instead of the query's saved period; IBKR
   refuses a range over 366 days (error 1023), and a range wholly before the account
   opened (error 1003, "Statement is not available").
2. `GetStatement?t=<token>&q=<referenceCode>&v=3` returns the report XML, or error
   1019 ("statement generation in progress") while it is still being built.

Error 1018 means too many requests from this token (one a second and ten a minute are allowed): the call waits and
tries again. Error 1004 ("Statement is incomplete at this time") means the day's statement is not finished, which some
mornings is so at the hour of the sync: the report is requested anew up to `INCOMPLETE_RETRIES` times, half a minute
apart, so the one report a daily sync reads holds the other accounts up for a minute and a half at most, well inside
the five minutes the timer gives the sync. Then `StatementNotReady` ends the sync of this account, which keeps its last
value and date.
Error codes: https://www.ibkrguides.com/clientportal/performanceandstatements/flex3error.htm
Flex data is end of previous business day, which is fine for a daily sync.
"""
from __future__ import annotations

import logging
import os
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from typing import Callable, Optional

import requests

from backend.database import SQLiteRepository
from backend.fx.service import FrankfurterClient, convert_to_chf
from backend.history.engine import DatasetResult
from backend.history.ibkr import StatementUnavailable, fetch_history
from backend.history.reconstruct import rebuild_ibkr

logger = logging.getLogger(__name__)

FLEX_BASE = "https://ndcdyn.interactivebrokers.com/AccountManagement/FlexWebService"
SOURCE = "ibkr"
IN_PROGRESS_CODES = {"1019"}
TOO_MANY_REQUESTS = "1018"
NOT_AVAILABLE = "1003"
INCOMPLETE = "1004"
POLL_ATTEMPTS = 10
POLL_SECONDS = 5.0
# How long to wait before asking again after IBKR said the token made too many requests.
SLOW_DOWN_SECONDS = 15.0
# How many more times a statement IBKR has not finished is requested, and how long to wait before each.
INCOMPLETE_RETRIES = 3
INCOMPLETE_SECONDS = 30.0


class StatementNotReady(RuntimeError):
    """IBKR has not finished putting the statement together; it will later."""


def _credentials() -> tuple[str, str]:
    return os.environ.get("IBKR_FLEX_TOKEN", "").strip(), os.environ.get("IBKR_FLEX_QUERY_ID", "").strip()


def is_configured() -> bool:
    token, query_id = _credentials()
    return bool(token and query_id)


def _call(endpoint: str, token: str, q: str, extra: Optional[dict] = None) -> ET.Element:
    # IBKR rejects requests without a User-Agent; the token never goes to the logs.
    # Errors are re-raised without the request URL, which carries the token; a network error keeps its kind,
    # which the sync turns into a plain reason.
    try:
        resp = requests.get(
            f"{FLEX_BASE}/{endpoint}",
            params={"t": token, "q": q, "v": "3", **(extra or {})},
            headers={"User-Agent": "finance_dash/1.0"},
            timeout=30,
        )
    except requests.RequestException as exc:
        raise type(exc)(f"IBKR Flex {endpoint} unreachable ({type(exc).__name__})") from None
    if resp.status_code >= 400:
        raise RuntimeError(f"IBKR Flex {endpoint} returned HTTP {resp.status_code}")
    return ET.fromstring(resp.content)


def _flex_error(root: ET.Element) -> Optional[tuple[str, str]]:
    if root.tag != "FlexStatementResponse":
        return None
    status = (root.findtext("Status") or "").strip()
    if status == "Success":
        return None
    return (root.findtext("ErrorCode") or "").strip(), (root.findtext("ErrorMessage") or status).strip()


def _send_request(token: str, query_id: str, period: Optional[tuple[date, date]],
                  sleep: Callable[[float], None]) -> str:
    extra = {"fd": period[0].strftime("%Y%m%d"), "td": period[1].strftime("%Y%m%d")} if period else None
    for attempt in range(POLL_ATTEMPTS):
        sent = _call("SendRequest", token, query_id, extra)
        error = _flex_error(sent)
        if error is None:
            return (sent.findtext("ReferenceCode") or "").strip()
        if error[0] == NOT_AVAILABLE:
            raise StatementUnavailable(f"IBKR Flex has no statement for these days ({error[0]}): {error[1]}")
        if error[0] == INCOMPLETE:
            raise StatementNotReady(f"IBKR Flex SendRequest: {error[1]}")
        if error[0] != TOO_MANY_REQUESTS:
            raise RuntimeError(f"IBKR Flex SendRequest failed ({error[0]}): {error[1]}")
        if attempt < POLL_ATTEMPTS - 1:
            sleep(SLOW_DOWN_SECONDS)
    raise RuntimeError("IBKR Flex kept answering that the token made too many requests")


def fetch_statement(sleep: Callable[[float], None] = time.sleep,
                    period: Optional[tuple[date, date]] = None) -> ET.Element:
    """The query's report: for its saved period, or for the days `period` names (first, last)."""
    token, query_id = _credentials()
    if not token or not query_id:
        raise RuntimeError("IBKR_FLEX_TOKEN and IBKR_FLEX_QUERY_ID must be set in environment")

    for _ in range(INCOMPLETE_RETRIES):
        try:
            return _request_statement(token, query_id, period, sleep)
        except StatementNotReady as exc:
            logger.info("%s Asking again in %.0f s", exc, INCOMPLETE_SECONDS)
            sleep(INCOMPLETE_SECONDS)
    return _request_statement(token, query_id, period, sleep)


def _request_statement(token: str, query_id: str, period: Optional[tuple[date, date]],
                       sleep: Callable[[float], None]) -> ET.Element:
    reference = _send_request(token, query_id, period, sleep)

    for attempt in range(POLL_ATTEMPTS):
        report = _call("GetStatement", token, reference)
        error = _flex_error(report)
        if error is None:
            return report
        if error[0] == INCOMPLETE:
            raise StatementNotReady(f"IBKR Flex GetStatement: {error[1]}")
        if error[0] not in IN_PROGRESS_CODES | {TOO_MANY_REQUESTS}:
            raise RuntimeError(f"IBKR Flex GetStatement failed ({error[0]}): {error[1]}")
        if attempt < POLL_ATTEMPTS - 1:
            sleep(SLOW_DOWN_SECONDS if error[0] == TOO_MANY_REQUESTS else POLL_SECONDS)
    raise RuntimeError("IBKR Flex statement still not ready after polling")


def parse_net_asset_value(report: ET.Element) -> list[dict]:
    """One `{"account", "currency", "value"}` per account in the Flex report."""
    accounts = []
    for statement in report.iter("FlexStatement"):
        account = statement.get("accountId") or "IBKR"
        info = statement.find("AccountInformation")
        base_currency = info.get("currency") if info is not None else None

        value = currency = None
        summaries = [e for e in statement.iter("EquitySummaryByReportDateInBase") if e.get("total")]
        if summaries:
            latest = max(summaries, key=lambda e: e.get("reportDate", ""))
            value, currency = float(latest.get("total")), latest.get("currency")
        else:
            nav = statement.find(".//ChangeInNAV")
            if nav is not None and nav.get("endingValue"):
                value, currency = float(nav.get("endingValue")), nav.get("currency")
        if value is None:
            raise RuntimeError(
                "IBKR Flex report has no 'Net Asset Value (NAV) in Base' or 'Change in NAV' section; "
                "add one to the Flex Query"
            )
        currency = currency or base_currency
        if not currency:
            raise RuntimeError("IBKR Flex report does not say which currency the NAV is in")
        accounts.append({"account": account, "currency": currency, "value": value})
    if not accounts:
        raise RuntimeError("IBKR Flex report contains no FlexStatement")
    return accounts


CATEGORIES = {"STK": "Stock", "OPT": "Option", "FUT": "Future", "BOND": "Bond", "FUND": "Fund", "CASH": "Forex"}


def parse_positions(report: ET.Element) -> list[dict]:
    """Each stock in the report's Open Positions: what it is, how many, and its worth in base currency."""
    positions = []
    for row in report.iter("OpenPosition"):
        if row.get("levelOfDetail", "SUMMARY") != "SUMMARY":
            continue
        category = row.get("assetCategory") or ""
        positions.append({
            "conid": row.get("conid") or row.get("symbol"),
            "symbol": row.get("symbol") or "",
            "name": row.get("description") or row.get("symbol") or "",
            "category": "ETF" if row.get("subCategory") == "ETF" else CATEGORIES.get(category, category),
            "currency": row.get("currency") or "",
            "quantity": float(row.get("position") or 0),
            "worth_base": float(row.get("positionValue") or 0) * float(row.get("fxRateToBase") or 1),
        })
    return positions


def _today() -> date:
    return datetime.now(timezone.utc).date()


def backfill_ibkr(repo: SQLiteRepository, since_ms: Optional[int] = None, restart: bool = False,
                  sleep: Callable[[float], None] = time.sleep, today: Optional[date] = None) -> list[DatasetResult]:
    """Store every Flex report not stored yet (`backend.history.ibkr`), for the history CLI."""
    since = datetime.fromtimestamp(since_ms / 1000, tz=timezone.utc).date() if since_ms is not None else None
    run = fetch_history(repo, lambda period: fetch_statement(sleep, period), today or _today(), since, restart)
    return [run.result]


def sync_ibkr(repo: SQLiteRepository, fx_client: Optional[FrankfurterClient] = None,
              sleep: Callable[[float], None] = time.sleep, today: Optional[date] = None) -> int:
    """Read the days not stored yet (all of them, the first time), then refresh the account from the latest.

    The account's value and each stock held come from the report that reaches today; the account's
    past month ends are rebuilt from the stored daily values (`rebuild_ibkr`).
    """
    today = today or _today()
    report = fetch_history(repo, lambda period: fetch_statement(sleep, period), today).latest
    if report is None:
        raise RuntimeError("IBKR Flex returned no report")
    accounts = parse_net_asset_value(report)
    holdings = []
    for acc in accounts:
        conv = convert_to_chf(repo, acc["value"], acc["currency"], fx_client)
        holdings.append({
            "label": "IBKR" if len(accounts) == 1 else f"IBKR {acc['account']}",
            "asset_class": "stock",
            "value_chf": conv["amount_chf"],
            "native_amount": acc["value"],
            "native_currency": acc["currency"],
        })
    repo.replace_source_holdings(SOURCE, "api", holdings)

    base_in_chf = convert_to_chf(repo, 1.0, accounts[0]["currency"], fx_client)["rate"]
    positions = parse_positions(report)
    for position in positions:
        position["worth_chf"] = round(position.pop("worth_base") * base_in_chf, 2)
    repo.replace_stock_positions(positions)
    rebuild_ibkr(repo, today=today)
    return len(holdings)
