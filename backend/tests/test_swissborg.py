"""SwissBorg from the account statement its app exports: read, checked, stored, valued, and its past rebuilt.

Every row and every name here is made up, in the layout SwissBorg exports: a preamble, the header on row 14, then
one row per movement, oldest first, with the amounts as numbers.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from freezegun import freeze_time
from openpyxl import Workbook

from backend import swissborg
from backend.api import app
from backend.config import AppConfig
from backend.database import SQLiteRepository
from backend.freshness import source_freshness
from backend.history import reconstruct
from backend.history import swissborg as swissborg_history
from backend.history.balances import held_on
from backend.history.reconstruct import Horizon
from backend.sources import coingecko
from backend.swissborg import __main__ as swissborg_command
from backend.tests.test_coingecko import FakeResponse, client, midnight

USD_CHF = 0.8
HEADER = ("Local time", "Time in UTC", "Type", "Currency", "Gross amount", "Gross amount (CHF)", "Fee", "Fee (CHF)",
          "Net amount", "Net amount (CHF)", "Note")
PREAMBLE = [(), (), (), ("Example Ltd", "", None, "Name", "Jane Example"), ("1 Example Road", "", None, "Address", "Nowhere"),
            (), ("", "", None, "Start Date", "2025-01-01"), (None, None, None, "End Date", "2025-04-19"),
            (None, None, None, "Local Currency", "CHF"), (None, None, None, "Time zone", "Europe/Zurich"), (), (), ()]


def row(utc: str, kind: str, coin: str, gross: float, fee: float, net: float, note: str = "") -> tuple:
    local = utc[:11] + f"{int(utc[11:13]) + 1:02d}" + utc[13:]
    return (local, utc, kind, coin, gross, gross * 2, fee, fee * 2, net, net * 2, note)


# Oldest first: 1,000 USDT in; 0.01 BTC and 300 FROG (an Alpha deal: locked, released in two parts) bought with it;
# a yield payout; 110 USDC bought, 100 of it put in an Alpha deal that trades it for TOAD (its entry fee taken from
# it) and back, then returns 110 net; a periodic fee; 4 HYPERLIQUID.
MOVES = [
    row("2025-01-05 09:00:00", "Deposit", "USDT", 1000.0, 0.0, 1000.0),
    row("2025-01-05 09:10:00", "Sell", "USDT", 500.0, 0.0, 500.0, "Exchanged to 0.01 BTC"),
    row("2025-01-05 09:10:00", "Buy", "BTC", 0.0101, 0.0001, 0.01, "Exchanged from 500 USDT"),
    row("2025-01-06 10:00:00", "Sell", "USDT", 100.0, 0.0, 100.0, "Exchanged to 300 FROG"),
    row("2025-01-06 10:00:00", "Buy", "FROG", 300.0, 0.0, 300.0, "Exchanged from 100 USDT"),
    row("2025-01-20 08:00:00", "Payouts", "USDT", 3.0, 1.0, 2.0, "Yield payouts"),
    row("2025-02-01 08:00:00", "Redemption", "FROG", 150.0, 0.0, 150.0, "Alpha redemption"),
    row("2025-02-03 08:00:00", "Sell", "USDT", 110.0, 0.0, 110.0, "Exchanged to 110 USDC"),
    row("2025-02-03 08:00:00", "Buy", "USDC", 110.0, 0.0, 110.0, "Exchanged from 110 USDT"),
    row("2025-02-04 08:00:00", "Subscription", "USDC", 100.0, 0.0, 100.0, "Alpha subscription"),
    row("2025-02-04 09:00:00", "Sell", "USDC", 98.0, 0.0, 98.0, "Exchanged to 49 TOAD. The fees were taken"),
    row("2025-02-04 09:00:00", "Buy", "TOAD", 49.0, 0.0, 49.0, "Exchanged from 98 USDC"),
    row("2025-02-05 08:00:00", "Withdrawal", "USDC", 0.0, 2.0, -2.0, "Alpha entry fee"),
    row("2025-03-01 08:00:00", "Redemption", "FROG", 150.0, 0.0, 150.0, "Alpha redemption"),
    row("2025-03-02 07:00:00", "Sell", "TOAD", 49.0, 0.0, 49.0, "Exchanged to 111 USDC. The fees were taken"),
    row("2025-03-02 07:00:00", "Buy", "USDC", 111.0, 0.0, 111.0, "Exchanged from 49 TOAD"),
    row("2025-03-02 08:00:00", "Redemption", "USDC", 111.0, 1.0, 110.0, "Alpha redemption"),
    row("2025-03-03 08:00:00", "Withdrawal", "BTC", 0.0, 0.0001, -0.0001, "Periodic fee"),
    row("2025-03-10 08:00:00", "Sell", "USDT", 40.0, 0.0, 40.0, "Exchanged to 4 HYPERLIQUID"),
    row("2025-03-10 08:00:00", "Buy", "HYPERLIQUID", 4.0, 0.0, 4.0, "Exchanged from 40 USDT"),
    row("2025-03-20 08:00:00", "Withdrawal", "USDC", 50.0, 1.0, 49.0),
]
HELD = {"USDT": Decimal("252"), "BTC": Decimal("0.0099"), "FROG": Decimal("300"), "USDC": Decimal("70"),
        "HYPE": Decimal("4")}
# Later, all FROG sold for USDT and every USDT taken out.
EMPTIED = [
    row("2025-04-02 08:00:00", "Sell", "FROG", 300.0, 0.0, 300.0, "Exchanged to 10 USDT"),
    row("2025-04-02 08:00:00", "Buy", "USDT", 10.0, 0.0, 10.0, "Exchanged from 300 FROG"),
    row("2025-04-03 08:00:00", "Withdrawal", "USDT", 262.0, 1.0, 261.0),
]


class FakePrices:
    """BTC has a month close in February 2025 only; HYPE in March; FROG none; USD/CHF is known every month."""

    def usd_price(self, asset, day):
        if asset in reconstruct.USD_STABLECOINS:
            return 1.0
        return {"BTC": {"2025-02": 50000.0}, "HYPE": {"2025-03": 25.0}}.get(asset, {}).get(day.strftime("%Y-%m"))

    def chf_rate(self, currency, day):
        return USD_CHF if currency == "USD" else None


class FakeFX:
    def fetch_rate(self, base, quote, valuation_date):
        return USD_CHF


def statement(folder: Path, rows: list[tuple], name: str = "statement.xlsx", header: tuple = HEADER,
              preamble: list[tuple] = PREAMBLE) -> Path:
    """A spreadsheet laid out as SwissBorg's app exports its account statement."""
    book = Workbook()
    sheet = book.active
    for line in [*preamble, header, *rows]:
        sheet.append(line)
    path = folder / name
    book.save(path)
    return path


