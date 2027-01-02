"""The return of each account and of all of them: the gain against the money put in, and never a guess."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
import requests
from fastapi.testclient import TestClient
from freezegun import freeze_time

from backend import confirmed_moves
from backend.api import app
from backend.database import SQLiteRepository
from backend.history.ibkr import statement_records
from backend.tests.flex_reports import cash, nav, report, transfer
from backend.tests.rate_site import ANSWERS_WITHOUT_RATES, rate_site, usd_in_chf
from backend.tests.test_flows import binance_export, binance_withdrawal, blofin, blofin_deposit, blofin_withdrawal, export_row, store

USD_CHF = 0.5
PRICES_USD = {"SOL": 100.0}


class Prices:
    """Every stablecoin is one USD and one USD is half a franc; a coin not in `PRICES_USD` has no price."""

    def usd_price(self, asset: str, day: date):
        if asset in ("USDT", "USDC"):
            return 1.0
        if asset == "CHF":
            return 1 / USD_CHF
        return PRICES_USD.get(asset)

    def chf_rate(self, currency: str, day: date):
        return {"CHF": 1.0, "USD": USD_CHF}.get(currency)


@pytest.fixture
def client(monkeypatch):
    with TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "test.db"
        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(db_path))
        app.state.repository = SQLiteRepository(db_path)
        app.state.repository.initialise_schema()
        with TestClient(app) as c:
            yield c


@pytest.fixture
def repo(client):
    return app.state.repository


def returns(client, currency: str = "CHF") -> dict:
    with patch("backend.api.MarketPrices", return_value=Prices()):
        response = client.get("/returns", params={"currency": currency})
    assert response.status_code == 200
    return response.json()


def account(body: dict, key: str) -> dict:
    return next(a for a in body["accounts"] if a["key"] == key)


def worth(repo, source: str, value: float, asset_class: str = "crypto", label: str | None = None) -> None:
    repo.upsert_holding(source, "api", asset_class, value, label or f"{source} line")


def ibkr(repo, *rows: str) -> None:
    for dataset, records in statement_records(ET.fromstring(report(rows))).items():
        repo.save_history_batch("ibkr", dataset, records)


class TestAnAccount:

    def test_the_gain_is_the_value_less_the_money_put_in_and_the_return_is_it_against_the_put_in(self, client, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "400", "2018-04-03")],
               withdrawals=[blofin_withdrawal("w1", "USDT", "100", "2018-05-01", fee="1")])
        worth(repo, "blofin", 100.0)
        worth(repo, "blofin", 80.004, label="blofin futures")

        line = account(returns(client), "blofin")

        assert (line["name"], line["since"]) == ("BloFin", "2018-04-03")
        assert (line["deposited_chf"], line["withdrawn_chf"], line["put_in_chf"]) == (200.0, 50.0, 150.0)
        assert (line["value_chf"], line["gain_chf"], line["return_pct"]) == (180.0, 30.0, 20.0)
        assert line["not_known"] is None

    def test_ibkrs_put_in_is_its_deposits_less_withdrawals_at_each_days_rate(self, client, repo):
        ibkr(repo, cash("2017-01-05", 1000.0), cash("2017-02-02", -200.0), nav("2017-02-27", 900.0))
        worth(repo, "ibkr", 1000.0, asset_class="stock")

        line = account(returns(client), "ibkr")

        assert (line["deposited_chf"], line["withdrawn_chf"], line["put_in_chf"]) == (1000.0, 200.0, 800.0)
        assert (line["gain_chf"], line["return_pct"]) == (200.0, 25.0)
        assert line["since"] == "2017-01-05"

    def test_ibkr_with_shares_moved_in_has_no_known_put_in(self, client, repo):
        ibkr(repo, cash("2017-01-05", 1000.0), transfer("2017-01-20"), nav("2017-02-27", 900.0))
        worth(repo, "ibkr", 1000.0, asset_class="stock")

        line = account(returns(client), "ibkr")

        assert (line["put_in_chf"], line["gain_chf"], line["return_pct"]) == (None, None, None)
        assert "moved in" in line["not_known"]

    def test_ibkr_with_no_history_stored_says_so(self, client, repo):
        worth(repo, "ibkr", 1000.0, asset_class="stock")

        line = account(returns(client), "ibkr")

        assert (line["put_in_chf"], line["not_known"]) == (None, "no deposit or withdrawal is stored")

    def test_more_taken_out_than_put_in_gives_a_gain_but_no_percent(self, client, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2018-04-03")],
               withdrawals=[blofin_withdrawal("w1", "USDT", "300", "2018-05-01")])
        worth(repo, "blofin", 10.0)

        line = account(returns(client), "blofin")

        assert (line["put_in_chf"], line["gain_chf"], line["return_pct"]) == (-100.0, 110.0, None)

    def test_a_movement_no_price_reaches_leaves_the_put_in_not_known_and_names_it(self, client, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2018-04-03"), blofin_deposit("d2", "OBSCURE", "5", "2018-04-04")])
        worth(repo, "blofin", 10.0)

        line = account(returns(client), "blofin")

        assert (line["put_in_chf"], line["gain_chf"], line["return_pct"]) == (None, None, None)
        assert line["not_known"] == "no price for OBSCURE on 2018-04-04"

    def test_many_movements_of_a_coin_no_price_reaches_name_it_once(self, client, repo):
        blofin(repo, deposits=[blofin_deposit(f"d{i}", "OBSCURE", "5", f"2024-04-0{i}") for i in range(1, 4)])
        worth(repo, "blofin", 10.0)

        assert account(returns(client), "blofin")["not_known"] == "no price for OBSCURE (3 movements)"

    def test_a_movement_this_month_waits_for_its_months_close(self, client, repo):
        class NoCloseYet(Prices):
            def usd_price(self, asset, day):
                return None if day >= date(2018, 12, 1) else super().usd_price(asset, day)

        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2018-04-03"), blofin_deposit("d2", "SOL", "1", "2018-12-20")])
        worth(repo, "blofin", 10.0)

        with freeze_time("2018-12-25"), patch("backend.api.MarketPrices", return_value=NoCloseYet()):
            body = client.get("/returns").json()

        assert account(body, "blofin")["not_known"] == "a movement this month waits for the month's Binance close"

    def test_a_price_source_that_does_not_answer_leaves_only_that_account_not_known(self, client, repo):
        class Unreachable(Prices):
            def usd_price(self, asset, day):
                if asset == "SOL":
                    raise requests.ConnectionError("no answer")
                return super().usd_price(asset, day)

        blofin(repo, deposits=[blofin_deposit("d1", "SOL", "1", "2018-04-03")])
        store(repo, "okx", "deposits", [{"depId": "a", "ccy": "USDT", "amt": "100", "state": "2", "day": "2018-04-03"}],
              "depId", "day")
        worth(repo, "blofin", 60.0)
        worth(repo, "okx", 60.0)

        with patch("backend.api.MarketPrices", return_value=Unreachable()):
            body = client.get("/returns").json()

        assert account(body, "blofin")["not_known"] == "a price source did not answer: try again later"
        assert account(body, "okx")["gain_chf"] == 10.0

    def test_an_account_moved_in_francs_shows_its_return_while_no_price_source_answers(self, client, repo):
        class Down(Prices):
            def usd_price(self, asset, day):
                raise requests.ConnectionError("no answer")

            chf_rate = usd_price

        worth(repo, "binance", 40.0)
        binance_export(repo, [export_row("2019-01-09", "Deposit", "CHF", "30")])

        with patch("backend.api.MarketPrices", return_value=Down()):
            line = account(client.get("/returns").json(), "binance")

        assert (line["put_in_chf"], line["gain_chf"], line["not_known"]) == (30.0, 10.0, None)

    def test_an_account_whose_movements_are_not_stored_says_why_and_shows_no_zero(self, client, repo):
        worth(repo, "swissborg", 300.0)
        worth(repo, "mexc", 20.0)
        worth(repo, "wise", 50.0, asset_class="cash")
        repo.upsert_holding("my-fund", "manual", "etf", 70.0, "My fund")

        body = returns(client)

        for key, why in (("swissborg", "fees"), ("mexc", "no deposit"), ("wise", "bank account"), ("my-fund", "typed by hand")):
            line = account(body, key)
            assert (line["put_in_chf"], line["gain_chf"], line["return_pct"]) == (None, None, None)
            assert why in line["not_known"], key

    def test_binance_needs_its_export_to_have_a_known_put_in(self, client, repo):
        worth(repo, "binance", 40.0)

        assert "export" in account(returns(client), "binance")["not_known"]

        binance_export(repo, [export_row("2019-01-09", "Deposit", "CHF", "30")])

        line = account(returns(client), "binance")
        assert (line["put_in_chf"], line["gain_chf"], line["not_known"]) == (30.0, 10.0, None)


class TestWhatTheOwnerConfirmed:

    def confirm(self, repo, tmp_path, accounts, moves=(), values=()) -> None:
        path = tmp_path / "moves.json"
        path.write_text(json.dumps({"accounts": accounts, "moves": list(moves), "values": list(values)}))
        confirmed_moves.load(repo, path)

    def test_an_account_that_serves_no_history_counts_by_its_confirmed_moves_and_says_what_is_assumed(self, client, repo, tmp_path):
        store(repo, "binance", "withdrawals", [{**binance_withdrawal("w1", "USDT", "80", "2018-04-03"), "txId": "tx1"}], "id", "day")
        binance_export(repo, [export_row("2018-04-01", "Deposit", "USDT", "300"), export_row("2018-04-03", "Withdraw", "USDT", "-81")])
        worth(repo, "binance", 100.0)
        worth(repo, "bybit", 10.0)
        self.confirm(repo, tmp_path, [{"key": "bybit", "name": "Bybit", "assumed": "no card payment"}],
                     [{"account": "bybit", "day": "2018-04-03", "coin": "USDT", "amount": 80, "transaction": "tx1"}])

        body = returns(client)

        line = account(body, "bybit")
        assert (line["put_in_chf"], line["gain_chf"], line["assumed"], line["closed"]) == (40.0, -30.0, "no card payment", False)
        assert (body["total"]["put_in_chf"], body["total"]["gain_chf"], body["total"]["assumed"]) == (150.0, -40.0, ["Bybit"])
        assert body["moves"] == {"between_counted": 1, "with_left_out": 0, "unmatched": 1}

    def test_a_closed_account_comes_last_worth_nothing_and_its_loss_is_in_the_total(self, client, repo, tmp_path):
        worth(repo, "wise", 50.0, asset_class="cash")
        blofin(repo, deposits=[blofin_deposit("d1", "SOL", "1", "2018-04-03")])
        worth(repo, "blofin", 60.0)
        self.confirm(repo, tmp_path, [{"key": "old", "name": "Old exchange"}],
                     [{"account": "old", "day": "2018-04-01", "coin": "CHF", "amount": 70},
                      {"account": "old", "day": "2018-04-03", "coin": "SOL", "amount": -1}])

        body = returns(client)

        assert [a["key"] for a in body["accounts"]] == ["blofin", "wise", "old"]
        line = account(body, "old")
        assert (line["name"], line["value_chf"], line["put_in_chf"], line["gain_chf"], line["closed"]) == (
            "Old exchange", 0.0, 20.0, -20.0, True)
        assert (body["total"]["put_in_chf"], body["total"]["gain_chf"], body["total"]["assumed"]) == (70.0, -10.0, [])

    def test_a_move_a_record_holds_counts_once_and_a_confirmed_value_stands_for_a_missing_price(self, client, repo, tmp_path):
        blofin(repo, deposits=[blofin_deposit("d1", "OBSCURE", "5", "2018-04-03"), blofin_deposit("d2", "USDT", "20", "2018-04-04")])
        worth(repo, "blofin", 60.0)
        self.confirm(repo, tmp_path, [{"key": "blofin", "name": "BloFin"}],
                     [{"account": "blofin", "day": "2018-04-05", "coin": "USDT", "amount": 20}],
                     [{"account": "blofin", "day": "2018-04-03", "coin": "OBSCURE", "amount": 5, "value_chf": 33},
                      {"account": "blofin", "day": "2018-04-03", "coin": "OBSCURE", "amount": 6, "value_chf": 99}])

        assert account(returns(client), "blofin")["put_in_chf"] == 43.0

    def test_binance_without_its_export_stays_not_known_whatever_is_confirmed(self, client, repo, tmp_path):
        worth(repo, "binance", 40.0)
        self.confirm(repo, tmp_path, [{"key": "binance", "name": "Binance"}],
                     [{"account": "binance", "day": "2018-04-05", "coin": "USDT", "amount": 20}],
                     [{"account": "binance", "day": "2018-04-05", "coin": "USDT", "amount": 20, "value_chf": 9}])

        assert "export" in account(returns(client), "binance")["not_known"]


class TestTheTotal:

    def test_it_is_the_return_over_the_accounts_whose_put_in_is_known_and_names_the_others(self, client, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "400", "2018-04-03")])
        worth(repo, "blofin", 300.0)
        ibkr(repo, cash("2017-01-05", 1000.0), nav("2017-02-27", 900.0))
        worth(repo, "ibkr", 1100.0, asset_class="stock")
        worth(repo, "swissborg", 600.0)

        total = returns(client)["total"]

        assert (total["put_in_chf"], total["value_chf"], total["gain_chf"], total["return_pct"]) == (1200.0, 1400.0, 200.0, 16.7)
        assert (total["counted"], total["accounts"]) == (2, 3)
        assert (total["all_value_chf"], total["value_share_pct"]) == (2000.0, 70.0)
        assert total["left_out"] == ["SwissBorg"]

    def test_a_move_between_two_counted_accounts_is_neither_put_in_nor_gain(self, client, repo):
        binance_export(repo, [export_row("2018-04-01", "Deposit", "USDT", "300"),
                              export_row("2018-04-03", "Withdraw", "USDT", "-100")])
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2018-04-03")])
        worth(repo, "binance", 100.0)
        worth(repo, "blofin", 60.0)

        body = returns(client)

        assert account(body, "blofin")["from_own_accounts_chf"] == 50.0
        assert account(body, "binance")["from_own_accounts_chf"] == -50.0
        total = body["total"]
        assert (total["put_in_chf"], total["gain_chf"]) == (150.0, 10.0)
        assert body["moves"] == {"between_counted": 1, "with_left_out": 0, "unmatched": 1}

    def test_a_move_to_an_account_left_out_counts_as_taken_out_of_the_counted_ones(self, client, repo):
        binance_export(repo, [export_row("2018-04-01", "Deposit", "USDT", "300"),
                              export_row("2018-04-03", "Withdraw", "USDT", "-100")])
        store(repo, "okx", "deposits", [{"depId": "a", "ccy": "USDT", "amt": "100", "state": "2", "day": "2018-04-03"},
                                        {"depId": "b", "ccy": "OBSCURE", "amt": "5", "state": "2", "day": "2018-04-04"}],
              "depId", "day")
        worth(repo, "binance", 100.0)
        worth(repo, "okx", 60.0)

        body = returns(client)

        assert body["total"]["put_in_chf"] == 100.0
        assert body["moves"] == {"between_counted": 0, "with_left_out": 1, "unmatched": 1}

    def test_with_no_account_counted_there_is_no_return(self, client, repo):
        worth(repo, "swissborg", 600.0)

        total = returns(client)["total"]

        assert (total["put_in_chf"], total["gain_chf"], total["return_pct"], total["counted"]) == (None, None, None, 0)

    def test_the_counted_accounts_come_first_the_largest_first(self, client, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "40", "2018-04-03")])
        worth(repo, "blofin", 30.0)
        ibkr(repo, cash("2017-01-05", 1000.0), nav("2017-02-27", 900.0))
        worth(repo, "ibkr", 1100.0, asset_class="stock")
        worth(repo, "swissborg", 600.0)

        assert [a["key"] for a in returns(client)["accounts"]] == ["ibkr", "blofin", "swissborg"]

    def test_another_currency_converts_the_amounts_and_not_the_percent(self, client, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "400", "2018-04-03")])
        worth(repo, "blofin", 300.0)
        repo.put_fx_rates([("CHF", "EUR", date.today().isoformat(), 2.0, "test")])

        body = returns(client, currency="EUR")

        assert (body["total"]["put_in_chf"], body["total"]["return_pct"]) == (400.0, 50.0)
        assert body["_fx"]["currency"] == "EUR"


MONTH_MS = {"2020-02": (1580515200000, 1583020799999), "2020-03": (1583020800000, 1585699199999),
            "2020-04": (1585699200000, 1588291199999), "2020-05": (1588291200000, 1590969599999),
            "2020-08": (1596240000000, 1598918399999), "2020-09": (1598918400000, 1601510399999)}
STILL_OPEN = 4_102_444_800_000


class Markets:
    """Binance's monthly closes and the ECB's USD/CHF rate, served from invented prices, every ask written down."""

    def __init__(self, closes: dict[str, dict[str, float]], open_month: str | None = None):
        self.closes, self.open_month = closes, open_month
        self.asked: list[str] = []
        self.down = False
        self.unknown_pair = requests.Response()
        self.unknown_pair.status_code = 400

    def klines(self, endpoint: str, params: dict | None = None) -> list:
        self.asked.append(params["symbol"])
        if self.down:
            raise requests.ConnectionError("no answer")
        if params["symbol"][:-4] not in self.closes:
            raise requests.HTTPError(response=self.unknown_pair)
        rows = [[MONTH_MS[month][0], "0", "0", "0", str(close), "0", MONTH_MS[month][1]]
                for month, close in sorted(self.closes[params["symbol"][:-4]].items())]
        if self.open_month:
            rows.append([MONTH_MS[self.open_month][0], "0", "0", "0", "1.5", "0", STILL_OPEN])
        return rows

    def usd_chf(self, base: str, quote: str, start: str, end: str) -> dict[str, float]:
        self.asked.append(f"{base}{quote}")
        return {"2020-01-02": USD_CHF}

    def drain_asked(self) -> list[str]:
        asked, self.asked = sorted(self.asked), []
        return asked


@pytest.fixture
def markets():
    return Markets({"SOL": {"2020-02": 40.0, "2020-04": 60.0, "2020-08": 70.0}, "ADA": {"2020-03": 0.5},
                    "BTC": {"2020-02": 8200.0}})


def load_returns(client, markets: Markets, today: str) -> dict:
    with freeze_time(today), patch("backend.history.reconstruct.binance_api._public_request", markets.klines), \
            patch("backend.history.reconstruct.FrankfurterClient.fetch_series", markets.usd_chf):
        response = client.get("/returns")
    assert response.status_code == 200
    return response.json()


class TestTheYearlyRate:

    def returns_on(self, client, day: str) -> dict:
        with freeze_time(day):
            return returns(client)

    def test_an_exchange_account_shows_the_rate_its_dated_movements_grew_at(self, client, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "2000", "2018-01-01")],
               withdrawals=[blofin_withdrawal("w1", "USDT", "1100", "2019-01-01")])
        worth(repo, "blofin", 605.0)

        line = account(self.returns_on(client, "2020-01-01"), "blofin")

        # By hand, at 10%: 1000 francs become 1100, less 550 is 550, which becomes 605.
        assert (line["put_in_chf"], line["return_pct"]) == (450.0, 34.4)
        assert (line["yearly_rate_pct"], line["no_yearly_rate"]) == (10.0, None)

    def test_ibkrs_rate_comes_from_its_deposits_at_each_days_rate(self, client, repo):
        ibkr(repo, cash("2018-01-01", 2000.0, currency="USD"), cash("2019-01-01", 2000.0, currency="USD"),
             nav("2019-12-31", 4620.0, currency="USD"))
        worth(repo, "ibkr", 2310.0, asset_class="stock")

        line = account(self.returns_on(client, "2020-01-01"), "ibkr")

        # By hand, at 10%: 1000 francs for two years are 1210, 1000 for one year 1100.
        assert (line["put_in_chf"], line["yearly_rate_pct"], line["no_yearly_rate"]) == (2000.0, 10.0, None)

    def test_an_account_whose_put_in_is_not_known_has_no_rate(self, client, repo):
        worth(repo, "mexc", 20.0)

        body = self.returns_on(client, "2020-01-01")

        for line in (account(body, "mexc"), body["total"]):
            assert (line["yearly_rate_pct"], line["no_yearly_rate"]) == (None, "put in not known")

    def test_less_than_a_year_shows_the_return_and_says_why_there_is_no_rate(self, client, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "2000", "2018-01-01")])
        worth(repo, "blofin", 1200.0)

        line = account(self.returns_on(client, "2018-06-01"), "blofin")

        assert (line["return_pct"], line["yearly_rate_pct"]) == (20.0, None)
        assert line["no_yearly_rate"] == "the money was in for less than a year"

    def test_the_total_has_the_rate_of_the_counted_accounts_together(self, client, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "2000", "2018-01-01")])
        worth(repo, "blofin", 1210.0)
        ibkr(repo, cash("2019-01-01", 1000.0), nav("2019-12-31", 1100.0))
        worth(repo, "ibkr", 1100.0, asset_class="stock")
        worth(repo, "swissborg", 9000.0)

        total = self.returns_on(client, "2020-01-01")["total"]

        assert (total["put_in_chf"], total["yearly_rate_pct"], total["no_yearly_rate"]) == (2000.0, 10.0, None)

    def test_a_move_between_two_counted_accounts_leaves_the_totals_rate_as_if_it_never_was(self, client, repo):
        binance_export(repo, [export_row("2017-12-31", "Deposit", "USDT", "2000"),
                              export_row("2018-12-31", "Withdraw", "USDT", "-1000")])
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "1000", "2019-01-01")])
        worth(repo, "binance", 700.0)
        worth(repo, "blofin", 510.0)

        body = self.returns_on(client, "2019-12-31")

        # By hand, at 10%: 1000 francs for two years are 1210, whatever moved inside.
        assert body["moves"]["between_counted"] == 1
        assert body["total"]["yearly_rate_pct"] == 10.0
        # Counted from the day it left, a year ago: 500 francs then are 510 now.
        assert account(body, "blofin")["yearly_rate_pct"] == 2.0


class TestPriceRequests:

    def test_a_second_load_asks_no_price_source_for_a_month_that_has_ended(self, client, repo, markets):
        blofin(repo, deposits=[blofin_deposit("d1", "SOL", "7.25", "2020-02-11"), blofin_deposit("d2", "ADA", "117", "2020-03-15"),
                               blofin_deposit("d3", "SOL", "3.25", "2020-04-22")])
        worth(repo, "blofin", 413.7)

        first = load_returns(client, markets, "2020-09-15")
        asked_first = markets.drain_asked()
        second = load_returns(client, markets, "2020-09-15")

        assert account(first, "blofin")["put_in_chf"] == 271.75
        assert asked_first == ["ADAUSDT", "SOLUSDT", "USDCHF"]
        assert markets.drain_asked() == []
        assert second == first

    def test_a_movement_this_month_is_not_priced_at_a_close_that_can_still_change(self, client, repo, markets):
        markets.open_month = "2020-09"
        blofin(repo, deposits=[blofin_deposit("d1", "SOL", "7.25", "2020-02-11"), blofin_deposit("d2", "SOL", "3.25", "2020-09-10")])
        worth(repo, "blofin", 413.7)

        first = load_returns(client, markets, "2020-09-15")
        markets.drain_asked()
        second = load_returns(client, markets, "2020-09-15")

        assert account(first, "blofin")["not_known"] == "a movement this month waits for the month's Binance close"
        assert second == first
        assert markets.drain_asked() == []
        assert repo.get_cached_fx_rate("SOL", "USD", "2020-09-30") is None

    def test_a_month_that_ends_after_a_load_is_asked_for_once_and_then_kept(self, client, repo, markets):
        markets.open_month = "2020-09"
        blofin(repo, deposits=[blofin_deposit("d1", "SOL", "7.25", "2020-02-11"), blofin_deposit("d2", "SOL", "3.25", "2020-09-10")])
        worth(repo, "blofin", 413.7)
        load_returns(client, markets, "2020-09-15")
        markets.closes["SOL"]["2020-09"], markets.open_month = 90.0, None
        markets.drain_asked()

        first = load_returns(client, markets, "2020-10-02")
        asked_first = markets.drain_asked()
        second = load_returns(client, markets, "2020-10-02")

        assert account(first, "blofin")["put_in_chf"] == 291.25
        assert asked_first == ["SOLUSDT"]
        assert markets.drain_asked() == []
        assert second == first

    def test_a_coin_that_is_asked_for_and_fails_is_asked_once_in_a_load_and_again_in_the_next(self, client, repo, markets):
        blofin(repo, deposits=[blofin_deposit("d1", "BTC", "0.46", "2020-02-11")])
        store(repo, "okx", "deposits", [{"depId": "a", "ccy": "BTC", "amt": "0.19", "state": "2", "day": "2020-02-12"}],
              "depId", "day")
        worth(repo, "blofin", 413.7)
        worth(repo, "okx", 366.2)
        markets.down = True

        failed = load_returns(client, markets, "2020-09-15")
        asked_failing = markets.drain_asked()
        markets.down = False
        recovered = load_returns(client, markets, "2020-09-15")

        assert [account(failed, key)["not_known"] for key in ("blofin", "okx")] == ["a price source did not answer: try again later"] * 2
        assert asked_failing == ["BTCUSDT"]
        assert [account(recovered, key)["put_in_chf"] for key in ("blofin", "okx")] == [1886.0, 779.0]

    def test_a_coin_binance_has_no_pair_for_is_asked_once_a_month(self, client, repo, markets):
        blofin(repo, deposits=[blofin_deposit("d1", "OBSCURE", "5", "2020-02-11")])
        worth(repo, "blofin", 413.7)

        first = load_returns(client, markets, "2020-09-15")
        asked_first = markets.drain_asked()
        second = load_returns(client, markets, "2020-09-20")
        asked_second = markets.drain_asked()
        load_returns(client, markets, "2020-10-02")

        assert account(first, "blofin")["not_known"] == "no price for OBSCURE on 2020-02-11"
        assert (asked_first, asked_second, markets.drain_asked()) == (["OBSCUREUSDT", "USDCHF"], [], ["OBSCUREUSDT"])
        assert second == first

    def test_an_exchange_rate_that_cannot_be_read_is_asked_once_in_a_load_and_stores_nothing(self, client, repo, markets):
        blofin(repo, deposits=[blofin_deposit("d1", "SOL", "7.25", "2020-02-11")])
        store(repo, "okx", "deposits", [{"depId": "a", "ccy": "SOL", "amt": "2.5", "state": "2", "day": "2020-04-22"}],
              "depId", "day")
        worth(repo, "blofin", 413.7)
        worth(repo, "okx", 366.2)

        def ecb_down(_client, base, quote, start, end):
            markets.asked.append(f"{base}{quote}")
            raise requests.ConnectionError("no answer")

        with freeze_time("2020-09-15"), patch("backend.history.reconstruct.binance_api._public_request", markets.klines), \
                patch("backend.history.reconstruct.FrankfurterClient.fetch_series", ecb_down):
            body = client.get("/returns").json()

        assert [account(body, key)["not_known"] for key in ("blofin", "okx")] == ["a price source did not answer: try again later"] * 2
        assert markets.drain_asked() == ["SOLUSDT", "USDCHF"]
        assert repo.get_cached_fx_rate("USD", "CHF", "2020-02-11") is None


class TestTheRateSiteAnswersWithoutRates:

    @pytest.mark.parametrize("body", ANSWERS_WITHOUT_RATES.values(), ids=ANSWERS_WITHOUT_RATES.keys())
    def test_the_page_answers_and_only_the_accounts_that_need_the_missing_rate_are_not_known(self, client, repo, body):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2018-04-03")])
        store(repo, "okx", "deposits", [{"depId": "a", "ccy": "USDT", "amt": "100", "state": "2", "day": "2018-05-01"}],
              "depId", "day")
        ibkr(repo, cash("2018-04-03", 1000.0, currency="USD"), nav("2018-04-30", 1000.0, currency="USD"))
        repo.put_fx_rates([("USD", "CHF", "2018-05-01", USD_CHF, "frankfurter")])
        worth(repo, "blofin", 60.0)
        worth(repo, "okx", 60.0)
        worth(repo, "ibkr", 1000.0, asset_class="stock")

        with rate_site(body):
            response = client.get("/returns")

        assert response.status_code == 200
        body = response.json()
        assert account(body, "blofin")["not_known"] == "a price source did not answer: try again later"
        assert account(body, "ibkr")["not_known"] == "a price source did not answer: try again later"
        assert (account(body, "okx")["put_in_chf"], account(body, "okx")["gain_chf"]) == (50.0, 10.0)
        assert repo.get_cached_fx_rate("USD", "CHF", "2018-04-03") is None

    def test_the_next_load_asks_again_and_knows_the_return(self, client, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2018-04-03")])
        worth(repo, "blofin", 60.0)

        with rate_site('{"message": "under maintenance"}'):
            before = account(client.get("/returns").json(), "blofin")
        with rate_site(usd_in_chf(USD_CHF, "2018-04-03")):
            after = account(client.get("/returns").json(), "blofin")

        assert (before["put_in_chf"], before["gain_chf"]) == (None, None)
        assert (after["put_in_chf"], after["gain_chf"], after["not_known"]) == (50.0, 10.0, None)
