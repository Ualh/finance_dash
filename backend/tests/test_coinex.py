"""CoinEx from its balance history export: read, checked, stored, valued, and its past rebuilt.

Every row here is made up, in the layout CoinEx exports (newest first, numbers written as signed text).
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
import requests
from fastapi.testclient import TestClient
from freezegun import freeze_time
from openpyxl import Workbook

from backend import coinex
from backend.api import app
from backend.coinex import __main__ as coinex_command
from backend.config import AppConfig
from backend.database import SQLiteRepository
from backend.freshness import source_freshness
from backend.history import coinex as coinex_history
from backend.history import reconstruct
from backend.history.balances import held_before_export, held_on
from backend.history.reconstruct import Horizon, PriceUnavailable

USD_CHF = 0.8
HEADER = ("Time", "Account", "Operation", "Coin", "Asset change", "Balance")
# Oldest first, as the account moved: 100 USDT in, 40 of it for 2,000 FROG, 10 more for 5 SOL, 1,000 FROG sold.
MOVES = [
    ("2025-01-05 10:00:00", "Spot Account", "Deposit", "USDT", "+100.00000000", "100.00000000"),
    ("2025-01-05 10:05:00", "Spot Account", "Transaction", "USDT", "-40.00000000", "60.00000000"),
    ("2025-01-05 10:05:00", "Spot Account", "Transaction", "FROG", "+2000.00000000", "2000.00000000"),
    ("2025-02-10 09:00:00", "Spot Account", "Transaction", "USDT", "-10.00000001", "49.99999999"),
    ("2025-02-10 09:00:00", "Spot Account", "Transaction", "SOL", "+5.00000000", "5.00000000"),
    ("2025-03-20 12:00:00", "Spot Account", "Transaction", "FROG", "-1000.00000000", "1000.00000000"),
    ("2025-03-20 12:00:00", "Spot Account", "Transaction", "USDT", "+30.00000000", "80.00000000"),
]
# Later, everything taken out: what an export taken after emptying the account adds.
EMPTIED = [
    ("2025-04-02 08:00:00", "Spot Account", "System", "FROG", "-1000.00000000", "0.00000000"),
    ("2025-04-02 08:00:00", "Spot Account", "System", "USDT", "+1.00000000", "81.00000000"),
    ("2025-04-03 08:00:00", "Spot Account", "Transaction", "SOL", "-5.00000000", "0.00000000"),
    ("2025-04-03 08:00:00", "Spot Account", "Transaction", "USDT", "+600.00000000", "681.00000000"),
    ("2025-04-04 08:00:00", "Spot Account", "Withdrawal fee", "USDT", "-1.00000000", "680.00000000"),
    ("2025-04-04 08:00:00", "Spot Account", "Withdrawal", "USDT", "-680.00000000", "0.00000000"),
]


class FakePrices:
    """SOL has a month close in February 2025 only; FROG none; USD/CHF is known every month."""

    def usd_price(self, asset, day):
        if asset in reconstruct.USD_STABLECOINS:
            return 1.0
        return {"SOL": {"2025-02": 200.0}}.get(asset, {}).get(day.strftime("%Y-%m"))

    def chf_rate(self, currency, day):
        return USD_CHF if currency == "USD" else None


class NoUsdRate(FakePrices):
    def chf_rate(self, currency, day):
        return None


class FakeFX:
    def fetch_rate(self, base, quote, valuation_date):
        return USD_CHF


def export(folder: Path, rows: list[tuple], name: str = "balance_history.xlsx", header: tuple = HEADER) -> Path:
    """A spreadsheet laid out as CoinEx exports it: the newest row first."""
    book = Workbook()
    sheet = book.active
    sheet.append(header)
    for row in reversed(rows):
        sheet.append(row)
    path = folder / name
    book.save(path)
    return path


def tickers(prices: dict[str, float]):
    calls = []

    def read() -> dict[str, float]:
        calls.append(1)
        return prices
    read.calls = calls
    return read


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


def held(entries, day=None) -> dict[str, Decimal]:
    return {coin: quantity for (_, coin), quantity in held_on(entries, day).items()}


class TestReadExport:

    def test_rows_come_oldest_first_with_exact_amounts(self, tmp_path):
        entries = coinex_history.read_export(export(tmp_path, MOVES))

        assert [e.at for e in entries] == [m[0] for m in MOVES]
        assert entries[1].change == Decimal("-40") and entries[1].balance == Decimal("60")
        assert entries[0].account == "Spot Account" and entries[0].operation == "Deposit"

    def test_an_export_written_oldest_first_keeps_its_order(self, tmp_path):
        book = Workbook()
        book.active.append(HEADER)
        for row in MOVES:
            book.active.append(row)
        book.save(tmp_path / "oldest_first.xlsx")

        entries = coinex_history.read_export(tmp_path / "oldest_first.xlsx")
        assert [e.at for e in entries] == [m[0] for m in MOVES]

    def test_cells_typed_as_dates_and_numbers_are_read_too(self, tmp_path):
        rows = [(datetime(2025, 1, 5, 10, 0), "Spot Account", "Deposit", "usdt", 100, 100),
                ("", None, None, None, None, None)]
        entries = coinex_history.read_export(export(tmp_path, rows))

        assert [(e.at, e.coin, e.balance) for e in entries] == [("2025-01-05 10:00:00", "USDT", Decimal("100"))]

    def test_coinex_rounding_a_balance_by_a_unit_is_not_a_missing_row(self, tmp_path):
        rows = [MOVES[0], ("2025-01-06 10:00:00", "Spot Account", "Transaction", "USDT", "-99.99999999",
                           "0.00000000")]
        assert held(coinex_history.read_export(export(tmp_path, rows))) == {"USDT": Decimal("0")}

    def test_an_export_with_a_row_missing_is_refused(self, tmp_path):
        with pytest.raises(ValueError, match="does not follow from 60.00000000 \\+1000.00000000; the export is missing rows"):
            coinex_history.read_export(export(tmp_path, MOVES[:3] + [
                ("2025-01-06 10:00:00", "Spot Account", "Transaction", "USDT", "+1000.00000000", "1100.00000000")]))

    def test_a_balance_below_zero_is_refused(self, tmp_path):
        with pytest.raises(ValueError, match="balance -5 is below zero"):
            coinex_history.read_export(export(tmp_path, [
                ("2025-01-05 10:00:00", "Spot Account", "Withdrawal", "USDT", "-5", "-5")]))

    @pytest.mark.parametrize("row, message", [
        (("5 Jan 2025", "Spot Account", "Deposit", "USDT", "+1", "1"), "row 2: '5 Jan 2025' is not a time"),
        (("2025-01-05 10:00:00", "Spot Account", "Deposit", "USDT", "one", "1"), "row 2: Asset change 'one' is not a number"),
        (("2025-01-05 10:00:00", "Spot Account", "Deposit", "USDT", "+1", "NaN"), "row 2: Balance 'NaN' is not a number"),
        (("2025-01-05 10:00:00", "", "Deposit", "USDT", "+1", "1"), "row 2: the account and the coin are required"),
        (("2025-01-05 10:00:00", "Spot Account", "Deposit"), "row 2: the account and the coin are required"),
    ])
    def test_a_row_that_cannot_be_read_is_named(self, tmp_path, row, message):
        with pytest.raises(ValueError, match=message):
            coinex_history.read_export(export(tmp_path, [row]))

    def test_another_spreadsheet_is_not_taken_for_an_export(self, tmp_path):
        with pytest.raises(ValueError, match="is not a CoinEx balance history export"):
            coinex_history.read_export(export(tmp_path, MOVES, header=("Date", "Amount")))
        empty = Workbook()
        empty.save(tmp_path / "empty.xlsx")
        with pytest.raises(ValueError, match="is not a CoinEx balance history export"):
            coinex_history.read_export(tmp_path / "empty.xlsx")

    def test_a_file_that_is_no_spreadsheet_is_refused(self, tmp_path):
        (tmp_path / "notes.xlsx").write_text("not a spreadsheet")
        with pytest.raises(ValueError, match="notes.xlsx cannot be read as a spreadsheet"):
            coinex_history.read_export(tmp_path / "notes.xlsx")

    def test_an_export_with_no_row_holds_nothing(self, tmp_path):
        entries = coinex_history.read_export(export(tmp_path, []))
        assert entries == [] and held(entries) == {}
        assert not held_before_export(entries)


class TestHeld:

    def test_each_coin_holds_its_last_balance_by_the_day(self, tmp_path):
        entries = coinex_history.read_export(export(tmp_path, MOVES))

        assert held(entries, "2025-01-31") == {"USDT": Decimal("60"), "FROG": Decimal("2000"), "SOL": Decimal("0")}
        assert held(entries) == {"USDT": Decimal("80"), "FROG": Decimal("1000"), "SOL": Decimal("5")}
        assert held(entries, "2024-12-31") == {"USDT": Decimal("0"), "FROG": Decimal("0"), "SOL": Decimal("0")}

    def test_an_export_that_starts_late_held_coins_before_its_first_row(self, tmp_path):
        late = coinex_history.read_export(export(tmp_path, MOVES[3:]))

        assert held_before_export(late)
        assert held(late, "2025-01-31")["USDT"] == Decimal("60")
        assert not held_before_export(coinex_history.read_export(export(tmp_path, MOVES)))

    def test_the_stored_export_reads_back_as_it_was_read(self, tmp_path, repo):
        entries = coinex_history.read_export(export(tmp_path, MOVES))
        coinex_history.store(repo, entries)

        assert coinex_history.stored_entries(repo) == entries


class TestReconstruction:

    def test_each_month_end_counts_the_coins_a_month_close_prices(self, tmp_path):
        entries = coinex_history.read_export(export(tmp_path, MOVES))
        rebuilt = reconstruct.coinex_reconstruction(entries, FakePrices(), Horizon("2025-04-15", date(2025, 4, 20)))

        assert rebuilt.values == {
            "2025-01-31": round(60 * USD_CHF, 2),                    # FROG has no price: it counts as zero
            "2025-02-28": round((50 + 5 * 200) * USD_CHF, 2),        # SOL's February close
            "2025-03-31": round(80 * USD_CHF, 2),                    # no SOL close in March
        }
        assert rebuilt.unpriced == {"FROG": 3, "SOL": 1}
        assert rebuilt.gaps == []

    def test_an_export_that_starts_late_leaves_the_time_before_it_unknown(self, tmp_path):
        late = coinex_history.read_export(export(tmp_path, MOVES[3:]))
        rebuilt = reconstruct.coinex_reconstruction(late, FakePrices(), Horizon("2025-04-15", date(2025, 4, 20)))

        assert rebuilt.gaps == [reconstruct.Gap("coinex", None, "2025-02-09", reconstruct.COINEX_GAP)]
        assert sorted(rebuilt.values) == ["2025-02-28", "2025-03-31"]

    def test_no_export_rebuilds_nothing(self):
        rebuilt = reconstruct.coinex_reconstruction([], FakePrices(), Horizon(None, date(2025, 4, 20)))
        assert rebuilt.values == {} and rebuilt.gaps == []

    def test_without_a_usd_rate_nothing_is_replaced(self, tmp_path):
        entries = coinex_history.read_export(export(tmp_path, MOVES))
        with pytest.raises(PriceUnavailable):
            reconstruct.coinex_reconstruction(entries, NoUsdRate(), Horizon(None, date(2025, 4, 20)))

    def test_the_full_rebuild_keeps_coinex(self, tmp_path, repo):
        coinex_history.store(repo, coinex_history.read_export(export(tmp_path, MOVES)))
        lines = reconstruct.rebuild(repo, FakePrices(), today=date(2025, 4, 20))

        assert any(line.startswith("coinex: 3 months reconstructed") for line in lines)
        assert [s["snapshot_date"] for s in repo.list_snapshots() if s["source"] == "coinex"] == \
            ["2025-01-31", "2025-02-28", "2025-03-31"]


@freeze_time("2025-04-20 09:00:00")
class TestImport:

    def test_the_account_is_stored_valued_and_rebuilt(self, tmp_path, repo):
        read = tickers({"SOLUSDT": 150.0})
        imported = coinex.import_export(repo, export(tmp_path, MOVES), FakeFX(), read, FakePrices())

        holdings = {h["label"]: (h["value_chf"], h["native_amount"]) for h in repo.list_holdings()}
        assert holdings == {"CoinEx Spot USDT": (round(80 * USD_CHF, 2), 80.0),
                            "CoinEx Spot SOL": (round(5 * 150 * USD_CHF, 2), 5.0)}
        assert imported.unpriced == ["FROG"] and imported.rows == len(MOVES) and imported.past_rebuilt
        assert {h["source_type"] for h in repo.list_holdings()} == {"statement"}
        assert len(repo.list_history_records("coinex", "balance_history")) == len(MOVES)
        recorded = [s for s in repo.list_snapshots() if s["source"] == "coinex"]
        assert [(s["snapshot_date"], s["reconstructed"]) for s in recorded] == [
            ("2025-01-31", True), ("2025-02-28", True), ("2025-03-31", True), ("2025-04-20", False)]
        assert imported.lines() == [
            f"{len(MOVES)} rows imported; counted: 5 SOL (CHF 600.00), 80 USDT (CHF 64.00)",
            "no price on Binance, held but not counted: FROG",
            "past: coinex: 3 months reconstructed, 2025-01-31 to 2025-03-31; no market price, left out: FROG (3 months), "
            "SOL (1 month)",
        ]

    def test_a_later_export_of_the_emptied_account_brings_it_to_zero(self, tmp_path, repo):
        coinex.import_export(repo, export(tmp_path, MOVES), FakeFX(), tickers({"SOLUSDT": 150.0}), FakePrices())
        imported = coinex.import_export(repo, export(tmp_path, MOVES + EMPTIED, "later.xlsx"), FakeFX(),
                                        tickers({}), FakePrices())

        assert [(h["label"], h["value_chf"]) for h in repo.list_holdings()] == [("CoinEx Spot", 0.0)]
        assert imported.unpriced == [] and imported.lines()[0] == f"{len(MOVES + EMPTIED)} rows imported; counted: nothing held"
        assert len(repo.list_history_records("coinex", "balance_history")) == len(MOVES + EMPTIED)
        assert coinex.coin_lines(repo) == []
        assert repo.get_aggregate_holdings()["sources"]["coinex"]["total_chf"] == 0.0

    def test_only_stablecoins_held_needs_no_market_price(self, tmp_path, repo):
        read = tickers({})
        coinex.import_export(repo, export(tmp_path, MOVES[:2]), FakeFX(), read, FakePrices())
        assert read.calls == []

    def test_a_priced_coin_worth_less_than_a_centime_is_counted_not_called_unpriced(self, tmp_path, repo):
        imported = coinex.import_export(repo, export(tmp_path, MOVES), FakeFX(), tickers({"SOLUSDT": 0.0001}),
                                        FakePrices())

        assert ("CoinEx Spot SOL", 0.0) in [(h["label"], h["value_chf"]) for h in repo.list_holdings()]
        assert imported.unpriced == ["FROG"]
        assert "FROG has no price on Binance" in coinex.note(repo)

    def test_nothing_is_stored_from_an_incomplete_export(self, tmp_path, repo):
        broken = MOVES[:1] + MOVES[2:]
        with pytest.raises(ValueError, match="missing rows"):
            coinex.import_export(repo, export(tmp_path, broken), FakeFX(), tickers({}), FakePrices())

        assert repo.list_holdings() == [] and repo.list_history_records("coinex", "balance_history") == []

    def test_a_past_that_cannot_be_rebuilt_keeps_the_account(self, tmp_path, repo):
        imported = coinex.import_export(repo, export(tmp_path, MOVES), FakeFX(), tickers({}), NoUsdRate())

        assert not imported.past_rebuilt
        assert imported.past.startswith("not rebuilt (no USD/CHF rate for 2025-01-31)")
        assert "CoinEx Spot USDT" in [h["label"] for h in repo.list_holdings()]


class TestThePage:

    @freeze_time("2025-04-20 09:00:00")
    def test_coinex_is_an_asset_with_its_coins_and_says_which_count_as_zero(self, tmp_path, monkeypatch):
        database = tmp_path / "api.db"
        monkeypatch.setattr("backend.api.load_config", lambda: AppConfig(tmp_path, database))
        with TestClient(app) as client:
            repo = app.state.repository
            repo.replace_crypto_places([{"key": "coinex", "kind": "exchange", "name": "CoinEx", "access": "open",
                                         "holding": "held_unmeasured"}])
            assert "CoinEx" in [n["label"] for n in client.get("/overview").json()["not_connected"]]

            coinex.import_export(repo, export(tmp_path, MOVES), FakeFX(), tickers({}), FakePrices())
            page = client.get("/overview").json()
            dashboard = client.get("/dashboard").json()

        asset = next(a for a in page["assets"] if a["source"] == "coinex")
        assert asset["label"] == "CoinEx" and asset["value_chf"] == round(80 * USD_CHF, 2)
        assert asset["holdings"] == [{"label": "Spot", "amount": 1000.0, "currency": "FROG"},
                                     {"label": "Spot", "amount": 5.0, "currency": "SOL"},
                                     {"label": "Spot", "amount": 80.0, "currency": "USDT"}]
        assert asset["note"] == ("From CoinEx's balance history export. FROG and SOL have no price on Binance, so "
                                 "they count as zero. Its past counts a coin only in the months Binance priced it.")
        assert asset["income"] is None and "export" in asset["income_note"]
        assert "CoinEx" not in [n["label"] for n in page["not_connected"]]
        assert dashboard["sources"]["coinex"]["note"] == asset["note"]

    def test_one_coin_without_a_price_is_said_alone(self, tmp_path, repo):
        coinex.import_export(repo, export(tmp_path, MOVES), FakeFX(), tickers({"SOLUSDT": 150.0}), FakePrices())
        assert "FROG has no price on Binance, so it counts as zero." in coinex.note(repo)

    def test_every_coin_priced_needs_no_word_about_zero(self, tmp_path, repo):
        coinex.import_export(repo, export(tmp_path, MOVES[:2]), FakeFX(), tickers({}), FakePrices())
        assert coinex.note(repo) == ("From CoinEx's balance history export. Its past counts a coin only in the "
                                     "months Binance priced it.")

    @freeze_time("2025-06-01 09:00:00")
    def test_freshness_says_to_export_again(self, tmp_path, repo):
        with freeze_time("2025-04-20 09:00:00"):
            coinex.import_export(repo, export(tmp_path, MOVES), FakeFX(), tickers({}), FakePrices())

        entry = next(e for e in source_freshness(repo) if e["source"] == "coinex")
        assert (entry["label"], entry["kind"], entry["as_of"], entry["stale"]) == ("CoinEx", "statement", "2025-04-20", True)
        assert entry["action"].startswith("Export CoinEx's balance history again")


class TestCommand:

    @freeze_time("2025-04-20 09:00:00")
    def test_the_command_imports_into_the_app_database(self, tmp_path, monkeypatch, capsys):
        database = tmp_path / "app.db"
        monkeypatch.setattr(coinex_command, "load_config", lambda: AppConfig(tmp_path, database))
        monkeypatch.setattr(coinex_command, "import_export",
                            lambda repo, path: coinex.import_export(repo, path, FakeFX(), tickers({}), FakePrices()))

        assert coinex_command.main([str(export(tmp_path, MOVES))]) == 0
        assert "rows imported" in capsys.readouterr().out
        check = SQLiteRepository(database)
        assert "coinex" in check.list_sources()
        check.close()

    def test_the_command_says_when_the_past_waits(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(coinex_command, "load_config", lambda: AppConfig(tmp_path, tmp_path / "app.db"))
        monkeypatch.setattr(coinex_command, "import_export",
                            lambda repo, path: coinex.import_export(repo, path, FakeFX(), tickers({}), NoUsdRate()))

        assert coinex_command.main([str(export(tmp_path, MOVES))]) == 1
        assert "past: not rebuilt" in capsys.readouterr().out

    def test_the_command_stores_nothing_from_a_bad_file(self, tmp_path, monkeypatch, capsys):
        database = tmp_path / "app.db"
        monkeypatch.setattr(coinex_command, "load_config", lambda: AppConfig(tmp_path, database))

        assert coinex_command.main([str(tmp_path / "missing.xlsx")]) == 1
        assert "not stored" in capsys.readouterr().err
        check = SQLiteRepository(database)
        assert check.list_sources() == []
        check.close()

    def test_the_command_stores_nothing_when_binance_cannot_be_reached(self, tmp_path, monkeypatch, capsys):
        database = tmp_path / "app.db"
        monkeypatch.setattr(coinex_command, "load_config", lambda: AppConfig(tmp_path, database))

        def unreachable() -> dict[str, float]:
            raise requests.ConnectionError("no network")
        monkeypatch.setattr(coinex_command, "import_export",
                            lambda repo, path: coinex.import_export(repo, path, FakeFX(), unreachable, FakePrices()))

        assert coinex_command.main([str(export(tmp_path, MOVES))]) == 1
        assert "not stored: no network" in capsys.readouterr().err
        check = SQLiteRepository(database)
        assert check.list_sources() == [] and check.list_history_records("coinex", "balance_history") == []
        check.close()
