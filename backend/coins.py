"""Where each coin stands: how much is held, how it got there, what it cost, what it is worth.

Two halves meet here:

- The **coin history**, rebuilt from the stored flows by every sync (`sync.engine`) and with the
  reconstructed past (`python -m backend.history`), walks every stored Binance flow in order. Per coin it sums the recorded quantities by how they
  moved (bought, converted, deposited, withdrawn, rewards) and keeps what the coins cost in CHF,
  at average cost:
  - money from outside is counted at what it was worth that day: a card buy at the CHF it took
    (ECB rate for another currency), a fiat deposit at its amount, a coin deposit at what
    Crypto.com's export proves it cost when both record its transaction, else at its month close;
  - a swap (Convert, Auto-Invest, Dual Investment, trade, dust, token swap) hands the cost of
    what left to what came in;
  - a withdrawal or a sale takes its share of the cost out; rewards come in at no cost; what each
    withdrawal took out of the cost, and how much of what left the history held, is kept for the
    wallet it reached (`backend.wallet_cost`);
  - a coin leaving that the history never saw come in was bought somewhere the API does not
    show: that part is counted at its month close, so the coin it became still has a cost.
- The **coin balances**, refreshed by every sync (`sources.binance.sync_binance`): what each
  coin holds now across Spot and Earn, and its CHF value.

The same walk notes every coin at each month end that has passed (what was held, what it cost)
and prices it at that month's close, so `coin_pnl` can draw what a coin's holding was worth
minus what it cost, month by month, up to the figures the list shows today.

`coin_positions` joins them for `GET /coins`. When the history explains less than is held, the
difference is "not in history" (old rewards Binance no longer serves) and costs
nothing, unless it is most of the coin: then its cost is unknown. When the history explains
more than is held, only the share still held keeps its cost.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Optional

from backend.assets import binance_asset
from backend.database import SQLiteRepository
from backend.history import crypto_com
from backend.months import month_end, month_ends
from backend.history.reconstruct import (
    DUST,
    Flow,
    MarketPrices,
    PriceBook,
    _num,
    _paid_from_balance,
    binance_flows,
    binance_history,
)

# A difference this small next to what is held is rounding, not a missing record.
UNRECORDED_SHARE_IGNORED = 1e-6

BOUGHT, SOLD, CONVERTED, DEPOSITED, WITHDRAWN, REWARDS = "bought", "sold", "converted", "deposited", "withdrawn", "rewards"

# How each dataset moved a coin, from that coin's side.
KIND = {
    "deposits": DEPOSITED, "fiat_deposits": DEPOSITED,
    "withdrawals": WITHDRAWN, "fiat_withdrawals": WITHDRAWN,
    "dividends": REWARDS,
    "converts": CONVERTED, "trades": CONVERTED, "auto_invest": CONVERTED,
    "dual_investments": CONVERTED, "dust": CONVERTED,
}


@dataclass
class CoinHistory:
    asset: str
    quantity: float = 0.0  # what the history says is held; a coin never goes below zero
    cost_chf: float = 0.0  # what `quantity` cost
    flows: dict[str, float] = field(default_factory=lambda: defaultdict(float))  # kind -> recorded quantity

    def as_row(self) -> dict:
        return {"asset": self.asset, "quantity": self.quantity, "cost_chf": round(self.cost_chf, 2),
                "flows": {k: v for k, v in self.flows.items() if abs(v) >= DUST}}


def _kind(flow: Flow, asset: str) -> str:
    if flow.swap:
        return CONVERTED
    if flow.dataset in ("fiat_buys", "fiat_sells"):
        crypto = binance_asset(flow.row["cryptoCurrency"])
        if asset != crypto:
            return CONVERTED  # the fiat side, paid from or into the cash balance
        return BOUGHT if flow.dataset == "fiat_buys" else SOLD
    return KIND[flow.dataset]


def _day(flow: Flow) -> date:
    return date.fromisoformat(flow.at[:10])


# (chain transaction, coin) -> what the coins of that deposit cost in CHF where they were bought.
HandedCosts = dict[tuple[str, str], float]


class _Ledger:
    def __init__(self, prices: PriceBook, handed: Optional[HandedCosts] = None) -> None:
        self.prices = prices
        self.handed = handed or {}
        self.coins: dict[str, CoinHistory] = {}
        # Binance's withdrawal id -> how much of what left the history held, and the cost that left with it.
        self.withdrawals: dict[str, tuple[float, float]] = {}

    def coin(self, asset: str) -> CoinHistory:
        return self.coins.setdefault(asset, CoinHistory(asset))

    def market_chf(self, asset: str, qty: float, day: date) -> float:
        """What `qty` of `asset` was worth that month, or 0 when no market or rate says."""
        usd, usd_chf = self.prices.usd_price(asset, day), self.prices.chf_rate("USD", day)
        return qty * usd * usd_chf if usd is not None and usd_chf is not None else 0.0

    def fiat_chf(self, currency: str, amount: float, day: date) -> float:
        rate = self.prices.chf_rate(binance_asset(currency), day)
        return amount * rate if rate is not None else self.market_chf(binance_asset(currency), amount, day)

    def take_held(self, asset: str, qty: float) -> tuple[float, float]:
        """Remove up to `qty` of `asset` from what the history holds; returns how much it held of it, and its cost."""
        coin = self.coin(asset)
        held = max(coin.quantity, 0.0)
        explained = min(qty, held)
        cost = coin.cost_chf * explained / held if held > DUST else 0.0
        coin.cost_chf -= cost
        coin.quantity = held - explained
        if coin.quantity <= DUST:
            coin.quantity, coin.cost_chf = 0.0, 0.0
        return explained, cost

    def take(self, asset: str, qty: float, day: date) -> float:
        """Remove `qty` of `asset`; returns the cost that leaves with it."""
        explained, cost = self.take_held(asset, qty)
        if qty - explained > DUST:
            cost += self.market_chf(asset, qty - explained, day)
        return cost

    def give(self, incoming: dict[str, float], cost: float) -> None:
        """Add the incoming coins, sharing `cost` evenly between them."""
        for asset, qty in incoming.items():
            coin = self.coin(asset)
            coin.quantity += qty
            coin.cost_chf += cost / len(incoming)

    def outside_cost(self, flow: Flow, day: date) -> Optional[float]:
        """CHF brought in from outside the account by this flow; None when nothing came from outside."""
        row = flow.row
        if flow.dataset == "fiat_buys" and not _paid_from_balance(row):
            return self.fiat_chf(row["fiatCurrency"], _num(row, "sourceAmount"), day)
        if flow.dataset == "fiat_deposits":
            return self.fiat_chf(row["fiatCurrency"], _num(row, "amount"), day)
        if flow.dataset == "deposits":
            bought_for = self.handed.get((row.get("txId") or "", row["coin"]))
            if bought_for is not None:
                return bought_for
            return self.market_chf(binance_asset(row["coin"]), _num(row, "amount"), day)
        if flow.dataset == "dividends" and not flow.swap:
            return 0.0
        return None

    def withdraw(self, flow: Flow, net: dict[str, float]) -> None:
        """Coins leave the account with their share of the cost; nothing comes in for them to hand it to."""
        left = [self.take_held(asset, -qty) for asset, qty in net.items() if qty < -DUST]
        if flow.row.get("id"):
            self.withdrawals[str(flow.row["id"])] = (sum(q for q, _ in left), sum(c for _, c in left))

    def apply(self, flow: Flow) -> None:
        day = _day(flow)
        net: dict[str, float] = defaultdict(float)
        for raw, qty in flow.deltas.items():
            asset = binance_asset(raw)
            net[asset] += qty
            self.coin(asset).flows[_kind(flow, asset)] += qty
        if flow.dataset == "withdrawals":
            self.withdraw(flow, net)
            return
        moved = sum(self.take(a, -q, day) for a, q in net.items() if q < -DUST)
        incoming = {a: q for a, q in net.items() if q > DUST}
        if incoming:
            outside = self.outside_cost(flow, day)
            self.give(incoming, moved if outside is None else outside + moved)


MonthEnds = dict[date, dict[str, tuple[float, float]]]  # month end -> asset -> (quantity, cost_chf)


def _replay(records: dict[str, list[dict]], prices: PriceBook, stop: Optional[date] = None,
            handed: Optional[HandedCosts] = None) -> tuple[_Ledger, MonthEnds]:
    """Walk every stored flow; with `stop`, note each coin seen so far at every month end before it."""
    ledger = _Ledger(prices, handed)
    flows = binance_flows(records)
    ends = month_ends(_day(flows[0]), stop) if flows and stop else []
    noted: MonthEnds = {}

    def note_until(day: Optional[date]) -> None:
        while len(noted) < len(ends) and (day is None or ends[len(noted)] < day):
            noted[ends[len(noted)]] = {a: (c.quantity, c.cost_chf) for a, c in ledger.coins.items()}

    for flow in flows:
        note_until(_day(flow))
        ledger.apply(flow)
    note_until(None)
    return ledger, noted


def _history_rows(ledger: _Ledger) -> list[dict]:
    return [coin.as_row() for coin in sorted(ledger.coins.values(), key=lambda c: c.asset)]


def _withdrawal_rows(ledger: _Ledger) -> list[dict]:
    """Every crypto withdrawal, by Binance's id: the cost in CHF it took out of Binance, and the quantity that cost
    was for (fee included). Any more that left was not in history: its cost is unknown."""
    return [{"withdrawal_id": key, "quantity": qty, "cost_chf": cost} for key, (qty, cost) in ledger.withdrawals.items()]


def coin_histories(records: dict[str, list[dict]], prices: PriceBook) -> list[dict]:
    """Per coin, from the stored Binance history: recorded quantities by kind, and the cost of what is left."""
    ledger, _ = _replay(records, prices)
    return _history_rows(ledger)


def coin_month_ends(records: dict[str, list[dict]], prices: PriceBook, today: date,
                    handed: Optional[HandedCosts] = None) -> list[dict]:
    """Every coin at each month end before `today`'s month, from its first flow on: held, cost, and worth.

    The worth is the quantity at that month's close; None when no market or rate prices it then.
    """
    _, noted = _replay(records, prices, stop=today.replace(day=1), handed=handed)
    rows = []
    for end, coins in noted.items():
        usd_chf = prices.chf_rate("USD", end)
        for asset, (qty, cost) in sorted(coins.items()):
            usd = prices.usd_price(asset, end) if qty > DUST else 0.0
            worth = None if usd is None or usd_chf is None else round(qty * usd * usd_chf, 2)
            rows.append({"asset": asset, "month": end.strftime("%Y-%m"), "quantity": qty,
                         "cost_chf": round(cost, 2), "worth_chf": worth})
    return rows


def rebuild_coins(repo: SQLiteRepository, prices: Optional[PriceBook] = None, today: Optional[date] = None) -> str:
    """Replace every coin's story, its month ends and its withdrawals' cost with ones rebuilt from the stored history."""
    records, prices = binance_history(repo), prices or MarketPrices(repo)
    handed = crypto_com.withdrawn_costs(crypto_com.stored_movements(repo))
    ledger, _ = _replay(records, prices, handed=handed)
    histories = _history_rows(ledger)
    months = coin_month_ends(records, prices, today or datetime.now(timezone.utc).date(), handed)
    repo.replace_coin_history(histories, months, _withdrawal_rows(ledger))
    return f"coins: {len(histories)} with a Binance history"


def coin_positions(balances: list[dict], histories: list[dict]) -> list[dict]:
    """Every coin held now: quantity, worth, cost of that quantity, and how it got there. Largest first.

    `unrecorded` is what the history does not explain: held now minus every recorded movement.
    A coin the history explains less than half of has no cost (None): too much of it is unknown.
    """
    by_asset = {h["asset"]: h for h in histories}
    positions = []
    for bal in balances:
        held = bal["quantity"]
        history = by_asset.get(bal["asset"], {"quantity": 0.0, "cost_chf": 0.0, "flows": {}})
        unrecorded = held - sum(history["flows"].values())
        if abs(unrecorded) <= UNRECORDED_SHARE_IGNORED * held:
            unrecorded = 0.0
        known = history["quantity"]
        cost: Optional[float] = history["cost_chf"] * min(1.0, held / known) if known > DUST else 0.0
        if unrecorded > held / 2:
            cost = None
        positions.append({
            "asset": bal["asset"],
            "quantity": held,
            "worth_chf": bal["value_chf"],
            "cost_chf": None if cost is None else round(cost, 2),
            "flows": history["flows"],
            "unrecorded": unrecorded,
        })
    return sorted(positions, key=lambda p: (p["worth_chf"] is None, -(p["worth_chf"] or 0.0), p["asset"]))


COST_UNKNOWN, NO_PRICE = "cost_unknown", "no_price"


def coin_pnl(position: dict, months: list[dict], synced_at: str) -> dict:
    """What one coin's holding was worth minus what it cost: at each past month end, then now.

    `position` is the coin as `coin_positions` shows it, `months` its stored month ends. A coin whose
    cost or worth is unknown today has no line (`status` says which); a month no price reaches is
    left out. The last point is the last sync's, the same figures the list shows.
    """
    if position["worth_chf"] is None:
        return {"asset": position["asset"], "status": NO_PRICE, "points": []}
    if position["cost_chf"] is None:
        return {"asset": position["asset"], "status": COST_UNKNOWN, "points": []}

    def point(day: str, worth: float, cost: float, now: bool = False) -> dict:
        return {"date": day, "worth_chf": worth, "cost_chf": cost, "pnl_chf": round(worth - cost, 2), "now": now}

    points = [point(month_end(m["month"]).isoformat(), m["worth_chf"], m["cost_chf"]) for m in months
              if m["worth_chf"] is not None]
    points.append(point(synced_at, position["worth_chf"], position["cost_chf"], now=True))
    return {"asset": position["asset"], "status": "ok", "points": points}
