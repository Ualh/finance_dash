"""What each trading account did, from the records its importer stored: nothing is fetched and no rate is needed.

A trading place is a source with a record flagged as trading (`history_records.trading`). Each one is read by the
reader named for it here; a trading place no reader understands is listed without analytics, never guessed at.
Amounts stay in the account's own currency, as its statement gives them.

Capital.com (`backend.history.capital_com`):

- **Put in and result** come from the funds history, the account's ledger: deposits less withdrawals is what was put
  in, and every other movement is what the trading made (its **result**), so put in plus result is what is left.
- The result is split into **trades** (closed deals), **fees** (rebates: a deal's spread is inside its own result),
  **funding** (overnight swaps) and **other** (corrections and dividend adjustments), each with the movement types in
  it, and summed **by month** from the first movement's month to the last's.
- **Deals** come from the trades history: the closes of one deal (`Trade Id`) are one deal, its result their summed
  `Rpl Converted` (in the account's currency). A deal won when that result is above zero and lost when below, before
  any overnight swap charged on it. Each instrument also carries the swaps and dividends the trades history lists for
  it. A row whose amount is not a number is left out and counted, so the page can say so.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

from backend.database import SQLiteRepository
from backend.freshness import LABELS
from backend.history import capital_com as capital_com_history
from backend.months import next_month

# The parts of the result, each with the ledger's movement types in it; every type the trading made is in one.
TRADES = frozenset({capital_com_history.TRADE})
OTHER = capital_com_history.MADE_BY_TRADING - TRADES - capital_com_history.FEES - capital_com_history.FUNDING
PARTS = (("trades", TRADES), ("fees", capital_com_history.FEES), ("funding", capital_com_history.FUNDING),
         ("other", OTHER))
# The trades history's own amount of each row that is not a close, in the account's currency.
AMOUNT_OF = {capital_com_history.OVERNIGHT_SWAP: "Swap Converted", capital_com_history.DIVIDEND: "Rpl Converted"}


def _cents(amount: float) -> float:
    return round(amount, 2) + 0.0  # never -0.0


@dataclass(frozen=True)
class Deal:
    """One deal of the trades history, closed in one or more closes."""

    trade_id: str
    symbol: str
    name: str
    day: str  # of its last close
    result: float
    closed_out: bool


def _amount(row: dict, field: str) -> Optional[float]:
    try:
        return float(row[field])
    except (KeyError, TypeError, ValueError):
        return None


def _deals(rows: list[dict]) -> tuple[list[Deal], int]:
    """The closed deals, by their last close; and how many closes were left out for an amount that is not a number."""
    closes: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        if row["Status"] == capital_com_history.CLOSED:
            closes[row["Trade Id"]].append(row)
    deals, left_out = [], 0
    for trade_id, parts in closes.items():
        results = [_amount(row, "Rpl Converted") for row in parts]
        if None in results:
            left_out += len(parts)
            continue
        last = max(parts, key=lambda row: capital_com_history.utc_time(row["Timestamp (UTC)"]))
        deals.append(Deal(trade_id, last["Instrument Symbol"], last["Instrument Name"],
                          capital_com_history.utc_time(last["Timestamp (UTC)"])[:10],
                          _cents(sum(results)),
                          any(row["Source"] == capital_com_history.CLOSE_OUT for row in parts)))
    return sorted(deals, key=lambda deal: (deal.day, deal.trade_id)), left_out


def _biggest(deals: Iterable[Deal], pick: Callable) -> Optional[dict]:
    deal = pick(deals, key=lambda d: d.result, default=None)
    return None if deal is None else {"amount": deal.result, "symbol": deal.symbol, "day": deal.day}


def _deal_figures(deals: list[Deal]) -> dict:
    wins = [d for d in deals if d.result > 0]
    losses = [d for d in deals if d.result < 0]
    return {
        "deals": len(deals),
        "wins": len(wins),
        "losses": len(losses),
        "closed_out": sum(1 for d in deals if d.closed_out),
        "result": _cents(sum(d.result for d in deals)),
        "biggest_win": _biggest(wins, max),
        "biggest_loss": _biggest(losses, min),
    }


def _instruments(rows: list[dict], deals: list[Deal]) -> tuple[list[dict], int]:
    """Each instrument's deals, swaps and dividends, the largest net result either way first."""
    names: dict[str, str] = {}
    by_symbol: dict[str, list[Deal]] = defaultdict(list)
    by_status: dict[str, dict[str, float]] = {status: defaultdict(float) for status in AMOUNT_OF}
    left_out = 0
    for deal in deals:
        by_symbol[deal.symbol].append(deal)
        names[deal.symbol] = deal.name
    for row in rows:
        if row["Status"] in AMOUNT_OF:
            amount = _amount(row, AMOUNT_OF[row["Status"]])
            if amount is None:
                left_out += 1
                continue
            by_status[row["Status"]][row["Instrument Symbol"]] += amount
            names.setdefault(row["Instrument Symbol"], row["Instrument Name"])
    instruments = []
    for symbol, name in names.items():
        figures = _deal_figures(by_symbol[symbol])
        swaps = _cents(by_status[capital_com_history.OVERNIGHT_SWAP][symbol])
        dividends = _cents(by_status[capital_com_history.DIVIDEND][symbol])
        instruments.append({"symbol": symbol, "name": name, **figures, "swaps": swaps, "dividends": dividends,
                            "net": _cents(figures["result"] + swaps + dividends)})
    return sorted(instruments, key=lambda i: (-abs(i["net"]), i["symbol"])), left_out


