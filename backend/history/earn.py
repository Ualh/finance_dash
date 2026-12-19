"""Coins put into Earn, seen only from the wallet they leave and come back to.

An exchange credits some Earn rewards inside the position, with no record of their own, so taking a position out
can bring back more than ever went in. That excess is real: it counts from the moment it comes out, the first a
record shows it, and is kept as an `UndatedReward`, since when it was earned is not known.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

# Less than this left in, or taken out beyond, an Earn position is rounding.
DUST = Decimal("0.000000001")
STABLECOINS = "USD stablecoins"


@dataclass(frozen=True)
class UndatedReward:
    """Coins an Earn position paid out beyond what went in: earned at some point while it was open."""

    coin: str  # a coin, or STABLECOINS for the USD stablecoins together
    amount: float
    opened: str  # when the position last started from empty (UTC, ISO)
    redeemed: str  # the move out that showed the excess (UTC, ISO)


@dataclass
class EarnPositions:
    """What is in Earn, position by position, from the wallet's side of each move into and out of it."""

    since: str  # when the record of moves starts (UTC, ISO): a position open from then opened then
    held: dict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    undated: list[UndatedReward] = field(default_factory=list)
    _opened: dict[str, str] = field(default_factory=dict)

    def move(self, at: str, position: str, change: Decimal) -> Decimal:
        """Record a move of `change` to the wallet (negative: into Earn) for `position`.

        Returns what came out beyond what went in, zero when nothing did; that excess is kept as an undated reward.
        """
        if self.held[position] <= DUST < self.held[position] - change:
            self._opened[position] = at
        self.held[position] -= change
        if self.held[position] >= -DUST:
            return Decimal(0)
        excess = -self.held[position]
        self.undated.append(UndatedReward(position, float(excess), self._opened.get(position, self.since), at))
        self.held[position] = Decimal(0)
        return excess
