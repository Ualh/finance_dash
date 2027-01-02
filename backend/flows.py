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
  and day (within one), and only when one place could have received it. The deposit is valued on the day the
  withdrawal left, so both sides count the same amount even across a month end.
- What the account's trading made (**realised profit and loss**, **trading fees**, **funding fees**) is only
  ever explanation (`blofin_explanation`, `capital_com_explanation`): it is already inside worth less put in, so it
  is shown beside the profit and never added to it.

Beside the exchange places, `account_flows` reads every other account whose deposits and withdrawals are all stored:

- **Binance**, from its Transaction History export (every movement since the account opened): a deposit, a card's
  money arriving, a P2P trade and a withdrawal; after the export's last day, the API's records. When the API also
  records a deposit or a withdrawal (same coin, same amount, within a day), the flow carries its transaction; a
  withdrawal in the export includes its fee, so with the API's record it is what was sent and the fee is a cost. Without an export
  Binance is not such an account: its API leaves out recurring card buys and P2P.
- **KuCoin**, from its ledger proven whole (ADR 0017): its deposits, and its withdrawals less their fee.
- **CoinEx**, from its exported balance history: its deposits and withdrawals; a withdrawal fee is a cost.
- **Crypto.com**, from its app export: the francs each purchase took, and its withdrawals. The export gives a
  withdrawal with its fee inside; the deposit that records the same transaction says what arrived, and the rest is the fee.
- **SwissBorg**, from its account statement: its deposits, and its withdrawals as what they sent. A statement stored
  before its fees were told from its withdrawals gives neither, until it is imported again.
- **The Bitcoin wallets**, from their confirmed movements: each one into or out of a wallet, with its transaction.

What no record holds comes from the moves the owner confirmed (`backend.confirmed_moves`): they add the flows of an
account that serves no history, and give a stored flow the francs really paid.

A transfer whose transaction both sides record (a Binance withdrawal and the wallet movement it became) is linked by
it, whatever the amounts; the others by coin, amount and day as above.
"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from math import copysign
from typing import Iterable, Optional

from backend import confirmed_moves
from backend.assets import RENAMED
from backend.database import SQLiteRepository
from backend.history import binance_export as binance_export_history
from backend.history import bitcoin as bitcoin_history
from backend.history import blofin as blofin_history
from backend.history import capital_com as capital_com_history
from backend.history import coinex as coinex_history
from backend.history import crypto_com as crypto_com_history
from backend.history import kucoin as kucoin_history
from backend.history import swissborg as swissborg_history
from backend.history.balances import stored_ledger
from backend.history.reconstruct import PriceBook, _crypto_deposit, _crypto_withdrawal, _paid_from_balance, stored_export
from backend.yearly_rate import Movement, in_and_out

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
# The rows of Binance's export that are money from or to outside the account: a deposit, a card's money arriving
# (the card buy itself then spends it), a P2P trade and a withdrawal.
# A coin's deposit and withdrawal, which the API also records, with its transaction.
EXPORT_TRANSFERS = frozenset({"Deposit", "Withdraw"})
EXPORT_FLOWS = EXPORT_TRANSFERS | {"Fiat OCBS - Add Fiat and Fees", "Deposit Fiat OCBS", "P2P Trading"}
# The rows a card's money can arrive as.
CARD_MONEY = frozenset({"Deposit", "Fiat OCBS - Add Fiat and Fees", "Deposit Fiat OCBS"})
KUCOIN_DEPOSIT, KUCOIN_WITHDRAWAL = "Deposit", "Withdrawal"
COINEX_FLOWS = frozenset({"Deposit", "Withdrawal"})
SWISSBORG_FLOWS = frozenset({"Deposit", swissborg_history.WITHDRAWAL})


