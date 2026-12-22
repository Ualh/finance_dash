"""Bitget's past from one account statement and one deposit: recorded, checked, rebuilt, and said to be worked out.

Every coin, quantity, price, date and amount here is made up.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest
import requests
from freezegun import freeze_time

from backend import bitget_history
from backend.config import AppConfig
from backend.database import SQLiteRepository
from backend.history import bitget as bitget_statement
from backend.history import reconstruct
from backend.history.reconstruct import Horizon, PriceUnavailable
from backend.sources import bitget
from backend.tests.test_bitget import Answer, bitget_says, ok

USD_CHF = 0.8
DEPOSIT_DAY = "2024-03-12"
REPORT_DAY = "2025-07-09"
COINS = {"ZED": Decimal("2"), "FROG": Decimal("1000"), "USDT": Decimal("10")}


class FakePrices:
    """ZED costs 100 USD every month but May 2024, when it has no price; FROG never has one; USD/CHF is known."""

    def usd_price(self, asset, day):
        if asset in reconstruct.USD_STABLECOINS:
            return 1.0
        if asset == "ZED" and day.strftime("%Y-%m") != "2024-05":
            return 100.0
        return None

    def chf_rate(self, currency, day):
        return USD_CHF if currency == "USD" else None


class NoUsdRate(FakePrices):
    def chf_rate(self, currency, day):
        return None


def statement(start: str = DEPOSIT_DAY, report: str = REPORT_DAY, total: str = "100") -> bitget_statement.Statement:
    return bitget_statement.Statement(start, report, Decimal(total), COINS)


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


def read_by_api(repo: SQLiteRepository) -> None:
    """Bitget as the daily sync stores it: Spot and Funding coins, an earn line, and a first reading on 14 December 2026."""
    line = lambda label, amount, coin: {"label": label, "asset_class": "crypto", "value_chf": 1.0,
                                        "native_amount": amount, "native_currency": coin}
    repo.replace_source_holdings("bitget", "api", [
        line("Bitget Spot ZED", 1.5, "ZED"), line("Bitget Funding ZED", 0.5, "ZED"), line("Bitget Spot FROG", 1000.0, "FROG"),
        line("Bitget Spot USDT", 10.0, "USDT"), line("Bitget Spot ETH", 0.0, "ETH"), line("Bitget Earn", 77.0, "USDT")])
    repo.upsert_snapshot("2026-12-14", "bitget", 50.0, 0.0, 50.0, 0.0, asset_class="crypto")


def gaps(repo: SQLiteRepository) -> list[tuple]:
    return [(g["start"], g["end"], g["reason"], g["kind"]) for g in repo.list_history_gaps() if g["source"] == "bitget"]


def curve(repo: SQLiteRepository) -> dict[str, float]:
    return {s["snapshot_date"]: s["total_chf"] for s in repo.list_snapshots()
            if s["source"] == "bitget" and s["reconstructed"]}


class TestStatementRecord:

    def test_the_stored_statement_reads_back_as_it_was_stored_and_a_later_one_replaces_it(self, repo):
        assert bitget_statement.stored_statement(repo) is None

        bitget_statement.store(repo, statement())
        bitget_statement.store(repo, statement(report="2025-08-01", total="120.5"))

        assert bitget_statement.stored_statement(repo) == statement(report="2025-08-01", total="120.5")
        assert len(repo.list_history_records("bitget", "statement")) == 1


class TestReconstruction:

    def rebuilt(self, read=None, first_recorded="2026-12-14", prices=None):
        return reconstruct.bitget_reconstruction(read or statement(), True, prices or FakePrices(),
                                                 Horizon(first_recorded, date(2026, 12, 22)))

    def test_every_month_end_from_the_deposits_month_counts_the_coins_held_until_the_first_reading(self):
        rebuilt = self.rebuilt()

        assert list(rebuilt.values)[:2] == ["2024-03-31", "2024-04-30"]
        assert list(rebuilt.values)[-1] == "2026-11-30"  # the first reading is on 14 December: it takes over
        assert len(rebuilt.values) == 33
        assert rebuilt.values["2024-04-30"] == round((2 * 100 + 10) * USD_CHF, 2)

    def test_a_coin_without_a_price_in_a_month_is_left_out_of_it_and_named_never_counted_as_zero_silently(self):
        rebuilt = self.rebuilt()

        assert rebuilt.values["2024-05-31"] == round(10 * USD_CHF, 2)  # ZED has no price that month
        assert rebuilt.unpriced == {"ZED": 1, "FROG": 33}
        assert "no market price, left out: FROG (33 months), ZED (1 month)" in rebuilt.line()

    def test_the_time_before_the_deposit_is_not_counted_and_the_reason_names_the_date(self):
        rebuilt = self.rebuilt()

        assert rebuilt.gaps[0] == reconstruct.Gap(
            "bitget", None, "2024-03-11",
            "Bitget's first known deposit was on 12 March 2024, so its balance before that day is unknown.")

    def test_the_counted_months_are_said_in_one_sentence_to_be_worked_out_not_recorded(self):
        rebuilt = self.rebuilt()

        assert rebuilt.gaps[1:] == [reconstruct.Gap(
            "bitget", "2024-03-12", "2026-12-13",
            "Bitget's balance from 12 March 2024 is worked out, not recorded: it counts the coins held when its "
            "statement of 9 July 2025 was recorded, which fit that statement and its first deposit, but no record "
            "shows the days between.", reconstruct.PARTLY_UNEXPLAINED)]

    def test_a_first_reading_before_the_deposit_leaves_nothing_to_rebuild(self):
        rebuilt = self.rebuilt(first_recorded="2024-03-05")

        assert rebuilt.values == {}
        assert [(g.start, g.end) for g in rebuilt.gaps] == [(None, "2024-03-04")]

    def test_without_a_statement_the_past_is_unknown_until_the_first_reading_as_before(self):
        rebuilt = reconstruct.bitget_reconstruction(None, True, FakePrices(), Horizon("2026-12-14", date(2026, 12, 22)))

        assert rebuilt.values == {}
        assert rebuilt.gaps == [reconstruct.Gap("bitget", None, "2026-12-13", reconstruct.BITGET_GAP)]

    def test_without_a_usd_rate_nothing_is_replaced(self):
        with pytest.raises(PriceUnavailable, match="no USD/CHF rate for 2024-03-31"):
            self.rebuilt(prices=NoUsdRate())

    def test_the_rebuild_replaces_bitgets_curve_and_gaps_beside_a_recorded_first_reading(self, repo):
        read_by_api(repo)
        bitget_statement.store(repo, statement())

        line = reconstruct.rebuild_bitget(repo, FakePrices(), date(2026, 12, 22))

        assert line.startswith("bitget: 33 months reconstructed, 2024-03-31 to 2026-11-30; gap start to 2024-03-11; "
                               "partly unexplained 2024-03-12 to 2026-12-13")
        assert curve(repo)["2024-03-31"] == round((2 * 100 + 10) * USD_CHF, 2)
        assert [(g[0], g[1], g[3]) for g in gaps(repo)] == [(None, "2024-03-11", "unknown"),
                                                             ("2024-03-12", "2026-12-13", "partly_unexplained")]
        assert [s["total_chf"] for s in repo.list_snapshots() if s["source"] == "bitget" and not s["reconstructed"]] == [50.0]

    def test_without_a_stored_statement_the_rebuild_is_the_gap_it_always_was(self, repo):
        read_by_api(repo)

        reconstruct.rebuild_bitget(repo, FakePrices(), date(2026, 12, 22))

        assert curve(repo) == {}
        assert gaps(repo) == [(None, "2026-12-13", reconstruct.BITGET_GAP, "unknown")]

    def test_the_full_rebuild_keeps_bitgets_past_beside_the_other_accounts(self, repo):
        read_by_api(repo)
        bitget_statement.store(repo, statement())

        with patch.object(bitget, "get_month_closes", lambda coin: {}):
            lines = reconstruct.rebuild(repo, FakePrices(), today=date(2026, 12, 22))

        assert any(line.startswith("bitget: 33 months reconstructed") for line in lines)
        assert len(curve(repo)) == 33


class TestPrices:

    def test_a_month_bitget_has_a_close_for_is_valued_at_it_and_otherwise_at_the_markets(self):
        prices = reconstruct.BitgetPrices(FakePrices(), closes=lambda coin: {"2024-04": 7.0} if coin == "ZED" else {})

        assert prices.usd_price("ZED", date(2024, 4, 30)) == 7.0
        assert prices.usd_price("ZED", date(2024, 6, 30)) == 100.0
        assert prices.usd_price("ZED", date(2024, 5, 31)) is None
        assert prices.usd_price("USDT", date(2024, 4, 30)) == 1.0
        assert prices.chf_rate("USD", date(2024, 4, 30)) == USD_CHF


def candles_served(rows_by_symbol: dict[str, list]):
    """A `requests.get` that serves Bitget's monthly candles of the pairs it lists and refuses any other."""
    def fake_get(url, headers=None, params=None, timeout=None):
        assert url == f"{bitget.BITGET_API_BASE}{bitget.HISTORY_CANDLES}"
        if params["symbol"] in rows_by_symbol:
            return ok(rows_by_symbol[params["symbol"]])
        return Answer({"code": "40034", "msg": f"Parameter {params['symbol']} does not exist", "data": None}, status=400)

    return patch("backend.sources.bitget.requests.get", side_effect=fake_get)


