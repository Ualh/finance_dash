"""Which Binance withdrawal became which deposit at another of the owner's places, when the stored records prove it.

Binance keeps its coins at average cost (`backend.coins`), and each rebuild stores what every withdrawal took out of
that cost (`coin_withdrawals`). That cost belongs to the coins where they arrived, so the move between the owner's
own places is neither a gain nor a cost, but only when the arrival is proven and unique. A cost handed to the wrong
deposit would look measured, so a match that is not proven hands nothing.

- **By transaction.** A deposit whose record names the withdrawal's chain transaction is that withdrawal: a Bitcoin
  wallet's movement (`backend.wallet_cost` hands its cost over), and a deposit at OKX, BloFin or KuCoin. Such a
  withdrawal is never a candidate for any other deposit, so its cost cannot arrive twice.
- **By coin, amount and time**, for a deposit whose record has no transaction (SwissBorg's statement, CoinEx's
  balance history): the same coin, what Binance sent less at most its fee, arriving after the withdrawal was asked for
  and within `ARRIVAL_WINDOW`. Only exactly one candidate on each side makes a match: a deposit two withdrawals could
  have been, or a withdrawal two deposits could have been, matches nothing.

What arrives has the cost the withdrawal took out, fee included, and the same costed share: when part of what left
was not in Binance's history, that part arrives with no known cost.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from backend.assets import binance_asset
from backend.database import SQLiteRepository
from backend.flows import BINANCE, DEPOSITS, WITHDRAWALS, received_of
from backend.history import bitcoin as bitcoin_history
from backend.history import blofin as blofin_history
from backend.history import coinex as coinex_history
from backend.history import kucoin as kucoin_history
from backend.history import okx as okx_history
from backend.history.balances import stored_ledger
from backend.history.reconstruct import _crypto_withdrawal

# A coin sent on a chain is credited within minutes to an hour; six hours leaves room for a slow chain while keeping
# the withdrawals a deposit could be to the few that left just before it.
ARRIVAL_WINDOW = timedelta(hours=6)
COINEX_DEPOSIT = "Deposit"


def _moment(at: str) -> datetime:
    """A stored time, in UTC when it gives no zone (the statements' times are UTC)."""
    moment = datetime.fromisoformat(at.replace(" ", "T"))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class Arrival:
    """A deposit with no transaction of its own: its place's key for it, when it arrived, the coin and the amount."""

    key: str
    at: str
    coin: str
    amount: float


@dataclass(frozen=True)
class Handed:
    """What a proven arrival brings: the part of it whose cost Binance knew, and that cost in CHF."""

    costed: float
    cost_chf: float


@dataclass(frozen=True)
class _Withdrawal:
    key: str
    at: datetime
    coin: str
    sent: float
    fee: float
    taken: dict | None  # what the last rebuild says it took out of Binance's cost; None: nothing stored

    def could_be(self, arrival: Arrival) -> bool:
        return (arrival.coin == self.coin and received_of(self.sent, self.fee, arrival.amount)
                and self.at <= _moment(arrival.at) <= self.at + ARRIVAL_WINDOW)

    def hands(self, arrival: Arrival) -> Handed:
        if not self.taken:
            return Handed(0.0, 0.0)
        share = min(self.taken["quantity"] / (self.sent + self.fee), 1.0)
        return Handed(arrival.amount * share, self.taken["cost_chf"])


def _received_transactions(repo: SQLiteRepository) -> set[str]:
    """Every chain transaction a deposit at another place, or a wallet's movement, records."""
    found = {record["record_id"].split(":", 1)[-1]
             for record in repo.list_history_records(bitcoin_history.SOURCE, bitcoin_history.MOVEMENTS)}
    for source in (okx_history.SOURCE, blofin_history.SOURCE):
        found |= {json.loads(record["payload"]).get("txId") for record in repo.list_history_records(source, DEPOSITS)}
    for record in repo.list_history_records(kucoin_history.SOURCE, kucoin_history.DATASET):
        row = json.loads(record["payload"])
        if row.get("bizType") == "Deposit" and row.get("context"):
            found.add(str(json.loads(row["context"]).get("txId") or "").split("@")[0])
    return found - {None, ""}


def _withdrawals(repo: SQLiteRepository) -> list[_Withdrawal]:
    """Binance's crypto withdrawals that left the balance and no other place's deposit names the transaction of."""
    taken, received = repo.withdrawal_costs(), _received_transactions(repo)
    withdrawals = []
    for record in repo.list_history_records(BINANCE, WITHDRAWALS):
        row = json.loads(record["payload"])
        if record["occurred_at"] and _crypto_withdrawal(row) and row.get("txId") not in received:
            withdrawals.append(_Withdrawal(record["record_id"], _moment(record["occurred_at"]),
                                           binance_asset(row["coin"]), float(row["amount"]),
                                           float(row.get("transactionFee") or 0), taken.get(record["record_id"])))
    return withdrawals


def _coinex_arrivals(repo: SQLiteRepository) -> list[Arrival]:
    return [Arrival(f"{coinex_history.SOURCE}:{index}", entry.at, entry.coin.upper(), float(entry.change))
            for index, entry in enumerate(stored_ledger(repo, coinex_history.SOURCE, coinex_history.DATASET))
            if entry.operation == COINEX_DEPOSIT]


def handed_over(repo: SQLiteRepository, arrivals: list[Arrival]) -> dict[str, Handed]:
    """By arrival key: what each of a place's `arrivals` brings from the one Binance withdrawal it is proven to be.

    The other places' deposits with no transaction (CoinEx's) count as candidates too, so a withdrawal either could have
    become is handed to neither.
    """
    withdrawals = _withdrawals(repo)
    candidates = {arrival.key: arrival for arrival in [*arrivals, *_coinex_arrivals(repo)]}.values()
    handed = {}
    for arrival in arrivals:
        sources = [w for w in withdrawals if w.could_be(arrival)]
        if len(sources) == 1 and sum(1 for other in candidates if sources[0].could_be(other)) == 1:
            handed[arrival.key] = sources[0].hands(arrival)
    return handed