@dataclass(frozen=True)
class Flow:
    place: str
    day: str
    coin: str
    amount: float  # positive in, negative out
    fee: float = 0.0
    counterparty: Optional[str] = None
    transaction: Optional[str] = None  # the chain transaction, where the record gives it
    priced_on: Optional[str] = None  # a deposit matched to a withdrawal: valued on the day it left, as that one is
    value_chf: Optional[float] = None  # the francs it was, where the owner confirmed them: no price is asked for

    @property
    def valued_on(self) -> str:
        return self.priced_on or self.day


def _is_flow(row: dict, fields: Fields) -> bool:
    return str(row.get(fields.state)) in fields.done and (fields.kind is None or row.get(fields.kind[0]) == fields.kind[1])


def _in_order(flows: Iterable[Flow]) -> list[Flow]:
    return sorted(flows, key=lambda f: (f.day, f.coin, f.amount))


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
    return _in_order(flows)


def _records(repo: SQLiteRepository, source: str, dataset: str) -> list[tuple[str, dict]]:
    """Each dated record of a dataset: its day and its row."""
    return [(record["occurred_at"][:10], json.loads(record["payload"]))
            for record in repo.list_history_records(source, dataset) if record["occurred_at"]]


def _binance_api_flows(repo: SQLiteRepository) -> list[Flow]:
    """Binance's deposits and withdrawals as its API records them: coins, fiat, and card buys and sells."""
    flows = []
    for day, row in _records(repo, BINANCE, DEPOSITS):
        if _crypto_deposit(row):
            flows.append(Flow(BINANCE, day, row["coin"].upper(), float(row["amount"]), transaction=row.get("txId")))
    for day, row in _records(repo, BINANCE, WITHDRAWALS):
        if _crypto_withdrawal(row):
            flows.append(Flow(BINANCE, day, row["coin"].upper(), -float(row["amount"]),
                              float(row.get("transactionFee") or 0), transaction=row.get("txId")))
    for day, row in _records(repo, BINANCE, "fiat_deposits"):
        if row.get("status") == "Successful":
            flows.append(Flow(BINANCE, day, row["fiatCurrency"], float(row["amount"]) - float(row.get("totalFee") or 0)))
    for day, row in _records(repo, BINANCE, "fiat_withdrawals"):
        if row.get("status") == "Successful":
            flows.append(Flow(BINANCE, day, row["fiatCurrency"], -float(row["amount"])))
    # A card buy or sell paid from the cash balance is a swap inside the account; one with a card is money in or out.
    for dataset, sign, amount in (("fiat_buys", +1, "sourceAmount"), ("fiat_sells", -1, "obtainAmount")):
        for day, row in _records(repo, BINANCE, dataset):
            if row.get("status") == "Completed" and not _paid_from_balance(row):
                flows.append(Flow(BINANCE, day, row["fiatCurrency"], sign * float(row[amount]),
                                  float(row.get("totalFee") or 0) if sign > 0 else 0.0))
    return _in_order(flows)


def _api_record(flow: Flow, api: list[Flow]) -> Optional[Flow]:
    """The API's record of a deposit or withdrawal of the export: the same coin within a day, and the same amount (a
    withdrawal's amount and fee adding up to the export's change, which includes the fee)."""
    day = date.fromisoformat(flow.day)

    def change(f: Flow) -> float:
        return f.amount - f.fee if f.amount < 0 else f.amount

    return next((f for f in api if (f.amount < 0) == (flow.amount < 0) and f.coin == flow.coin
                 and abs(change(f) - flow.amount) <= TRANSFER_TOLERANCE
                 and abs((date.fromisoformat(f.day) - day).days) <= TRANSFER_DAYS), None)


def _card_payment(flow: Flow, api: list[Flow]) -> Optional[Flow]:
    """The API's record of the card payment a deposit of the export came from: the export gives the money after the
    card's fee, the API what the card paid and the fee in it."""
    day = date.fromisoformat(flow.day)
    return next((f for f in api if f.amount > 0 and f.fee > 0 and f.coin == flow.coin
                 and received_of(f.amount, f.fee, flow.amount)
                 and abs((date.fromisoformat(f.day) - day).days) <= TRANSFER_DAYS), None)


