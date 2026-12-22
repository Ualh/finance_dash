"""MEXC's past from its Spot Statement: read, refused when it holds movement, stored with the coins held, rebuilt.

Every coin, quantity and price here is made up. The statement is laid out as MEXC exports it: a heading row, then
one row per movement, and its period is in its name only.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from freezegun import freeze_time
from openpyxl import Workbook

from backend import mexc_history
from backend.config import AppConfig
from backend.database import SQLiteRepository
from backend.history import mexc as mexc_statement
from backend.history import reconstruct
from backend.history.reconstruct import Horizon, PriceUnavailable
from backend.sources import mexc
from backend.tests.test_mexc import SPOT_HOST, Answer, mexc_says

USD_CHF = 0.8
NAME = "Spot-Spot_Statement-2024-10-01-2026-12-22.xlsx"
HEADER = ("UID", "Creation Time(UTC+01:00)", "Crypto", "Transaction Type", "Direction", "Quantity")
MOVEMENT = ("12345", "2025-02-03 10:00:00", "ZED", "Spot Trade", "In", "1.5")
COINS = {"ZED": Decimal("2"), "FROG": Decimal("1000"), "USDT": Decimal("10")}


class FakePrices:
    """ZED costs 100 USD every month but March 2025, when it has no price; FROG never has one; USD/CHF is known."""

    def usd_price(self, asset, day):
        if asset in reconstruct.USD_STABLECOINS:
            return 1.0
        if asset == "ZED" and day.strftime("%Y-%m") != "2025-03":
            return 100.0
        return None

    def chf_rate(self, currency, day):
        return USD_CHF if currency == "USD" else None


class NoUsdRate(FakePrices):
    def chf_rate(self, currency, day):
        return None


class KlinesByCoin(Answer):
    """MEXC's klines of each pair it lists, and its refusal ("Invalid symbol") of any other."""

    def __init__(self, rows_by_symbol: dict[str, list]) -> None:
        super().__init__(None)
        self.rows_by_symbol = rows_by_symbol

    def response(self, request):
        symbol = parse_qs(urlsplit(request.url).query)["symbol"][0]
        if symbol in self.rows_by_symbol:
            return Answer(self.rows_by_symbol[symbol]).response(request)
        return Answer({"msg": "Invalid symbol.", "code": -1121}, status=400).response(request)


def statement_file(folder: Path, rows: list[tuple] = (), name: str = NAME, header: tuple = HEADER) -> Path:
    book = Workbook()
    sheet = book.active
    sheet.append(header)
    for row in rows:
        sheet.append(row)
    path = folder / name
    book.save(path)
    return path


def statement(start: str = "2024-10-01", end: str = "2026-12-22") -> mexc_statement.Statement:
    return mexc_statement.Statement(start, end, COINS)


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


def read_by_api(repo: SQLiteRepository) -> None:
    """MEXC as the daily sync stores it: spot coins, a futures line, and a first reading on 14 December 2026."""
    line = lambda label, amount, coin: {"label": label, "asset_class": "crypto", "value_chf": 1.0,
                                        "native_amount": amount, "native_currency": coin}
    repo.replace_source_holdings("mexc", "api", [
        line("MEXC Spot ZED", 2.0, "ZED"), line("MEXC Spot FROG", 1000.0, "FROG"), line("MEXC Spot USDT", 10.0, "USDT"),
        line("MEXC Spot ETH", 0.0, "ETH"), line("MEXC Futures USDT", 77.0, "USDT")])
    repo.upsert_snapshot("2026-12-14", "mexc", 50.0, 0.0, 50.0, 0.0, asset_class="crypto")


def gaps(repo: SQLiteRepository) -> list[tuple]:
    return [(g["start"], g["end"], g["reason"]) for g in repo.list_history_gaps() if g["source"] == "mexc"]


def curve(repo: SQLiteRepository) -> dict[str, float]:
    return {s["snapshot_date"]: s["total_chf"] for s in repo.list_snapshots()
            if s["source"] == "mexc" and s["reconstructed"]}