APRIL_MAY_AND_JUNE_2024 = [["1711929600000", "1", "9", "1", "7.5", "1", "1", "1"],
                           ["1714521600000", "1", "9", "1", "8.5", "1", "1", "1"],
                           ["1717200000000", "1", "9", "1", "9.5", "1", "1", "1"]]


class TestMonthCloses:

    def test_each_month_that_has_ended_is_valued_at_its_candles_close(self):
        with candles_served({"ZEDUSDT": APRIL_MAY_AND_JUNE_2024}) as get, freeze_time("2024-06-10 12:00:00"):
            closes = bitget.get_month_closes("ZED")

        assert closes == {"2024-04": 7.5, "2024-05": 8.5}  # June is not over
        assert get.call_args.kwargs["params"] == {"symbol": "ZEDUSDT", "granularity": "1Mutc",
                                                  "endTime": "1718020800000", "limit": "200"}
        assert get.call_args.kwargs["headers"] == {"User-Agent": bitget.USER_AGENT}  # public: no key, no signature

    def test_a_pair_bitget_does_not_list_has_no_closes(self):
        with candles_served({}):
            assert bitget.get_month_closes("FROG") == {}

    def test_a_refusal_with_no_body_is_not_read_as_a_missing_pair(self):
        with patch("backend.sources.bitget.requests.get", return_value=Answer(None, status=502)):
            with pytest.raises(requests.HTTPError):
                bitget.get_month_closes("ZED")

    def test_any_other_refusal_is_raised_not_read_as_no_closes(self):
        with patch("backend.sources.bitget.requests.get", return_value=Answer({"code": "40020"}, status=400)):
            with pytest.raises(requests.HTTPError):
                bitget.get_month_closes("ZED")