def tickers(prices: dict[str, float]):
    return lambda: prices


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


def held(entries, day=None) -> dict[str, Decimal]:
    return {coin: quantity for (_, coin), quantity in held_on(entries, day).items() if quantity}


class TestReadStatement:

    def test_each_coin_holds_what_its_rows_add_up_to(self, tmp_path):
        entries = swissborg_history.read_export(statement(tmp_path, MOVES))

        assert held(entries) == HELD

    def test_a_fee_is_told_from_a_withdrawal_which_is_what_was_sent(self, tmp_path):
        entries = swissborg_history.read_export(statement(tmp_path, MOVES))

        assert [(e.coin, e.change) for e in entries if e.operation == "Withdrawal"] == [("USDC", Decimal("-49"))]
        assert [(e.coin, e.change) for e in entries if e.operation == "Fee"] == [
            ("USDC", Decimal("0")), ("BTC", Decimal("-0.0001")), ("USDC", Decimal("-1"))]

    def test_rows_are_timed_in_utc(self, tmp_path):
        entries = swissborg_history.read_export(statement(tmp_path, MOVES))
        assert entries[0].at == "2025-01-05 09:00:00" and entries[0].operation == "Deposit"

    def test_a_buy_adds_its_net_and_a_sell_takes_its_gross(self, tmp_path):
        entries = swissborg_history.read_export(statement(tmp_path, MOVES[:3]))
        assert held(entries) == {"USDT": Decimal("500"), "BTC": Decimal("0.01")}

    def test_a_fee_taken_by_itself_comes_off_the_balance(self, tmp_path):
        entries = swissborg_history.read_export(statement(tmp_path, MOVES))
        assert held(entries, "2025-03-02")["BTC"] == Decimal("0.01")
        assert held(entries, "2025-03-03")["BTC"] == Decimal("0.0099")

    def test_an_alpha_redemption_releases_coins_already_bought_rather_than_adding_them(self, tmp_path):
        entries = swissborg_history.read_export(statement(tmp_path, MOVES))
        assert [held(entries, day)["FROG"] for day in ("2025-01-06", "2025-02-01", "2025-03-01")] == [Decimal("300")] * 3

    def test_a_redemption_of_a_subscription_returns_the_coin(self, tmp_path):
        entries = swissborg_history.read_export(statement(tmp_path, MOVES))
        assert held(entries, "2025-02-05") == {**held(entries, "2025-02-03"), "USDC": Decimal("10"), "TOAD": Decimal("49"),
                                               "USDT": Decimal("292")}
        assert held(entries, "2025-03-02")["USDC"] == Decimal("120") and "TOAD" not in held(entries, "2025-03-02")

    def test_a_redemption_returns_what_a_deal_left_unspent(self, tmp_path):
        rows = [row("2025-01-05 09:00:00", "Deposit", "USDC", 100.0, 0.0, 100.0),
                row("2025-01-06 09:00:00", "Subscription", "USDC", 100.0, 0.0, 100.0, "Alpha subscription"),
                row("2025-01-07 09:00:00", "Sell", "USDC", 30.0, 0.0, 30.0, "Exchanged to 3 TOAD"),
                row("2025-01-07 09:00:00", "Buy", "TOAD", 3.0, 0.0, 3.0, "Exchanged from 30 USDC"),
                row("2025-01-08 09:00:00", "Redemption", "USDC", 70.0, 0.0, 70.0, "Alpha redemption")]
        assert held(swissborg_history.read_export(statement(tmp_path, rows))) == {"USDC": Decimal("70"),
                                                                                  "TOAD": Decimal("3")}

    def test_a_redemption_matching_nothing_in_its_deals_is_refused(self, tmp_path):
        rows = [row("2025-01-05 09:00:00", "Deposit", "USDC", 100.0, 0.0, 100.0),
                row("2025-01-06 09:00:00", "Subscription", "USDC", 100.0, 0.0, 100.0, "Alpha subscription"),
                row("2025-01-08 09:00:00", "Redemption", "USDC", 40.0, 0.0, 40.0, "Alpha redemption")]
        with pytest.raises(ValueError, match="row 17: a redemption of 40 USDC matches neither"):
            swissborg_history.read_export(statement(tmp_path, rows))

    def test_shares_bought_with_a_withdrawal_for_investment_are_held_and_the_cash_spent_once(self, tmp_path):
        rows = [row("2025-01-05 09:00:00", "Deposit", "CHF", 200.0, 0.0, 200.0),
                row("2025-01-06 09:00:00", "Withdrawal", "CHF", 150.0, 0.0, 150.0, "Withdrawal for investment"),
                row("2025-03-01 00:00:00", "Buy", "CHF", 150.0, 0.0, 150.0,
                    "Investment into 100 Shares of Example AG at a price of 1.5 CHF per Share")]
        entries = swissborg_history.read_export(statement(tmp_path, rows))
        assert held(entries) == {"CHF": Decimal("50"), swissborg_history.SHARES: Decimal("100")}
        assert len(entries) == len(rows)

    def test_an_investment_no_withdrawal_paid_for_is_refused(self, tmp_path):
        rows = [row("2025-01-05 09:00:00", "Deposit", "CHF", 200.0, 0.0, 200.0),
                row("2025-03-01 00:00:00", "Buy", "CHF", 150.0, 0.0, 150.0, "Investment into 100 Shares of Example AG")]
        with pytest.raises(ValueError, match="row 16: an investment of 150 CHF that no withdrawal"):
            swissborg_history.read_export(statement(tmp_path, rows))

    def test_swissborgs_own_name_for_a_coin_becomes_binances_ticker(self, tmp_path):
        entries = swissborg_history.read_export(statement(tmp_path, MOVES))
        assert "HYPE" in held(entries) and "HYPERLIQUID" not in held(entries)

    def test_movements_in_the_same_second_are_taken_together(self, tmp_path):
        sold_first = [row("2025-01-05 09:00:00", "Deposit", "USDT", 10.0, 0.0, 10.0),
                      row("2025-01-05 09:10:00", "Sell", "BTC", 0.01, 0.0, 0.01, "Exchanged to 10 USDT"),
                      row("2025-01-05 09:10:00", "Buy", "BTC", 0.01, 0.0, 0.01, "Exchanged from 10 USDT"),
                      row("2025-01-05 09:10:00", "Sell", "USDT", 10.0, 0.0, 10.0, "Exchanged to 0.01 BTC")]
        entries = swissborg_history.read_export(statement(tmp_path, sold_first))
        assert held(entries) == {}

    def test_a_statement_that_starts_after_coins_were_held_is_refused_naming_them(self, tmp_path):
        late = statement(tmp_path, MOVES[1:])
        with pytest.raises(ValueError) as refused:
            swissborg_history.read_export(late)

        message = str(refused.value)
        assert "USDT" in message and "start earlier" in message and "BTC" not in message

    def test_a_redemption_beyond_what_was_bought_is_refused_with_its_row(self, tmp_path):
        extra = row("2025-03-25 08:00:00", "Redemption", "FROG", 1.0, 0.0, 1.0, "Alpha redemption")
        with pytest.raises(ValueError, match=r"row 36: .*FROG"):
            swissborg_history.read_export(statement(tmp_path, [*MOVES, extra]))

    def test_a_redemption_of_a_coin_never_bought_nor_subscribed_is_refused(self, tmp_path):
        stray = row("2025-01-07 08:00:00", "Redemption", "TOAD", 1.0, 0.0, 1.0, "Alpha redemption")
        with pytest.raises(ValueError, match=r"row 15: .*TOAD"):
            swissborg_history.read_export(statement(tmp_path, [stray]))

    @pytest.mark.parametrize("bad, message", [
        (row("2025-01-07 08:00:00", "Airdrop", "USDT", 1.0, 0.0, 1.0), "row 15: type 'Airdrop' is not one"),
        (row("2025-01-07 08:00:00", "Buy", "USDT", 1.0, 0.0, -1.0), "row 15: a Buy of USDT"),
        (row("2025-01-07 08:00:00", "Withdrawal", "USDT", 0.0, 1.0, 1.0), "row 15: a Withdrawal of USDT"),
        (row("2025-01-07 08:00:00", "Deposit", "", 1.0, 0.0, 1.0), "row 15: the currency is required"),
        (("2025-01-07", "yesterday", "Deposit", "USDT", 1.0, 2.0, 0.0, 0.0, 1.0, 2.0, ""), "row 15: 'yesterday' is not"),
        (("x", "2025-01-07 08:00:00", "Deposit", "USDT", "lots", 2.0, 0.0, 0.0, 1.0, 2.0, ""), "row 15: Gross amount"),
    ])
    def test_a_row_that_cannot_be_explained_is_named(self, tmp_path, bad, message):
        with pytest.raises(ValueError, match=message):
            swissborg_history.read_export(statement(tmp_path, [bad]))

    def test_cells_typed_as_dates_and_blank_rows_are_read_too(self, tmp_path):
        typed = ("x", datetime(2025, 1, 5, 9), "Deposit", "USDT", 10.0, 8.0, 0.0, 0.0, 10.0, 8.0, None)
        entries = swissborg_history.read_export(statement(tmp_path, [typed, (None,) * 11]))
        assert [(e.at, e.coin, e.balance) for e in entries] == [("2025-01-05 09:00:00", "USDT", Decimal("10"))]

    def test_an_amount_that_is_not_finite_is_named(self, tmp_path):
        endless = ("x", "2025-01-05 09:00:00", "Deposit", "USDT", 1.0, 2.0, 0.0, 0.0, "Infinity", 2.0, "")
        with pytest.raises(ValueError, match="row 15: Net amount 'Infinity' is not a number"):
            swissborg_history.read_export(statement(tmp_path, [endless]))

    def test_withdrawals_and_fees_of_a_subscribed_coin_still_count_while_its_deal_is_open(self, tmp_path):
        rows = [row("2025-01-05 09:00:00", "Deposit", "USDC", 100.0, 0.0, 100.0),
                row("2025-01-06 09:00:00", "Subscription", "USDC", 50.0, 0.0, 50.0, "Alpha subscription"),
                row("2025-01-07 09:00:00", "Withdrawal", "USDC", 0.0, 1.0, -1.0, "Periodic fee"),
                row("2025-01-08 09:00:00", "Withdrawal", "USDC", 20.0, 1.0, 19.0)]
        assert held(swissborg_history.read_export(statement(tmp_path, rows))) == {"USDC": Decimal("29")}

    def test_rows_out_of_order_are_refused(self, tmp_path):
        rows = [row("2025-01-05 09:00:00", "Deposit", "USDT", 10.0, 0.0, 10.0),
                row("2025-01-04 09:00:00", "Deposit", "USDT", 10.0, 0.0, 10.0)]
        with pytest.raises(ValueError, match="row 16: 2025-01-04 09:00:00 comes before the row above it"):
            swissborg_history.read_export(statement(tmp_path, rows))

    def test_a_sell_of_a_subscribed_coin_into_nothing_named_is_an_ordinary_sell(self, tmp_path):
        rows = [row("2025-01-05 09:00:00", "Deposit", "USDC", 100.0, 0.0, 100.0),
                row("2025-01-06 09:00:00", "Subscription", "USDC", 50.0, 0.0, 50.0, "Alpha subscription"),
                row("2025-01-07 09:00:00", "Sell", "USDC", 20.0, 0.0, 20.0)]
        assert held(swissborg_history.read_export(statement(tmp_path, rows))) == {"USDC": Decimal("30")}

    def test_another_spreadsheet_is_not_taken_for_a_statement(self, tmp_path):
        with pytest.raises(ValueError, match="not a SwissBorg account statement"):
            swissborg_history.read_export(statement(tmp_path, MOVES, header=("Time", "Coin", "Amount")))

    def test_a_file_that_is_no_spreadsheet_is_refused(self, tmp_path):
        path = tmp_path / "statement.xlsx"
        path.write_text("not a spreadsheet")
        with pytest.raises(ValueError, match="cannot be read as a spreadsheet"):
            swissborg_history.read_export(path)

    def test_the_stored_statement_reads_back_as_it_was_read(self, tmp_path, repo):
        entries = swissborg_history.read_export(statement(tmp_path, MOVES))
        swissborg_history.store(repo, entries)

        assert swissborg_history.stored_entries(repo) == entries


