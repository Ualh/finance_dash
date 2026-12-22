"""Count Bitget's past from one account statement: python -m backend.bitget_history <report date> <total in USD>

Bitget gives no history to rebuild a balance from: its API serves 90 days, and the exports it offered held no
transaction. What exists is the one deposit the app knows of (the Bitget place's credited transfer) and an account
statement that gives the total value of the account in USD on its report date (read it off the PDF; no coin is listed).
When the coins the app reads now were worth that total on the report date (check 2), and were worth the deposit on the
day it arrived or the next (check 3), the deposit is read as spent on those coins at once and left untouched since.
Worth is the range between the sum of each coin's lowest and its highest price that day on Binance (public daily
candles); a total or a deposit outside it is refused, saying which check failed, and nothing is stored.

The statement is stored with the Spot and Funding coins as the last sync read them (so sync Bitget first), and Bitget's
past is rebuilt from it (`history.reconstruct.bitget_reconstruction`): each month-end from the deposit's day until the app
first recorded Bitget counts those coins at Bitget's own monthly close (`GET /api/v2/spot/market/history-candles`,
public). The stretch is said to be worked out, not recorded. The time before the deposit stays a gap, and the coins
are never carried back past it. Every later sync rebuilds the past from the stored statement, whatever the account
holds by then.

Uses the same database (FINANCE_DASH_DB_FILE) as the app and sends GET requests only, without the key. Exits 1 when
nothing was stored or the past could not be rebuilt.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Callable, Optional

import requests

from backend.assets import USD_STABLECOINS
from backend.config import load_config
from backend.database import SQLiteRepository
from backend.history import bitget as statement_history
from backend.history.engine import date_to_ms
from backend.history.reconstruct import PriceBook, PriceUnavailable, rebuild_bitget
from backend.sources import binance as binance_api
from backend.sources import bitget

DAILY_CANDLES = "/api/v3/klines"
COIN_ACCOUNT_LABELS = tuple(bitget.account_label(account) for account in bitget.COIN_ACCOUNTS)
CENTS = Decimal("0.01")

DayRange = tuple[Decimal, Decimal]
DailyRanges = Callable[[str, date], Optional[DayRange]]


class NoDailyPrice(ValueError):
    pass


def binance_day_range(coin: str, day: date) -> Optional[DayRange]:
    """The lowest and highest price of `coin` in USD on `day` (UTC), from Binance's public daily candle of its USDT pair;
    None when Binance has no such candle. A dollar coin is worth one dollar and is not asked for."""
    start = date_to_ms(day.isoformat())
    try:
        candles = binance_api._public_request(DAILY_CANDLES, {"symbol": f"{coin}USDT", "interval": "1d",
                                                              "startTime": start, "limit": 1})
    except requests.HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 400:  # not a Binance pair
            return None
        raise
    if not candles or int(candles[0][0]) != start:
        return None
    return Decimal(candles[0][3]), Decimal(candles[0][2])


def _usd(amount: Decimal) -> str:
    return format(amount.quantize(CENTS).normalize(), "f")


def _worth_between(coins: dict[str, Decimal], days: list[date], daily: DailyRanges) -> DayRange:
    """What `coins` were worth in USD, at the lowest and at the highest, over `days` together."""
    lows, highs = [], []
    for day in days:
        low = high = Decimal(0)
        for coin, quantity in sorted(coins.items()):
            found = (Decimal(1), Decimal(1)) if coin in USD_STABLECOINS else daily(coin, day)
            if found is None:
                raise NoDailyPrice(f"Binance has no daily price of {coin} on {day}")
            low, high = low + quantity * found[0], high + quantity * found[1]
        lows.append(low)
        highs.append(high)
    return min(lows), max(highs)


@dataclass(frozen=True)
class Deposit:
    day: date
    amount_usd: Decimal
    text: str  # the amount and coin as the place lists them


def known_deposit(repo: SQLiteRepository) -> Deposit:
    """The one credited deposit to Bitget the app knows of, with its day (the start of its description); ValueError
    when there is none or more than one, it gives no day, or it is not in a dollar coin."""
    place = next((p for p in repo.list_crypto_places() if p["key"] == bitget.SOURCE), None)
    credits = [c for c in place["credits"] if c["credited"]] if place else []
    if not credits:
        raise ValueError("no deposit to Bitget is known: the places list gives no credited transfer to it")
    if len(credits) > 1:
        raise ValueError(f"{len(credits)} deposits to Bitget are known; the statement is checked against exactly one")
    transfer = credits[0]
    try:
        day = date.fromisoformat(transfer["transfer"][:10])
    except ValueError:
        raise ValueError(f"the deposit {transfer['transfer']!r} gives no day: its description should start with it "
                         f"(YYYY-MM-DD)") from None
    if transfer["coin"].upper() not in USD_STABLECOINS:
        raise ValueError(f"the deposit is in {transfer['coin']}, not a dollar coin, so its worth in USD is not checked")
    amount = Decimal(repr(transfer["amount"]))
    return Deposit(day, amount, f"{_usd(amount)} {transfer['coin'].upper()}")


def _is_coin_line(label: str) -> bool:
    return any(label == account or label.startswith(f"{account} ") for account in COIN_ACCOUNT_LABELS)


def held_coins(repo: SQLiteRepository) -> dict[str, Decimal]:
    """Every coin of the Spot and Funding accounts the last sync stored, with its quantity; ValueError when it stored
    none."""
    lines = [h for h in repo.list_holdings() if h["source"] == bitget.SOURCE and _is_coin_line(h["label"])]
    if not lines:
        raise ValueError("the app has not read Bitget's Spot and Funding coins yet: sync Bitget first, so there are "
                         "coins to count")
    coins: dict[str, Decimal] = {}
    for line in lines:
        if line["native_amount"]:
            coin = line["native_currency"].upper()
            coins[coin] = coins.get(coin, Decimal(0)) + Decimal(repr(line["native_amount"]))
    if not coins:
        raise ValueError("Bitget's Spot and Funding hold nothing, so there are no coins to count")
    return coins


def check_total(coins: dict[str, Decimal], report_date: date, total_usd: Decimal, daily: DailyRanges) -> str:
    """Check 2: the statement's total lies inside what the coins were worth on its report date."""
    try:
        low, high = _worth_between(coins, [report_date], daily)
    except NoDailyPrice as exc:
        raise ValueError(f"check 2 failed: {exc}") from None
    if not low <= total_usd <= high:
        raise ValueError(f"check 2 failed: the statement's {_usd(total_usd)} USD on {report_date} is outside the "
                         f"{_usd(low)} to {_usd(high)} USD the coins were worth that day")
    return (f"check 2: the statement of {report_date} gives {_usd(total_usd)} USD; the coins were worth "
            f"{_usd(low)} to {_usd(high)} USD that day")