class TestReadStatement:

    def test_a_statement_with_no_movement_says_which_coins_were_held_through_its_period(self, tmp_path):
        read = mexc_statement.read_statement(statement_file(tmp_path), COINS)

        assert (read.start, read.end, read.coins) == ("2024-10-01", "2026-12-22", COINS)

    def test_rows_with_nothing_in_them_are_no_movement(self, tmp_path):
        blank = (None, None, None, "", None, " ")

        assert mexc_statement.read_statement(statement_file(tmp_path, [blank, blank]), COINS) == statement()

    def test_empty_cells_after_the_last_heading_are_no_other_heading(self, tmp_path):
        trailing = (*HEADER, None, " ")

        assert mexc_statement.read_statement(statement_file(tmp_path, header=trailing), COINS) == statement()

    def test_a_statement_with_movement_is_refused_and_says_replaying_it_is_not_done(self, tmp_path):
        with pytest.raises(ValueError, match=r"has 2 rows of movement.*replaying rows is not supported"):
            mexc_statement.read_statement(statement_file(tmp_path, [MOVEMENT, MOVEMENT]), COINS)

    def test_one_row_of_movement_is_enough_to_refuse(self, tmp_path):
        with pytest.raises(ValueError, match="has 1 row of movement"):
            mexc_statement.read_statement(statement_file(tmp_path, [MOVEMENT]), COINS)

    @pytest.mark.parametrize("header", [
        ("Time", "Account", "Operation", "Coin", "Asset change", "Balance"),
        HEADER[:5],
        (*HEADER[:5], "Amount"),
        (),
    ])
    def test_a_file_with_other_headings_is_refused_naming_the_headings_expected(self, tmp_path, header):
        with pytest.raises(ValueError, match=r"not a MEXC Spot Statement.*UID, Creation Time\(UTC\+01:00\)"):
            mexc_statement.read_statement(statement_file(tmp_path, header=header), COINS)

    def test_a_file_that_is_no_spreadsheet_is_refused(self, tmp_path):
        path = tmp_path / NAME
        path.write_text("UID,Creation Time\n")

        with pytest.raises(ValueError, match="cannot be read as a spreadsheet"):
            mexc_statement.read_statement(path, COINS)

    @pytest.mark.parametrize("name", [
        "Spot-Spot_Statement.xlsx",
        "Spot-Spot_Statement-2024-10-01.xlsx",
        "Spot-Spot_Statement-2024-13-01-2026-12-22.xlsx",
        "Spot-Spot_Statement-2024-10-01-2026-02-30.xlsx",
        "Spot-Spot_Statement-2026-12-22-2024-10-01.xlsx",
    ])
    def test_a_period_the_name_does_not_give_is_refused(self, tmp_path, name):
        with pytest.raises(ValueError, match="period"):
            mexc_statement.read_statement(statement_file(tmp_path, name=name), COINS)

    def test_a_period_is_refused_before_the_file_is_opened(self, tmp_path):
        with pytest.raises(ValueError, match="period"):
            mexc_statement.read_statement(tmp_path / "Spot-Spot_Statement.xlsx", COINS)

    def test_the_stored_statement_reads_back_as_it_was_read_and_a_later_one_replaces_it(self, repo):
        assert mexc_statement.stored_statement(repo) is None

        mexc_statement.store(repo, statement())
        mexc_statement.store(repo, statement("2024-10-01", "2027-01-31"))

        assert mexc_statement.stored_statement(repo) == statement("2024-10-01", "2027-01-31")
        assert len(repo.list_history_records("mexc", "statement")) == 1


