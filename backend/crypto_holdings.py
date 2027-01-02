"""Every coin held, once, over every exchange and wallet that holds it: the Crypto page's list.

The list is built from the same holdings the crypto headline sums (every shown source whose class is crypto), so the
coins and the lines that are not split by coin add up to it:

- **Binance** gives its coins (`coin_balances`, each with its cost from `backend.coins`) apart from its wallet totals
  (`holdings`). What the wallet totals hold beyond the coins (a wallet not read coin by coin, a coin no market prices, a
  valuation of another moment) is one line not split by coin, unless it is no more than rounding each of those figures
  to a centime can add up to.
- **A Bitcoin wallet** holds bitcoin, with the cost of the part Binance sent it (`backend.wallet_cost`).
- **An exchange** stores one line per account and coin ("Bitget Spot SOL"); a line for a whole account ("Bitget Futures",
  at the exchange's own valuation) gives only a total. An exported account (CoinEx, SwissBorg) also holds the coins its
  ledger shows but no market prices: they appear without a worth. SwissBorg's coins carry the cost its statement
  proves (`backend.place_cost`).
- **Anything else** counted under crypto (Capital.com, a holding typed by hand) gives only its total.

A ticker is not an identity (ADR 0022). Lines merge into one coin only when they are the same coin: a coin in
`SAME_COIN_EVERYWHERE`, or a coin an exported account values at Binance's price for its ticker, which the total already
counts as Binance's coin. Otherwise one ticker at two places stays two coins, each naming the other place.

A merged coin's cost is the cost known at each place. When it is known for part of the coin only, it is the cost of that
part, with that part's worth and quantity, and never a cost of the whole. A move between the owner's own places is
neither gain nor cost: Binance's withdrawal to a wallet hands its cost over, and a move nothing proves hands over none.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

from backend.coins import coin_positions
from backend.database import HIDDEN_SOURCES, SQLiteRepository
from backend.freshness import LABELS
from backend.history.bitcoin import SOURCE as BITCOIN_WALLETS
from backend.history.reconstruct import DUST
from backend.overview import EXPORTED_ACCOUNTS
from backend.sources import coingecko
from backend.sources.bitcoin_wallets import wallet_places
from backend.wallet_cost import wallet_costs

BINANCE = "binance"
# Sources that store one holding line per account and coin, labelled "<place> <account> <coin>".
COIN_LINE_SOURCES = frozenset({"bitget", "bybit", "kucoin", "okx", "mexc", "blofin", *EXPORTED_ACCOUNTS})
# Coins whose ticker names that coin at every exchange this app reads: each is the native coin of its own chain, or its
# issuer's dollar token, and nothing else is listed under it. Proven per coin, never by the ticker alone (ADR 0022).
SAME_COIN_EVERYWHERE = frozenset({"BTC", "ETH", "SOL", "AVAX", "DOGE", "USDT", "USDC"})
TOTAL_ONLY, BINANCE_REST = "total_only", "binance_rest"
HALF_CENT = 0.005  # a worth below this rounds to nothing, and the most rounding moves one figure by


@dataclass
class _Line:
    """One coin at one place."""

    key: str  # the coin's identity: lines with the same key are the same coin
    ticker: str
    place: str
    place_name: str
    quantity: float
    worth_chf: Optional[float]
    cost_chf: Optional[float] = None  # what the costed part cost; None when no part has a known cost
    costed_quantity: float = 0.0
    costed_worth_chf: Optional[float] = None
    story: Optional[dict] = None  # how Binance's part got there: its recorded flows, and what no record explains

    @property
    def costed(self) -> bool:
        return self.cost_chf is not None and self.costed_worth_chf is not None

    def as_row(self) -> dict:
        return {"ticker": self.ticker, "place": self.place, "place_name": self.place_name, "quantity": self.quantity,
                "worth_chf": self.worth_chf, "cost_chf": self.cost_chf, "costed_quantity": self.costed_quantity,
                "costed_worth_chf": self.costed_worth_chf}


@dataclass
class _Place:
    key: str
    name: str
    kind: str  # "exchange", "wallet" or "other"
    worth_chf: float
    lines: list[_Line]
    not_split_chf: Optional[float] = None
    why: str = TOTAL_ONLY
    accounts: tuple[str, ...] = ()


def _identity(source: str, ticker: str, priced: bool) -> str:
    if ticker in SAME_COIN_EVERYWHERE:
        return ticker
    if source == BINANCE:
        return f"{BINANCE}:{ticker}"
    if source in EXPORTED_ACCOUNTS and priced:
        coin = coingecko.coin_id(source, ticker)
        return f"coingecko:{coin}" if coin else f"{BINANCE}:{ticker}"
    return f"{source}:{ticker}"


def _account(label: str, name: str) -> Optional[str]:
    """The account a whole-account line is for ("Futures" of "Bitget Futures"); None for a line named as its place."""
    account = label.removeprefix(name).strip()
    return account if account and account != label else None


def _binance(repo: SQLiteRepository, rows: list[dict]) -> _Place:
    total = sum(h["value_chf"] or 0.0 for h in rows)
    lines = []
    for coin in coin_positions(repo.list_coin_balances(), repo.list_coin_history()):
        line = _Line(key=_identity(BINANCE, coin["asset"], True), ticker=coin["asset"], place=BINANCE,
                     place_name=LABELS[BINANCE], quantity=coin["quantity"], worth_chf=coin["worth_chf"],
                     story={"flows": coin["flows"], "unrecorded": coin["unrecorded"]})
        if coin["cost_chf"] is not None:
            line.cost_chf, line.costed_quantity, line.costed_worth_chf = coin["cost_chf"], coin["quantity"], coin["worth_chf"]
        lines.append(line)
    worths = [line.worth_chf for line in lines if line.worth_chf is not None]
    rest = total - sum(worths)
    rounding = HALF_CENT * (len(worths) + len(rows))
    return _Place(BINANCE, LABELS[BINANCE], "exchange", total, lines,
                  not_split_chf=rest if abs(rest) > rounding else None, why=BINANCE_REST)


def _wallets(repo: SQLiteRepository, rows: list[dict]) -> list[_Place]:
    keys = {p["name"]: p["key"] for p in wallet_places(repo)}
    costs = {w["name"]: w for w in wallet_costs(repo)["wallets"]}
    places = []
    for row in rows:
        name, worth = row["label"], row["value_chf"] or 0.0
        key = keys.get(name, name)
        line = _Line(key="BTC", ticker="BTC", place=key, place_name=name, quantity=row["native_amount"] or 0.0,
                     worth_chf=worth)
        cost = costs.get(name)
        if cost and cost["cost_chf"] is not None:
            line.cost_chf, line.costed_quantity, line.costed_worth_chf = (cost["cost_chf"], cost["costed_btc"],
                                                                          cost["costed_worth_chf"])
        places.append(_Place(key, name, "wallet", worth, [line]))
    return places


def _unpriced(repo: SQLiteRepository, source: str, name: str, counted: set[str]) -> list[_Line]:
    """The coins an exported account's ledger holds that no market prices: held, with no worth."""
    if source not in EXPORTED_ACCOUNTS:
        return []
    held: dict[str, float] = {}
    for line in EXPORTED_ACCOUNTS[source].coin_lines(repo):
        if line["currency"] not in counted:
            held[line["currency"]] = held.get(line["currency"], 0.0) + line["amount"]
    return [_Line(key=_identity(source, coin, False), ticker=coin, place=source, place_name=name, quantity=quantity,
                  worth_chf=None) for coin, quantity in held.items()]


