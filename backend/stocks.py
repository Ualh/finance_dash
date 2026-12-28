"""The IBKR account and each stock in it: what is held, what it cost, what it is worth, over time.

Everything is read from the stored Flex history (`backend.history.ibkr`) and the stocks the last
sync read; amounts are in CHF, the account's base currency taken at each day's rate.

- The **account**: its worth is its value; what was **put in** is the money deposited less the money
  taken out, each at its day's rate. Its profit is worth minus put in, so a deposit raises both and
  is never profit. On its profit-and-loss line (`coin_pnl`), what was put in stands where a coin's
  cost stands. At each past month end the same, from the value IBKR reported for that day and
  the deposits up to it. Shares transferred in from elsewhere are money put in that no deposit
  shows: with any transfer stored, what was put in is unknown.
- A **stock**: its trades are walked in order, at average cost: a buy adds what it took (price and
  commission), a sale takes its share of the cost out; a buy whose day has no rate leaves the cost
  unknown until the stock is sold out. At each month end the quantity then is
  priced at the close IBKR reports for the last day of that month it was held (Prior Period
  Positions). When the trades explain less than is held (shares moved in, a split), the difference
  is "not in history", with the rule coins follow (`backend.coins.coin_positions`).
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

from backend.coins import coin_pnl, coin_positions
from backend.history import ibkr as history
from backend.history.reconstruct import DUST, PriceBook
from backend.months import month_ends
from backend.place_profit import ReachablePrices

BOUGHT, SOLD = "bought", "sold"
# Trades in these categories exchange one currency for another: no stock comes of them.
NOT_STOCKS = frozenset({"CASH"})


@dataclass
class _Stock:
    quantity: float = 0.0
    cost_chf: Optional[float] = 0.0  # None once a buy had no rate, until the stock is sold out
    flows: dict[str, float] = field(default_factory=lambda: defaultdict(float))


@dataclass(frozen=True)
class Account:
    """The stored history, and the account's base currency with what one unit of it was in CHF."""

    nav: list[history.NavDay]
    deposits: list[history.Deposit]
    trades: list[dict]
    prior_positions: list[dict]
    transferred: bool
    prices: ReachablePrices

    @property
    def base(self) -> str:
        return self.nav[-1].currency if self.nav else "CHF"

    @property
    def unanswered(self) -> bool:
        """Whether a rate asked for so far went unanswered, so a later load can know it; a rate its source answered it
        does not publish is not that."""
        return self.prices.unanswered

    def in_chf(self, amount: float, day: str) -> Optional[float]:
        rate = self.prices.chf_rate(self.base, date.fromisoformat(day))
        return None if rate is None else amount * rate


def load_account(repo, prices: PriceBook) -> Account:
    return Account(
        nav=history.nav_days(history.stored(repo, "nav")),
        deposits=history.deposits(history.stored(repo, "cash_transactions")),
        trades=sorted((t for t in history.stored(repo, "trades")
                       if t.get("assetCategory") not in NOT_STOCKS and history.trade_day(t)),
                      key=history.trade_day),
        prior_positions=history.stored(repo, "prior_positions"),
        transferred=bool(repo.list_history_records(history.SOURCE, "transfers")),
        prices=ReachablePrices(prices),
    )


# --- The account ----------------------------------------------------------------------------

def _moved(account: Account, until: Optional[str]) -> Optional[tuple[float, float]]:
    if account.transferred:
        return None
    deposited = withdrawn = 0.0
    for deposit in account.deposits:
        if until is not None and deposit.day > until:
            break
        amount = account.in_chf(deposit.amount, deposit.day)
        if amount is None:
            return None
        if amount >= 0:
            deposited += amount
        else:
            withdrawn -= amount
    return deposited, withdrawn


def moved(account: Account) -> Optional[tuple[float, float]]:
    """All the money deposited and all taken out, each in CHF at its day's rate; None as `put_in`."""
    money = _moved(account, None)
    return None if money is None else (round(money[0], 2), round(money[1], 2))


def put_in(account: Account, until: Optional[str] = None) -> Optional[float]:
    """Money deposited less money taken out, up to the day `until` (all of it without), in CHF.

    None when shares were transferred in or out, or a day's rate is unknown.
    """
    money = _moved(account, until)
    return None if money is None else round(money[0] - money[1], 2)


def account_months(account: Account, today: date) -> list[dict]:
    """The account at each month end before `today`'s month: worth (its value then) and what was put in by then."""
    if not account.nav:
        return []
    months = []
    for end in month_ends(date.fromisoformat(account.nav[0].day), today.replace(day=1)):
        day = end.isoformat()
        worth = account.in_chf(history.value_on(account.nav, day).value, day)
        put_in_by_then = put_in(account, day)
        if worth is not None and put_in_by_then is not None:
            months.append({"month": day[:7], "worth_chf": round(worth, 2), "cost_chf": put_in_by_then})
    return months