class Days:
    """Made-up Binance daily lows and highs, by coin and day; a coin and day it has none of has no candle."""

    def __init__(self, ranges: dict) -> None:
        self.ranges = ranges

    def __call__(self, coin: str, day: date):
        found = self.ranges.get((coin, day.isoformat()))
        return None if found is None else (Decimal(found[0]), Decimal(found[1]))


# The coins are worth 100 to 150 on the report day, 80 to 110 on the day of the deposit and 90 to 120 on the next.
DAYS = Days({("ZED", REPORT_DAY): ("40", "60"), ("FROG", REPORT_DAY): ("0.01", "0.02"),
             ("ZED", DEPOSIT_DAY): ("30", "40"), ("FROG", DEPOSIT_DAY): ("0.01", "0.02"),
             ("ZED", "2024-03-13"): ("35", "45"), ("FROG", "2024-03-13"): ("0.01", "0.02")})


def deposited(repo: SQLiteRepository, *credits: dict) -> None:
    repo.replace_crypto_places([{"key": "bitget", "kind": "exchange", "name": "Bitget", "access": "open",
                                 "holding": "held_unmeasured", "credits": list(credits)}])


def credit(amount: float = 100.0, transfer: str = f"{DEPOSIT_DAY} 100 USDT from Elsewhere", coin: str = "USDT",
           credited: bool = True) -> dict:
    return {"transfer": transfer, "coin": coin, "amount": amount, "credited": credited}


@pytest.fixture
def read(repo):
    read_by_api(repo)
    deposited(repo, credit())
    return repo


