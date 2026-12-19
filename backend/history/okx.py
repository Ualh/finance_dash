"""OKX history: the money put into the account, and the bills its past is rebuilt from.

`GET /api/v5/asset/deposit-history` and `GET /api/v5/asset/withdrawal-history` list newest first, 100 a page, each
page asking for the records older than the last one's time (`after`). Rows are keyed by OKX's own ids (`depId`,
`wdId`), so reading them again never stores one twice. They are the money put into the account: its profit is what
it is worth less that (`backend.flows`). The sync reads them every day.

The bills are every change to a coin's balance in the funding or the trading account, each with the balance after
it. `load_bills` reads them once, from the quarter of the account's first funding bill to now
(`python -m backend.okx_history`):

- **Funding** (`GET /api/v5/asset/bills-history`): every bill since February 2021, newest first, 100 a page, each
  page asking for the bills older than the last one's id.
- **Trading, the last three months** (`GET /api/v5/account/bills-archive`), the same way, from the first day of the
  current quarter.
- **Trading, each quarter before**: a file OKX prepares when asked (`POST /api/v5/account/bills-history-archive` with
  the year and the quarter, the one request to OKX that is not a GET), whose link the same path gives by GET once it
  is ready, usually within two hours. The link is downloaded without the key. OKX takes twelve such requests a day
  and keeps a file for thirty days, so a quarter already asked for is not asked for again.

Every bill is stored once, under OKX's own id (`billId`), in `history_records` (source `okx`, datasets
`funding_bills` and `trading_bills`); a quarter's file, once stored, is not read again. Before the bills are
marked whole (the `okx.bills` cursor, at the time they were read up to), each coin's balance in each account must
follow from its bill before (`backend.history.balances`), so bills missing are found rather than rebuilt from.

What the bills say the account held (`ledger`): each coin's balance in each account, and in each isolated margin
position (its position-level balance), after its last bill by then. Coins moved into Simple Earn or on-chain staking
leave the funding account's balance but are still held: they are counted as an `Earn` account, and what comes back
beyond what went in is an undated reward (`backend.history.earn`).
A move into any other product the bills cannot follow refuses the bills, naming its type, instead of losing it.
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import time
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Callable, Optional

import requests

from backend.assets import RENAMED
from backend.database import SQLiteRepository
from backend.history.balances import Entry, check_balances
from backend.history.earn import EarnPositions, UndatedReward
from backend.history.engine import (
    CursorDataset,
    DatasetResult,
    Pacer,
    date_to_ms,
    ms_to_iso,
    run_dataset,
    with_rate_limit_retry,
)

SOURCE = "okx"
DEPOSIT_HISTORY = "/api/v5/asset/deposit-history"
WITHDRAWAL_HISTORY = "/api/v5/asset/withdrawal-history"
FUNDING_BILLS = "/api/v5/asset/bills-history"
TRADING_BILLS = "/api/v5/account/bills-archive"
BILLS_ARCHIVE = "/api/v5/account/bills-history-archive"
HISTORY_PATHS = frozenset({DEPOSIT_HISTORY, WITHDRAWAL_HISTORY, FUNDING_BILLS, TRADING_BILLS, BILLS_ARCHIVE})
DEPOSITS, WITHDRAWALS = "deposits", "withdrawals"
FUNDING_DATASET, TRADING_DATASET = "funding_bills", "trading_bills"
FUNDING, TRADING, EARN = "Funding", "Trading", "Earn"
WHOLE = "okx.bills"  # the cursor whose position is the time, in ms, up to which every bill is stored and checked
QUARTERS = ("Q1", "Q2", "Q3", "Q4")
FIRST_ARCHIVE_YEAR = 2021  # OKX keeps bills from February 2021
PAGE = 100
MIN_INTERVAL = 0.5
FUNDING_INTERVAL = 1.0  # OKX serves the funding bills once a second
POLL_INTERVAL = 300.0
APPLICATIONS_PER_DAY = 12  # OKX's limit on asking for files; a longer past is asked for over several days  # seconds between two looks at files OKX is still preparing
NOT_APPLIED = "51604"  # OKX's answer for the link of a quarter nobody asked a file for
READY, FAILED = "finished", "failed"
ARCHIVE_COLUMNS = ("billId", "ts", "ccy", "balChg", "bal")
BILL_FIELDS = (*ARCHIVE_COLUMNS, "type", "subType", "instId", "posBalChg", "posBal")

# Funding bill types that move coins into and out of a product they are still held in: Simple Earn flexible
# (75, 76) and on-chain earn and staking (80, 82).
EARN_MOVES = frozenset({"75", "76", "80", "82"})
# Funding bill types that move coins into or out of a product the bills cannot follow (Jumpstart, ETH, SOL and BTC
# staking, Dual Investment, loans' collateral, Price Lock, Shark Fin, Snowball, Seagull, fixed Simple Earn, OKUSD).
OTHER_PRODUCT_MOVES = frozenset({
    "78", "124", "137", "138", "160", "161", "163", "175", "177", "178", "180", "202", "203", "205", "207", "208", "210",
    "212", "215", "225", "226", "228", "240", "241", "249", "250", "252", "304", "305", "306", "329", "331", "332",
    "339", "340", "341", "342", "348", "349", "509", "511",
})

Get = Callable[[str, str], list]
Apply = Callable[[int, str], dict]
Download = Callable[[str], bytes]


class BillsError(ValueError):
    """The bills cannot be rebuilt from: a file is not what OKX describes, a bill is missing, or a product is not
    followed."""


# --- Deposits and withdrawals ----------------------------------------------------------------

def _listing(get: Get, name: str, path: str, id_field: str) -> CursorDataset:
    def fetch(cursor: Optional[str]) -> list[dict]:
        return get(path, f"limit={PAGE}" + (f"&after={cursor}" if cursor else ""))

    return CursorDataset(SOURCE, name, fetch, lambda row: row["ts"], lambda row: row[id_field], lambda row: row["ts"], PAGE)


def _paced(get: Get, interval: float, sleep: Callable[[float], None]) -> Get:
    pacer = Pacer(interval, sleep=sleep)

    def paced(path: str, query: str) -> list:
        pacer.wait()
        return with_rate_limit_retry(lambda: get(path, query), sleep=sleep)

    return paced


def refresh(repo: SQLiteRepository, get: Get, sleep: Callable[[float], None] = time.sleep) -> list[DatasetResult]:
    """Store every deposit and withdrawal OKX serves that is not stored yet."""
    paced = _paced(get, MIN_INTERVAL, sleep)
    return [run_dataset(repo, ds) for ds in (_listing(paced, DEPOSITS, DEPOSIT_HISTORY, "depId"),
                                             _listing(paced, WITHDRAWALS, WITHDRAWAL_HISTORY, "wdId"))]


# --- Bills -----------------------------------------------------------------------------------

def _bill(row: dict) -> dict:
    """The part of a bill the past is rebuilt from, alike whether OKX served it or wrote it in a file (which puts a
    quote before its long numbers, so a spreadsheet keeps them as written)."""
    return {key: str(row.get(key) or "").strip().lstrip("'") for key in BILL_FIELDS}


def _records(rows: list[dict]) -> list[dict]:
    return [{"record_id": bill["billId"], "occurred_at": ms_to_iso(int(bill["ts"])),
             "payload": json.dumps(bill, sort_keys=True)} for bill in map(_bill, rows)]


def _funding_bills(get: Get) -> CursorDataset:
    def fetch(cursor: Optional[str]) -> list[dict]:
        return get(FUNDING_BILLS, f"limit={PAGE}&pagingType=2" + (f"&after={cursor}" if cursor else ""))

    return CursorDataset(SOURCE, FUNDING_DATASET, fetch, lambda row: row["billId"], lambda row: row["billId"],
                         lambda row: row["ts"], PAGE)


def _recent_trading_bills(get: Get, begin_ms: int) -> list[dict]:
    """The trading account's bills from `begin_ms` on, newest first: OKX serves its last three months."""
    rows: list[dict] = []
    while True:
        cursor = f"&after={rows[-1]['billId']}" if rows else ""
        page = get(TRADING_BILLS, f"limit={PAGE}&begin={begin_ms}{cursor}")
        rows += page
        if len(page) < PAGE:
            return rows


