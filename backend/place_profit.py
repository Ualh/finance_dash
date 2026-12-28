"""Put in, worth and profit of each exchange place that has stored flows (`backend.flows`).

Profit is worth now less what was put in, the account profit of IBKR's Stocks page. A figure the data cannot
back is None, never zero: a flow no rate reaches makes the put in, and with it the profit, unknown, and the
flows without a price are named so the owner can see why. When only withdrawals lack a price, what was put in is
at most what the priced flows say, so the profit is at least `profit_at_least_chf`. When every deposit, or every
withdrawal, lacks a price, their total is unknown too.

A price source that cannot be reached leaves out only the figures that need it: the flows it did not answer for are
named in `unanswered`, apart from those no market prices (`unpriced`), since asking again later can price them.

BloFin and Capital.com also carry what their trading made (`flows.blofin_explanation`,
`flows.capital_com_explanation`), shown beside the profit and never added to it, with the part of the profit the
trading does not explain: coins still held that moved in price, tokens withdrawn, and exchange rates since the money
moved. A place whose records are flagged as trading is marked `trading`.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Callable, Optional, TypeVar

import requests

from backend import flows as flows_module
from backend.database import SQLiteRepository
from backend.freshness import LABELS
from backend.history.blofin import SOURCE as BLOFIN
from backend.history.capital_com import SOURCE as CAPITAL_COM
from backend.history.reconstruct import PriceBook

EXPLANATIONS = {BLOFIN: flows_module.blofin_explanation, CAPITAL_COM: flows_module.capital_com_explanation}

logger = logging.getLogger(__name__)
T = TypeVar("T")


class ReachablePrices:
    """A price book whose source may be down: a price it does not answer for is None, and is counted as a miss."""

    def __init__(self, prices: PriceBook) -> None:
        self._prices = prices
        self._misses = 0
        self._logged: set[str] = set()

    @property
    def unanswered(self) -> bool:
        """Whether any price asked for so far went unanswered."""
        return self._misses > 0

    def _ask(self, name: str, ask: Callable[[], Optional[float]]) -> Optional[float]:
        try:
            return ask()
        except requests.RequestException as exc:
            self._misses += 1
            if name not in self._logged:
                self._logged.add(name)
                logger.warning("No price source answered for %s: %s", name, exc)
            return None

    def usd_price(self, asset: str, day: date) -> Optional[float]:
        return self._ask(asset, lambda: self._prices.usd_price(asset, day))

    def chf_rate(self, currency: str, day: date) -> Optional[float]:
        return self._ask(currency, lambda: self._prices.chf_rate(currency, day))

    def went_unanswered(self, flow: flows_module.Flow) -> bool:
        """Whether a flow without a price can get one later: its coin or the rate went unanswered. A coin no market
        prices never will, whether the rate is known or not, and one moved this month waits for the month's close."""
        day = date.fromisoformat(flow.valued_on)
        usd, coin_unanswered = self.missed_in(lambda: self.usd_price(flow.coin, day))
        if usd is None:
            return coin_unanswered and flow.valued_on[:7] < datetime.now(timezone.utc).strftime("%Y-%m")
        return self.missed_in(lambda: self.chf_rate("USD", day))[1]

    def missed_in(self, work: Callable[[], T]) -> tuple[T, bool]:
        """What `work` gives, and whether a price it asked for went unanswered."""
        before = self._misses
        return work(), self._misses > before


def _worth(repo: SQLiteRepository, place: str) -> Optional[float]:
    values = [h["value_chf"] for h in repo.list_holdings() if h["source"] == place]
    return round(sum(values), 2) if values else None


def _profit(worth: Optional[float], put_in: Optional[float]) -> Optional[float]:
    return None if worth is None or put_in is None else round(worth - put_in, 2)


def _profit_at_least(worth: Optional[float], money: flows_module.PutIn) -> Optional[float]:
    """The profit when the withdrawals no price reaches are counted as worth nothing: it can only be more."""
    if worth is None or money.put_in_chf is not None or any(f.amount > 0 for f in money.unpriced):
        return None
    return round(worth - (money.deposited_chf - money.withdrawn_chf), 2)


def _known_part(total: float, unpriced: list[flows_module.Flow]) -> Optional[float]:
    """The total of the deposits, or of the withdrawals, that have a price; None when some exist and none has one."""
    return None if unpriced and total == 0 else total


def _named(flows: list[flows_module.Flow]) -> list[dict]:
    return [{"coin": f.coin, "amount": f.amount, "day": f.day} for f in flows]


def _explanation(repo: SQLiteRepository, prices: ReachablePrices, place: str,
                 profit: Optional[float]) -> tuple[Optional[dict], bool]:
    """What the place's trading made, and whether a figure of it is missing because a price source did not answer."""
    explain = EXPLANATIONS.get(place)
    if explain is None:
        return None, False
    trading, unanswered = prices.missed_in(lambda: explain(repo, prices))
    if trading is None:
        return None, False
    parts = [trading["realised_pnl_chf"], trading["trading_fees_chf"], trading["funding_fees_chf"]]
    unexplained = None if profit is None or None in parts else round(profit - sum(parts), 2)
    return {**trading, "unexplained_chf": unexplained}, unanswered


def _place(repo: SQLiteRepository, prices: ReachablePrices, place: str, flows: list[flows_module.Flow],
           trading: set[str]) -> dict:
    money = flows_module.put_in(flows, prices)
    worth = _worth(repo, place)
    profit = _profit(worth, money.put_in_chf)
    unanswered = [f for f in money.unpriced if prices.went_unanswered(f)]
    explanation, explanation_unanswered = _explanation(repo, prices, place, profit)
    between_places = flows_module.put_in([f for f in flows if f.counterparty], prices)
    return {
        "key": place,
        "name": LABELS.get(place, place),
        "trading": place in trading,
        "since": min(f.day for f in flows),
        "worth_chf": worth,
        "put_in_chf": money.put_in_chf,
        "deposited_chf": _known_part(money.deposited_chf, [f for f in money.unpriced if f.amount > 0]),
        "withdrawn_chf": _known_part(money.withdrawn_chf, [f for f in money.unpriced if f.amount < 0]),
        "profit_chf": profit,
        "profit_at_least_chf": _profit_at_least(worth, money),
        "from_other_places_chf": between_places.put_in_chf,
        "unpriced": _named([f for f in money.unpriced if f not in unanswered]),
        "unanswered": _named(unanswered),
        "explanation": explanation,
        "explanation_unanswered": explanation_unanswered,
    }


def place_profits(repo: SQLiteRepository, prices: PriceBook) -> dict:
    """Every place with flows, and the money put in from outside all of them (a transfer between them counted once)."""
    reachable = ReachablePrices(prices)
    by_place = flows_module.place_flows(repo)
    everything = [f for flows in by_place.values() for f in flows]
    trading = repo.trading_sources()
    return {
        "places": [_place(repo, reachable, place, flows, trading) for place, flows in by_place.items()],
        "external_put_in_chf": flows_module.put_in(flows_module.external(everything), reachable).put_in_chf if everything else None,
    }