def record(repo, total: str = "120", prices=None, report: str = REPORT_DAY, days=DAYS):
    return bitget_history.import_statement(repo, date.fromisoformat(report), Decimal(total), days, prices or FakePrices())


@freeze_time("2026-12-22 09:00:00")
class TestImport:

    def test_the_coins_the_page_reads_are_recorded_as_bought_with_the_deposit_and_the_past_is_rebuilt(self, read):
        imported = record(read)

        assert bitget_statement.stored_statement(read) == statement(total="120")  # Spot and Funding coins, no zero ETH
        assert imported.past_rebuilt and len(curve(read)) == 33
        assert imported.lines() == [
            "check 2: the statement of 2025-07-09 gives 120 USD; the coins were worth 100 to 150 USD that day",
            "check 3: the deposit of 100 USDT on 2024-03-12 is inside the 80 to 120 USD the coins were worth that day "
            "and the next",
            "recorded: counted from 2024-03-12, held: FROG, USDT, ZED",
            "past: bitget: 33 months reconstructed, 2024-03-31 to 2026-11-30; gap start to 2024-03-11; partly "
            "unexplained 2024-03-12 to 2026-12-13; no market price, left out: FROG (33 months), ZED (1 month)",
        ]

    def test_the_holdings_the_sync_stored_are_left_as_they_were(self, read):
        before = read.list_holdings()

        record(read)

        assert read.list_holdings() == before

    def test_the_bounds_of_a_range_are_inside_it(self, read):
        record(read, total="100")
        record(read, total="150")

    def test_a_total_outside_the_range_the_coins_were_worth_refuses_naming_check_2_and_stores_nothing(self, read):
        with pytest.raises(ValueError, match=r"check 2 failed: the statement's 150\.01 USD on 2025-07-09 is outside "
                                             r"the 100 to 150 USD"):
            record(read, total="150.01")
        with pytest.raises(ValueError, match="check 2 failed: the statement's 99.99 USD"):
            record(read, total="99.99")

        assert bitget_statement.stored_statement(read) is None and curve(read) == {}

    def test_a_deposit_outside_the_range_the_coins_were_worth_refuses_naming_check_3_and_stores_nothing(self, read):
        deposited(read, credit(amount=120.01))

        with pytest.raises(ValueError, match=r"check 3 failed: the deposit of 120\.01 USDT on 2024-03-12 is outside the "
                                             r"80 to 120 USD the coins were worth that day and the next"):
            record(read)

        assert bitget_statement.stored_statement(read) is None

    def test_a_coin_binance_has_no_candle_for_on_a_day_fails_the_check_that_needs_it_and_says_which_coin(self, read):
        days = Days({key: value for key, value in DAYS.ranges.items() if key != ("FROG", REPORT_DAY)})

        with pytest.raises(ValueError, match="check 2 failed: Binance has no daily price of FROG on 2025-07-09"):
            record(read, days=days)

        assert bitget_statement.stored_statement(read) is None

    def test_a_deposit_day_with_no_candle_fails_check_3(self, read):
        days = Days({key: value for key, value in DAYS.ranges.items() if key != ("ZED", "2024-03-13")})

        with pytest.raises(ValueError, match="check 3 failed: Binance has no daily price of ZED on 2024-03-13"):
            record(read, days=days)

    def test_a_bitget_the_app_has_not_read_has_no_coins_to_count(self, repo):
        deposited(repo, credit())

        with pytest.raises(ValueError, match="has not read Bitget's Spot and Funding coins"):
            record(repo)

    def test_accounts_holding_nothing_have_no_coins_to_count(self, repo):
        repo.replace_source_holdings("bitget", "api", [
            {"label": "Bitget Spot", "asset_class": "crypto", "value_chf": 0.0, "native_amount": 0.0,
             "native_currency": "USDT"}])
        deposited(repo, credit())

        with pytest.raises(ValueError, match="Bitget's Spot and Funding hold nothing"):
            record(repo)

    @pytest.mark.parametrize("credits, message", [
        ([], "no deposit to Bitget is known"),
        ([credit(credited=False)], "no deposit to Bitget is known"),
        ([credit(), credit(transfer="2024-04-02 5 USDT from Elsewhere")], "2 deposits to Bitget are known"),
        ([credit(transfer="a month ago 100 USDT")], "gives no day"),
        ([credit(transfer="2024-02-30 100 USDT")], "gives no day"),
        ([credit(coin="ZED", amount=2.0)], "not a dollar coin"),
    ])
    def test_it_rests_on_exactly_one_credited_deposit_in_a_dollar_coin_given_a_day(self, read, credits, message):
        deposited(read, *credits)

        with pytest.raises(ValueError, match=message):
            record(read)

        assert bitget_statement.stored_statement(read) is None

    def test_a_bitget_with_no_place_known_has_no_deposit(self, repo):
        read_by_api(repo)

        with pytest.raises(ValueError, match="no deposit to Bitget is known"):
            record(repo)

    def test_a_report_date_before_the_deposit_is_refused(self, read):
        with pytest.raises(ValueError, match="before the deposit"):
            record(read, report="2024-03-11")

    def test_a_later_statement_replaces_the_one_stored(self, read):
        record(read)

        record(read, total="130")

        assert bitget_statement.stored_statement(read).total_usd == Decimal("130")
        assert len(read.list_history_records("bitget", "statement")) == 1

    def test_a_past_that_cannot_be_rebuilt_keeps_the_statement_stored_and_says_so(self, read):
        imported = record(read, prices=NoUsdRate())

        assert not imported.past_rebuilt
        assert imported.past.startswith("not rebuilt (no USD/CHF rate for 2024-03-31)")
        assert bitget_statement.stored_statement(read) == statement(total="120")

    def test_the_rebuild_reads_bitgets_own_monthly_closes_by_get_and_the_market_for_the_rest(self, read):
        april_2024 = [["1711929600000", "1", "9", "1", "400.5", "1", "1", "1"]]
        with candles_served({"ZEDUSDT": april_2024}) as get, patch.object(reconstruct, "MarketPrices", lambda repo: FakePrices()), \
                patch("backend.sources.bitget.requests.post", side_effect=AssertionError("only GET is sent")):
            bitget_history.import_statement(read, date.fromisoformat(REPORT_DAY), Decimal("120"), DAYS)

        assert sorted(call.kwargs["params"]["symbol"] for call in get.call_args_list) == ["FROGUSDT", "ZEDUSDT"]
        assert curve(read)["2024-04-30"] == round((2 * 400.5 + 10) * USD_CHF, 2)
        assert curve(read)["2024-06-30"] == round((2 * 100 + 10) * USD_CHF, 2)  # no Bitget close: the market's


