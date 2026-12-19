"""KuCoin history: its ledger, walked one day per request, and what it says the account held.

`GET /api/v1/accounts/ledgers` lists every change to a coin's balance in the Spot-side accounts (main, trade, margin),
at most one day per request and 500 rows a page (a full page splits the day in two). `load_ledger` walks it once,
from `LEDGER_SINCE` (or a later stored position) to now (`python -m backend.kucoin_history`), and stores each row once
under KuCoin's own id in `history_records` (source `kucoin`, dataset `ledgers`), so a run that stops resumes and a run
again stores nothing twice.

KuCoin's rows give no usable balance (their `balance` field is deprecated and reads "0"), so no row can be checked
against the one before it. The balances are replayed from the empty account instead: `amount` is the whole change,
fee included, in or out as `direction` says. The replay is proven whole by the closing check: what it says each
account holds after the last row must equal what KuCoin reports it holds when the walk ends, to the eighth decimal or
to less than a cent's worth (KuCoin keeps balances to fewer decimals than its rows' amounts add up to). Only then is the ledger
marked whole (the `kucoin.ledger` cursor, at the time it was read up to). A replay that takes a coin below zero fails
too: an account older than `LEDGER_SINCE` can end at what KuCoin holds after spending what it held before. A row
missing, an account the ledger does not cover (futures, high-frequency) or an older account all fail the check, and the
past stays a gap. A later run that fails it unmarks the ledger, so the past is a gap again until the check holds.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from itertools import groupby
from typing import Callable, Optional

from backend.assets import RENAMED
from backend.database import SQLiteRepository
from backend.history.balances import ROUNDING, Entry, held_on
from backend.history.engine import (
    MS_PER_DAY,
    WindowedDataset,
    date_to_ms,
    ms_to_iso,
    paced,
    run_dataset,
)

SOURCE = "kucoin"
LEDGERS = "/api/v1/accounts/ledgers"
DATASET = "ledgers"
WHOLE = "kucoin.ledger"  # the cursor whose position is the time, in ms, up to which the ledger is stored and checked
LEDGER_SINCE = "2024-01-01"  # the first day walked unless another is asked for
PAGE = 500
# KuCoin weighs a ledger request 2 against 2,000 every 30 seconds for the key; ten a second stays well inside.
MIN_INTERVAL = 0.1
INCOMING = "in"
# KuCoin keeps a balance to fewer decimals than the sum of its rows' amounts: a coin's replay can differ from what KuCoin
# holds by a few hundred-millionths. A difference worth less than this, in USD, is that rounding, not a row missing.
ROUNDING_USD = 0.01
ACCOUNT_NAMES = {"main": "Main", "trade": "Trade", "margin": "Margin", "trade_hf": "High-frequency"}

Get = Callable[[str, str], dict]
Holdings = dict[str, dict[str, float]]  # account name -> coin -> quantity, as the sync reads them
UsdPrice = Callable[[str], Optional[float]]  # a coin's price in USD now, None when no pair quotes it


class LedgerError(ValueError):
    """The ledger cannot be rebuilt from: a row is not what KuCoin describes, or the replay does not reach what
    KuCoin holds."""


def ledger_dataset(get: Get, since: str = LEDGER_SINCE) -> WindowedDataset:
    def fetch(start_ms: int, end_ms: int) -> list[dict]:
        return get(LEDGERS, f"startAt={start_ms}&endAt={end_ms}&pageSize={PAGE}&currentPage=1")["items"]

    return WindowedDataset(SOURCE, DATASET, fetch, lambda row: row["id"], lambda row: row["createdAt"],
                           window_ms=MS_PER_DAY, earliest_ms=date_to_ms(since), page_size=PAGE)


# --- What the ledger says was held ------------------------------------------------------------

def account_name(account_type: str) -> str:
    """The name the app gives a KuCoin account type ("trade", or "TRADE" as the ledger writes it): one it does not know
    is still named, by its type."""
    kind = account_type.lower()
    return ACCOUNT_NAMES.get(kind, kind.replace("_", " ").title())


def _coin(currency: str) -> str:
    return RENAMED.get(currency.upper(), currency.upper())


def _change(row: dict) -> Decimal:
    try:
        amount = Decimal(str(row["amount"]))
    except (KeyError, InvalidOperation):
        raise LedgerError(f"ledger row {row.get('id', '?')}: amount {row.get('amount')!r} is not a number") from None
    if not amount.is_finite() or amount < 0 or row.get("direction") not in ("in", "out"):
        raise LedgerError(f"ledger row {row.get('id', '?')}: not a change KuCoin describes")
    return amount if row["direction"] == INCOMING else -amount


def replayed(rows: list[dict]) -> list[Entry]:
    """The ledger's rows (as KuCoin serves them) as balances replayed from the empty account, oldest first."""
    held: dict[tuple[str, str], Decimal] = {}
    entries = []
    for row in sorted(rows, key=lambda row: (int(row["createdAt"]), str(row["id"]))):
        account, coin, change = account_name(row["accountType"]), _coin(row["currency"]), _change(row)
        balance = held.get((account, coin), Decimal(0)) + change
        held[(account, coin)] = balance
        entries.append(Entry(ms_to_iso(int(row["createdAt"])), account, row.get("bizType") or "", coin, change, balance))
    return entries


