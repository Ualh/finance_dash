"""The return of each account and of all of them together: what each gained against the money put into it.

An account's **put in** is its deposits less its withdrawals, each at its own day's value in CHF (CONTEXT.md, Put in),
worked out where it already is: IBKR's by `backend.stocks` (its base currency at the ECB rate of the day), and that of
every account whose deposits and withdrawals are all stored by `backend.flows` (a stablecoin at one USD, any other coin
at its Binance month close, both at the ECB's USD/CHF rate of the day; fiat at its ECB rate of the day). Its **gain**
is its value now less what was put in, and its **return** the gain divided by what was put in, over the whole time
held. When no more was put in than taken out there is a gain but no return, since a percent of nothing or of less than
nothing means nothing.

An account no stored record gives the put in of says why (`NOT_KNOWN`; a cash account's money in is income, a
hand-typed holding has no movements) and has neither put in, gain nor return: never zero. So does an account one of
whose movements no price reaches (a coin Binance does not list, or one moved this month, whose month close is not known
until the month ends), or whose prices could not be fetched: the others still show.

An account the owner confirmed moves for and that holds nothing now (`backend.confirmed_moves`: a closed exchange, a
wallet coins passed through) is `closed`: worth nothing, it still says where money was gained or lost, so the total does
not leave it out. What of an account is taken as true and not proven is said in its `assumed`.

The **total** counts only the accounts whose put in is known: their put in, value and gain summed, with how many
accounts and how much of the value they are, and the others named. A move between two counted accounts leaves one at
its value that day and enters the other, so it cancels in the sum: neither put in nor gain. A move to or from an
account left out is money out of or into the counted ones, which it is. `moves` counts both kinds, and the deposits and
withdrawals no other account of the owner's matches, which count as money from or to outside.

Beside each return, and the total's, stands a **yearly rate** (`backend.yearly_rate`), so accounts held for different
times compare. It is worked out from the very movements the put in sums and the same value now: for the total, those of
all the counted accounts together. Where there is none, `no_yearly_rate` says why.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Optional

import requests

from backend import confirmed_moves
from backend import flows as flows_module
from backend import stocks
from backend.database import SQLiteRepository
from backend.history.ibkr import SOURCE as IBKR
from backend.history.reconstruct import PriceBook
from backend.yearly_rate import Movement, YearlyRate, in_and_out, yearly_rate

# Why an account's put in is not known, when its stored records cannot give it.
NOT_KNOWN = {
    flows_module.BINANCE: "no Transaction History export is stored, and Binance's API leaves out card buys and P2P",
    "swissborg": "its stored statement does not tell its withdrawals from its fees: import the statement again",
    "bitget": "only one deposit is known: Bitget serves no older deposits or withdrawals",
    "mexc": "its statement holds no deposit or withdrawal",
}
CASH = "a bank account: what comes in is income, not money put in to invest"
MANUAL = "typed by hand: no deposit or withdrawal is stored"
NOTHING_STORED = "no deposit or withdrawal is stored"
NOT_READ = "its value is not read yet"
TRANSFERRED = "shares were moved in from elsewhere: what they cost is not known"
NO_RATE = "a day's exchange rate is missing"
UNANSWERED = "a price source did not answer: try again later"
OPEN_MONTH = "a movement this month waits for the month's Binance close"
# Why an account, or the total, has no yearly rate while its put in is not known.
NO_PUT_IN = YearlyRate(why="put in not known")


@dataclass(frozen=True)
class _Money:
    """What went into an account and out of it, in CHF, in all and movement by movement; `why` says why the put in is
    not known."""

    deposited_chf: Optional[float] = None
    withdrawn_chf: Optional[float] = None
    from_own_accounts_chf: Optional[float] = None
    since: Optional[str] = None
    movements: tuple[Movement, ...] = ()
    why: Optional[str] = None


def _ibkr(repo: SQLiteRepository, prices: PriceBook) -> tuple[_Money, int]:
    """IBKR's money in and out, and how many deposits and withdrawals it has."""
    account = stocks.load_account(repo, prices)
    if not account.deposits and not account.transferred:
        return _Money(why=NOTHING_STORED), 0
    movements = stocks.movements(account)
    if movements is None:
        why = TRANSFERRED if account.transferred else UNANSWERED if account.unanswered else NO_RATE
        return _Money(why=why), len(account.deposits)
    deposited, withdrawn = in_and_out(movements)
    return _Money(round(deposited, 2), round(withdrawn, 2), 0.0, movements[0].day, tuple(movements)), len(movements)


def _unpriced(flows: tuple[flows_module.Flow, ...], today: date) -> str:
    """Why movements have no price: each coin once, and a movement whose month has not closed yet."""
    this_month = today.isoformat()[:7]
    by_coin: dict[str, list[str]] = defaultdict(list)
    for flow in flows:
        if (flow.priced_on or flow.day)[:7] != this_month:
            by_coin[flow.coin].append(flow.day)
    reasons = [f"no price for {coin} on {days[0]}" if len(days) == 1 else f"no price for {coin} ({len(days)} movements)"
               for coin, days in sorted(by_coin.items())]
    if sum(len(days) for days in by_coin.values()) < len(flows):
        reasons.append(OPEN_MONTH)
    return ", ".join(reasons)