def _binance_flows(repo: SQLiteRepository) -> tuple[list[Flow], bool]:
    """Binance's flows, and whether they are all of them: from the export with the API after it, else the API alone."""
    api = _binance_api_flows(repo)
    export = stored_export(repo)
    if export is None or export.last_day is None:
        return api, False
    unmatched = list(api)
    flows = []
    for row in binance_export_history.stored_rows(repo):
        if row.operation not in EXPORT_FLOWS:
            continue
        flow = Flow(BINANCE, row.day, row.coin.upper(), float(row.change))
        recorded = _api_record(flow, unmatched) if row.operation in EXPORT_TRANSFERS else None
        if recorded is None and row.operation in CARD_MONEY:
            recorded = _card_payment(flow, unmatched)
        if recorded is not None:
            unmatched.remove(recorded)
            flow = replace(recorded, day=row.day)
        flows.append(flow)
    return flows + [f for f in unmatched if f.day > export.last_day], True


def _kucoin_flows(repo: SQLiteRepository) -> list[Flow]:
    """KuCoin's deposits, and its withdrawals as what they sent: its ledger's amount includes the fee."""
    flows = []
    for day, row in _records(repo, kucoin_history.SOURCE, kucoin_history.DATASET):
        coin = RENAMED.get(row["currency"].upper(), row["currency"].upper())
        if row.get("bizType") == KUCOIN_DEPOSIT and row.get("direction") == "in":
            flows.append(Flow(kucoin_history.SOURCE, day, coin, float(row["amount"])))
        elif row.get("bizType") == KUCOIN_WITHDRAWAL and row.get("direction") == "out":
            fee = float(row.get("fee") or 0)
            flows.append(Flow(kucoin_history.SOURCE, day, coin, -(float(row["amount"]) - fee), fee))
    return flows


def _coinex_flows(repo: SQLiteRepository) -> list[Flow]:
    """CoinEx's deposits and withdrawals, from its balance history; its withdrawal fee, a row of its own, is a cost."""
    return [Flow(coinex_history.SOURCE, entry.day, entry.coin.upper(), float(entry.change))
            for entry in stored_ledger(repo, coinex_history.SOURCE, coinex_history.DATASET)
            if entry.operation in COINEX_FLOWS]


def _crypto_com_flows(repo: SQLiteRepository, binance: list[Flow]) -> list[Flow]:
    """Crypto.com's purchases as the francs they took, and its withdrawals as what arrived where that is recorded."""
    arrived = {(f.transaction, f.coin): f.amount for f in binance if f.transaction and f.amount > 0}
    flows = []
    for move in crypto_com_history.stored_movements(repo):
        if move.paid_chf is not None:
            flows.append(Flow(crypto_com_history.SOURCE, move.day, "CHF", float(move.paid_chf)))
            continue
        left = float(-move.change)
        sent = min(arrived.get((move.transaction, move.coin), left), left)
        flows.append(Flow(crypto_com_history.SOURCE, move.day, move.coin, -sent, left - sent, transaction=move.transaction))
    return flows


def _swissborg_flows(repo: SQLiteRepository) -> list[Flow]:
    """SwissBorg's deposits and withdrawals; none while its stored statement does not tell a withdrawal from a fee."""
    entries = swissborg_history.stored_entries(repo)
    operations = {entry.operation for entry in entries}
    if swissborg_history.WITHDRAWAL in operations and swissborg_history.FEE not in operations:
        return []
    return [Flow(swissborg_history.SOURCE, entry.day, entry.coin.upper(), float(entry.change)) for entry in entries
            if entry.operation in SWISSBORG_FLOWS and entry.change]


def _wallet_flows(repo: SQLiteRepository) -> list[Flow]:
    """Each confirmed movement into or out of a Bitcoin wallet, with its transaction."""
    flows = []
    for record in repo.list_history_records(bitcoin_history.SOURCE, bitcoin_history.MOVEMENTS):
        sats = int(json.loads(record["payload"])["sats"])
        flows.append(Flow(bitcoin_history.SOURCE, record["occurred_at"][:10], "BTC", sats / bitcoin_history.SATS_PER_BTC,
                          transaction=record["record_id"].split(":", 1)[-1]))
    return flows