class TestReconstruction:

    def rebuilt(self, read=None, first_recorded="2026-12-14", prices=None):
        return reconstruct.mexc_reconstruction(read or statement(), True, prices or FakePrices(),
                                               Horizon(first_recorded, date(2026, 12, 22)))

    def test_every_month_end_counts_the_coins_held_since_the_period_began_until_the_first_reading(self):
        rebuilt = self.rebuilt()

        assert list(rebuilt.values)[:3] == ["2024-10-31", "2024-11-30", "2024-12-31"]
        assert list(rebuilt.values)[-1] == "2026-11-30"  # the first reading is on 14 December: it takes over
        assert len(rebuilt.values) == 26
        assert rebuilt.values["2025-02-28"] == round((2 * 100 + 10) * USD_CHF, 2)

    def test_a_coin_without_a_price_in_a_month_is_left_out_of_it_and_named_never_counted_as_zero_silently(self):
        rebuilt = self.rebuilt()

        assert rebuilt.values["2025-03-31"] == round(10 * USD_CHF, 2)  # ZED has no price that month
        assert rebuilt.unpriced == {"ZED": 1, "FROG": 26}
        assert "no market price, left out: FROG (26 months), ZED (1 month)" in rebuilt.line()

    def test_the_time_before_the_period_is_not_counted_and_the_reason_names_the_date(self):
        rebuilt = self.rebuilt()

        assert rebuilt.gaps == [reconstruct.Gap(
            "mexc", None, "2024-09-30", "MEXC's Spot Statement starts on 1 October 2024, so its balance before that "
            "day is unknown.")]

    def test_a_period_that_starts_mid_month_counts_from_that_months_end(self):
        rebuilt = self.rebuilt(statement("2024-10-15", "2026-12-22"))

        assert next(iter(rebuilt.values)) == "2024-10-31"
        assert (rebuilt.gaps[0].start, rebuilt.gaps[0].end) == (None, "2024-10-14")
        assert "15 October 2024" in rebuilt.gaps[0].reason

    def test_a_statement_that_ends_before_the_first_reading_leaves_the_days_between_unknown(self):
        rebuilt = self.rebuilt(statement("2024-10-01", "2026-11-15"))

        assert list(rebuilt.values)[-1] == "2026-10-31"
        assert [(g.start, g.end, g.reason) for g in rebuilt.gaps][1:] == [(
            "2026-11-16", "2026-12-13", "MEXC's Spot Statement ends on 15 November 2026, so its balance from the next "
            "day until the app first read it is unknown.")]

    def test_a_statement_whose_last_day_is_a_month_end_counts_that_month(self):
        rebuilt = self.rebuilt(statement("2024-10-01", "2026-10-31"))

        assert list(rebuilt.values)[-1] == "2026-10-31"

    def test_a_first_reading_before_the_period_leaves_nothing_to_rebuild(self):
        rebuilt = self.rebuilt(first_recorded="2024-09-20")

        assert rebuilt.values == {}
        assert [(g.start, g.end) for g in rebuilt.gaps] == [(None, "2024-09-19")]

    def test_without_a_statement_the_past_is_unknown_until_the_first_reading(self):
        rebuilt = reconstruct.mexc_reconstruction(None, True, FakePrices(), Horizon("2026-12-14", date(2026, 12, 22)))

        assert rebuilt.values == {}
        assert rebuilt.gaps == [reconstruct.Gap("mexc", None, "2026-12-13", reconstruct.MEXC_GAP)]

    def test_without_a_usd_rate_nothing_is_replaced(self):
        with pytest.raises(PriceUnavailable, match="no USD/CHF rate for 2024-10-31"):
            self.rebuilt(prices=NoUsdRate())

    def test_the_rebuild_replaces_mexcs_curve_and_gap_beside_a_recorded_first_reading(self, repo):
        read_by_api(repo)
        mexc_statement.store(repo, statement())

        line = reconstruct.rebuild_mexc(repo, FakePrices(), date(2026, 12, 22))

        assert line.startswith("mexc: 26 months reconstructed, 2024-10-31 to 2026-11-30; gap start to 2024-09-30")
        assert curve(repo)["2024-10-31"] == round((2 * 100 + 10) * USD_CHF, 2)
        assert gaps(repo) == [(None, "2024-09-30", "MEXC's Spot Statement starts on 1 October 2024, so its balance "
                                                   "before that day is unknown.")]
        assert [s["total_chf"] for s in repo.list_snapshots() if s["source"] == "mexc" and not s["reconstructed"]] == [50.0]

    def test_the_full_rebuild_keeps_mexcs_past_beside_the_other_accounts(self, repo):
        read_by_api(repo)
        mexc_statement.store(repo, statement())

        lines = reconstruct.rebuild(repo, FakePrices(), today=date(2026, 12, 22))

        assert any(line.startswith("mexc: 26 months reconstructed") for line in lines)
        assert len(curve(repo)) == 26


class TestPrices:

    def test_a_month_mexc_has_a_close_for_is_valued_at_it_and_otherwise_at_the_markets(self):
        prices = reconstruct.MexcPrices(FakePrices(), closes=lambda coin: {"2025-01": 7.0} if coin == "ZED" else {})

        assert prices.usd_price("ZED", date(2025, 1, 31)) == 7.0
        assert prices.usd_price("ZED", date(2025, 2, 28)) == 100.0
        assert prices.usd_price("ZED", date(2025, 3, 31)) is None
        assert prices.usd_price("USDT", date(2025, 1, 31)) == 1.0
        assert prices.chf_rate("USD", date(2025, 1, 31)) == USD_CHF

    def test_a_coin_is_asked_for_once(self):
        asked = []
        prices = reconstruct.MexcPrices(FakePrices(), closes=lambda coin: asked.append(coin) or {})

        for day in (date(2025, 1, 31), date(2025, 2, 28)):
            prices.usd_price("ZED", day)

        assert asked == ["ZED"]


