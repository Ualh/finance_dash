"""What the coins held at a place other than Binance cost: SwissBorg's, from its stored statement.

The statement (`backend.history.swissborg`) keeps every movement since its first day at SwissBorg, oldest first. The
walk replays it once and keeps each coin at average cost, as Binance's coins are kept (`backend.coins`), with one
difference: part of a coin can have no known cost. Each coin holds a quantity whose cost is known, a quantity whose cost
is not, and the known cost in CHF. Whatever leaves takes the same share of both quantities and of the cost, so a coin
bought from one that was half costed is half costed too. A cost is never guessed: what the statement does not prove
stays unknown, and the Crypto page names it ("Cost known for X of Y").

- **A trade is a Sell row directly followed by its Buy row, in the same second, of another coin.** The statement writes
  each trade that way; time alone does not pair them, as several trades can share a second. The Buy takes over what
  the Sell took out, except a currency: francs a sale brings in cost their amount (another currency the ECB rate of
  its day), and the sold coin's cost leaves, as a sale's does at Binance.
- A deposit of a currency costs its amount in CHF, at the ECB rate of its day. A deposit of a coin proven to be a
  Binance withdrawal (`backend.handover`) has the cost that withdrawal took out of Binance's. A currency no rate
  reaches, and a coin deposited from where no record says, has no known cost.
- Payouts (staking, cashback, rewards) arrive at no cost, as Binance's rewards do.
- A withdrawal takes its share of the cost out. So does a fee, a withdrawal's or one charged on its own: it pays for no
  coin the cost could pass to.
- **Alpha deals** (ADR 0020). A Subscription takes its share of the cost into the coin's deals, and a Redemption brings
  it back in proportion to what was put in; what comes back beyond that was earned, at no cost. The deals' own trades
  and entry fee are stored with no amount: a coin a deal bought that way has no known cost, and a trade of it back into
  the deal's coin hands its cost back to the deals. Once the deals that traded hold none of what they bought, they are
  over: the next Redemption brings back every cost left in them, so a deal that lost shows its loss. What was put in
  since the deals last bought is a deal still waiting to trade: it stays in the deals, unless the Redemption that ends
  the others returns at least all of it as well. A Redemption with no amount, which releases coins already bought, moves
  nothing, and anything a deal buys, francs included, has no known cost.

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
BUY, SELL, DEPOSIT, PAYOUTS = "Buy", "Sell", "Deposit", "Payouts"
LEAVES = frozenset({swissborg_history.WITHDRAWAL, swissborg_history.FEE})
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
        # What each coin's deals bought with it and still hold, by the coin bought: while any is left, they are open.
        self.bought_in_deals: dict[str, dict[str, float]] = {}
        # What each coin's deals took in since they last bought: a deal that has not traded yet, which stays when the
        # deals that did trade are over.
        self.waiting: dict[str, Part] = {}
        self.sold: Optional[tuple[Entry, Part]] = None  # the Sell a Buy in the next row takes over

    def coin(self, name: str) -> Part:
        return self.coins.setdefault(name, Part())

    def in_deals(self, name: str) -> Part:
        return self.deals.setdefault(name, Part())

    def currency(self, entry: Entry, quantity: float) -> Part:
        """Francs at their amount, another currency at the ECB rate of its day; unknown when no rate reaches it."""
        rate = 1.0 if entry.coin == CHF else self.prices.chf_rate(entry.coin, date.fromisoformat(entry.day))
        return Part(costed=quantity, cost_chf=quantity * rate) if rate is not None else Part(unknown=quantity)

    def deposit(self, index: int, entry: Entry, quantity: float) -> Part:
        """A currency at its value; a coin with the cost the Binance withdrawal it is proven to be took out of
        Binance's; anything else with no known cost."""
        if entry.coin in CURRENCIES:
            return self.currency(entry, quantity)
        handed = self.handed.get(str(index))
        if handed is None:
            return Part(unknown=quantity)
        return Part(costed=handed.costed, unknown=quantity - handed.costed, cost_chf=handed.cost_chf)

    def buy(self, entry: Entry, quantity: float) -> None:
        """Take over what the Sell in the row before took out; a currency a sale brings in is worth its amount, and the
        sold coin's cost leaves. A deal's own trades have no amount on their deal coin's side: what a deal buys has no
        known cost, and what it sells hands its cost back to the deals, which their Redemption returns."""
        sold, self.sold = self.sold, None
        if not (sold and sold[0].at == entry.at and sold[0].coin != entry.coin):
            self.coin(entry.coin).add(Part(unknown=quantity))
            return
        sale, part = sold
        if quantity <= DUST:
            self.in_deals(entry.coin).cost_chf += part.cost_chf
            held = self.bought_in_deals.setdefault(entry.coin, {})
            held[sale.coin] = held.get(sale.coin, 0.0) + float(sale.change)
        elif sale.change == 0:
            held = self.bought_in_deals.setdefault(sale.coin, {})
            held[entry.coin] = held.get(entry.coin, 0.0) + quantity
            self.waiting[sale.coin] = Part()
            self.coin(entry.coin).add(Part(unknown=quantity))
        elif entry.coin in CURRENCIES:
            self.coin(entry.coin).add(self.currency(entry, quantity))
        else:
            self.coin(entry.coin).add(part.becoming(quantity))

    def subscribe(self, entry: Entry, quantity: float) -> None:
        part = self.coin(entry.coin).take(quantity)
        self.in_deals(entry.coin).add(part)
        self.waiting.setdefault(entry.coin, Part()).add(Part(part.costed, part.unknown, part.cost_chf))

    def redeem(self, entry: Entry, quantity: float) -> None:
        """Bring back from the deals what was put in, with its cost, in proportion; what comes back beyond it was
        earned, at no cost. Once the deals that traded hold nothing they bought, they are over: every cost they still
        hold comes back, so a deal that lost shows its loss. What was put in since the deals last bought stays, unless
        the Redemption returns at least all of it beyond the deals that are over: then it comes back with its cost."""
        deals, waiting = self.in_deals(entry.coin), self.waiting.setdefault(entry.coin, Part())
        bought = self.bought_in_deals.get(entry.coin, {})
        if bought and all(left <= DUST for left in bought.values()):
            over = Part(deals.costed - waiting.costed, deals.unknown - waiting.unknown,
                        deals.cost_chf - waiting.cost_chf)
            back = over.becoming(min(quantity, over.quantity))
            if quantity - over.quantity >= waiting.quantity - DUST:  # it returns all that waits too
                back.add(waiting)
                waiting = self.waiting[entry.coin] = Part()
            self.deals[entry.coin] = Part(waiting.costed, waiting.unknown, waiting.cost_chf)
            self.bought_in_deals[entry.coin] = {}
        else:
            share = min(quantity / deals.quantity, 1.0) if deals.quantity > DUST else 0.0
            back = deals.take(quantity)
            waiting.take(waiting.quantity * share)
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
        elif entry.operation in LEAVES:
            self.coin(entry.coin).take(-change)
        elif entry.operation == SUBSCRIPTION:
            self.subscribe(entry, -change)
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
    return [{"coin": name, "quantity": part.quantity, "costed_quantity": part.costed,
             "cost_chf": round(part.cost_chf, 2)} for name, part in sorted(walk.coins.items()) if part.quantity > DUST]


def rebuild_place_costs(repo: SQLiteRepository, prices: Optional[PriceBook] = None) -> str:
    """Replace the stored cost of SwissBorg's coins with one worked out again from its stored statement."""
    costs = swissborg_costs(repo, prices or MarketPrices(repo))
    repo.replace_place_costs(SWISSBORG, costs)
    costed = sum(1 for cost in costs if cost["costed_quantity"] > DUST)
    return f"place costs: SwissBorg {costed} of {len(costs)} coins with a known cost"