def received_of(sent: float, fee: float, received: float) -> bool:
    """`received` can be what was `sent`: the same amount, less at most the withdrawal's fee."""
    return sent - fee - TRANSFER_TOLERANCE <= received <= sent + TRANSFER_TOLERANCE


def _matches(out: Flow, into: Flow) -> bool:
    """`into` is what `out` sent: another place, the same coin, the amount less at most the fee, within a day."""
    return (out.place != into.place and out.coin == into.coin and received_of(-out.amount, out.fee, into.amount)
            and abs((date.fromisoformat(out.day) - date.fromisoformat(into.day)).days) <= TRANSFER_DAYS)


def _link_by_transaction(flows: list[Flow]) -> list[Flow]:
    """Tag the withdrawals and deposits at two places that record the same transaction with the other's place."""
    outs: dict[str, list[Flow]] = defaultdict(list)
    ins: dict[str, list[Flow]] = defaultdict(list)
    for flow in flows:
        if flow.transaction:
            (outs if flow.amount < 0 else ins)[flow.transaction].append(flow)
    linked = []
    for flow in flows:
        sent, received = outs.get(flow.transaction or "", []), ins.get(flow.transaction or "", [])
        others = {f.place for f in (received if flow.amount < 0 else sent)} - {flow.place}
        if len(others) != 1:
            linked.append(flow)
        elif flow.amount < 0:
            linked.append(replace(flow, counterparty=others.pop()))
        else:
            linked.append(replace(flow, counterparty=others.pop(), priced_on=min(f.day for f in sent)))
    return linked


def link_transfers(flows: list[Flow]) -> list[Flow]:
    """Tag each withdrawal and the deposit it became with the other's place, the deposit valued on the day the
    withdrawal left. A flow with no match stays external, and so does a withdrawal more than one place could have
    received: which one did is not chosen."""
    flows = _link_by_transaction(flows)
    outs = sorted((i for i, f in enumerate(flows) if f.amount < 0 and f.counterparty is None), key=lambda i: flows[i].day)
    free = {i for i, f in enumerate(flows) if f.amount > 0 and f.counterparty is None}
    linked = list(flows)
    for out in outs:
        candidates = [i for i in free if _matches(flows[out], flows[i])]
        if len({flows[i].place for i in candidates}) != 1:
            continue
        # The closest amount first, then the closest day, so two transfers of one size pair up in order.
        into = min(candidates, key=lambda i: (abs(flows[i].amount + flows[out].amount),
                                              abs((date.fromisoformat(flows[i].day) - date.fromisoformat(flows[out].day)).days), i))
        free.discard(into)
        linked[out] = replace(flows[out], counterparty=flows[into].place)
        linked[into] = replace(flows[into], counterparty=flows[out].place, priced_on=flows[out].day)
    return linked


def _is_recorded(move: confirmed_moves.Move, flow: Flow) -> bool:
    return (flow.coin == move.coin and abs(flow.amount - move.amount) <= TRANSFER_TOLERANCE
            and abs((date.fromisoformat(flow.day) - date.fromisoformat(move.day)).days) <= TRANSFER_DAYS)


def _with_moves(stored: list[Flow], moves: list[confirmed_moves.Move]) -> list[Flow]:
    """An account's flows and the moves the owner confirmed, each move a record already holds left out."""
    left, added = list(stored), []
    for move in moves:
        recorded = next((f for f in left if _is_recorded(move, f)), None)
        if recorded is None:
            added.append(Flow(move.account, move.day, move.coin, move.amount, transaction=move.transaction,
                              value_chf=move.value_chf))
        else:
            left.remove(recorded)
    return [*stored, *added]