def _known_costs(lines: Iterable[_Line], costs: dict[str, dict]) -> None:
    """Give each line the cost its place knows of the coin (`backend.place_cost`): of the part costed, never more than
    is held. A coin no market prices keeps its cost, with no worth to set against it, as at Binance."""
    for line in lines:
        cost = costs.get(line.ticker)
        if not cost or cost["costed_quantity"] <= DUST or line.quantity <= 0:
            continue
        share_held = min(line.quantity / cost["quantity"], 1.0)
        line.costed_quantity = min(cost["costed_quantity"] * share_held, line.quantity)
        line.cost_chf = round(cost["cost_chf"] * share_held, 2)
        if line.worth_chf is not None:
            line.costed_worth_chf = round(line.worth_chf * line.costed_quantity / line.quantity, 2)


def _exchange_or_other(repo: SQLiteRepository, source: str, rows: list[dict]) -> _Place:
    name = LABELS.get(source) or rows[0]["label"] or source
    lines: dict[str, _Line] = {}
    whole: list[dict] = []
    for row in rows:
        coin = row["native_currency"]
        if source in COIN_LINE_SOURCES and coin and (row["label"] or "").endswith(f" {coin}"):
            line = lines.setdefault(coin, _Line(key=_identity(source, coin, True), ticker=coin, place=source,
                                                place_name=name, quantity=0.0, worth_chf=0.0))
            line.quantity += row["native_amount"] or 0.0
            line.worth_chf = (line.worth_chf or 0.0) + (row["value_chf"] or 0.0)
        else:
            whole.append(row)
    held = [*lines.values(), *_unpriced(repo, source, name, set(lines))]
    _known_costs(held, repo.place_costs(source))
    not_split = sum(row["value_chf"] or 0.0 for row in whole)
    accounts = tuple(a for row in whole if (a := _account(row["label"] or "", name)))
    return _Place(source, name, "exchange" if source in LABELS else "other",
                  sum(row["value_chf"] or 0.0 for row in rows),
                  held,
                  not_split_chf=not_split if abs(not_split) >= HALF_CENT else None, accounts=accounts)