def quarter_of(day: date) -> tuple[int, str]:
    return day.year, QUARTERS[(day.month - 1) // 3]


def quarter_start(year: int, quarter: str) -> date:
    return date(year, QUARTERS.index(quarter) * 3 + 1, 1)


def ended_quarters(first: date, today: date) -> list[tuple[int, str]]:
    """Every quarter from `first`'s to the one before `today`'s: the ones OKX keeps a file of."""
    quarters, current = [], quarter_of(today)
    year, quarter = quarter_of(first)
    while (year, QUARTERS.index(quarter)) < (current[0], QUARTERS.index(current[1])):
        quarters.append((year, quarter))
        year, quarter = (year + 1, QUARTERS[0]) if quarter == QUARTERS[-1] else (year, QUARTERS[QUARTERS.index(quarter) + 1])
    return quarters


def _quarter_key(year: int, quarter: str) -> str:
    return f"{SOURCE}.{TRADING_DATASET}.{year}{quarter}"


def read_archive_file(content: bytes) -> list[dict]:
    """The bills of one quarter's file: a CSV, zipped or gzipped as OKX sends it; BillsError when it is not one."""
    if zipfile.is_zipfile(io.BytesIO(content)):
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = [name for name in archive.namelist() if name.lower().endswith(".csv")]
            if len(names) != 1:
                raise BillsError("OKX's file should hold one CSV of bills")
            content = archive.read(names[0])
    elif content[:2] == b"\x1f\x8b":
        content = gzip.decompress(content)
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
    missing = [column for column in ARCHIVE_COLUMNS if column not in (reader.fieldnames or [])]
    if missing:
        raise BillsError(f"OKX's file of bills has no {', '.join(missing)} column")
    bills = [_bill(row) for row in reader if any((value or "").strip() for value in row.values())]
    for bill in bills:
        if not bill["ts"].isdigit() or not bill["billId"].isdigit() or not bill["ccy"]:
            raise BillsError(f"bill {bill['billId'] or '?'} has no time, id or coin OKX describes")
        _balances(bill)
    return bills


@dataclass
class Loaded:
    """What `load_bills` did: one line per step, and whether every bill is now stored and checked."""

    lines: list[str] = field(default_factory=list)
    whole: bool = False


def _archived_quarters(repo: SQLiteRepository, get: Get, apply: Apply, download: Download, quarters: list,
                       wait_s: float, sleep: Callable[[float], None], done: Loaded) -> list[tuple[int, str]]:
    """Store each quarter's file, asking OKX for it first when needed (at most APPLICATIONS_PER_DAY a run), looking
    again every POLL_INTERVAL seconds for up to `wait_s`; returns the quarters still not stored."""
    pending = [q for q in quarters if repo.get_history_cursor(_quarter_key(*q)) is None]
    applied: set[tuple[int, str]] = set()
    for look in range(1 + int(wait_s // POLL_INTERVAL)):
        if look:
            sleep(POLL_INTERVAL)
        for year, quarter in list(pending):
            links = _archive_links(get, year, quarter)
            state = links[0].get("state") if links else None
            if state == READY and links[0].get("fileHref"):
                bills = read_archive_file(download(links[0]["fileHref"]))
                repo.save_history_batch(SOURCE, TRADING_DATASET, _records(bills), _quarter_key(year, quarter), READY)
                done.lines.append(f"trading bills of {year} {quarter}: {len(bills)} stored")
                pending.remove((year, quarter))
            elif (state is None or state == FAILED) and (year, quarter) not in applied \
                    and len(applied) < APPLICATIONS_PER_DAY:
                apply(year, quarter)
                applied.add((year, quarter))
                done.lines.append(f"trading bills of {year} {quarter}: asked OKX to prepare the file")
        if not pending:
            break
    return pending


def _archive_links(get: Get, year: int, quarter: str) -> list[dict]:
    try:
        return get(BILLS_ARCHIVE, f"year={year}&quarter={quarter}")
    except requests.HTTPError as exc:
        if getattr(exc, "code", None) == NOT_APPLIED:
            return []
        raise


def load_bills(repo: SQLiteRepository, get: Get, apply: Apply, download: Download, wait_s: float = 0.0,
               sleep: Optional[Callable[[float], None]] = None) -> Loaded:
    """Store every bill of both accounts, waiting up to `wait_s` seconds for the files OKX prepares, and mark them
    whole once each balance follows from the one before. BillsError when they cannot be."""
    now, sleep = datetime.now(timezone.utc), sleep or time.sleep
    done = Loaded()
    funding = run_dataset(repo, _funding_bills(_paced(get, FUNDING_INTERVAL, sleep)))
    done.lines.append(funding.line())
    if funding.status != "ok":
        return done
    stored = repo.list_history_records(SOURCE, FUNDING_DATASET)
    if not stored:
        done.lines.append("OKX's funding account has no bill: nothing to rebuild from")
        return done
    first = date.fromisoformat(stored[0]["occurred_at"][:10])
    paced = _paced(get, MIN_INTERVAL, sleep)
    pending = _archived_quarters(repo, paced, apply, download, ended_quarters(first, now.date()), wait_s, sleep, done)
    if pending:
        waiting = ", ".join(f"{year} {quarter}" for year, quarter in pending)
        done.lines.append(f"OKX is still preparing the trading bills of {waiting}: run this again later; "
                          "a quarter already asked for is not asked for again")
        return done
    read_at = int(now.timestamp() * 1000)
    begin = max(date_to_ms(quarter_start(*quarter_of(now.date())).isoformat()), date_to_ms(first.isoformat()))
    recent = _recent_trading_bills(paced, begin)
    repo.save_history_batch(SOURCE, TRADING_DATASET, _records(recent))
    done.lines.append(f"trading bills since {ms_to_iso(begin)[:10]}: {len(recent)} read")
    try:
        bills = ledger(repo)
        check_balances([e for e in bills.entries if e.account != EARN], "OKX's ledger")
    except ValueError as exc:  # the bills stored now are not whole: a mark of an earlier load no longer holds
        repo.set_history_cursor_status(WHOLE, "error", str(exc))
        raise BillsError(str(exc)) from None
    repo.move_history_cursor(WHOLE, str(read_at))
    done.whole = True
    done.lines.append(f"bills whole and checked up to {ms_to_iso(read_at)[:10]}: {len(bills.entries)} balances")
    return done


# --- What the bills say was held ---------------------------------------------------------------

@dataclass(frozen=True)
class Ledger:
    """Every balance the bills give, in each account, oldest first, and the Earn rewards they show but do not date."""

    entries: list[Entry]
    undated: list[UndatedReward]
    whole_until: Optional[str] = None  # the last day every bill is stored and checked for; None: not yet


def _amount(bill: dict, key: str, empty_is_zero: bool = False) -> Decimal:
    text = bill[key] or ("0" if empty_is_zero else "")
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise BillsError(f"bill {bill['billId']}: {key} {bill[key]!r} is not a number") from None
    if not number.is_finite():
        raise BillsError(f"bill {bill['billId']}: {key} {bill[key]!r} is not a number")
    return number


def _balances(bill: dict) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """The change and the balance after it, in the account and in the position the bill is about (zero if none)."""
    return (_amount(bill, "balChg"), _amount(bill, "bal"),
            _amount(bill, "posBalChg", empty_is_zero=True), _amount(bill, "posBal", empty_is_zero=True))


def _stored(repo: SQLiteRepository, dataset: str, account: str) -> list[tuple[str, int, str, dict]]:
    return [(record["occurred_at"], int(record["record_id"]), account, _bill(json.loads(record["payload"])))
            for record in repo.list_history_records(SOURCE, dataset)]


def _coin(ccy: str) -> str:
    """One name per coin: a coin renamed 1:1 (TON became GRAM) keeps its balance, with no bill for the rename."""
    return RENAMED.get(ccy.upper(), ccy.upper())


def ledger(repo: SQLiteRepository) -> Ledger:
    """The stored bills as balances, with the Earn account their moves into and out of Earn make."""
    bills = sorted(_stored(repo, FUNDING_DATASET, FUNDING) + _stored(repo, TRADING_DATASET, TRADING))
    unfollowed = sorted({bill["type"] for _, _, account, bill in bills if account == FUNDING
                         and bill["type"] in OTHER_PRODUCT_MOVES}, key=int)
    if unfollowed:
        raise BillsError(f"OKX's funding bills move coins into products this rebuild does not follow (bill types "
                         f"{', '.join(unfollowed)})")
    entries: list[Entry] = []
    earn = EarnPositions(bills[0][0] if bills else "")
    for at, _, account, bill in bills:
        change, balance, position_change, position = _balances(bill)
        kind, coin = (bill["type"] if account == FUNDING else bill["subType"]), _coin(bill["ccy"])
        entries.append(Entry(at, account, kind, coin, change, balance))
        if position_change or position:
            entries.append(Entry(at, f"{account} {bill['instId']}", kind, coin, position_change, position))
        if account == FUNDING and bill["type"] in EARN_MOVES:
            before = earn.held[coin]
            earn.move(at, coin, change)
            entries.append(Entry(at, EARN, kind, coin, earn.held[coin] - before, earn.held[coin]))
    cursor = repo.get_history_cursor(WHOLE)
    whole_until = ms_to_iso(int(cursor["position"]))[:10] if cursor and cursor.get("position") else None
    return Ledger(entries, earn.undated, whole_until)


def stored_ledger(repo: SQLiteRepository) -> Optional[Ledger]:
    """The bills, when every one is stored and checked (`load_bills`); None otherwise."""
    mark = repo.get_history_cursor(WHOLE)
    bills = ledger(repo) if mark and mark["status"] == "ok" else None
    return bills if bills and bills.entries and bills.whole_until else None