class TestReconstruction:

    def test_each_month_end_counts_the_coins_a_month_close_prices(self, tmp_path):
        entries = swissborg_history.read_export(statement(tmp_path, MOVES))
        rebuilt = reconstruct.swissborg_reconstruction(entries, FakePrices(), Horizon("2025-04-15", date(2025, 4, 20)))

        assert rebuilt.values == {
            "2025-01-31": round(402 * USD_CHF, 2),                              # no BTC close in January; FROG none
            "2025-02-28": round((292 + 0.01 * 50000 + 10) * USD_CHF, 2),        # BTC's February close; TOAD none
            "2025-03-31": round((252 + 70 + 4 * 25) * USD_CHF, 2),              # HYPE's March close
        }
        assert rebuilt.unpriced == {"FROG": 3, "BTC": 2, "TOAD": 1}
        assert rebuilt.gaps == []

    def test_the_full_rebuild_keeps_swissborg(self, tmp_path, repo):
        swissborg_history.store(repo, swissborg_history.read_export(statement(tmp_path, MOVES)))
        lines = reconstruct.rebuild(repo, FakePrices(), today=date(2025, 4, 20))

        assert any(line.startswith("swissborg: 3 months reconstructed") for line in lines)


@freeze_time("2025-04-20 09:00:00")
class TestImport:

    def test_the_account_is_stored_valued_and_rebuilt(self, tmp_path, repo):
        imported = swissborg.import_export(repo, statement(tmp_path, MOVES), FakeFX(),
                                           tickers({"BTCUSDT": 60000.0, "HYPEUSDT": 30.0}), FakePrices())

        holdings = {h["label"]: (h["value_chf"], h["native_amount"]) for h in repo.list_holdings()}
        assert holdings == {"SwissBorg Wallet BTC": (round(0.0099 * 60000 * USD_CHF, 2), 0.0099),
                            "SwissBorg Wallet HYPE": (round(4 * 30 * USD_CHF, 2), 4.0),
                            "SwissBorg Wallet USDC": (round(70 * USD_CHF, 2), 70.0),
                            "SwissBorg Wallet USDT": (round(252 * USD_CHF, 2), 252.0)}
        assert imported.unpriced == ["FROG"] and imported.rows == len(MOVES) + 1 and imported.past_rebuilt
        assert {h["source_type"] for h in repo.list_holdings()} == {"statement"}
        recorded = [(s["snapshot_date"], s["reconstructed"]) for s in repo.list_snapshots() if s["source"] == "swissborg"]
        assert recorded == [("2025-01-31", True), ("2025-02-28", True), ("2025-03-31", True), ("2025-04-20", False)]

    def test_swiss_francs_held_count_at_their_face_value(self, tmp_path, repo):
        rows = [row("2025-01-05 09:00:00", "Deposit", "CHF", 40.0, 0.0, 40.0)]
        imported = swissborg.import_export(repo, statement(tmp_path, rows), FakeFX(), tickers({}), FakePrices())

        assert [(h["label"], h["value_chf"]) for h in repo.list_holdings()] == [("SwissBorg Wallet CHF", 40.0)]
        assert imported.unpriced == []

    def test_a_later_statement_replaces_the_one_before_whole(self, tmp_path, repo):
        swissborg.import_export(repo, statement(tmp_path, MOVES), FakeFX(), tickers({}), FakePrices())
        swissborg.import_export(repo, statement(tmp_path, MOVES + EMPTIED, "later.xlsx"), FakeFX(), tickers({}),
                                FakePrices())

        assert len(repo.list_history_records("swissborg", "account_statement")) == len(MOVES + EMPTIED) + 2  # the two withdrawals' fees
        assert [line["currency"] for line in swissborg.coin_lines(repo)] == ["BTC", "HYPE", "USDC"]

    def test_nothing_is_stored_from_a_statement_that_starts_too_late(self, tmp_path, repo):
        with pytest.raises(ValueError, match="start earlier"):
            swissborg.import_export(repo, statement(tmp_path, MOVES[1:]), FakeFX(), tickers({}), FakePrices())

        assert repo.list_holdings() == [] and repo.list_history_records("swissborg", "account_statement") == []


