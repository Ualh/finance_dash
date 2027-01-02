"""The yearly rate: the one at which the dated deposits and withdrawals grow to the value now, and none where there is none."""
from __future__ import annotations

from datetime import date

import pytest

from backend.yearly_rate import NO_CLEAR_RATE, UNDER_A_YEAR, Movement, yearly_rate

DAYS_A_YEAR = 365


def rate(movements: dict[str, float], value: float, today: str):
    return yearly_rate([Movement(day, chf) for day, chf in movements.items()], value, date.fromisoformat(today))


def grown(movements: dict[str, float], pct: float, today: str) -> float:
    """What the movements would be worth today had each grown at `pct` a year from its own day, one at a time."""
    worth = 0.0
    for day, chf in movements.items():
        years = (date.fromisoformat(today) - date.fromisoformat(day)).days / DAYS_A_YEAR
        worth += chf * (1 + pct / 100) ** years
    return worth


class TestTheRate:

    def test_money_put_in_once_and_grown_by_a_fifth_in_a_year(self):
        found = rate({"2018-01-01": 1000.0}, 1200.0, "2019-01-01")

        assert (found.pct, found.why) == (20.0, None)

    def test_each_deposit_counts_from_its_own_day(self):
        # By hand, at 10%: 1000 for two years is 1210, 1000 for one year is 1100, together 2310.
        assert rate({"2018-01-01": 1000.0, "2019-01-01": 1000.0}, 2310.0, "2020-01-01").pct == 10.0

    def test_money_taken_out_stops_earning_the_day_it_leaves(self):
        # By hand, at 10%: 1000 becomes 1100, less 550 is 550, which becomes 605.
        assert rate({"2018-01-01": 1000.0, "2019-01-01": -550.0}, 605.0, "2020-01-01").pct == 10.0

    def test_a_loss_is_a_rate_below_zero(self):
        # By hand, at -50%: 1000 for two years is 250.
        assert rate({"2018-01-01": 1000.0}, 250.0, "2020-01-01").pct == -50.0

    def test_no_gain_is_a_rate_of_zero(self):
        assert rate({"2018-01-01": 1000.0, "2018-07-01": 500.0}, 1500.0, "2020-01-01").pct == 0.0

    def test_it_agrees_with_the_example_microsoft_publishes_for_xirr(self):
        # support.microsoft.com, XIRR function: 0.373362535.
        movements = {"2008-01-01": 10000.0, "2008-03-01": -2750.0, "2008-10-30": -4250.0, "2009-02-15": -3250.0}

        assert rate(movements, 2750.0, "2009-04-01").pct == 37.3

    def test_the_rate_put_back_into_the_movements_gives_the_value(self):
        movements = {"2015-02-03": 812.0, "2015-02-20": 1500.0, "2016-07-11": -640.0, "2017-03-30": 2210.5,
                     "2018-12-01": -1999.0, "2019-05-05": 75.25}

        found = rate(movements, 3111.0, "2021-08-09").pct

        assert grown(movements, found - 0.05, "2021-08-09") < 3111.0 < grown(movements, found + 0.05, "2021-08-09")

    def test_more_taken_out_than_put_in_still_has_a_rate(self):
        # By hand, at 100%: 100 becomes 200, less 150 is 50, which becomes 100.
        assert rate({"2018-01-01": 100.0, "2019-01-01": -150.0}, 100.0, "2020-01-01").pct == 100.0

    def test_a_move_that_leaves_and_arrives_the_same_day_cancels(self):
        across = [Movement("2018-01-01", 1000.0), Movement("2018-06-01", -400.0), Movement("2018-06-01", 400.0)]

        assert yearly_rate(across, 1200.0, date(2019, 1, 1)).pct == 20.0


class TestAnAccountWorthNothing:

    def test_its_rate_stops_the_day_its_last_money_left(self):
        # By hand, at 10%: 1000 for a year is 1100, all taken out then; the years since change nothing.
        movements = {"2018-01-01": 1000.0, "2019-01-01": -1100.0}

        assert [rate(movements, 0.0, today).pct for today in ("2019-02-01", "2026-02-01")] == [10.0, 10.0]

    def test_money_that_stayed_a_few_months_has_no_rate_however_long_ago(self):
        found = rate({"2018-01-01": 1000.0, "2018-04-01": -700.0}, 0.0, "2026-02-01")

        assert (found.pct, found.why) == (None, UNDER_A_YEAR)

    def test_when_nothing_ever_came_back_all_of_it_was_lost(self):
        assert rate({"2018-01-01": 1000.0, "2018-04-01": 200.0}, 0.0, "2026-02-01").pct == -100.0


class TestNoRate:

    @pytest.mark.parametrize("today, pct", [("2018-12-31", None), ("2019-01-01", 20.0)])
    def test_less_than_a_year_since_the_first_movement_gives_none(self, today, pct):
        found = rate({"2018-01-01": 1000.0}, 1200.0, today)

        assert (found.pct, found.why) == (pct, None if pct else UNDER_A_YEAR)

    @pytest.mark.parametrize("movements, value, today", [
        # By hand, 10% and 40% both fit: 1000 x 1.1 x 1.1 - 2500 x 1.1 + 1540 = 0, and so with 1.4.
        ({"2018-01-01": 1000.0, "2019-01-01": -2500.0, "2020-01-01": 1640.0}, 100.0, "2020-01-01"),
        # None fits: at every rate the money put in outweighs what came back.
        ({"2018-01-01": 1000.0, "2019-01-01": -50.0, "2020-01-01": 20.0}, 0.0, "2021-01-01"),
        # Money out before any came in: a record is missing.
        ({"2018-01-01": -100.0, "2019-01-01": 50.0}, 0.0, "2021-01-01"),
        # Less than nothing left.
        ({"2018-01-01": 100.0}, -50.0, "2021-01-01"),
        # Tripled overnight, then a franc two years later: the only rate that fits has dozens of digits.
        ({"2018-01-01": 100.0, "2018-01-02": -300.0, "2020-01-02": -1.0}, 0.0, "2021-01-01"),
        ({}, 100.0, "2021-01-01"),
    ], ids=["two fit", "none fits", "out before in", "a debt", "beyond sense", "no movement"])
    def test_movements_that_give_no_clear_answer_give_none(self, movements, value, today):
        found = rate(movements, value, today)

        assert (found.pct, found.why) == (None, NO_CLEAR_RATE)

    def test_an_answer_that_two_rates_share_is_not_passed_over_for_the_other(self):
        # By hand, with g a year's growth: 1000 (g - 1)(g - 1)(g - 1.5) is 1000 g3 - 3500 g2 + 4000 g - 1500.
        found = rate({"2017-01-01": 1000.0, "2018-01-01": -3500.0, "2019-01-01": 4000.0}, 1500.0, "2020-01-01")

        assert (found.pct, found.why) == (None, NO_CLEAR_RATE)