@freeze_time("2026-12-22 09:00:00")
class TestImport:

    def test_the_coins_the_page_reads_are_stored_as_held_through_the_period_and_the_past_is_rebuilt(self, tmp_path, repo):
        read_by_api(repo)

        imported = mexc_history.import_statement(repo, statement_file(tmp_path), FakePrices())

        assert mexc_statement.stored_statement(repo) == statement()  # spot coins only: no zero ETH, no futures line
        assert imported.past_rebuilt and len(curve(repo)) == 26
        assert imported.lines() == [
            "no movement from 2024-10-01 to 2026-12-22; held throughout: FROG, ZED, USDT",
            "past: mexc: 26 months reconstructed, 2024-10-31 to 2026-11-30; gap start to 2024-09-30; "
            "no market price, left out: FROG (26 months), ZED (1 month)",
        ]

    def test_the_holdings_the_sync_stored_are_left_as_they_were(self, tmp_path, repo):
        read_by_api(repo)
        before = repo.list_holdings()

        mexc_history.import_statement(repo, statement_file(tmp_path), FakePrices())

        assert repo.list_holdings() == before

    def test_a_statement_with_movement_stores_nothing(self, tmp_path, repo):
        read_by_api(repo)

        with pytest.raises(ValueError, match="movement"):
            mexc_history.import_statement(repo, statement_file(tmp_path, [MOVEMENT]), FakePrices())

        assert mexc_statement.stored_statement(repo) is None and curve(repo) == {}

    def test_a_mexc_the_app_has_not_read_has_no_coins_to_count(self, tmp_path, repo):
        with pytest.raises(ValueError, match="has not read MEXC's spot account"):
            mexc_history.import_statement(repo, statement_file(tmp_path), FakePrices())

        assert mexc_statement.stored_statement(repo) is None

    def test_a_spot_account_holding_nothing_has_no_coins_to_count(self, tmp_path, repo):
        repo.replace_source_holdings("mexc", "api", [
            {"label": "MEXC Spot", "asset_class": "crypto", "value_chf": 0.0, "native_amount": 0.0,
             "native_currency": "USDT"}])

        with pytest.raises(ValueError, match="holds nothing"):
            mexc_history.import_statement(repo, statement_file(tmp_path), FakePrices())

    def test_a_later_statement_replaces_the_one_stored(self, tmp_path, repo):
        read_by_api(repo)
        mexc_history.import_statement(repo, statement_file(tmp_path), FakePrices())

        mexc_history.import_statement(
            repo, statement_file(tmp_path, name="Spot-Spot_Statement-2024-10-01-2027-01-31.xlsx"), FakePrices())

        assert mexc_statement.stored_statement(repo).end == "2027-01-31"
        assert len(repo.list_history_records("mexc", "statement")) == 1

    def test_a_past_that_cannot_be_rebuilt_keeps_the_statement_stored_and_says_so(self, tmp_path, repo):
        read_by_api(repo)

        imported = mexc_history.import_statement(repo, statement_file(tmp_path), NoUsdRate())

        assert not imported.past_rebuilt
        assert imported.past.startswith("not rebuilt (no USD/CHF rate for 2024-10-31)")
        assert mexc_statement.stored_statement(repo) == statement()

    def test_the_rebuild_reads_mexcs_own_monthly_closes_by_get_and_the_market_for_the_rest(self, tmp_path, repo):
        read_by_api(repo)
        october_and_november_2024 = [[1727740800000, "1", "1", "1", "400.5", "1", 1730332800000, "1"],
                                     [1730419200000, "1", "1", "1", "300.5", "1", 1732924800000, "1"]]
        with mexc_says({(SPOT_HOST, mexc.KLINES): KlinesByCoin({"ZEDUSDT": october_and_november_2024})}) as sent, \
                patch.object(reconstruct, "MarketPrices", lambda repo: FakePrices()):
            mexc_history.import_statement(repo, statement_file(tmp_path))

        assert {request.method for request in sent} == {"GET"}
        assert sorted(request.url.split("?", 1)[1] for request in sent) == [
            "symbol=FROGUSDT&interval=1M&limit=500", "symbol=ZEDUSDT&interval=1M&limit=500"]
        assert {request.url.split("?")[0] for request in sent} == {f"https://{SPOT_HOST}{mexc.KLINES}"}
        assert curve(repo)["2024-10-31"] == round((2 * 400.5 + 10) * USD_CHF, 2)
        assert curve(repo)["2024-11-30"] == round((2 * 300.5 + 10) * USD_CHF, 2)
        assert curve(repo)["2025-02-28"] == round((2 * 100 + 10) * USD_CHF, 2)  # no MEXC close: the market's


