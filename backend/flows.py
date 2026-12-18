"""The money put into each exchange place and what its profit is made of.

A **flow** is one deposit into a place or one withdrawal out of it, read from the stored history records
(`history_records`, keyed by the exchange's own id, so no flow is stored twice). A place's **put in** is its
deposits less its withdrawals, each at its day's value in CHF, so its profit is its worth less what was put in,
as the IBKR account's is (`backend.stocks`). A deposit is never profit.

- A stablecoin is worth one USD, at that day's ECB rate; any other coin is worth its Binance month close, as
  Binance's own deposits are valued. A flow no rate reaches makes the put in unknown, never zero: the figures
  that are known stay, and the flows that have no price are named.
- A transfer between two of the owner's places (a Binance withdrawal that an exchange credited) is a withdrawal
  at one and a deposit at the other. Each is tagged with the other as its **counterparty** (`link_transfers`):
  per place it is money in or out like any, but it is not money from outside, so `external` leaves it out of
  any figure for the portfolio as a whole. The transfer is matched by coin, amount (within the withdrawal fee)
  and day (within one).
- What the account's trading made (**realised profit and loss**, **trading fees**, **funding fees**) is only
  ever explanation (`blofin_explanation`, `capital_com_explanation`): it is already inside worth less put in, so it
  is shown beside the profit and never added to it.
"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from typing import Iterable, Optional

from backend.database import SQLiteRepository
from backend.history import blofin as blofin_history
from backend.history import capital_com as capital_com_history
from backend.history.reconstruct import PriceBook, _crypto_deposit, _crypto_withdrawal

DEPOSITS, WITHDRAWALS = "deposits", "withdrawals"
BINANCE = "binance"
# A transfer is credited at the other place within a day of leaving (the two clocks read UTC days apart).
TRANSFER_DAYS = 1
# What the rounding of an amount can hide.
TRANSFER_TOLERANCE = 1e-6


@dataclass(frozen=True)
class Fields:
    """Where one exchange keeps a flow in its records, and which states of it count as having happened.

    A place that keeps every movement in one ledger names it (`dataset`) and the field and value that make a row
    this flow (`kind`); otherwise the flow has a dataset of its own, named after it.
    """

    coin: str
    amount: str
    done: frozenset[str]
    sign: int
    fee: Optional[str] = None
    state: str = "state"
    dataset: Optional[str] = None
    kind: Optional[tuple[str, str]] = None


# state: BloFin credits a deposit in 1 and completes a withdrawal in 3; OKX credits a deposit in 1 or 2
# and completes a withdrawal in 2. Everything else is pending, failed or cancelled. Capital.com's funds
# history is its ledger: a movement happened when it is processed, and its amount is signed.
_CAPITAL_COM = {"state": "Status", "dataset": capital_com_history.FUNDS}
FIELDS: dict[tuple[str, str], Fields] = {
    ("blofin", DEPOSITS): Fields("currency", "amount", frozenset({"1"}), +1),
    ("blofin", WITHDRAWALS): Fields("currency", "amount", frozenset({"3"}), -1, fee="fee"),
    ("okx", DEPOSITS): Fields("ccy", "amt", frozenset({"1", "2"}), +1),
    ("okx", WITHDRAWALS): Fields("ccy", "amt", frozenset({"2"}), -1, fee="fee"),
    (capital_com_history.SOURCE, DEPOSITS): Fields(
        "Currency", "Amount", frozenset({capital_com_history.PROCESSED}), +1,
        kind=("Type", capital_com_history.DEPOSIT), **_CAPITAL_COM),
    (capital_com_history.SOURCE, WITHDRAWALS): Fields(
        "Currency", "Amount", frozenset({capital_com_history.PROCESSED}), -1,
        kind=("Type", capital_com_history.WITHDRAWAL), **_CAPITAL_COM),
}
PLACES = tuple(sorted({place for place, _ in FIELDS}))


@dataclass(frozen=True)
class Flow:
    place: str
    day: str
    coin: str
    amount: float  # positive in, negative out
    fee: float = 0.0
    counterparty: Optional[str] = None


def _is_flow(row: dict, fields: Fields) -> bool:
    return str(row.get(fields.state)) in fields.done and (fields.kind is None or row.get(fields.kind[0]) == fields.kind[1])


def _flows(repo: SQLiteRepository, place: str) -> list[Flow]:
    flows = []
    for dataset in (DEPOSITS, WITHDRAWALS):
        fields = FIELDS[(place, dataset)]
        for record in repo.list_history_records(place, fields.dataset or dataset):
            row = json.loads(record["payload"])
            if _is_flow(row, fields) and record["occurred_at"]:
                fee = float(row.get(fields.fee) or 0) if fields.fee else 0.0
                flows.append(Flow(place, record["occurred_at"][:10], str(row[fields.coin]).upper(),
                                  fields.sign * abs(float(row[fields.amount])), fee))
    return sorted(flows, key=lambda f: (f.day, f.coin, f.amount))


def _binance_flows(repo: SQLiteRepository) -> list[Flow]:
    """Binance's crypto deposits and withdrawals: only to find which of them an exchange credited."""
    flows = []
    for record in repo.list_history_records(BINANCE, DEPOSITS):
        row = json.loads(record["payload"])
        if _crypto_deposit(row) and record["occurred_at"]:
            flows.append(Flow(BINANCE, record["occurred_at"][:10], row["coin"].upper(), float(row["amount"])))
    for record in repo.list_history_records(BINANCE, WITHDRAWALS):
        row = json.loads(record["payload"])
        if _crypto_withdrawal(row) and record["occurred_at"]:
            flows.append(Flow(BINANCE, record["occurred_at"][:10], row["coin"].upper(), -float(row["amount"]),
                              float(row.get("transactionFee") or 0)))
    return flows