def _from_flows(flows: list[flows_module.Flow], prices: PriceBook, today: date) -> _Money:
    money = flows_module.put_in(flows, prices)
    if money.unpriced:
        return _Money(why=_unpriced(money.unpriced, today))
    between = flows_module.put_in([f for f in flows if f.counterparty], prices).put_in_chf
    return _Money(money.deposited_chf, money.withdrawn_chf, between, min(f.day for f in flows), money.movements)


def _not_known(source: str, info: dict) -> str:
    if source in NOT_KNOWN:
        return NOT_KNOWN[source]
    if info.get("asset_class") == "cash":
        return CASH
    return MANUAL if info.get("kind") == "manual" else NOTHING_STORED


def _return_pct(gain: float, put_in: float) -> Optional[float]:
    return round(gain / put_in * 100, 1) if put_in > 0 else None


def _row(source: str, info: dict, money: _Money, assumed: Optional[str], closed: bool, today: date) -> dict:
    value = None if info.get("total_chf") is None else round(info["total_chf"], 2)
    why = NOT_READ if value is None else money.why
    known = why is None
    put_in = round(money.deposited_chf - money.withdrawn_chf, 2) if known else None
    gain = round(value - put_in, 2) if known else None
    rate = yearly_rate(money.movements, value, today) if known else NO_PUT_IN
    return {
        "key": source,
        "name": info.get("label") or source,
        "value_chf": value,
        "put_in_chf": put_in,
        "deposited_chf": money.deposited_chf if known else None,
        "withdrawn_chf": money.withdrawn_chf if known else None,
        "from_own_accounts_chf": money.from_own_accounts_chf if known else None,
        "since": money.since if known else None,
        "gain_chf": gain,
        "return_pct": _return_pct(gain, put_in) if known else None,
        "yearly_rate_pct": rate.pct,
        "no_yearly_rate": rate.why,
        "not_known": why,
        "assumed": assumed,
        "closed": closed,
    }


def _total(rows: list[dict], movements: dict[str, tuple[Movement, ...]], today: date) -> dict:
    counted = [r for r in rows if r["gain_chf"] is not None]
    all_value = round(sum(r["value_chf"] for r in rows if r["value_chf"] is not None), 2)
    value = round(sum(r["value_chf"] for r in counted), 2)
    put_in = round(sum(r["put_in_chf"] for r in counted), 2) if counted else None
    gain = round(sum(r["gain_chf"] for r in counted), 2) if counted else None
    rate = yearly_rate([m for r in counted for m in movements[r["key"]]], value, today) if counted else NO_PUT_IN
    return {
        "put_in_chf": put_in,
        "value_chf": value if counted else None,
        "gain_chf": gain,
        "return_pct": None if put_in is None else _return_pct(gain, put_in),
        "yearly_rate_pct": rate.pct,
        "no_yearly_rate": rate.why,
        "counted": len(counted),
        "accounts": len(rows),
        "all_value_chf": all_value,
        "value_share_pct": round(value / all_value * 100) if counted and all_value > 0 else None,
        "left_out": [r["name"] for r in rows if r["gain_chf"] is None],
        "assumed": [r["name"] for r in counted if r["assumed"]],
    }


def _moves(by_account: dict[str, list[flows_module.Flow]], counted: set[str], ibkr_moves: int) -> dict:
    """How the counted accounts' deposits and withdrawals stand to the owner's other accounts."""
    flows = [f for place, place_flows in by_account.items() if place in counted for f in place_flows]
    return {
        "between_counted": sum(1 for f in flows if f.amount < 0 and f.counterparty in counted),
        "with_left_out": sum(1 for f in flows if f.counterparty and f.counterparty not in counted),
        "unmatched": sum(1 for f in flows if f.counterparty is None) + (ibkr_moves if IBKR in counted else 0),
    }


def account_returns(repo: SQLiteRepository, sources: dict[str, dict], prices: PriceBook, today: date) -> dict:
    """Each shown account's put in, value, gain, return and yearly rate, the counted ones first, the largest first, and
    the closed ones last; and the total.

    `sources` are the shown accounts, by source, with their `label`, `total_chf`, `asset_class` and `kind`.
    """
    by_account = flows_module.account_flows(repo)
    confirmed = {account.key: account for account in confirmed_moves.stored_accounts(repo)}
    closed = {key: {"label": account.name, "total_chf": 0.0} for key, account in confirmed.items() if key not in sources}
    ibkr_moves = 0
    rows = []
    movements: dict[str, tuple[Movement, ...]] = {}
    for source, info in {**sources, **closed}.items():
        try:
            if source == IBKR:
                money, ibkr_moves = _ibkr(repo, prices)
            elif source in by_account:
                money = _from_flows(by_account[source], prices, today)
            else:
                money = _Money(why=_not_known(source, info))
        except requests.RequestException:
            money = _Money(why=UNANSWERED)
        assumed = confirmed[source].assumed if source in confirmed else None
        movements[source] = money.movements
        rows.append(_row(source, info, money, assumed, source in closed, today))
    rows.sort(key=lambda r: (r["closed"], r["gain_chf"] is None, -(r["value_chf"] or 0.0), r["name"]))
    counted = {r["key"] for r in rows if r["gain_chf"] is not None}
    return {"accounts": rows, "total": _total(rows, movements, today), "moves": _moves(by_account, counted, ibkr_moves)}