def account_pnl(account: Account, worth_now: float, synced_at: str, today: date) -> dict:
    """The account's worth minus what was put in, at each month end and now: the `coin_pnl` line."""
    position = {"asset": "IBKR", "worth_chf": worth_now, "cost_chf": put_in(account)}
    return coin_pnl(position, account_months(account, today), synced_at)


# --- Stocks ---------------------------------------------------------------------------------

def _replay(account: Account, stop: Optional[date] = None) -> tuple[dict[str, _Stock], dict[str, dict[str, tuple[float, float]]]]:
    """Walk every trade; with `stop`, note each stock held at every month end before it.

    Returns each stock by conid, and month end -> conid -> (quantity, cost in CHF).
    """
    stocks: dict[str, _Stock] = defaultdict(_Stock)
    ends = month_ends(date.fromisoformat(history.trade_day(account.trades[0])), stop) if account.trades and stop else []
    noted: dict[str, dict[str, tuple[float, float]]] = {}

    def note_until(day: Optional[str]) -> None:
        while len(noted) < len(ends) and (day is None or ends[len(noted)].isoformat() < day):
            noted[ends[len(noted)].isoformat()] = {c: (h.quantity, h.cost_chf) for c, h in stocks.items()
                                                   if h.quantity > DUST}

    for trade in account.trades:
        day = history.trade_day(trade)
        note_until(day)
        stock = stocks[trade.get("conid") or trade.get("symbol") or ""]
        quantity = float(trade.get("quantity") or 0)
        if quantity > 0:
            spent = account.in_chf(-float(trade.get("netCash") or 0) * float(trade.get("fxRateToBase") or 1), day)
            stock.cost_chf = None if spent is None or stock.cost_chf is None else stock.cost_chf + spent
            stock.flows[BOUGHT] += quantity
        elif quantity < 0:
            held = stock.quantity
            if stock.cost_chf is not None:
                stock.cost_chf -= stock.cost_chf * min(-quantity, held) / held if held > DUST else 0.0
            stock.flows[SOLD] += quantity
        stock.quantity = max(stock.quantity + quantity, 0.0)
        if stock.quantity <= DUST:
            stock.quantity, stock.cost_chf = 0.0, 0.0
    note_until(None)
    return stocks, noted


def stock_positions(positions: list[dict], account: Account) -> list[dict]:
    """Every stock now: what it is, how many, worth, cost of that quantity, how it got there. Largest first."""
    stocks, _ = _replay(account)
    histories = [{"asset": conid, "quantity": h.quantity, "cost_chf": round(h.cost_chf or 0.0, 2),
                  "flows": {k: v for k, v in h.flows.items() if abs(v) > DUST}} for conid, h in stocks.items()]
    cost_unknown = {conid for conid, h in stocks.items() if h.cost_chf is None}
    balances = [{"asset": p["conid"], "quantity": p["quantity"], "value_chf": p["worth_chf"]} for p in positions]
    by_conid = {p["conid"]: p for p in positions}
    return [
        {**row, "asset": by_conid[row["asset"]]["symbol"], "conid": row["asset"],
         "cost_chf": None if row["asset"] in cost_unknown else row["cost_chf"],
         "name": by_conid[row["asset"]]["name"], "category": by_conid[row["asset"]]["category"]}
        for row in coin_positions(balances, histories)
    ]


def _closes(account: Account, conid: str) -> list[tuple[str, float]]:
    """One stock's close on every day IBKR reports it, in the base currency, oldest first."""
    rows = []
    for row in account.prior_positions:
        day = history.flex_day(row.get("date"))
        if (row.get("conid") or row.get("symbol")) == conid and day and row.get("price"):
            rows.append((day, float(row["price"]) * float(row.get("fxRateToBase") or 1)))
    return sorted(rows)


def stock_months(account: Account, conid: str, today: date) -> list[dict]:
    """One stock at each month end it was held, before `today`'s month: held, cost, and worth.

    The worth is the quantity at the last close IBKR reports in that month; None when it reports none or its day's rate
    is unknown. A month where the cost is unknown is left out.
    """
    _, noted = _replay(account, stop=today.replace(day=1))
    closes = _closes(account, conid)
    months = []
    for end, held in noted.items():
        if conid not in held:
            continue
        quantity, cost = held[conid]
        if cost is None:
            continue
        close = next((price for day, price in reversed(closes) if end[:7] == day[:7] and day <= end), None)
        worth = None if close is None else account.in_chf(quantity * close, end)
        months.append({"month": end[:7], "quantity": quantity, "cost_chf": round(cost, 2),
                       "worth_chf": None if worth is None else round(worth, 2)})
    return months


def stock_pnl(position: dict, account: Account, synced_at: str, today: date) -> dict:
    """One stock's worth minus its cost at each month end and now: the `coin_pnl` line."""
    return coin_pnl(position, stock_months(account, position["conid"], today), synced_at)