class TestPastKeepsItsCoins:

    @freeze_time("2026-12-22 09:00:00")
    def test_coins_held_after_the_statement_was_recorded_do_not_change_the_past_the_sync_rebuilds(self, read):
        record(read)
        before = curve(read)
        read.replace_source_holdings("bitget", "api", [
            {"label": "Bitget Spot NEW", "asset_class": "crypto", "value_chf": 9.0, "native_amount": 9.0,
             "native_currency": "NEW"}])

        with patch.object(bitget, "get_month_closes", lambda coin: {}), \
                patch.object(reconstruct, "MarketPrices", lambda repo: FakePrices()):
            bitget.refresh_past(read)

        assert curve(read) == before and len(before) == 33

    @freeze_time("2026-12-22 09:00:00")
    def test_a_sync_that_cannot_reach_bitgets_candles_keeps_the_last_past(self, read, caplog):
        record(read)
        before = curve(read)

        with patch.object(bitget, "get_month_closes", side_effect=requests.ConnectionError("no route")), \
                patch.object(reconstruct, "MarketPrices", lambda repo: FakePrices()):
            bitget.refresh_past(read)

        assert curve(read) == before
        assert "rebuilding Bitget's past failed" in caplog.text


class TestBinanceDays:

    def test_a_days_low_and_high_are_read_from_its_daily_candle(self):
        candle = [1710201600000, "1", "9.5", "2.5", "3", "1", 1711497599999, "1"]
        with patch("backend.bitget_history.binance_api._public_request", return_value=[candle]) as asked:
            found = bitget_history.binance_day_range("ZED", date(2024, 3, 12))

        assert found == (Decimal("2.5"), Decimal("9.5"))
        assert asked.call_args.args == ("/api/v3/klines", {"symbol": "ZEDUSDT", "interval": "1d",
                                                           "startTime": 1710201600000, "limit": 1})

    def test_a_pair_binance_does_not_list_and_a_day_before_it_listed_it_have_no_candle(self):
        refused = requests.HTTPError("400", response=Answer({"code": -1121}, status=400))
        with patch("backend.bitget_history.binance_api._public_request", side_effect=refused):
            assert bitget_history.binance_day_range("FROG", date(2024, 3, 12)) is None
        with patch("backend.bitget_history.binance_api._public_request", return_value=[]):
            assert bitget_history.binance_day_range("ZED", date(2010, 1, 1)) is None

    def test_a_refusal_that_is_not_a_missing_pair_is_raised(self):
        refused = requests.HTTPError("429", response=Answer({}, status=429))
        with patch("backend.bitget_history.binance_api._public_request", side_effect=refused):
            with pytest.raises(requests.HTTPError):
                bitget_history.binance_day_range("ZED", date(2024, 3, 12))

    def test_any_other_failure_is_raised(self):
        with patch("backend.bitget_history.binance_api._public_request", side_effect=requests.ConnectionError("no route")):
            with pytest.raises(requests.ConnectionError):
                bitget_history.binance_day_range("ZED", date(2024, 3, 12))