def _with_values(flows: list[Flow], values: list[confirmed_moves.Move]) -> list[Flow]:
    """The flows, each one the owner confirmed the francs of taking them."""
    valued = list(flows)
    for value in values:
        index = next((i for i, f in enumerate(valued) if f.value_chf is None and _is_recorded(value, f)), None)
        if index is not None:
            valued[index] = replace(valued[index], value_chf=value.value_chf)
    return valued


def _by_account(moves: list[confirmed_moves.Move]) -> dict[str, list[confirmed_moves.Move]]:
    by_account: dict[str, list[confirmed_moves.Move]] = defaultdict(list)
    for move in moves:
        by_account[move.account].append(move)
    return by_account


def account_flows(repo: SQLiteRepository) -> dict[str, list[Flow]]:
    """The flows of every account whose deposits and withdrawals are all stored, the transfers between them tagged.

    Binance's flows without an export still find the transfers an exchange credited, but Binance is not listed.
    """
    binance, whole = _binance_flows(repo)
    own = {place: _flows(repo, place) for place in PLACES}
    own |= {kucoin_history.SOURCE: _kucoin_flows(repo), coinex_history.SOURCE: _coinex_flows(repo),
            crypto_com_history.SOURCE: _crypto_com_flows(repo, binance),
            swissborg_history.SOURCE: _swissborg_flows(repo), bitcoin_history.SOURCE: _wallet_flows(repo)}
    if whole:
        own[BINANCE] = binance
    for place, moves in _by_account(confirmed_moves.stored_moves(repo)).items():
        if place != BINANCE or whole:
            own[place] = _with_moves(own.get(place, []), moves)
    for place, values in _by_account(confirmed_moves.stored_values(repo)).items():
        own[place] = _with_values(own.get(place, []), values)
    own = {place: flows for place, flows in own.items() if flows}
    everything = link_transfers([f for flows in own.values() for f in flows] + ([] if whole else binance))
    by_place: dict[str, list[Flow]] = defaultdict(list)
    for flow in everything:
        if flow.place in own:
            by_place[flow.place].append(flow)
    return {place: _in_order(flows) for place, flows in by_place.items()}


def place_flows(repo: SQLiteRepository) -> dict[str, list[Flow]]:
    """The flows of each exchange place with a stored history, the transfers between the owner's accounts tagged."""
    return {place: flows for place, flows in account_flows(repo).items() if place in PLACES}


def external(flows: Iterable[Flow]) -> list[Flow]:
    """The flows that are money from or to outside the owner's places: what a figure for all of them may count."""
    return [f for f in flows if f.counterparty is None]


@dataclass(frozen=True)
class PutIn:
    """Deposits less withdrawals in CHF; `put_in_chf` is None while a flow has no price, and `unpriced` names them.

    `movements` are the flows that have one, each on the day it is valued on."""

    put_in_chf: Optional[float]
    deposited_chf: float
    withdrawn_chf: float
    unpriced: tuple[Flow, ...]
    movements: tuple[Movement, ...]


def _chf(coin: str, amount: float, day: str, prices: PriceBook) -> Optional[float]:
    """An amount of a coin or a currency on a day, in CHF; francs are what they are, whatever the prices know."""
    if coin == "CHF":
        return amount
    on = date.fromisoformat(day)
    usd, rate = prices.usd_price(coin, on), prices.chf_rate("USD", on)
    return None if usd is None or rate is None else amount * usd * rate


def put_in(flows: Iterable[Flow], prices: PriceBook) -> PutIn:
    movements, unpriced = [], []
    for flow in flows:
        value = (_chf(flow.coin, flow.amount, flow.valued_on, prices) if flow.value_chf is None
                 else copysign(flow.value_chf, flow.amount))
        if value is None:
            unpriced.append(flow)
        else:
            movements.append(Movement(flow.valued_on, value))
    deposited, withdrawn = in_and_out(movements)
    return PutIn(None if unpriced else round(deposited - withdrawn, 2), round(deposited, 2), round(withdrawn, 2),
                 tuple(unpriced), tuple(movements))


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
        value = _chf(quote, amount, day, prices)
        if value is None:
            return None
        total += value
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
