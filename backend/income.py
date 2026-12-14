"""Passive income the stored data shows, per source, as a monthly average over the last twelve months.

Three sources pay something the app has stored:

- **Binance**: every coin credited without a trade (Earn interest, staking rewards, airdrops), valued in CHF at its
  month's close (the coin's month-end figures, `coin_months`) or, for a coin no month end prices, at today's price.
  A reward neither prices is left out and counted, so the figure says it is a floor.
- **Wise**: the interest lines of the stored statements. Wise serves no statements, so only the months with
  a stored statement line count.
- **IBKR**: dividends, payments in lieu of dividends and broker interest received, less the tax withheld, from the
  stored cash transactions, in the account's base currency.

An average covers the months the source was read in full, out of the twelve full calendar months before the current
one (the month its record starts in is only partly on record, so it is left out);
a source with no such month has no figure (`None`), which is not zero.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Optional

from backend.assets import binance_asset
from backend.coins import DUST
from backend.database import SQLiteRepository
from backend.history import ibkr as ibkr_history
from backend.history.reconstruct import binance_flows, binance_history
from backend.months import last_day_of_month
from backend.sources.wise import INTEREST_DETAIL_TYPE

WINDOW_MONTHS = 12
IBKR_INCOME_TYPES = frozenset({"Dividends", "Payment In Lieu Of Dividends", "Broker Interest Received",
                               "Withholding Tax"})


@dataclass(frozen=True)
class Income:
    per_month_chf: float
    months: int  # the months the average covers
    what: str  # "staking and Earn rewards"
    note: Optional[str] = None  # what the figure leaves out


def window(today: date) -> list[str]:
    """The twelve full calendar months before `today`'s month, oldest first ("2025-12" … "2026-11")."""
    months, year, month = [], today.year, today.month
    for _ in range(WINDOW_MONTHS):
        month -= 1
        if month == 0:
            year, month = year - 1, 12
        months.append(f"{year}-{month:02d}")
    return months[::-1]


def _average(total_chf: float, months: int, what: str, note: Optional[str] = None) -> Optional[Income]:
    return Income(round(total_chf / months, 2), months, what, note) if months else None


def _read_since(months: list[str], first_day: Optional[str]) -> list[str]:
    """The window's months after the one the source's record starts in: that one is only partly on record."""
    return [m for m in months if first_day is not None and m > first_day[:7]]


def binance_rewards(repo: SQLiteRepository, today: date) -> Optional[Income]:
    flows = binance_flows(binance_history(repo))
    if not flows:
        return None
    months = _read_since(window(today), flows[0].at[:10])
    prices = _coin_prices(repo)
    total, unpriced = 0.0, 0
    for flow in flows:
        if flow.dataset != "dividends" or flow.swap or flow.at[:7] not in months:
            continue
        for raw, quantity in flow.deltas.items():
            price = prices.get((binance_asset(raw), flow.at[:7])) or prices.get((binance_asset(raw), None))
            if price is None:
                unpriced += 1
            else:
                total += quantity * price
    noun = "reward" if unpriced == 1 else "rewards"
    note = f"Left out: {unpriced} {noun} no price could value." if unpriced else None
    return _average(total, len(months), "Earn and staking rewards", note)


def _coin_prices(repo: SQLiteRepository) -> dict[tuple[str, Optional[str]], float]:
    """CHF per coin at each stored month end, and (with month None) today's price of each coin held."""
    prices: dict[tuple[str, Optional[str]], float] = {}
    for row in repo.list_all_coin_months():
        if row["quantity"] > DUST and row["worth_chf"] is not None:
            prices[(row["asset"], row["month"])] = row["worth_chf"] / row["quantity"]
    for balance in repo.list_coin_balances():
        if balance["quantity"] > DUST and balance["value_chf"] is not None:
            prices[(balance["asset"], None)] = balance["value_chf"] / balance["quantity"]
    return prices


def wise_interest(repo: SQLiteRepository, today: date) -> Optional[Income]:
    months = window(today)
    read = [m for m in months if "wise" in repo.bank_sources_with_lines(*_bounds(m))]
    if not read:
        return None
    lines = repo.list_wise_lines(INTEREST_DETAIL_TYPE, _bounds(months[0])[0], _bounds(months[-1])[1])
    total = sum(line["amount_chf"] for line in lines if line["date"][:7] in read)
    return _average(total, len(read), "interest", "Only the months with a stored Wise statement line count.")


def _bounds(month: str) -> tuple[str, str]:
    first = date.fromisoformat(f"{month}-01")
    return first.isoformat(), last_day_of_month(first).isoformat()


def ibkr_payouts(repo: SQLiteRepository, today: date) -> Optional[Income]:
    days = ibkr_history.nav_days(ibkr_history.stored(repo, "nav"))
    if not days:
        return None
    months = _read_since(window(today), days[0].day)
    if not months:
        return None
    rate = 1.0 if days[-1].currency == "CHF" else repo.get_latest_fx_rate(days[-1].currency, "CHF")
    if rate is None:
        return None
    total = 0.0
    for row in ibkr_history.stored(repo, "cash_transactions"):
        day = ibkr_history.flex_day(row.get("dateTime") or row.get("reportDate"))
        if row.get("type") in IBKR_INCOME_TYPES and day is not None and day[:7] in months:
            total += float(row.get("amount") or 0) * float(row.get("fxRateToBase") or 1) * rate
    return _average(total, len(months), "dividends and interest, after withholding tax")


READERS = {"binance": binance_rewards, "wise": wise_interest, "ibkr": ibkr_payouts}