class TestThePage:

    @freeze_time("2025-04-20 09:00:00")
    def test_swissborg_is_an_asset_with_its_coins_and_leaves_not_connected(self, tmp_path, monkeypatch):
        database = tmp_path / "api.db"
        monkeypatch.setattr("backend.api.load_config", lambda: AppConfig(tmp_path, database))
        with TestClient(app) as client:
            repo = app.state.repository
            repo.replace_crypto_places([{"key": "swissborg", "kind": "exchange", "name": "SwissBorg",
                                         "access": "open", "holding": "held_unmeasured"}])
            assert "SwissBorg" in [n["label"] for n in client.get("/overview").json()["not_connected"]]

            swissborg.import_export(repo, statement(tmp_path, MOVES), FakeFX(), tickers({"BTCUSDT": 60000.0}),
                                    FakePrices())
            page = client.get("/overview").json()
            dashboard = client.get("/dashboard").json()

        asset = next(a for a in page["assets"] if a["source"] == "swissborg")
        assert asset["label"] == "SwissBorg" and asset["value_chf"] == pytest.approx((0.0099 * 60000 + 252 + 70) * USD_CHF)
        assert {"label": "Wallet", "amount": 300.0, "currency": "FROG"} in asset["holdings"]
        assert asset["note"] == ("From SwissBorg's account statement. FROG and HYPE have no price on Binance or "
                                 "CoinGecko, so they count as zero. Its past counts a coin only in the months "
                                 "Binance or CoinGecko priced it: CoinGecko's free history reaches back about one "
                                 "year, so earlier months leave these coins out.")
        assert asset["income"] is None and "statement" in asset["income_note"]
        assert "SwissBorg" not in [n["label"] for n in page["not_connected"]]
        assert dashboard["sources"]["swissborg"]["note"] == asset["note"]

    @freeze_time("2025-06-01 09:00:00")
    def test_freshness_says_to_export_again(self, tmp_path, repo):
        with freeze_time("2025-04-20 09:00:00"):
            swissborg.import_export(repo, statement(tmp_path, MOVES), FakeFX(), tickers({}), FakePrices())

        entry = next(e for e in source_freshness(repo) if e["source"] == "swissborg")
        assert (entry["label"], entry["kind"], entry["stale"]) == ("SwissBorg", "statement", True)
        assert entry["action"].startswith("Export SwissBorg's account statement again")