def _matches(out: Flow, into: Flow) -> bool:
    """`into` is what `out` sent: another place, the same coin, the amount less at most the fee, within a day."""
    sent = -out.amount
    return (out.place != into.place and out.coin == into.coin
            and sent - out.fee - TRANSFER_TOLERANCE <= into.amount <= sent + TRANSFER_TOLERANCE
            and abs((date.fromisoformat(out.day) - date.fromisoformat(into.day)).days) <= TRANSFER_DAYS)


def link_transfers(flows: list[Flow]) -> list[Flow]:
    """Tag each withdrawal and the deposit it became with the other's place. A flow with no match stays external."""
    outs = sorted((i for i, f in enumerate(flows) if f.amount < 0), key=lambda i: flows[i].day)
    free = {i for i, f in enumerate(flows) if f.amount > 0}
    linked = list(flows)
    for out in outs:
        candidates = [i for i in free if _matches(flows[out], flows[i])]
        if not candidates:
            continue
        # The closest amount first, then the closest day, so two transfers of one size pair up in order.
        into = min(candidates, key=lambda i: (abs(flows[i].amount + flows[out].amount),
                                              abs((date.fromisoformat(flows[i].day) - date.fromisoformat(flows[out].day)).days), i))
        free.discard(into)
        linked[out] = replace(flows[out], counterparty=flows[into].place)
        linked[into] = replace(flows[into], counterparty=flows[out].place)
    return linked


def place_flows(repo: SQLiteRepository) -> dict[str, list[Flow]]:
    """The flows of each place with a stored history, the transfers between the owner's places tagged."""
    own = {place: _flows(repo, place) for place in PLACES}
    own = {place: flows for place, flows in own.items() if flows}
    everything = link_transfers([f for flows in own.values() for f in flows] + _binance_flows(repo))
    by_place: dict[str, list[Flow]] = defaultdict(list)
    for flow in everything:
        if flow.place in own:
            by_place[flow.place].append(flow)
    return dict(by_place)


def external(flows: Iterable[Flow]) -> list[Flow]:
    """The flows that are money from or to outside the owner's places: what a figure for all of them may count."""
    return [f for f in flows if f.counterparty is None]


@dataclass(frozen=True)
class PutIn:
    """Deposits less withdrawals in CHF; `put_in_chf` is None while a flow has no price, and `unpriced` names them."""

    put_in_chf: Optional[float]
    deposited_chf: float
    withdrawn_chf: float
    unpriced: tuple[Flow, ...]


def _chf(flow: Flow, prices: PriceBook) -> Optional[float]:
    day = date.fromisoformat(flow.day)
    usd, rate = prices.usd_price(flow.coin, day), prices.chf_rate("USD", day)
    return None if usd is None or rate is None else flow.amount * usd * rate


