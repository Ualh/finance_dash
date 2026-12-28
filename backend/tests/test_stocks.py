"""The IBKR account and its stocks: money put in is never profit; each stock's cost and line over time."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date

import pytest
import requests
from fastapi.testclient import TestClient
from freezegun import freeze_time

from backend.api import app
from backend.config import AppConfig
from backend.database import SQLiteRepository
from backend.history.ibkr import statement_records
from backend.stocks import account_months, account_pnl, load_account, put_in, stock_months, stock_pnl, stock_positions
from backend.tests.flex_reports import cash, close, nav, report, trade, transfer
from backend.tests.rate_site import NO_RATES_FROM_THE_SITE, rate_site, rate_site_down, usd_in_chf


class Rates:
    """CHF per unit of a currency, by month ("2026-01"); CHF is always 1."""

    def __init__(self, rates: dict[str, dict[str, float]] | None = None):
        self.rates = rates or {}

    def usd_price(self, asset, day):
        return None

    def chf_rate(self, currency, day):
        if currency == "CHF":
            return 1.0
        return self.rates.get(currency, {}).get(day.strftime("%Y-%m"))


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


def store(repo: SQLiteRepository, *rows: str) -> None:
    for dataset, records in statement_records(ET.fromstring(report(rows))).items():
        repo.save_history_batch("ibkr", dataset, records)


NOW = "2026-04-15T06:00:00+00:00"
TODAY = date(2026, 4, 15)


class TestAccount:

    def test_a_deposit_does_not_show_as_profit(self, repo):
        """The account grows by every deposit; what was put in grows by as much, so the profit stays put."""
        store(repo,
              cash("2026-01-05", 1000.0), nav("2026-01-05", 1000.0), nav("2026-01-30", 1000.0),
              cash("2026-02-10", 5000.0), nav("2026-02-10", 6000.0), nav("2026-02-27", 6000.0),
              nav("2026-03-31", 6000.0))
        account = load_account(repo, Rates())

        assert put_in(account) == 6000.0
        line = account_pnl(account, 6000.0, NOW, TODAY)
        assert line["status"] == "ok"
        assert [(p["date"], p["worth_chf"], p["cost_chf"], p["pnl_chf"]) for p in line["points"]] == [
            ("2026-01-31", 1000.0, 1000.0, 0.0), ("2026-02-28", 6000.0, 6000.0, 0.0),
            ("2026-03-31", 6000.0, 6000.0, 0.0), (NOW, 6000.0, 6000.0, 0.0)]

    def test_profit_is_what_the_account_gained_beyond_the_money_put_in(self, repo):
        store(repo,
              cash("2026-01-05", 1000.0), nav("2026-01-05", 1000.0), nav("2026-01-30", 1200.0),
              cash("2026-02-02", -300.0), nav("2026-02-27", 950.0))
        account = load_account(repo, Rates())
        assert put_in(account) == 700.0
        assert [m["worth_chf"] - m["cost_chf"] for m in account_months(account, TODAY)] == [200.0, 250.0, 250.0]

    def test_money_put_in_in_another_base_currency_counts_at_its_day_rate(self, repo):
        store(repo, cash("2026-01-05", 1000.0, currency="USD"), nav("2026-01-30", 1000.0, currency="USD"),
              nav("2026-02-27", 1000.0, currency="USD"))
        account = load_account(repo, Rates({"USD": {"2026-01": 0.9, "2026-02": 0.8}}))
        assert put_in(account) == 900.0
        assert account_months(account, date(2026, 3, 2)) == [
            {"month": "2026-01", "worth_chf": 900.0, "cost_chf": 900.0},
            {"month": "2026-02", "worth_chf": 800.0, "cost_chf": 900.0}]

    def test_without_a_rate_what_was_put_in_is_unknown_and_its_months_are_left_out(self, repo):
        store(repo, cash("2026-01-05", 1000.0, currency="USD"), nav("2026-01-30", 1000.0, currency="USD"))
        account = load_account(repo, Rates())
        assert put_in(account) is None
        assert account_months(account, TODAY) == []

    def test_shares_transferred_in_leave_what_was_put_in_unknown(self, repo):
        store(repo, cash("2026-01-05", 1000.0), nav("2026-01-30", 3000.0), transfer("2026-01-07"))
        account = load_account(repo, Rates())
        assert put_in(account) is None
        assert account_pnl(account, 3000.0, NOW, TODAY) == {"asset": "IBKR", "status": "cost_unknown", "points": []}

    def test_no_stored_value_means_no_month(self, repo):
        assert account_months(load_account(repo, Rates()), TODAY) == []


VTI_TRADES = (
    trade("2026-01-05", "VTI", 10, 100.0, fx=0.9, commission=1.0),
    trade("2026-02-02", "VTI", 10, 120.0, fx=0.8),
    trade("2026-02-03", "USD.CHF", 1000, 0.8, category="CASH"),
    trade("2026-03-02", "VTI", -5, 140.0, fx=0.8),
    close("2026-01-29", "VTI", 105.0, fx=0.9), close("2026-01-30", "VTI", 110.0, fx=0.9),
    close("2026-02-27", "VTI", 130.0, fx=0.8),
)
VTI_NOW = {"conid": "VTI", "symbol": "VTI", "name": "VANGUARD TOTAL", "category": "ETF", "currency": "USD",
           "quantity": 15.0, "worth_chf": 2000.0}


class TestStocks:

    def test_cost_is_what_the_buys_took_less_the_share_sold_at_average_cost(self, repo):
        store(repo, *VTI_TRADES)
        (vti,) = stock_positions([VTI_NOW], load_account(repo, Rates()))
        assert vti["asset"] == "VTI" and vti["conid"] == "VTI"
        assert vti["name"] == "VANGUARD TOTAL" and vti["category"] == "ETF"
        assert vti["cost_chf"] == 1395.68  # (1001 USD at 0.9 + 1200 USD at 0.8), less the 5 of 20 sold
        assert vti["flows"] == {"bought": 20.0, "sold": -5.0}
        assert vti["unrecorded"] == 0.0

    def test_a_trade_without_a_day_is_left_out(self, repo):
        undated = trade("2026-01-05", "VTI", 3, 100.0).replace('dateTime="20260105;093000"', 'dateTime=""').replace(
            'tradeDate="20260105"', 'tradeDate=""')
        store(repo, undated, *VTI_TRADES)
        assert len(load_account(repo, Rates()).trades) == 3

    def test_currency_exchanges_make_no_stock(self, repo):
        store(repo, *VTI_TRADES)
        assert {t["symbol"] for t in load_account(repo, Rates()).trades} == {"VTI"}

    def test_shares_the_trades_do_not_explain_are_not_in_history_and_most_of_them_hide_the_cost(self, repo):
        store(repo, trade("2026-01-05", "VTI", 4, 100.0))
        (vti,) = stock_positions([{**VTI_NOW, "quantity": 10.0}], load_account(repo, Rates()))
        assert vti["unrecorded"] == 6.0
        assert vti["cost_chf"] is None

    def test_each_month_end_prices_the_quantity_then_at_the_months_last_close(self, repo):
        store(repo, *VTI_TRADES)
        assert stock_months(load_account(repo, Rates()), "VTI", TODAY) == [
            {"month": "2026-01", "quantity": 10.0, "cost_chf": 900.9, "worth_chf": 990.0},
            {"month": "2026-02", "quantity": 20.0, "cost_chf": 1860.9, "worth_chf": 2080.0},
            {"month": "2026-03", "quantity": 15.0, "cost_chf": 1395.68, "worth_chf": None},
        ]

    def test_months_after_everything_was_sold_are_left_out(self, repo):
        store(repo, trade("2026-01-05", "PDD", 2, 100.0), trade("2026-02-02", "PDD", -2, 90.0),
              close("2026-01-30", "PDD", 95.0))
        assert [m["month"] for m in stock_months(load_account(repo, Rates()), "PDD", TODAY)] == ["2026-01"]

    def test_the_line_runs_through_every_priced_month_to_now(self, repo):
        store(repo, *VTI_TRADES)
        account = load_account(repo, Rates())
        (vti,) = stock_positions([VTI_NOW], account)
        line = stock_pnl(vti, account, NOW, TODAY)
        assert line["status"] == "ok"
        assert [(p["date"], p["pnl_chf"]) for p in line["points"]] == [
            ("2026-01-31", 89.1), ("2026-02-28", 219.1), (NOW, round(2000.0 - vti["cost_chf"], 2))]


class TestApi:

    @pytest.fixture
    def client(self, monkeypatch, tmp_path):
        monkeypatch.setattr("backend.api.load_config",
                            lambda: AppConfig(project_root=tmp_path, database_file=tmp_path / "api.db"))
        with TestClient(app) as c:
            yield c

    @pytest.fixture
    def synced(self, client):
        repo = app.state.repository
        repo.replace_source_holdings("ibkr", "api", [{"label": "IBKR", "asset_class": "stock", "value_chf": 2300.0,
                                                      "native_amount": 2300.0, "native_currency": "CHF"}])
        repo.replace_stock_positions([VTI_NOW])
        store(repo, cash("2026-01-05", 1000.0), cash("2026-02-01", 1000.0), nav("2026-01-30", 1100.0),
              nav("2026-02-27", 2150.0), *VTI_TRADES)
        return repo

    @freeze_time("2026-04-15")
    def test_lists_the_account_and_every_stock(self, client, synced):
        body = client.get("/stocks/holdings").json()
        assert body["account"] == {"worth_chf": 2300.0, "put_in_chf": 2000.0, "cash_chf": 300.0}
        (vti,) = body["stocks"]
        assert (vti["asset"], vti["name"], vti["category"], vti["quantity"]) == ("VTI", "VANGUARD TOTAL", "ETF", 15.0)
        assert vti["cost_chf"] == 1395.68
        assert body["synced_at"] is not None

    @freeze_time("2026-04-15")
    def test_the_account_line_is_its_worth_less_the_money_put_in(self, client, synced):
        body = client.get("/stocks/pnl").json()
        assert [(p["worth_chf"], p["cost_chf"], p["pnl_chf"]) for p in body["points"]] == [
            (1100.0, 1000.0, 100.0), (2150.0, 2000.0, 150.0), (2150.0, 2000.0, 150.0), (2300.0, 2000.0, 300.0)]

    @freeze_time("2026-04-15")
    def test_a_stocks_line(self, client, synced):
        body = client.get("/stocks/vti/pnl").json()
        assert body["asset"] == "VTI" and body["status"] == "ok"
        assert [p["date"] for p in body["points"]][:2] == ["2026-01-31", "2026-02-28"]

    def test_a_stock_not_held_is_not_found(self, client, synced):
        assert client.get("/stocks/XYZ/pnl").status_code == 404

    def test_no_account_yet(self, client):
        assert client.get("/stocks/pnl").status_code == 404
        assert client.get("/stocks/holdings").json() == {
            "account": {"worth_chf": None, "put_in_chf": 0.0, "cash_chf": None}, "stocks": [], "synced_at": None,
            "unanswered": False}


class TestAPriceSourceThatDoesNotAnswer:
    """An account whose base currency is the dollar, no rate saved, and a rate website that gives nothing."""

    @pytest.fixture
    def client(self, monkeypatch, tmp_path):
        monkeypatch.setattr("backend.api.load_config",
                            lambda: AppConfig(project_root=tmp_path, database_file=tmp_path / "api.db"))
        with TestClient(app) as c:
            yield c

    @pytest.fixture
    def repo(self, client):
        repo = app.state.repository
        repo.replace_source_holdings("ibkr", "api", [{"label": "IBKR", "asset_class": "stock", "value_chf": 2300.0,
                                                      "native_amount": 2300.0, "native_currency": "CHF"}])
        repo.replace_stock_positions([VTI_NOW])
        return repo

    @pytest.fixture
    def dollar_account(self, repo):
        store(repo, cash("2026-01-05", 1000.0, currency="USD"), nav("2026-01-30", 1100.0, currency="USD"),
              nav("2026-02-27", 1200.0, currency="USD"), trade("2026-01-05", "VTI", 10, 100.0),
              close("2026-01-30", "VTI", 110.0), close("2026-02-27", "VTI", 120.0))
        return repo

    @freeze_time("2026-04-15")
    @pytest.mark.parametrize("site", NO_RATES_FROM_THE_SITE.values(), ids=NO_RATES_FROM_THE_SITE.keys())
    def test_every_stocks_address_answers_with_the_figures_it_can_work_out_and_says_what_is_missing(self, client, dollar_account, site):
        with site():
            holdings = client.get("/stocks/holdings")
            account_line = client.get("/stocks/pnl")
            stock_line = client.get("/stocks/vti/pnl")

        assert (holdings.status_code, account_line.status_code, stock_line.status_code) == (200, 200, 200)
        body = holdings.json()
        assert body["account"] == {"worth_chf": 2300.0, "put_in_chf": None, "cash_chf": 300.0}
        assert [(s["asset"], s["worth_chf"], s["cost_chf"]) for s in body["stocks"]] == [("VTI", 2000.0, None)]
        assert body["unanswered"] is True
        assert [(line["status"], line["points"], line["unanswered"]) for line in (account_line.json(), stock_line.json())] == [
            ("cost_unknown", [], True)] * 2
        assert dollar_account.get_cached_fx_rate("USD", "CHF", "2026-01-05") is None

    @freeze_time("2026-04-15")
    def test_a_day_whose_rate_is_saved_is_shown_and_a_month_without_one_is_left_out_and_said_so(self, client, dollar_account):
        dollar_account.put_fx_rates([("USD", "CHF", day, 0.9, "frankfurter") for day in ("2026-01-05", "2026-01-31")])

        with rate_site_down():
            holdings = client.get("/stocks/holdings").json()
            line = client.get("/stocks/vti/pnl").json()

        assert (holdings["account"]["put_in_chf"], holdings["stocks"][0]["cost_chf"], holdings["unanswered"]) == (900.0, 900.0, False)
        assert (line["status"], line["unanswered"]) == ("ok", True)
        assert [(p["date"], p["worth_chf"]) for p in line["points"]] == [("2026-01-31", 990.0), (line["points"][-1]["date"], 2000.0)]

    @freeze_time("2026-04-15")
    def test_a_rate_the_site_does_not_publish_is_not_blamed_on_a_source_that_did_not_answer(self, client, dollar_account):
        with rate_site(usd_in_chf(0.9, "2026-03-02")):
            holdings = client.get("/stocks/holdings").json()

        assert (holdings["account"]["put_in_chf"], holdings["stocks"][0]["cost_chf"], holdings["unanswered"]) == (None, None, False)

    @freeze_time("2026-04-15")
    def test_the_next_load_asks_again_and_shows_the_figures(self, client, dollar_account):
        with rate_site('{"message": "under maintenance"}'):
            before = client.get("/stocks/holdings").json()
        with rate_site(usd_in_chf(0.9, "2026-01-05")):
            after = client.get("/stocks/holdings").json()

        assert (before["account"]["put_in_chf"], before["stocks"][0]["cost_chf"], before["unanswered"]) == (None, None, True)
        assert (after["account"]["put_in_chf"], after["stocks"][0]["cost_chf"], after["unanswered"]) == (900.0, 900.0, False)

    @freeze_time("2026-04-15")
    def test_an_account_in_francs_asks_no_rate_site_and_is_never_unanswered(self, client, repo):
        store(repo, cash("2026-01-05", 1000.0), nav("2026-01-30", 1100.0), trade("2026-01-05", "VTI", 10, 100.0, fx=1.0))

        with rate_site_down() as asked:
            body = client.get("/stocks/holdings").json()
            line = client.get("/stocks/pnl").json()

        assert (body["account"]["put_in_chf"], body["stocks"][0]["cost_chf"], body["unanswered"]) == (1000.0, 1000.0, False)
        assert (line["status"], line["unanswered"]) == ("ok", False)
        asked.assert_not_called()

    def test_a_buy_without_a_rate_leaves_the_stocks_cost_unknown_not_zero(self, repo):
        store(repo, nav("2026-01-30", 1100.0, currency="USD"), trade("2026-01-05", "VTI", 10, 100.0),
              trade("2026-02-02", "VTI", 10, 120.0, fx=0.8))
        (vti,) = stock_positions([{**VTI_NOW, "quantity": 20.0}], load_account(repo, Rates({"USD": {"2026-02": 0.5}})))

        assert vti["cost_chf"] is None

    def test_a_stock_sold_out_and_bought_again_has_a_cost_again(self, repo):
        store(repo, nav("2026-01-30", 1100.0, currency="USD"), trade("2026-01-05", "VTI", 10, 100.0),
              trade("2026-01-20", "VTI", -10, 110.0), trade("2026-02-02", "VTI", 10, 120.0, fx=0.8))
        (vti,) = stock_positions([{**VTI_NOW, "quantity": 10.0}], load_account(repo, Rates({"USD": {"2026-02": 0.5}})))

        assert vti["cost_chf"] == 480.0  # 1200 USD paid at 0.8 to the base, at 0.5 to CHF

    def test_a_month_whose_cost_is_unknown_is_left_out_of_the_line_though_its_worth_is_known(self, repo):
        class NoRateOnTheFirstBuy(Rates):
            def chf_rate(self, currency, day):
                return None if day == date(2026, 1, 5) else 0.5

        store(repo, nav("2026-01-30", 1100.0, currency="USD"), trade("2026-01-05", "VTI", 10, 100.0),
              trade("2026-02-05", "VTI", -10, 110.0), trade("2026-03-02", "VTI", 10, 120.0),
              close("2026-01-30", "VTI", 110.0), close("2026-03-30", "VTI", 125.0))
        account = load_account(repo, NoRateOnTheFirstBuy())

        assert [(m["month"], m["cost_chf"], m["worth_chf"]) for m in stock_months(account, "VTI", date(2026, 4, 15))] == [
            ("2026-03", 600.0, 625.0)]