class TestCommand:

    @staticmethod
    def app_database(tmp_path, monkeypatch, prices=None, days=DAYS):
        """The app's database after a sync read Bitget and the places list its deposit; the import is given the prices
        it is not to fetch."""
        database = tmp_path / "app.db"
        monkeypatch.setattr(bitget_history, "load_config", lambda: AppConfig(tmp_path, database))
        import_statement = bitget_history.import_statement

        def import_after_reading(repo, report_date, total):
            read_by_api(repo)
            deposited(repo, credit())
            return import_statement(repo, report_date, total, days, prices or FakePrices())

        monkeypatch.setattr(bitget_history, "import_statement", import_after_reading)
        return database

    @staticmethod
    def stored(database):
        check = SQLiteRepository(database)
        try:
            return bitget_statement.stored_statement(check)
        finally:
            check.close()

    @freeze_time("2026-12-22 09:00:00")
    def test_the_command_records_the_statement_in_the_app_database(self, tmp_path, monkeypatch, capsys):
        database = self.app_database(tmp_path, monkeypatch)

        assert bitget_history.main([REPORT_DAY, "120"]) == 0

        assert "check 2: the statement of 2025-07-09 gives 120 USD" in capsys.readouterr().out
        assert self.stored(database) == statement(total="120")

    @freeze_time("2026-12-22 09:00:00")
    def test_the_command_says_when_the_past_waits_and_exits_1(self, tmp_path, monkeypatch, capsys):
        self.app_database(tmp_path, monkeypatch, prices=NoUsdRate())

        assert bitget_history.main([REPORT_DAY, "120"]) == 1

        assert "past: not rebuilt" in capsys.readouterr().out

    def test_the_command_names_the_check_that_failed_and_stores_nothing(self, tmp_path, monkeypatch, capsys):
        database = self.app_database(tmp_path, monkeypatch)

        assert bitget_history.main([REPORT_DAY, "500"]) == 1

        assert "not stored: check 2 failed" in capsys.readouterr().err
        assert self.stored(database) is None

    @pytest.mark.parametrize("arguments", [["2025-02-30", "120"], ["9 July 2025", "120"], [REPORT_DAY, "abc"],
                                           [REPORT_DAY, "0"], [REPORT_DAY, "-5"], [REPORT_DAY, "NaN"]])
    def test_a_date_or_a_total_that_is_none_is_refused(self, tmp_path, monkeypatch, capsys, arguments):
        database = self.app_database(tmp_path, monkeypatch)

        assert bitget_history.main(arguments) == 1

        assert "not stored: " in capsys.readouterr().err
        assert self.stored(database) is None

    def test_a_network_failure_is_said_and_stores_nothing(self, tmp_path, monkeypatch, capsys):
        database = self.app_database(tmp_path, monkeypatch)

        def unreachable(repo, report_date, total):
            raise requests.ConnectionError("no route")

        monkeypatch.setattr(bitget_history, "import_statement", unreachable)

        assert bitget_history.main([REPORT_DAY, "120"]) == 1

        assert "not stored: no route" in capsys.readouterr().err
        assert self.stored(database) is None