class TestCheck:

    def test_end_balances_that_agree_are_not_reported(self, tmp_path):
        balances = tmp_path / "balances.json"
        balances.write_text(json.dumps({"USDT": "252", "BTC": 0.0099, "FROG": "300", "USDC": "70", "HYPERLIQUID": "4"}))
        assert swissborg.differences(statement(tmp_path, MOVES), balances) == []

    def test_each_coin_that_differs_is_reported_with_both_amounts(self, tmp_path):
        balances = tmp_path / "balances.json"
        balances.write_text(json.dumps({"USDT": "252", "BTC": "0.0098", "FROG": "300", "USDC": "70", "DOGE": "5"}))

        assert swissborg.differences(statement(tmp_path, MOVES), balances) == [
            "BTC: the statement says 0.0098, the ledger adds up to 0.0099",
            "DOGE: the statement says 5, the ledger adds up to 0",
            "HYPE: the statement says 0, the ledger adds up to 4",
        ]

    def test_a_balance_file_that_is_not_coin_amounts_is_refused(self, tmp_path):
        balances = tmp_path / "balances.json"
        balances.write_text(json.dumps({"BTC": "a lot"}))
        with pytest.raises(ValueError, match="BTC"):
            swissborg.differences(statement(tmp_path, MOVES), balances)


    def test_a_balance_file_that_is_no_mapping_is_refused(self, tmp_path):
        balances = tmp_path / "balances.json"
        balances.write_text(json.dumps([["BTC", "1"]]))
        with pytest.raises(ValueError, match="should map each coin"):
            swissborg.differences(statement(tmp_path, MOVES), balances)