class TestSyncKeepsThePast:

    def test_the_daily_sync_rebuilds_it_from_the_stored_statement_rather_than_saying_it_is_unknown(self, repo):
        read_by_api(repo)
        mexc_statement.store(repo, statement())

        with mexc_says({(SPOT_HOST, mexc.KLINES): Answer([])}), freeze_time("2026-12-22 09:00:00"), \
                patch.object(reconstruct, "MarketPrices", lambda repo: FakePrices()):
            mexc.refresh_past(repo)

        assert len(curve(repo)) == 26
        assert [g[:2] for g in gaps(repo)] == [(None, "2024-09-30")]


class TestCommand:

    def test_the_command_imports_into_the_app_database(self, tmp_path, monkeypatch, capsys):
        database = tmp_path / "app.db"
        monkeypatch.setattr(mexc_history, "load_config", lambda: AppConfig(tmp_path, database))
        monkeypatch.setattr(mexc_history, "import_statement", self.after_reading_mexc(FakePrices()))

        with freeze_time("2026-12-22 09:00:00"):
            assert mexc_history.main([str(statement_file(tmp_path))]) == 0

        assert "no movement from 2024-10-01 to 2026-12-22" in capsys.readouterr().out
        check = SQLiteRepository(database)
        assert mexc_statement.stored_statement(check) == statement()
        check.close()

    @staticmethod
    def after_reading_mexc(prices):
        """The import, given the prices it is not to fetch, for an app database a sync has read MEXC into."""
        import_statement = mexc_history.import_statement

        def import_after_reading(repo, path):
            read_by_api(repo)
            return import_statement(repo, path, prices)
        return import_after_reading

    def test_the_command_says_when_the_past_waits_and_exits_1(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(mexc_history, "load_config", lambda: AppConfig(tmp_path, tmp_path / "app.db"))
        monkeypatch.setattr(mexc_history, "import_statement", self.after_reading_mexc(NoUsdRate()))

        with freeze_time("2026-12-22 09:00:00"):
            assert mexc_history.main([str(statement_file(tmp_path))]) == 1

        assert "past: not rebuilt" in capsys.readouterr().out

    def test_the_command_stores_nothing_from_a_statement_with_movement(self, tmp_path, monkeypatch, capsys):
        database = self.app_database_that_read_mexc(tmp_path, monkeypatch)

        assert mexc_history.main([str(statement_file(tmp_path, [MOVEMENT]))]) == 1

        assert "not stored: " in capsys.readouterr().err
        assert self.stored(database) is None

    def test_the_command_stores_nothing_from_a_file_that_is_not_there(self, tmp_path, monkeypatch, capsys):
        database = self.app_database_that_read_mexc(tmp_path, monkeypatch)

        assert mexc_history.main([str(tmp_path / NAME)]) == 1

        assert "not stored: " in capsys.readouterr().err
        assert self.stored(database) is None

    def test_the_command_stores_nothing_when_the_app_has_not_read_mexc(self, tmp_path, monkeypatch, capsys):
        database = tmp_path / "app.db"
        monkeypatch.setattr(mexc_history, "load_config", lambda: AppConfig(tmp_path, database))

        assert mexc_history.main([str(statement_file(tmp_path))]) == 1

        assert "not stored: the app has not read MEXC's spot account" in capsys.readouterr().err
        assert self.stored(database) is None

    @staticmethod
    def app_database_that_read_mexc(tmp_path, monkeypatch) -> Path:
        database = tmp_path / "app.db"
        monkeypatch.setattr(mexc_history, "load_config", lambda: AppConfig(tmp_path, database))
        app = SQLiteRepository(database)
        app.initialise_schema()
        read_by_api(app)
        app.close()
        return database

    @staticmethod
    def stored(database: Path):
        check = SQLiteRepository(database)
        try:
            return mexc_statement.stored_statement(check)
        finally:
            check.close()

    def test_the_command_stores_nothing_when_mexc_cannot_be_reached(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(mexc_history, "load_config", lambda: AppConfig(tmp_path, tmp_path / "app.db"))

        def unreachable(repo, path):
            raise requests.ConnectionError("no network")
        monkeypatch.setattr(mexc_history, "import_statement", unreachable)

        assert mexc_history.main([str(statement_file(tmp_path))]) == 1
        assert "not stored: no network" in capsys.readouterr().err