def _months(ledger: list[capital_com_history.Movement]) -> list[dict]:
    """Every month from the first movement's to the last's: what the trading made in it, and in all until its end."""
    made: dict[str, float] = defaultdict(float)
    put_in: dict[str, float] = defaultdict(float)
    for movement in ledger:
        bucket = put_in if movement.type in capital_com_history.FLOWS else made
        bucket[movement.day[:7]] += movement.amount
    months, month, last = [], ledger[0].day[:7], ledger[-1].day[:7]
    result_so_far = put_in_so_far = 0.0
    while month <= last:
        result_so_far += made[month]
        put_in_so_far += put_in[month]
        months.append({"month": month, "result": _cents(made[month]), "result_so_far": _cents(result_so_far),
                       "put_in_so_far": _cents(put_in_so_far)})
        month = next_month(month)
    return months


def capital_com(repo: SQLiteRepository) -> Optional[dict]:
    """Capital.com's put in, result, its parts and months from the ledger; its deals from the trades history."""
    ledger = capital_com_history.stored_ledger(repo)
    if not ledger:
        return None
    total = defaultdict(float)
    count: dict[str, int] = defaultdict(int)
    for movement in ledger:
        total[movement.type] += movement.amount
        count[movement.type] += 1
    parts = [{"part": part, "amount": _cents(sum(total[t] for t in types)),
              "items": [{"type": t, "amount": _cents(total[t]), "count": count[t]} for t in sorted(types) if count[t]]}
             for part, types in PARTS]
    rows = capital_com_history.stored_rows(repo, capital_com_history.TRADES)
    deals, closes_left_out = _deals(rows)
    instruments, rows_left_out = _instruments(rows, deals)
    deposited, withdrawn = total[capital_com_history.DEPOSIT], -total[capital_com_history.WITHDRAWAL]
    return {
        "currency": ledger[-1].currency,
        "first_day": ledger[0].day,
        "last_day": ledger[-1].day,
        "deposited": _cents(deposited),
        "withdrawn": _cents(withdrawn),
        "put_in": _cents(deposited - withdrawn),
        "result": _cents(sum(part["amount"] for part in parts)),
        "left": _cents(ledger[-1].balance),
        "parts": parts,
        "months": _months(ledger),
        "deals": {**_deal_figures(deals), "left_out": closes_left_out + rows_left_out},
        "instruments": instruments,
    }


READERS: dict[str, Callable[[SQLiteRepository], Optional[dict]]] = {capital_com_history.SOURCE: capital_com}


def trading_places(repo: SQLiteRepository) -> dict:
    """Every trading place, by name, with what its reader makes of its records (None when no reader does)."""
    places = []
    for source in repo.trading_sources():
        read = READERS.get(source)
        places.append({"key": source, "name": LABELS.get(source, source), "analytics": read(repo) if read else None})
    return {"places": sorted(places, key=lambda place: place["name"])}
