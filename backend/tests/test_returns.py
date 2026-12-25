"""The return of each account and of all of them: the gain against the money put in, and never a guess."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
import requests
from fastapi.testclient import TestClient
from freezegun import freeze_time

from backend.api import app
from backend.database import SQLiteRepository
from backend.history.ibkr import statement_records
from backend.tests.flex_reports import cash, nav, report, transfer
from backend.tests.test_flows import binance_export, blofin, blofin_deposit, blofin_withdrawal, export_row, store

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
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "400", "2024-04-03")],
               withdrawals=[blofin_withdrawal("w1", "USDT", "100", "2024-05-01", fee="1")])
        worth(repo, "blofin", 100.0)
        worth(repo, "blofin", 80.004, label="blofin futures")

        line = account(returns(client), "blofin")

        assert (line["name"], line["since"]) == ("BloFin", "2024-04-03")
        assert (line["deposited_chf"], line["withdrawn_chf"], line["put_in_chf"]) == (200.0, 50.0, 150.0)
        assert (line["value_chf"], line["gain_chf"], line["return_pct"]) == (180.0, 30.0, 20.0)
        assert line["not_known"] is None

    def test_ibkrs_put_in_is_its_deposits_less_withdrawals_at_each_days_rate(self, client, repo):
        ibkr(repo, cash("2026-01-05", 1000.0), cash("2026-02-02", -200.0), nav("2026-02-27", 900.0))
        worth(repo, "ibkr", 1000.0, asset_class="stock")

        line = account(returns(client), "ibkr")

        assert (line["deposited_chf"], line["withdrawn_chf"], line["put_in_chf"]) == (1000.0, 200.0, 800.0)
        assert (line["gain_chf"], line["return_pct"]) == (200.0, 25.0)
        assert line["since"] == "2026-01-05"

    def test_ibkr_with_shares_moved_in_has_no_known_put_in(self, client, repo):
        ibkr(repo, cash("2026-01-05", 1000.0), transfer("2026-01-20"), nav("2026-02-27", 900.0))
        worth(repo, "ibkr", 1000.0, asset_class="stock")

        line = account(returns(client), "ibkr")

        assert (line["put_in_chf"], line["gain_chf"], line["return_pct"]) == (None, None, None)
        assert "moved in" in line["not_known"]

    def test_ibkr_with_no_history_stored_says_so(self, client, repo):
        worth(repo, "ibkr", 1000.0, asset_class="stock")

        line = account(returns(client), "ibkr")

        assert (line["put_in_chf"], line["not_known"]) == (None, "no deposit or withdrawal is stored")

    def test_more_taken_out_than_put_in_gives_a_gain_but_no_percent(self, client, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2024-04-03")],
               withdrawals=[blofin_withdrawal("w1", "USDT", "300", "2024-05-01")])
        worth(repo, "blofin", 10.0)

        line = account(returns(client), "blofin")

        assert (line["put_in_chf"], line["gain_chf"], line["return_pct"]) == (-100.0, 110.0, None)

    def test_a_movement_no_price_reaches_leaves_the_put_in_not_known_and_names_it(self, client, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2024-04-03"), blofin_deposit("d2", "OBSCURE", "5", "2024-04-04")])
        worth(repo, "blofin", 10.0)

        line = account(returns(client), "blofin")

        assert (line["put_in_chf"], line["gain_chf"], line["return_pct"]) == (None, None, None)
        assert line["not_known"] == "no price for OBSCURE on 2024-04-04"

    def test_many_movements_of_a_coin_no_price_reaches_name_it_once(self, client, repo):
        blofin(repo, deposits=[blofin_deposit(f"d{i}", "OBSCURE", "5", f"2024-04-0{i}") for i in range(1, 4)])
        worth(repo, "blofin", 10.0)

        assert account(returns(client), "blofin")["not_known"] == "no price for OBSCURE (3 movements)"

    def test_a_movement_this_month_waits_for_its_months_close(self, client, repo):
        class NoCloseYet(Prices):
            def usd_price(self, asset, day):
                return None if day >= date(2026, 12, 1) else super().usd_price(asset, day)

        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2024-04-03"), blofin_deposit("d2", "SOL", "1", "2026-12-20")])
        worth(repo, "blofin", 10.0)

        with freeze_time("2026-12-25"), patch("backend.api.MarketPrices", return_value=NoCloseYet()):
            body = client.get("/returns").json()

        assert account(body, "blofin")["not_known"] == "a movement this month waits for the month's Binance close"

    def test_a_price_source_that_does_not_answer_leaves_only_that_account_not_known(self, client, repo):
        class Unreachable(Prices):
            def usd_price(self, asset, day):
                if asset == "SOL":
                    raise requests.ConnectionError("no answer")
                return super().usd_price(asset, day)

        blofin(repo, deposits=[blofin_deposit("d1", "SOL", "1", "2024-04-03")])
        store(repo, "okx", "deposits", [{"depId": "a", "ccy": "USDT", "amt": "100", "state": "2", "day": "2024-04-03"}],
              "depId", "day")
        worth(repo, "blofin", 60.0)
        worth(repo, "okx", 60.0)

        with patch("backend.api.MarketPrices", return_value=Unreachable()):
            body = client.get("/returns").json()

        assert account(body, "blofin")["not_known"] == "a price source did not answer: try again later"
        assert account(body, "okx")["gain_chf"] == 10.0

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

        binance_export(repo, [export_row("2022-01-28", "Deposit", "CHF", "30")])

        line = account(returns(client), "binance")
        assert (line["put_in_chf"], line["gain_chf"], line["not_known"]) == (30.0, 10.0, None)


class TestTheTotal:

    def test_it_is_the_return_over_the_accounts_whose_put_in_is_known_and_names_the_others(self, client, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "400", "2024-04-03")])
        worth(repo, "blofin", 300.0)
        ibkr(repo, cash("2026-01-05", 1000.0), nav("2026-02-27", 900.0))
        worth(repo, "ibkr", 1100.0, asset_class="stock")
        worth(repo, "swissborg", 600.0)

        total = returns(client)["total"]

        assert (total["put_in_chf"], total["value_chf"], total["gain_chf"], total["return_pct"]) == (1200.0, 1400.0, 200.0, 16.7)
        assert (total["counted"], total["accounts"]) == (2, 3)
        assert (total["all_value_chf"], total["value_share_pct"]) == (2000.0, 70.0)
        assert total["left_out"] == ["SwissBorg"]

    def test_a_move_between_two_counted_accounts_is_neither_put_in_nor_gain(self, client, repo):
        binance_export(repo, [export_row("2024-04-01", "Deposit", "USDT", "300"),
                              export_row("2024-04-03", "Withdraw", "USDT", "-100")])
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2024-04-03")])
        worth(repo, "binance", 100.0)
        worth(repo, "blofin", 60.0)

        body = returns(client)

        assert account(body, "blofin")["from_own_accounts_chf"] == 50.0
        assert account(body, "binance")["from_own_accounts_chf"] == -50.0
        total = body["total"]
        assert (total["put_in_chf"], total["gain_chf"]) == (150.0, 10.0)
        assert body["moves"] == {"between_counted": 1, "with_left_out": 0, "unmatched": 1}

    def test_a_move_to_an_account_left_out_counts_as_taken_out_of_the_counted_ones(self, client, repo):
        binance_export(repo, [export_row("2024-04-01", "Deposit", "USDT", "300"),
                              export_row("2024-04-03", "Withdraw", "USDT", "-100")])
        store(repo, "okx", "deposits", [{"depId": "a", "ccy": "USDT", "amt": "100", "state": "2", "day": "2024-04-03"},
                                        {"depId": "b", "ccy": "OBSCURE", "amt": "5", "state": "2", "day": "2024-04-04"}],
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
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "40", "2024-04-03")])
        worth(repo, "blofin", 30.0)
        ibkr(repo, cash("2026-01-05", 1000.0), nav("2026-02-27", 900.0))
        worth(repo, "ibkr", 1100.0, asset_class="stock")
        worth(repo, "swissborg", 600.0)

        assert [a["key"] for a in returns(client)["accounts"]] == ["ibkr", "blofin", "swissborg"]

    def test_another_currency_converts_the_amounts_and_not_the_percent(self, client, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "400", "2024-04-03")])
        worth(repo, "blofin", 300.0)
        repo.put_fx_rates([("CHF", "EUR", date.today().isoformat(), 2.0, "test")])

        body = returns(client, currency="EUR")

        assert (body["total"]["put_in_chf"], body["total"]["return_pct"]) == (400.0, 50.0)
        assert body["_fx"]["currency"] == "EUR"
