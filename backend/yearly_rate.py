"""The yearly rate of an account: the single rate at which its dated deposits and withdrawals grow to its value now.

Every franc put in counts from its own day and every franc taken out stops counting on its own (the money-weighted
rate, a spreadsheet's XIRR, in years of 365 days). It needs the movements and the value now, nothing in between, and
describes what happened: it is no forecast. It looks at the same movements as the return beside it, so money a day
took in and sent on again, such as a move between two accounts counted together, cancels.

There is a rate only where one answer is the answer, else a few words say why not:

- **Less than a year** (`UNDER_A_YEAR`): a few months blown up to a year mislead. The time runs from the first movement
  to today or, for an account emptied by its last withdrawal, to that withdrawal.
- **No clear rate** (`NO_CLEAR_RATE`): money out before any came in, no rate that fits, more than one that does, or one
  beyond all sense (`HIGHEST`). The rates that fit are counted, not looked for from a first guess: every stretch of
  rates is either shown to hold none or exactly one, or is cut in two.

An account worth nothing now is not a case apart. With nothing left today, the day it is today has no part in the sum:
once its last withdrawal left, its rate no longer moves. When nothing ever came back, only losing all of it each year
(-100%) fits, however long it took.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Iterable, NamedTuple, Optional

YEAR_DAYS = 365
# Less than this is what rounding to a cent hides, not money.
HALF_A_CENT = 0.005
# A rate above this many times a year (10,000% a year) comes of money that left within days, and says nothing of a year.
HIGHEST = 100.0
# Rates closer than this (in the logarithm of a year's growth) are not told apart.
NARROWEST = 1e-9

UNDER_A_YEAR = "the money was in for less than a year"
NO_CLEAR_RATE = "the deposits and withdrawals give no clear one"


class Movement(NamedTuple):
    """Money put in on a day (positive) or taken out (negative), in CHF."""

    day: str
    chf: float


def in_and_out(movements: Iterable[Movement]) -> tuple[float, float]:
    """All the money put in, and all taken out."""
    deposited = withdrawn = 0.0
    for movement in movements:
        if movement.chf >= 0:
            deposited += movement.chf
        else:
            withdrawn -= movement.chf
    return deposited, withdrawn


@dataclass(frozen=True)
class YearlyRate:
    """The rate in percent, or `why` there is none."""

    pct: Optional[float] = None
    why: Optional[str] = None


class _Term(NamedTuple):
    years: float
    chf: float


class _Sides(NamedTuple):
    """What the terms put in and took out are worth at one growth, and the same weighted by their years (the slope)."""

    put_in: float
    taken_out: float
    put_in_slope: float
    taken_out_slope: float


def _money(by_day: dict[date, float]) -> list[tuple[date, float]]:
    return [(day, chf) for day, chf in sorted(by_day.items()) if abs(chf) >= HALF_A_CENT]


def _sides(terms: list[_Term], decay: float) -> _Sides:
    sides = [0.0, 0.0, 0.0, 0.0]
    for years, chf in terms:
        worth = abs(chf) * math.exp(-years * decay)
        side = 0 if chf > 0 else 1
        sides[side] += worth
        sides[side + 2] += years * worth
    return _Sides(*sides)


def _balance(terms: list[_Term], decay: float) -> float:
    sides = _sides(terms, decay)
    return sides.put_in - sides.taken_out


def _bisect(terms: list[_Term], low: float, high: float) -> float:
    """Where the balance crosses zero between `low` and `high`, which it does once."""
    at_low = _balance(terms, low)
    if at_low == 0:
        return low
    while high - low > NARROWEST:
        middle = (low + high) / 2
        if _balance(terms, middle) * at_low > 0:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def _zeros(terms: list[_Term]) -> list[float]:
    """Every decay from zero up at which the terms balance; two too close to tell apart count as two.

    One term has no years, so beyond some decay it outweighs all the others. Each side of the balance only falls as the
    decay grows, so its values at the ends of a stretch bound it all along: a stretch where one side outweighs the other
    throughout holds no zero, and one where the slope keeps its sign holds one at most.
    """
    at_once = sum(chf for years, chf in terms if years == 0)
    nearest = min(years for years, _ in terms if years > 0)
    zeros: list[float] = []
    stretches = [(0.0, math.log(sum(abs(chf) for _, chf in terms) / abs(at_once)) / nearest)]
    while stretches:
        low, high = stretches.pop()
        start, end = _sides(terms, low), _sides(terms, high)
        if end.put_in > start.taken_out or end.taken_out > start.put_in:
            continue
        if end.put_in_slope > start.taken_out_slope or end.taken_out_slope > start.put_in_slope:
            at_low, at_high = start.put_in - start.taken_out, end.put_in - end.taken_out
            if at_low == 0 or at_low * at_high < 0:
                zeros.append(_bisect(terms, low, high))
            continue
        if high - low < NARROWEST:
            zeros += [low, high]
            continue
        middle = (low + high) / 2
        stretches += [(low, middle), (middle, high)]
    return zeros


def _only_growth(money: list[tuple[date, float]]) -> Optional[float]:
    """The logarithm of the one yearly growth at which the money balances; None when none does, or more than one.

    Seen from the first day, growth is what wears the later money down; seen from the last, a loss wears the earlier.
    """
    first, last = money[0][0], money[-1][0]
    gains = _zeros([_Term((day - first).days / YEAR_DAYS, chf) for day, chf in money])
    losses = _zeros([_Term((last - day).days / YEAR_DAYS, chf) for day, chf in money])
    fits = {*gains, *(-loss for loss in losses)}
    return fits.pop() if len(fits) == 1 else None


def yearly_rate(movements: Iterable[Movement], value: float, today: date) -> YearlyRate:
    """The rate at which `movements` grow to `value`, what the account is worth `today`."""
    by_day: dict[date, float] = defaultdict(float)
    for movement in movements:
        by_day[date.fromisoformat(movement.day)] += movement.chf
    moved = _money(by_day)
    if not moved or moved[0][1] < 0 or value <= -HALF_A_CENT:
        return YearlyRate(why=NO_CLEAR_RATE)
    last_day, last_chf = moved[-1]
    emptied = value < HALF_A_CENT
    end = last_day if emptied and last_chf < 0 else max(today, last_day)
    if (end - moved[0][0]).days < YEAR_DAYS:
        return YearlyRate(why=UNDER_A_YEAR)
    if not emptied:
        by_day[end] -= value
    money = _money(by_day)
    if all(chf > 0 for _, chf in money):
        return YearlyRate(pct=-100.0)
    growth = _only_growth(money)
    if growth is None or growth > math.log1p(HIGHEST):
        return YearlyRate(why=NO_CLEAR_RATE)
    return YearlyRate(pct=round(math.expm1(growth) * 100, 1))
