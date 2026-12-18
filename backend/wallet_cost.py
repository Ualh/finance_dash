"""What the Bitcoin in each wallet cost: the cost Binance's withdrawals to it took out of Binance.

Binance keeps its coins at average cost (`backend.coins`), and a withdrawal takes its share of that cost out,
its fee included; every rebuild of the coins stores what each withdrawal took, and how much of what left the
history held. When a BTC withdrawal's address is one of a wallet's Bitcoin addresses and the wallet's confirmed
movements (`backend.history.bitcoin`) hold its transaction, that cost arrives in the wallet with the coins. It
leaves Binance's cost as it arrives here, so it is counted once.

A cost is never guessed. Bitcoin that reached the wallet any other way, and bitcoin Binance sent that was not in
its history, have no known cost: they are named and left out of the profit, which is what the costed coins are
worth now less what they cost. Coins that leave the wallet take their share of each kind and of the cost, as at
Binance.
"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field

from backend.database import SQLiteRepository
from backend.flows import BINANCE, WITHDRAWALS
from backend.history.bitcoin import MOVEMENTS, SATS_PER_BTC, SOURCE
from backend.sources.bitcoin_wallets import _bitcoin_addresses, wallet_places

BTC = "BTC"


@dataclass(frozen=True)
class Withdrawal:
    """What Binance sent to one address in one transaction, how much of it had a cost, and that cost."""

    address: str
    txid: str
    sats: int
    costed_sats: float
    cost_chf: float


def btc_withdrawals(repo: SQLiteRepository) -> list[Withdrawal]:
    """Every BTC withdrawal of Binance's with an address, a transaction and what the last rebuild says it took.

    The cost was for part of what left (sent and fee alike); the same share of what was sent has that cost. A
    withdrawal with nothing stored (cancelled, or not rebuilt yet) hands nothing over.
    """
    taken = repo.withdrawal_costs()
    withdrawals = []
    for record in repo.list_history_records(BINANCE, WITHDRAWALS):
        row, cost_left = json.loads(record["payload"]), taken.get(record["record_id"])
        if cost_left is None or str(row.get("coin")).upper() != BTC or not row.get("address") or not row.get("txId"):
            continue
        sent = float(row["amount"])
        held_share = min(1.0, cost_left["quantity"] / (sent + float(row.get("transactionFee") or 0)))
        sats = round(sent * SATS_PER_BTC)
        withdrawals.append(Withdrawal(row["address"], row["txId"], sats, sats * held_share, cost_left["cost_chf"]))
    return withdrawals


@dataclass
class _Wallet:
    """A wallet's coins at average cost: those from Binance with a cost, and those without one, by where from."""

    costed_sats: float = 0.0
    not_in_history_sats: float = 0.0
    elsewhere_sats: float = 0.0
    cost_chf: float = 0.0
    from_binance: list[dict] = field(default_factory=list)

    @property
    def held_sats(self) -> float:
        return self.costed_sats + self.not_in_history_sats + self.elsewhere_sats

    def receive(self, day: str, sats: int, withdrawals: list[Withdrawal]) -> None:
        sent_sats = sum(w.sats for w in withdrawals)
        arrived = min(sats, sent_sats)
        if arrived:
            share = arrived / sent_sats
            costed, cost = sum(w.costed_sats for w in withdrawals) * share, sum(w.cost_chf for w in withdrawals) * share
            self.costed_sats += costed
            self.not_in_history_sats += arrived - costed
            self.cost_chf += cost
            self.from_binance.append({"day": day, "btc": arrived / SATS_PER_BTC,
                                      "costed_btc": costed / SATS_PER_BTC, "cost_chf": round(cost, 2)})
        self.elsewhere_sats += sats - arrived

    def send(self, sats: int) -> None:
        held = self.held_sats
        kept = max(held - sats, 0.0) / held if held > 0 else 0.0
        self.costed_sats *= kept
        self.not_in_history_sats *= kept
        self.elsewhere_sats *= kept
        self.cost_chf *= kept

    def as_row(self, place: dict, holding: dict) -> dict:
        """The wallet as the Crypto page reads it: its reading, and the cost and profit of its costed coins."""
        costed_worth = cost = profit = None
        if self.costed_sats > 0:
            costed_worth = round(holding["value_chf"] * self.costed_sats / self.held_sats, 2)
            cost = round(self.cost_chf, 2)
            profit = round(costed_worth - cost, 2)
        return {
            "key": place["key"],
            "name": place["name"],
            "quantity_btc": holding["native_amount"],
            "worth_chf": holding["value_chf"],
            "costed_btc": self.costed_sats / SATS_PER_BTC,
            "costed_worth_chf": costed_worth,
            "cost_chf": cost,
            "profit_chf": profit,
            "not_in_history_btc": self.not_in_history_sats / SATS_PER_BTC,
            "elsewhere_btc": self.elsewhere_sats / SATS_PER_BTC,
            "from_binance": self.from_binance,
        }


def _walk(place: dict, movements: list[dict], withdrawals: list[Withdrawal]) -> _Wallet:
    """Replay the place's confirmed movements, oldest first, handing each Binance withdrawal's cost to its arrival."""
    addresses = set(_bitcoin_addresses(place))
    by_txid: dict[str, list[Withdrawal]] = defaultdict(list)
    for withdrawal in withdrawals:
        if withdrawal.address in addresses:
            by_txid[withdrawal.txid].append(withdrawal)
    prefix = f"{place['key']}:"
    wallet = _Wallet()
    for record in movements:
        if not record["record_id"].startswith(prefix):
            continue
        sats = int(json.loads(record["payload"])["sats"])
        if sats > 0:
            wallet.receive(record["occurred_at"][:10], sats, by_txid.pop(record["record_id"][len(prefix):], []))
        elif sats < 0:
            wallet.send(-sats)
    return wallet


def wallet_costs(repo: SQLiteRepository) -> dict:
    """Every wallet that has been read: its worth, the cost of its costed coins and their profit, and the rest."""
    holdings = {h["label"]: h for h in repo.list_holdings() if h["source"] == SOURCE}
    places = [p for p in wallet_places(repo) if p["name"] in holdings]
    movements = repo.list_history_records(SOURCE, MOVEMENTS)
    withdrawals = btc_withdrawals(repo)
    return {"wallets": [_walk(p, movements, withdrawals).as_row(p, holdings[p["name"]]) for p in places]}