def put_in(flows: Iterable[Flow], prices: PriceBook) -> PutIn:
    deposited = withdrawn = 0.0
    unpriced = []
    for flow in flows:
        value = _chf(flow, prices)
        if value is None:
            unpriced.append(flow)
        elif value >= 0:
            deposited += value
        else:
            withdrawn -= value
    return PutIn(None if unpriced else round(deposited - withdrawn, 2), round(deposited, 2), round(withdrawn, 2),
                 tuple(unpriced))


# --- What the trading made: explanation only -------------------------------------------------

def _day_sums(records: list[dict], amount: str, instrument: Optional[str] = None) -> dict[tuple[str, str], float]:
    """Each day's total of a field, by the quote coin it is in (the part of the instrument after its dash)."""
    sums: dict[tuple[str, str], float] = defaultdict(float)
    for record in records:
        row = json.loads(record["payload"])
        quote = str(row[instrument]).split("-")[-1] if instrument else "USDT"
        sums[(record["occurred_at"][:10], quote.upper())] += float(row[amount] or 0)
    return sums


def _in_chf(sums: dict[tuple[str, str], float], prices: PriceBook) -> Optional[float]:
    total = 0.0
    for (day, quote), amount in sums.items():
        usd, rate = prices.usd_price(quote, date.fromisoformat(day)), prices.chf_rate("USD", date.fromisoformat(day))
        if usd is None or rate is None:
            return None
        total += amount * usd * rate
    return round(total, 2)


def blofin_explanation(repo: SQLiteRepository, prices: PriceBook) -> Optional[dict]:
    """What BloFin's trading made, in CHF at each day's rate: realised profit and loss, fees, funding.

    Realised is the sum of every fill's profit and loss (they reach back to the first trade; closed positions
    do not), fees are what the fills paid (positive in BloFin's records, so negative here), funding is what the
    positions paid or earned. None while nothing of its trading is stored.
    """
    place = blofin_history.SOURCE
    fills = repo.list_history_records(place, blofin_history.FILLS)
    funding = repo.list_history_records(place, blofin_history.FUNDING)
    positions = [json.loads(r["payload"]) for r in repo.list_history_records(place, blofin_history.POSITIONS)]
    if not (fills or funding or positions):
        return None
    fees = {key: -amount for key, amount in _day_sums(fills, "fee", "instId").items()}
    return {
        "realised_pnl_chf": _in_chf(_day_sums(fills, "fillPnl", "instId"), prices),
        "trading_fees_chf": _in_chf(fees, prices),
        "funding_fees_chf": _in_chf(_day_sums(funding, "fundingFee"), prices),
        "fills": len(fills),
        "closed_positions": len(positions),
        "liquidated_positions": sum(1 for p in positions if float(p.get("liquidationPositions") or 0) > 0),
    }


def capital_com_explanation(repo: SQLiteRepository, prices: PriceBook) -> Optional[dict]:
    """What Capital.com's trading made, in CHF at each day's rate, from its ledger (the funds history).

    Realised is what the closed deals, their corrections and the dividend adjustments added to the balance; funding is
    the overnight swaps; fees are the rebates (a deal's spread is inside its realised result). The deals opened and
    closed, and the closes Capital.com made itself, come from the trades history. None while no movement of its
    trading is stored.
    """
    trading = [m for m in capital_com_history.stored_ledger(repo) if m.type in capital_com_history.MADE_BY_TRADING]
    if not trading:
        return None

    def made(types: frozenset[str]) -> Optional[float]:
        sums: dict[tuple[str, str], float] = defaultdict(float)
        for movement in trading:
            if movement.type in types:
                sums[(movement.day, movement.currency)] += movement.amount
        return _in_chf(sums, prices)

    deals = capital_com_history.stored_rows(repo, capital_com_history.TRADES)
    closed = [d for d in deals if d["Status"] == capital_com_history.CLOSED]
    return {
        "realised_pnl_chf": made(capital_com_history.REALISED),
        "trading_fees_chf": made(capital_com_history.FEES),
        "funding_fees_chf": made(capital_com_history.FUNDING),
        "fills": sum(1 for d in deals if d["Status"] == capital_com_history.OPENED) + len(closed),
        "closed_positions": len(closed),
        "liquidated_positions": sum(1 for d in closed if d["Source"] == capital_com_history.CLOSE_OUT),
    }