def check_deposit(coins: dict[str, Decimal], deposit: Deposit, daily: DailyRanges) -> str:
    """Check 3: the deposit lies inside what the coins were worth on the day it arrived or the next."""
    try:
        low, high = _worth_between(coins, [deposit.day, deposit.day + timedelta(days=1)], daily)
    except NoDailyPrice as exc:
        raise ValueError(f"check 3 failed: {exc}") from None
    worth = f"{_usd(low)} to {_usd(high)} USD the coins were worth that day and the next"
    if not low <= deposit.amount_usd <= high:
        raise ValueError(f"check 3 failed: the deposit of {deposit.text} on {deposit.day} is outside the {worth}")
    return f"check 3: the deposit of {deposit.text} on {deposit.day} is inside the {worth}"


@dataclass(frozen=True)
class Imported:
    statement: statement_history.Statement
    checks: list[str]
    past: str  # what the rebuild of the past says, or why it failed
    past_rebuilt: bool

    def lines(self) -> list[str]:
        coins = ", ".join(sorted(self.statement.coins))
        return [*self.checks, f"recorded: counted from {self.statement.start}, held: {coins}", f"past: {self.past}"]


def import_statement(repo: SQLiteRepository, report_date: date, total_usd: Decimal,
                     daily: Optional[DailyRanges] = None, prices: Optional[PriceBook] = None,
                     today: Optional[date] = None) -> Imported:
    """Record the statement's total on `report_date` as Bitget's coins held since its deposit, and rebuild its past.

    Raises before storing anything when a check fails or the coins or the deposit are unknown (ValueError).
    """
    daily = daily or binance_day_range
    coins, deposit = held_coins(repo), known_deposit(repo)
    if report_date < deposit.day:
        raise ValueError(f"the statement's report date {report_date} is before the deposit on {deposit.day}")
    checks = [check_total(coins, report_date, total_usd, daily), check_deposit(coins, deposit, daily)]
    statement = statement_history.Statement(deposit.day.isoformat(), report_date.isoformat(), total_usd, coins)
    statement_history.store(repo, statement)
    try:
        return Imported(statement, checks, rebuild_bitget(repo, prices, today), past_rebuilt=True)
    except (PriceUnavailable, requests.RequestException) as exc:  # the statement is stored; only the past waits
        past = f"not rebuilt ({exc}); run python -m backend.history --reconstruct-only"
        return Imported(statement, checks, past, past_rebuilt=False)


def _report_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"{text!r} is not a date (YYYY-MM-DD)") from None


def _total_usd(text: str) -> Decimal:
    try:
        total = Decimal(text)
    except ArithmeticError:
        total = Decimal("NaN")
    if not total.is_finite() or total <= 0:
        raise ValueError(f"{text!r} is not an amount in USD above zero")
    return total


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.bitget_history", description=__doc__.splitlines()[0])
    parser.add_argument("report_date", help="the statement's report date, YYYY-MM-DD")
    parser.add_argument("total_usd", help="the statement's total account value in USD, as printed (150.25)")
    args = parser.parse_args(argv)
    repo = SQLiteRepository(load_config().database_file)
    repo.initialise_schema()
    try:
        imported = import_statement(repo, _report_date(args.report_date), _total_usd(args.total_usd))
    except (ValueError, requests.RequestException) as exc:
        print(f"not stored: {exc}", file=sys.stderr)
        return 1
    finally:
        repo.close()
    for line in imported.lines():
        print(line)
    return 0 if imported.past_rebuilt else 1


if __name__ == "__main__":
    sys.exit(main())
