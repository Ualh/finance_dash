"""Put in, worth and profit of each exchange place that has stored flows (`backend.flows`).

Profit is worth now less what was put in, the account profit of IBKR's Stocks page. A figure the data cannot
back is None, never zero: a flow no rate reaches makes the put in, and with it the profit, unknown, and the
flows without a price are named so the owner can see why, those whose price source did not answer (`unanswered`)
apart from those no market prices. What was deposited or withdrawn counts the priced flows, and is None when there
are such flows and none has a price. When only withdrawals lack a price, what was put in is
at most what the priced flows say, so the profit is at least `profit_at_least_chf`.

BloFin and Capital.com also carry what their trading made (`flows.blofin_explanation`,
`flows.capital_com_explanation`), shown beside the profit and never added to it, with the part of the profit the
trading does not explain: coins still held that moved in price, tokens withdrawn, and exchange rates since the money
moved. A place whose records are flagged as trading is marked `trading`.
"""
from __future__ import annotations

from typing import Optional

from backend import flows as flows_module
from backend.database import SQLiteRepository
from backend.freshness import LABELS
from backend.history.blofin import SOURCE as BLOFIN
from backend.history.capital_com import SOURCE as CAPITAL_COM
from backend.history.reconstruct import PriceBook

EXPLANATIONS = {BLOFIN: flows_module.blofin_explanation, CAPITAL_COM: flows_module.capital_com_explanation}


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


def _priced_total(total: float, flows: list[flows_module.Flow], unpriced: tuple[flows_module.Flow, ...]) -> Optional[float]:
    """What the priced flows of one direction add up to; None when there are some and none has a price."""
    return None if flows and all(f in unpriced for f in flows) else total


def _explanation(repo: SQLiteRepository, prices: PriceBook, place: str, profit: Optional[float]) -> Optional[dict]:
    explain = EXPLANATIONS.get(place)
    trading = explain(repo, prices) if explain else None
    if trading is None:
        return None
    parts = [trading["realised_pnl_chf"], trading["trading_fees_chf"], trading["funding_fees_chf"]]
    unexplained = None if profit is None or None in parts else round(profit - sum(parts), 2)
    return {**trading, "unexplained_chf": unexplained}


def _place(repo: SQLiteRepository, prices: PriceBook, place: str, flows: list[flows_module.Flow],
           trading: set[str]) -> dict:
    money = flows_module.put_in(flows, prices)
    worth = _worth(repo, place)
    profit = _profit(worth, money.put_in_chf)
    between_places = flows_module.put_in([f for f in flows if f.counterparty], prices)
    return {
        "key": place,
        "name": LABELS.get(place, place),
        "trading": place in trading,
        "since": min(f.day for f in flows),
        "worth_chf": worth,
        "put_in_chf": money.put_in_chf,
        "deposited_chf": _priced_total(money.deposited_chf, [f for f in flows if f.amount > 0], money.unpriced),
        "withdrawn_chf": _priced_total(money.withdrawn_chf, [f for f in flows if f.amount < 0], money.unpriced),
        "profit_chf": profit,
        "profit_at_least_chf": _profit_at_least(worth, money),
        "from_other_places_chf": between_places.put_in_chf,
        "unpriced": [{"coin": f.coin, "amount": f.amount, "day": f.day, "unanswered": f in money.unanswered}
                     for f in money.unpriced],
        "explanation": _explanation(repo, prices, place, profit),
    }


def place_profits(repo: SQLiteRepository, prices: PriceBook) -> dict:
    """Every place with flows, and the money put in from outside all of them (a transfer between them counted once)."""
    by_place = flows_module.place_flows(repo)
    everything = [f for flows in by_place.values() for f in flows]
    trading = repo.trading_sources()
    return {
        "places": [_place(repo, prices, place, flows, trading) for place, flows in by_place.items()],
        "external_put_in_chf": flows_module.put_in(flows_module.external(everything), prices).put_in_chf if everything else None,
    }
