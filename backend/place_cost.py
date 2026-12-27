"""What the coins held at a place other than Binance cost: SwissBorg's, from its stored statement.

The statement (`backend.history.swissborg`) keeps every movement since the account's first day, oldest first. The walk
replays it once and keeps each coin at average cost, as Binance's coins are kept (`backend.coins`), with one difference:
part of a coin can have no known cost. Each coin holds a quantity whose cost is known, a quantity whose cost is not,
and the known cost in CHF. Whatever leaves takes the same share of both quantities and of the cost, so a coin bought
from one that was half costed is half costed too. A cost is never guessed: what the statement does not prove stays
unknown, and the Crypto page names it ("Cost known for X of Y").

- **A trade is a Sell row directly followed by its Buy row, in the same second, of another coin.** The statement writes
  each trade that way; time alone does not pair them, as several trades can share a second. The Buy takes over what
  the Sell took out.
- A deposit of a currency costs its amount in CHF, at the ECB rate of its day. A deposit of a coin proven to be a
  Binance withdrawal (`backend.handover`) has the cost that withdrawal took out of Binance's. A currency no rate
  reaches, and a coin deposited from where no record says, has no known cost.
- Payouts (staking, cashback, rewards) arrive at no cost, as Binance's rewards do.
- A withdrawal takes its share of the cost out. So does a fee charged on its own: the stored statement keeps it as a
  withdrawal, and it pays for no coin the cost could pass to.
- **Alpha deals** (ADR 0020). A Subscription takes its share of the cost into the coin's deals, and a Redemption brings
  it back in proportion to what was put in; what comes back beyond that was earned, at no cost. The deals' own trades
  and entry fee are stored with no amount: a coin a deal bought that way has no known cost, and a trade of it back into
  the deal's coin hands its cost back to the deals. A Redemption with no amount, which releases coins already bought,
  moves nothing.

Every rebuild replaces the stored costs whole (`place_coin_costs`).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Optional

from backend.database import SQLiteRepository
from backend.handover import Arrival, Handed, handed_over
from backend.history import swissborg as swissborg_history
from backend.history.balances import Entry
from backend.history.reconstruct import DUST, MarketPrices, PriceBook

SWISSBORG = swissborg_history.SOURCE
BUY, SELL, DEPOSIT, PAYOUTS, WITHDRAWAL = "Buy", "Sell", "Deposit", "Payouts", "Withdrawal"
SUBSCRIPTION, REDEMPTION = "Subscription", "Redemption"
CHF = "CHF"
CURRENCIES = frozenset({CHF, "EUR", "USD", "GBP"})


@dataclass
class Part:
    """Some of a coin: the quantity with a known cost, the quantity without one, and the known cost in CHF."""

    costed: float = 0.0
    unknown: float = 0.0
    cost_chf: float = 0.0

    @property
    def quantity(self) -> float:
        return self.costed + self.unknown

    def add(self, part: "Part") -> None:
        self.costed += part.costed
        self.unknown += part.unknown
        self.cost_chf += part.cost_chf

    def take(self, quantity: float) -> "Part":
        """Remove up to `quantity`, with its share of each kind and of the cost; returns what was removed."""
        held = self.quantity
        share = min(quantity / held, 1.0) if held > DUST else 0.0
        taken = Part(self.costed * share, self.unknown * share, self.cost_chf * share)
        self.costed -= taken.costed
        self.unknown -= taken.unknown
        self.cost_chf -= taken.cost_chf
        return taken

    def becoming(self, quantity: float) -> "Part":
        """The same mix of known and unknown cost, as `quantity` of another coin."""
        share = self.costed / self.quantity if self.quantity > DUST else 0.0
        return Part(quantity * share, quantity * (1 - share), self.cost_chf)


class _Walk:
    def __init__(self, prices: PriceBook, handed: dict[str, Handed]) -> None:
        self.prices, self.handed = prices, handed
        self.coins: dict[str, Part] = {}
        self.deals: dict[str, Part] = {}  # what each coin's Alpha deals hold of it: subscribed, not yet redeemed
        self.sold: Optional[tuple[Entry, Part]] = None  # the Sell a Buy in the next row takes over

    def coin(self, name: str) -> Part:
        return self.coins.setdefault(name, Part())

    def in_deals(self, name: str) -> Part:
        return self.deals.setdefault(name, Part())

    def deposit(self, index: int, entry: Entry, quantity: float) -> Part:
        """A currency at its day's rate; a coin with what the Binance withdrawal it proven was took out; else unknown."""
        if entry.coin in CURRENCIES:
            rate = 1.0 if entry.coin == CHF else self.prices.chf_rate(entry.coin, date.fromisoformat(entry.day))
            return Part(costed=quantity, cost_chf=quantity * rate) if rate is not None else Part(unknown=quantity)
        handed = self.handed.get(str(index))
        if handed is None:
            return Part(unknown=quantity)
        return Part(costed=handed.costed, unknown=quantity - handed.costed, cost_chf=handed.cost_chf)

    def buy(self, entry: Entry, quantity: float) -> None:
        """Take over what the Sell in the row before took out. A deal's own trade back into its coin has no amount:
        the cost goes back to the deals, which its Redemption returns."""
        sold, self.sold = self.sold, None
        if not (sold and sold[0].at == entry.at and sold[0].coin != entry.coin):
            self.coin(entry.coin).add(Part(unknown=quantity))
        elif quantity > DUST:
            self.coin(entry.coin).add(sold[1].becoming(quantity))
        else:
            self.in_deals(entry.coin).cost_chf += sold[1].cost_chf

    def redeem(self, entry: Entry, quantity: float) -> None:
        """Bring back from the deals what was put in, with its cost; what comes back beyond it was earned, at no cost."""
        back = self.in_deals(entry.coin).take(quantity)
        self.coin(entry.coin).add(back)
        self.coin(entry.coin).add(Part(costed=quantity - back.quantity))

    def apply(self, index: int, entry: Entry) -> None:
        change = float(entry.change)
        if entry.operation == SELL:
            self.sold = (entry, self.coin(entry.coin).take(-change))
            return
        if entry.operation == BUY:
            self.buy(entry, change)
        elif entry.operation == DEPOSIT:
            self.coin(entry.coin).add(self.deposit(index, entry, change))
        elif entry.operation == PAYOUTS:
            self.coin(entry.coin).add(Part(costed=change))
        elif entry.operation == WITHDRAWAL:
            self.coin(entry.coin).take(-change)
        elif entry.operation == SUBSCRIPTION:
            self.in_deals(entry.coin).add(self.coin(entry.coin).take(-change))
        elif entry.operation == REDEMPTION and change > DUST:
            self.redeem(entry, change)
        self.sold = None