# 1,000 USDT in, 100 of it traded for 500 BORG, a coin Binance does not list and CoinGecko does.
BORG_MOVES = [
    row("2025-01-05 09:00:00", "Deposit", "USDT", 1000.0, 0.0, 1000.0),
    row("2025-01-06 10:00:00", "Sell", "USDT", 100.0, 0.0, 100.0, "Exchanged to 500 BORG"),
    row("2025-01-06 10:00:00", "Buy", "BORG", 500.0, 0.0, 500.0, "Exchanged from 100 USDT"),
]
BORG_CHART = {"prices": [[midnight("2025-02-01"), 0.10], [midnight("2025-03-01"), 0.20],
                         [midnight("2025-04-01"), 0.30], [midnight("2025-04-20"), 0.40]]}


def priced(borg: float) -> FakeResponse:
    return FakeResponse({"swissborg": {"usd": borg}})


def imported(repo, tmp_path, gecko, moves=BORG_MOVES, binance=None, prices=None):
    return swissborg.import_export(repo, statement(tmp_path, moves), FakeFX(), tickers(binance or {}),
                                   prices or FakePrices(), gecko)


@freeze_time("2025-04-20 09:00:00")
class TestPricedOnCoinGecko:

    def test_a_coin_binance_has_no_price_for_counts_at_coingeckos(self, tmp_path, repo):
        gecko, get, _ = client(priced(0.4), FakeResponse(BORG_CHART))

        result = imported(repo, tmp_path, gecko)

        counted = {h["label"]: (h["value_chf"], h["native_amount"]) for h in repo.list_holdings()}
        assert counted == {"SwissBorg Wallet BORG": (round(500 * 0.4 * USD_CHF, 2), 500.0),
                           "SwissBorg Wallet USDT": (round(900 * USD_CHF, 2), 900.0)}
        assert result.unpriced == []
        assert result.lines()[1] == "priced on CoinGecko: BORG"
        assert get.calls[0][1]["params"] == {"ids": "swissborg", "vs_currencies": "usd"}

    def test_binance_is_asked_first_and_coingecko_not_at_all_when_it_prices_every_coin(self, tmp_path, repo):
        gecko, get, _ = client(FakeResponse(BORG_CHART))

        imported(repo, tmp_path, gecko, binance={"BORGUSDT": 0.5})

        assert get.calls[0][0].endswith("/market_chart")
        assert {h["label"]: h["value_chf"] for h in repo.list_holdings()}["SwissBorg Wallet BORG"] == round(
            500 * 0.5 * USD_CHF, 2)

    def test_a_coin_without_a_proven_id_is_not_asked_for_and_stays_named_as_not_counted(self, tmp_path, repo):
        gecko, get, _ = client()

        result = imported(repo, tmp_path, gecko, moves=MOVES, binance={"BTCUSDT": 60000.0, "HYPEUSDT": 30.0})

        assert result.unpriced == ["FROG"] and get.calls == []

    def test_when_coingecko_does_not_answer_the_last_price_stands_with_its_day(self, tmp_path, repo):
        with freeze_time("2025-04-10 09:00:00"):
            first, _, _ = client(priced(0.25), FakeResponse(BORG_CHART))
            imported(repo, tmp_path, first)
        down, _, _ = client(FakeResponse({}, status=429), FakeResponse({}, status=429))

        result = imported(repo, tmp_path, down)

        counted = {h["label"]: h["value_chf"] for h in repo.list_holdings()}
        assert counted["SwissBorg Wallet BORG"] == round(500 * 0.25 * USD_CHF, 2)
        assert result.unpriced == []
        assert result.lines()[1] == "priced on CoinGecko: BORG (not answered: its last price, of 2025-04-10)"

    def test_when_coingecko_does_not_answer_a_coin_never_priced_is_named_not_counted(self, tmp_path, repo):
        down, _, _ = client(FakeResponse({}, status=503), FakeResponse({}, status=503))

        result = imported(repo, tmp_path, down)

        assert result.unpriced == ["BORG"]
        assert "no price on Binance or CoinGecko, held but not counted: BORG" in result.lines()
        assert [h["label"] for h in repo.list_holdings()] == ["SwissBorg Wallet USDT"]
        assert not result.past_rebuilt and result.past.startswith("not rebuilt")

    def test_the_past_counts_a_coin_at_coingecko_month_ends_and_leaves_earlier_months_out(self, tmp_path, repo):
        gecko, _, _ = client(priced(0.4), FakeResponse({"prices": [[midnight("2025-03-01"), 0.20],
                                                                  [midnight("2025-04-01"), 0.30]]}))

        result = imported(repo, tmp_path, gecko)

        past = {s["snapshot_date"]: s["total_chf"] for s in repo.list_snapshots()
                if s["source"] == "swissborg" and s["reconstructed"]}
        assert result.past_rebuilt
        assert past == {"2025-01-31": round(900 * USD_CHF, 2),
                        "2025-02-28": round((900 + 500 * 0.2) * USD_CHF, 2),
                        "2025-03-31": round((900 + 500 * 0.3) * USD_CHF, 2)}

    def past_of_a_rebuild_with_the_market_alone(self, tmp_path, repo, monkeypatch, rebuild):
        swissborg_history.store(repo, swissborg_history.read_export(statement(tmp_path, BORG_MOVES)))
        monkeypatch.setattr(reconstruct, "MarketPrices", lambda repo: FakePrices())
        gecko = client(FakeResponse(BORG_CHART))[0]
        monkeypatch.setattr(coingecko, "CoinGecko", lambda: gecko)
        rebuild(repo)
        return {s["snapshot_date"]: s["total_chf"] for s in repo.list_snapshots()
                if s["source"] == "swissborg" and s["reconstructed"]}

    def test_rebuilding_the_past_of_swissborg_alone_reaches_coingecko_for_the_coin(self, tmp_path, repo, monkeypatch):
        past = self.past_of_a_rebuild_with_the_market_alone(
            tmp_path, repo, monkeypatch, lambda repo: reconstruct.rebuild_swissborg(repo, today=date(2025, 4, 20)))

        assert past["2025-02-28"] == round((900 + 500 * 0.2) * USD_CHF, 2)

    def test_rebuilding_every_past_reaches_coingecko_for_the_coin_too(self, tmp_path, repo, monkeypatch):
        past = self.past_of_a_rebuild_with_the_market_alone(
            tmp_path, repo, monkeypatch, lambda repo: reconstruct.rebuild(repo, today=date(2025, 4, 20)))

        assert past["2025-02-28"] == round((900 + 500 * 0.2) * USD_CHF, 2)

    def test_the_page_names_the_coins_counted_at_coingecko_and_those_still_at_zero(self, tmp_path, repo):
        gecko, _, _ = client(priced(0.4), FakeResponse(BORG_CHART))
        imported(repo, tmp_path, gecko, moves=[*BORG_MOVES,
            row("2025-01-07 10:00:00", "Sell", "USDT", 50.0, 0.0, 50.0, "Exchanged to 80 FROG"),
            row("2025-01-07 10:00:00", "Buy", "FROG", 80.0, 0.0, 80.0, "Exchanged from 50 USDT")])

        assert swissborg.note(repo) == (
            "From SwissBorg's account statement. BORG counts at CoinGecko's price. FROG has no price on Binance or "
            "CoinGecko, so it counts as zero. Its past counts a coin only in the months Binance or CoinGecko priced "
            "it: CoinGecko's free history reaches back about one year, so earlier months leave these coins out.")

    def test_the_page_says_when_a_coin_counts_at_a_price_kept_from_an_earlier_day(self, tmp_path, repo):
        with freeze_time("2025-04-10 09:00:00"):
            first, _, _ = client(priced(0.25), FakeResponse(BORG_CHART))
            imported(repo, tmp_path, first)
        down, _, _ = client(FakeResponse({}, status=429), FakeResponse({}, status=429))
        imported(repo, tmp_path, down)

        assert swissborg.note(repo) == (
            "From SwissBorg's account statement. BORG counts at CoinGecko's last price, of 10 April 2025, as it "
            "did not answer. Its past counts a coin only in the months Binance or CoinGecko priced it: "
            "CoinGecko's free history reaches back about one year, so earlier months leave these coins out.")


