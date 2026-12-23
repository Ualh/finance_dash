"""CoinGecko's keyless price API, asked only for a held coin Binance has no price for.

No account and no key. Each request is a GET that carries coin ids and the currency, and nothing else: no amount,
account, name or identifying header. Keyless access is about 5 calls a minute for everyone behind the same address, and
its history reaches back 365 days (https://docs.coingecko.com/docs/keyless-public-api).

A ticker is not an identity: many coins share one on CoinGecko. A coin is asked for only under the id `IDS` gives
for its (source, ticker), and an entry is added only once the id is proven: the CHF value the source's own statement gives
for a trade matched CoinGecko's price that day, or the project's own site or contract as CoinGecko lists it matched
what the source says. A coin with no entry is not counted.

Prices are kept in `fx_rates` under `coingecko:<id>`: the latest price each time one is read, so a coin CoinGecko
does not answer for keeps its last price and the day of it, and each month end the history gave.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

import requests

from backend.database import SQLiteRepository
from backend.months import month_end

logger = logging.getLogger(__name__)

API = "https://api.coingecko.com/api/v3"
PACE = 13.0
TIMEOUT = 15
HISTORY_DAYS = 365
DAY_MS = 86_400_000
CURRENT = "coingecko-spot"
MONTH_END = "coingecko"
HISTORY_READ = "coingecko-history-read"

# (source, ticker as that source names it) -> CoinGecko id. Each entry was proven for its source, not by the ticker:
# SwissBorg's CHF value per unit in its statement matched CoinGecko's price that day, within a few percent.
IDS: dict[tuple[str, str], str] = {
    ("swissborg", "BORG"): "swissborg",
    ("swissborg", "ATH"): "aethir",
    ("swissborg", "CARV"): "carv",
    ("swissborg", "DGLD"): "gold-token-sa-dgld-tokenized-gold",
}


def coin_id(source: str, ticker: str) -> Optional[str]:
    return IDS.get((source, ticker))


def knows(source: str) -> bool:
    return any(known == source for known, _ in IDS)


def _stored_as(coin: str) -> str:
    return f"coingecko:{coin}"


SPOT_QUOTE = "USD_SPOT"


class BadAnswer(requests.RequestException):
    """CoinGecko answered, but not in the shape its documentation gives."""


def _usable(price: object) -> bool:
    return isinstance(price, (int, float)) and price > 0


class CoinGecko:
    """The two questions the app asks: every current price in one request, and a coin's month ends."""

    def __init__(self, get: Callable = requests.get, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._get, self._sleep, self._clock = get, sleep, clock
        self._last: Optional[float] = None

    def _ask(self, path: str, params: dict):
        if self._last is not None:
            wait = self._last + PACE - self._clock()
            if wait > 0:
                self._sleep(wait)
        self._last = self._clock()
        response = self._get(f"{API}{path}", params=params, timeout=TIMEOUT)
        response.raise_for_status()
        answer = response.json()
        if not isinstance(answer, dict):
            raise BadAnswer(f"{path}: the answer is not an object")
        return answer

    def prices(self, ids: Iterable[str]) -> dict[str, float]:
        """The latest USD price of each id CoinGecko answers for, in one request."""
        wanted = sorted(set(ids))
        if not wanted:
            return {}
        answer = self._ask("/simple/price", {"ids": ",".join(wanted), "vs_currencies": "usd"})
        return {coin: answer[coin]["usd"] for coin in wanted
                if isinstance(answer.get(coin), dict) and _usable(answer[coin].get("usd"))}

    def month_ends(self, coin: str) -> dict[str, float]:
        """Month ("2026-01") -> USD price at the end of its last day, for each month over within the year's history.

        The history has one price at each midnight UTC, and a last point for the moment of asking, which is not a month
        end: a month ends at the price of the next month's first midnight.
        """
        chart = self._ask(f"/coins/{coin}/market_chart",
                          {"vs_currency": "usd", "days": HISTORY_DAYS, "interval": "daily"})
        ends: dict[str, float] = {}
        points = chart.get("prices", [])
        if not isinstance(points, list) or not all(isinstance(point, list) and len(point) == 2 for point in points):
            raise BadAnswer(f"{coin}: the history has no list of [time, price]")
        for at, price in points:
            day = datetime.fromtimestamp(at / 1000, timezone.utc).date()
            if at % DAY_MS == 0 and day.day == 1 and _usable(price):
                ends[(day - timedelta(days=1)).strftime("%Y-%m")] = price
        return ends


@dataclass(frozen=True)
class Quote:
    usd: float
    day: str  # the day the price was read


def quotes(repo: SQLiteRepository, source: str, tickers: Iterable[str], gecko: CoinGecko,
           today: date) -> dict[str, Quote]:
    """A price for each ticker that has an id for `source`, asked in one request.

    A coin CoinGecko does not answer for, or any coin when it does not answer at all, keeps the last price read, with the
    day of it; a coin never priced is left out.
    """
    ids = {ticker: coin_id(source, ticker) for ticker in tickers}
    ids = {ticker: coin for ticker, coin in ids.items() if coin}
    if not ids:
        return {}
    try:
        fresh = gecko.prices(ids.values())
    except requests.RequestException as exc:
        logger.warning("CoinGecko did not answer (%s); the last prices read stand", type(exc).__name__)
        fresh = {}
    repo.put_fx_rates([(_stored_as(coin), SPOT_QUOTE, today.isoformat(), price, CURRENT)
                       for coin, price in fresh.items()])
    found = {}
    for ticker, coin in ids.items():
        if coin in fresh:
            found[ticker] = Quote(fresh[coin], today.isoformat())
        else:
            last = last_quote(repo, coin)
            if last:
                found[ticker] = last
    return found


def last_quote(repo: SQLiteRepository, coin: str) -> Optional[Quote]:
    """The latest price read for `coin` and the day it was read, or None when none was."""
    last = repo.get_latest_dated_fx_rate(_stored_as(coin), SPOT_QUOTE, CURRENT)
    return Quote(last[1], last[0]) if last else None


def month_end_price(repo: SQLiteRepository, coin: str, day: date, gecko: CoinGecko, today: date) -> Optional[float]:
    """The USD price of `coin` at the end of `day`, a month end, or None when the history does not reach it.

    The history is read when a price is missing and not yet read this month, and raises when it cannot be read: the past
    is then left as it was, not rebuilt without the coin.
    """
    stored = _stored_as(coin)
    kept = repo.get_cached_fx_rate(stored, "USD", day.isoformat())
    this_month = today.replace(day=1).isoformat()
    if kept is None and repo.get_cached_fx_rate(stored, HISTORY_READ, this_month) is None:
        ends = gecko.month_ends(coin)
        repo.put_fx_rates([(stored, "USD", month_end(month).isoformat(), price, MONTH_END)
                           for month, price in ends.items()])
        repo.put_fx_rates([(stored, HISTORY_READ, this_month, 1.0, MONTH_END)])
        kept = repo.get_cached_fx_rate(stored, "USD", day.isoformat())
    return kept