def _rounding(coin: str, difference: float, usd_price: UsdPrice) -> bool:
    if difference <= float(ROUNDING):
        return True
    price = usd_price(coin)
    return price is not None and difference * price < ROUNDING_USD


def overdrawn(entries: list[Entry]) -> list[str]:
    """Where the replay takes a coin below zero, one line per account and coin: coins were held before the first row
    walked, or a row is missing. A balance counts once every row of its moment is in, since KuCoin may list the coin
    leaving before it arrives within one moment."""
    below: dict[tuple[str, str], Entry] = {}
    for _, moment in groupby(entries, key=lambda entry: entry.at):
        after = {(entry.account, entry.coin): entry for entry in moment}
        for key, entry in after.items():
            if entry.balance < -ROUNDING:
                below.setdefault(key, entry)
    return [f"{account} {coin}: the ledger takes it below zero on {entry.day}"
            for (account, coin), entry in sorted(below.items())]


def closing_differences(entries: list[Entry], holdings: Holdings, usd_price: UsdPrice) -> list[str]:
    """Where the replay after its last row differs from what KuCoin holds by more than rounding, one line per account
    and coin."""
    replay = {key: float(quantity) for key, quantity in held_on(entries).items()}
    actual = {(account, _coin(coin)): quantity for account, coins in holdings.items() for coin, quantity in coins.items()}
    return [f"{account} {coin}: the ledger gives {replay.get((account, coin), 0.0):.8f}, "
            f"KuCoin holds {actual.get((account, coin), 0.0):.8f}"
            for account, coin in sorted(set(replay) | set(actual))
            if not _rounding(coin, abs(replay.get((account, coin), 0.0) - actual.get((account, coin), 0.0)), usd_price)]


@dataclass
class Loaded:
    """What `load_ledger` did: one line per step, and whether the ledger is now stored and checked."""

    lines: list[str] = field(default_factory=list)
    whole: bool = False


def _stored_rows(repo: SQLiteRepository) -> list[dict]:
    return [json.loads(record["payload"]) for record in repo.list_history_records(SOURCE, DATASET)]


def load_ledger(repo: SQLiteRepository, get: Get, holdings: Callable[[], Holdings], prices: Callable[[], UsdPrice],
                since: Optional[str] = None, sleep: Optional[Callable[[float], None]] = None,
                now_ms: Optional[int] = None) -> Loaded:
    """Walk the ledger day by day up to now and store it, then mark it whole if replaying it from the empty account
    never takes a coin below zero and gives what KuCoin holds (`holdings`, read after the walk), but for differences
    `prices` values at less than ROUNDING_USD. `since` walks again from that day. LedgerError when it does not."""
    read_at = now_ms if now_ms is not None else int(time.time() * 1000)
    done = Loaded()
    walked = run_dataset(repo, ledger_dataset(paced(get, MIN_INTERVAL, sleep or time.sleep), since or LEDGER_SINCE),
                         now_ms=read_at, restart=since is not None)
    done.lines.append(walked.line())
    if walked.status != "ok":
        return done
    entries = replayed(_stored_rows(repo))
    differences = overdrawn(entries) + closing_differences(entries, holdings(), prices())
    if differences:
        note = "the ledger does not replay to what KuCoin holds: " + "; ".join(differences)
        repo.set_history_cursor_status(WHOLE, "error", note)
        raise LedgerError(note)
    repo.move_history_cursor(WHOLE, str(read_at))
    done.whole = True
    done.lines.append(f"ledger whole and checked up to {ms_to_iso(read_at)[:10]}: {len(entries)} rows replay to what "
                      "KuCoin holds")
    return done


@dataclass(frozen=True)
class Ledger:
    """Every balance the ledger gives, in each account, oldest first, and the last day it is whole for."""

    entries: list[Entry]
    whole_until: str


def stored_ledger(repo: SQLiteRepository) -> Optional[Ledger]:
    """The ledger, when it is stored and checked (`load_ledger`) and has a row; None otherwise."""
    mark = repo.get_history_cursor(WHOLE)
    if not mark or mark["status"] != "ok" or not mark.get("position"):
        return None
    entries = replayed(_stored_rows(repo))
    return Ledger(entries, ms_to_iso(int(mark["position"]))[:10]) if entries else None