class TestCommand:

    @freeze_time("2025-04-20 09:00:00")
    def test_the_command_imports_into_the_app_database(self, tmp_path, monkeypatch, capsys):
        database = tmp_path / "app.db"
        monkeypatch.setattr(swissborg_command, "load_config", lambda: AppConfig(tmp_path, database))
        monkeypatch.setattr(swissborg_command, "import_export",
                            lambda repo, path: swissborg.import_export(repo, path, FakeFX(), tickers({}), FakePrices()))

        assert swissborg_command.main([str(statement(tmp_path, MOVES))]) == 0
        assert "rows imported" in capsys.readouterr().out
        check = SQLiteRepository(database)
        assert "swissborg" in check.list_sources()
        check.close()

    @freeze_time("2025-04-20 09:00:00")
    def test_the_stored_statement_is_valued_again_without_the_file(self, tmp_path, monkeypatch, capsys):
        database = tmp_path / "app.db"
        monkeypatch.setattr(swissborg_command, "load_config", lambda: AppConfig(tmp_path, database))
        stored = SQLiteRepository(database)
        stored.initialise_schema()
        imported(stored, tmp_path, client(FakeResponse({}, status=503), FakeResponse({}, status=503))[0])
        assert [h["label"] for h in stored.list_holdings()] == ["SwissBorg Wallet USDT"]
        stored.close()
        gecko = client(priced(0.4), FakeResponse(BORG_CHART))[0]
        monkeypatch.setattr(swissborg_command, "revalue",
                            lambda repo: swissborg.revalue(repo, FakeFX(), tickers({}), FakePrices(), gecko))

        assert swissborg_command.main(["--stored"]) == 0
        assert "priced on CoinGecko: BORG" in capsys.readouterr().out
        check = SQLiteRepository(database)
        assert {h["label"] for h in check.list_holdings()} == {"SwissBorg Wallet BORG", "SwissBorg Wallet USDT"}
        check.close()

    def test_nothing_is_valued_again_when_no_statement_is_stored(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(swissborg_command, "load_config", lambda: AppConfig(tmp_path, tmp_path / "app.db"))

        assert swissborg_command.main(["--stored"]) == 1
        assert "not stored: no statement is stored" in capsys.readouterr().err

    def test_the_command_wants_a_file_or_the_stored_statement(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(swissborg_command, "load_config", lambda: AppConfig(tmp_path, tmp_path / "app.db"))

        with pytest.raises(SystemExit):
            swissborg_command.main([])

    def test_the_command_stores_nothing_from_a_statement_that_starts_too_late(self, tmp_path, monkeypatch, capsys):
        database = tmp_path / "app.db"
        monkeypatch.setattr(swissborg_command, "load_config", lambda: AppConfig(tmp_path, database))

        assert swissborg_command.main([str(statement(tmp_path, MOVES[1:]))]) == 1
        assert "not stored: " in capsys.readouterr().err
        check = SQLiteRepository(database)
        assert check.list_sources() == []
        check.close()

    def test_the_check_names_each_coin_that_differs(self, tmp_path, capsys):
        balances = tmp_path / "balances.json"
        balances.write_text(json.dumps({"USDT": "252", "BTC": "0.0099", "FROG": "300", "USDC": "70"}))

        assert swissborg_command.main([str(statement(tmp_path, MOVES)), "--check", str(balances)]) == 1
        assert capsys.readouterr().out.splitlines() == ["HYPE: the statement says 0, the ledger adds up to 4"]

    def test_the_check_says_why_it_could_not_compare(self, tmp_path, capsys):
        assert swissborg_command.main([str(statement(tmp_path, MOVES)), "--check", str(tmp_path / "none.json")]) == 1
        assert capsys.readouterr().err.startswith("not checked: ")

    def test_the_check_says_when_every_coin_agrees(self, tmp_path, capsys):
        balances = tmp_path / "balances.json"
        balances.write_text(json.dumps({"USDT": "252", "BTC": "0.0099", "FROG": "300", "USDC": "70", "HYPE": "4"}))

        assert swissborg_command.main([str(statement(tmp_path, MOVES)), "--check", str(balances)]) == 0
        assert "every coin agrees" in capsys.readouterr().out