def _arrivals(entries: list[Entry]) -> list[Arrival]:
    """Each deposit of a coin, keyed by its row: none of them records a chain transaction."""
    return [Arrival(str(index), entry.at, entry.coin, float(entry.change)) for index, entry in enumerate(entries)
            if entry.operation == DEPOSIT and entry.coin not in CURRENCIES and entry.change > 0]


def swissborg_costs(repo: SQLiteRepository, prices: PriceBook) -> list[dict]:
    """Every coin the stored statement holds after its last row: its quantity, the part with a known cost, and that
    cost."""
    entries = swissborg_history.stored_entries(repo)
    walk = _Walk(prices, handed_over(repo, _arrivals(entries)))
    for index, entry in enumerate(entries):
        walk.apply(index, entry)
    return [{"coin": name, "quantity": part.quantity, "costed_quantity": part.costed, "cost_chf": round(part.cost_chf, 2)}
            for name, part in sorted(walk.coins.items()) if part.quantity > DUST]


def rebuild_place_costs(repo: SQLiteRepository, prices: Optional[PriceBook] = None) -> str:
    """Replace the stored cost of SwissBorg's coins with one worked out again from its stored statement."""
    costs = swissborg_costs(repo, prices or MarketPrices(repo))
    repo.replace_place_costs(SWISSBORG, costs)
    costed = sum(1 for cost in costs if cost["costed_quantity"] > DUST)
    return f"place costs: SwissBorg {costed} of {len(costs)} coins with a known cost"