def _places(repo: SQLiteRepository) -> list[_Place]:
    classes = repo.source_classes()
    by_source: dict[str, list[dict]] = {}
    for row in repo.list_holdings():
        if classes.get(row["source"]) == "crypto" and row["source"] not in HIDDEN_SOURCES:
            by_source.setdefault(row["source"], []).append(row)
    places: list[_Place] = []
    for source, rows in sorted(by_source.items()):
        if source == BINANCE:
            places.append(_binance(repo, rows))
        elif source == BITCOIN_WALLETS:
            places += _wallets(repo, rows)
        else:
            places.append(_exchange_or_other(repo, source, rows))
    return places


def _by_worth(worth: Optional[float], name: str) -> tuple:
    return worth is None, -(worth or 0.0), name


def _cost(lines: list[_Line], left_out: bool = False) -> Optional[dict]:
    """What the part with a known cost cost, and what it is worth; `whole` when that part is all of the lines and
    nothing beside them is `left_out`."""
    known = [line for line in lines if line.costed]
    if not known:
        return None
    costed = sum(line.costed_quantity for line in known)
    whole = all(line.costed_quantity >= line.quantity * (1 - 1e-9) for line in lines)
    return {"cost_chf": round(sum(line.cost_chf for line in known), 2),
            "worth_chf": round(sum(line.costed_worth_chf for line in known), 2),
            "quantity": costed,
            "whole": len(known) == len(lines) and whole and not left_out}


def _place_cost(place: _Place) -> Optional[dict]:
    """The cost known of a place's coins and what they are worth: no quantity, its coins being many."""
    cost = _cost(place.lines, left_out=place.not_split_chf is not None)
    return None if cost is None else {key: value for key, value in cost.items() if key != "quantity"}


def _coins(places: list[_Place]) -> list[dict]:
    by_key: dict[str, list[_Line]] = {}
    for place in places:
        for line in place.lines:
            by_key.setdefault(line.key, []).append(line)
    keys_of_ticker: dict[str, list[str]] = {}
    for key, lines in by_key.items():
        keys_of_ticker.setdefault(lines[0].ticker, []).append(key)
    coins = []
    for key, lines in by_key.items():
        lines.sort(key=lambda line: _by_worth(line.worth_chf, line.place_name))
        priced = [line.worth_chf for line in lines if line.worth_chf is not None]
        ticker = lines[0].ticker
        coins.append({
            "key": key,
            "ticker": ticker,
            "quantity": sum(line.quantity for line in lines),
            "worth_chf": round(sum(priced), 2) if priced else None,
            "cost": _cost(lines),
            "places": [line.as_row() for line in lines],
            "story": next((line.story for line in lines if line.story), None),
            "same_ticker_elsewhere": sorted({line.place_name for other in keys_of_ticker[ticker] if other != key
                                             for line in by_key[other]}),
        })
    return sorted(coins, key=lambda c: _by_worth(c["worth_chf"], c["ticker"]))


def crypto_holdings(repo: SQLiteRepository) -> dict:
    """The crypto headline, every coin once with where it is held, the lines not split by coin, and every place."""
    places = sorted(_places(repo), key=lambda p: _by_worth(p.worth_chf, p.name))
    return {
        "crypto_chf": round(sum(place.worth_chf for place in places), 2),
        "coins": _coins(places),
        "not_split": sorted(({"place": p.key, "name": p.name, "worth_chf": round(p.not_split_chf, 2), "why": p.why,
                              "accounts": list(p.accounts)} for p in places if p.not_split_chf is not None),
                            key=lambda line: _by_worth(line["worth_chf"], line["name"])),
        "places": [{"key": p.key, "name": p.name, "kind": p.kind, "worth_chf": round(p.worth_chf, 2),
                    "not_split_chf": None if p.not_split_chf is None else round(p.not_split_chf, 2),
                    "cost": _place_cost(p),
                    "coins": [line.as_row() for line in sorted(p.lines, key=lambda l: _by_worth(l.worth_chf, l.ticker))]}
                   for p in places],
    }
