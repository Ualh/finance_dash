"""CoinGecko's keyless price answers, for coins Binance does not list.

CoinGecko is mocked with answers shaped like its API; every coin id here is real, every price and amount is made up.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
import requests

from backend.database import SQLiteRepository
from backend.sources import coingecko


def midnight(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)


class FakeResponse:
    def __init__(self, body, status: int = 200) -> None:
        self._body, self.status_code = body, status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}", response=self)

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeGet:
    """Answers each request with the next of `answers`, and remembers what was asked."""

    def __init__(self, *answers: FakeResponse) -> None:
        self.answers, self.calls = list(answers), []

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.answers.pop(0)


class Clock:
    """A clock that only moves when the client sleeps."""

    def __init__(self) -> None:
        self.now, self.slept = 1000.0, []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def client(*answers: FakeResponse) -> tuple[coingecko.CoinGecko, FakeGet, Clock]:
    get, clock = FakeGet(*answers), Clock()
    return coingecko.CoinGecko(get=get, sleep=clock.sleep, clock=clock), get, clock


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


class TestTheMap:

    def test_a_coin_is_asked_for_only_under_an_id_proven_for_its_source(self):
        assert coingecko.coin_id("swissborg", "BORG") == "swissborg"
        assert coingecko.coin_id("coinex", "BORG") is None
        assert coingecko.coin_id("swissborg", "FROG") is None


class TestCurrentPrices:

    def test_every_id_is_asked_in_one_get_with_nothing_but_the_ids_and_the_currency(self):
        gecko, get, _ = client(FakeResponse({"swissborg": {"usd": 0.12}, "aethir": {"usd": 0.003}}))

        assert gecko.prices(["swissborg", "aethir"]) == {"swissborg": 0.12, "aethir": 0.003}

        assert get.calls == [("https://api.coingecko.com/api/v3/simple/price",
                              {"params": {"ids": "aethir,swissborg", "vs_currencies": "usd"}, "timeout": 15})]

    def test_an_id_without_a_usable_price_is_left_out(self):
        gecko, _, _ = client(FakeResponse({"swissborg": {"usd": 0.12}, "aethir": {}, "carv": {"usd": 0},
                                           "dgld": {"usd": None}}))

        assert gecko.prices(["swissborg", "aethir", "carv", "dgld", "unknown"]) == {"swissborg": 0.12}

    def test_nothing_is_asked_when_there_is_no_id(self):
        gecko, get, _ = client()

        assert gecko.prices([]) == {} and get.calls == []

    def test_an_answer_of_another_shape_is_raised_as_a_request_error(self):
        gecko, _, _ = client(FakeResponse([]))

        with pytest.raises(requests.RequestException):
            gecko.prices(["swissborg"])

    def test_a_history_of_another_shape_is_raised_as_a_request_error(self):
        gecko, _, _ = client(FakeResponse({"prices": "none"}))

        with pytest.raises(requests.RequestException):
            gecko.month_ends("aethir")

    def test_a_refusal_is_raised(self):
        gecko, _, _ = client(FakeResponse({}, status=429))

        with pytest.raises(requests.HTTPError):
            gecko.prices(["swissborg"])

    def test_an_answer_that_is_not_json_is_raised_as_a_request_error(self):
        gecko, _, _ = client(FakeResponse(requests.JSONDecodeError("not json", "<html>", 0)))

        with pytest.raises(requests.RequestException):
            gecko.prices(["swissborg"])


class TestMonthEnds:
    CHART = {"prices": [[midnight("2026-01-01"), 10.0], [midnight("2026-01-31"), 11.0], [midnight("2026-02-01"), 12.0],
                        [midnight("2026-02-28"), 13.0], [midnight("2026-03-01"), 14.0],
                        [midnight("2026-03-15"), 15.0]]}

    def test_a_month_ends_at_the_price_of_the_next_midnight_and_a_month_not_over_has_none(self):
        gecko, get, _ = client(FakeResponse(self.CHART))

        assert gecko.month_ends("aethir") == {"2025-12": 10.0, "2026-01": 12.0, "2026-02": 14.0}
        assert get.calls == [("https://api.coingecko.com/api/v3/coins/aethir/market_chart",
                              {"params": {"vs_currency": "usd", "days": 365, "interval": "daily"}, "timeout": 15})]

    def test_the_last_point_is_the_moment_of_asking_not_a_midnight_and_ends_no_month(self):
        moment = midnight("2026-03-01") + 13 * 3_600_000
        gecko, _, _ = client(FakeResponse({"prices": [[midnight("2026-03-01"), 14.0], [moment, 99.0]]}))

        assert gecko.month_ends("aethir") == {"2026-02": 14.0}

    def test_a_point_without_a_price_is_ignored(self):
        chart = {"prices": [[midnight("2026-02-01"), None], [midnight("2026-03-01"), 14.0],
                            [midnight("2026-03-15"), 15.0]]}
        gecko, _, _ = client(FakeResponse(chart))

        assert gecko.month_ends("aethir") == {"2026-02": 14.0}

    def test_requests_keep_to_keyless_pace(self):
        gecko, _, clock = client(FakeResponse({}), FakeResponse(self.CHART), FakeResponse(self.CHART))

        gecko.prices(["swissborg"])
        gecko.month_ends("aethir")
        clock.now += 100
        gecko.month_ends("carv")

        assert clock.slept == [coingecko.PACE]


class TestCurrentQuotes:
    TODAY = date(2026, 12, 23)

    def test_a_coin_with_an_id_is_priced_and_the_price_is_kept_with_its_day(self, repo):
        gecko, get, _ = client(FakeResponse({"swissborg": {"usd": 0.12}, "aethir": {"usd": 0.003}}))

        quotes = coingecko.quotes(repo, "swissborg", ["BORG", "ATH", "FROG"], gecko, self.TODAY)

        assert quotes == {"BORG": coingecko.Quote(0.12, "2026-12-23"), "ATH": coingecko.Quote(0.003, "2026-12-23")}
        assert len(get.calls) == 1 and get.calls[0][1]["params"]["ids"] == "aethir,swissborg"

    def test_no_request_is_made_for_coins_that_have_no_id(self, repo):
        gecko, get, _ = client()

        assert coingecko.quotes(repo, "swissborg", ["FROG"], gecko, self.TODAY) == {}
        assert get.calls == []

    def test_a_coin_the_answer_lacks_keeps_its_last_price_and_the_day_of_it(self, repo):
        first, _, _ = client(FakeResponse({"swissborg": {"usd": 0.12}, "aethir": {"usd": 0.003}}))
        coingecko.quotes(repo, "swissborg", ["BORG", "ATH"], first, date(2026, 12, 10))

        later, _, _ = client(FakeResponse({"aethir": {"usd": 0.004}}))
        quotes = coingecko.quotes(repo, "swissborg", ["BORG", "ATH"], later, self.TODAY)

        assert quotes == {"BORG": coingecko.Quote(0.12, "2026-12-10"), "ATH": coingecko.Quote(0.004, "2026-12-23")}

    def test_when_coingecko_does_not_answer_every_coin_keeps_its_last_price(self, repo):
        first, _, _ = client(FakeResponse({"swissborg": {"usd": 0.12}}))
        coingecko.quotes(repo, "swissborg", ["BORG"], first, date(2026, 12, 10))

        down, _, _ = client(FakeResponse({}, status=429))

        assert coingecko.quotes(repo, "swissborg", ["BORG", "ATH"], down, self.TODAY) == {
            "BORG": coingecko.Quote(0.12, "2026-12-10")}

    def test_a_connection_that_fails_is_no_price(self, repo):
        def refuse(url, **kwargs):
            raise requests.ConnectionError("no network")

        gecko = coingecko.CoinGecko(get=refuse, sleep=lambda seconds: None, clock=lambda: 0.0)

        assert coingecko.quotes(repo, "swissborg", ["BORG"], gecko, self.TODAY) == {}


class TestMonthEndPrices:
    CHART = TestMonthEnds.CHART

    def test_a_price_read_on_the_last_day_of_a_month_is_not_that_months_end(self, repo):
        coingecko.quotes(repo, "swissborg", ["BORG"], client(FakeResponse({"swissborg": {"usd": 7.0}}))[0],
                         date(2026, 1, 31))
        gecko, _, _ = client(FakeResponse(self.CHART))

        assert coingecko.month_end_price(repo, "swissborg", date(2026, 1, 31), gecko, date(2026, 12, 23)) == 12.0

    def test_a_month_end_is_fetched_once_and_kept(self, repo):
        gecko, get, _ = client(FakeResponse(self.CHART))

        first = coingecko.month_end_price(repo, "aethir", date(2026, 1, 31), gecko, date(2026, 12, 23))
        again = coingecko.month_end_price(repo, "aethir", date(2026, 2, 28), gecko, date(2026, 12, 23))

        assert (first, again) == (12.0, 14.0) and len(get.calls) == 1

    def test_a_month_the_history_does_not_reach_is_checked_once_a_month_not_every_time(self, repo):
        gecko, get, _ = client(FakeResponse(self.CHART))

        assert coingecko.month_end_price(repo, "aethir", date(2025, 6, 30), gecko, date(2026, 12, 23)) is None
        assert coingecko.month_end_price(repo, "aethir", date(2025, 7, 31), gecko, date(2026, 12, 29)) is None
        assert len(get.calls) == 1

        again, get_again, _ = client(FakeResponse(self.CHART))
        assert coingecko.month_end_price(repo, "aethir", date(2025, 6, 30), again, date(2027, 1, 2)) is None
        assert len(get_again.calls) == 1

    def test_a_failed_request_is_raised_so_the_past_is_not_replaced_without_the_coin(self, repo):
        gecko, _, _ = client(FakeResponse({}, status=503))

        with pytest.raises(requests.HTTPError):
            coingecko.month_end_price(repo, "aethir", date(2026, 1, 31), gecko, date(2026, 12, 23))

    def test_prices_kept_do_not_need_a_new_request(self, repo):
        gecko, _, _ = client(FakeResponse(self.CHART))
        coingecko.month_end_price(repo, "aethir", date(2026, 1, 31), gecko, date(2026, 12, 23))

        down, get, _ = client(FakeResponse({}, status=503))
        assert coingecko.month_end_price(repo, "aethir", date(2026, 2, 28), down, date(2026, 12, 24)) == 14.0
        assert get.calls == []
