"""The Rich Dad Poor Dad view: what each asset pays, what goes out, and never a figure the data cannot back."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient
from freezegun import freeze_time

from backend.api import app
from backend.config import AppConfig
from backend.database import SQLiteRepository
from backend.history.ibkr import statement_records
from backend.income import binance_rewards, ibkr_payouts, wise_interest, window
from backend.overview import build_overview
from backend.tests.flex_reports import cash, nav, report

TODAY = date(2026, 12, 14)


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


def reward(repo: SQLiteRepository, record: str, day: str, asset: str, amount: str, info: str = "Flexible") -> None:
    repo.save_history_batch("binance", "dividends", [
        {"record_id": record, "occurred_at": f"{day}T12:00:00+00:00",
         "payload": json.dumps({"asset": asset, "amount": amount, "enInfo": info})}])


def month_end_of(repo: SQLiteRepository, asset: str, month: str, quantity: float, worth: float | None) -> None:
    repo.replace_coin_history([], [*repo.list_all_coin_months(),
                                   {"asset": asset, "month": month, "quantity": quantity, "cost_chf": 0.0,
                                    "worth_chf": worth}])


def wise_line(repo: SQLiteRepository, ref: str, day: str, amount: float, detail_type: str = "CARD_PAYMENT") -> None:
    repo.import_wise_transactions([{"reference_number": ref, "currency": "CHF", "date": day, "amount": amount,
                                    "amount_chf": amount, "detail_type": detail_type, "description": ref}])


def ibkr(repo: SQLiteRepository, *rows: str) -> None:
    for dataset, records in statement_records(ET.fromstring(report(rows))).items():
        repo.save_history_batch("ibkr", dataset, records)


def source(label: str, total: float | None, asset_class: str = "cash", **extra) -> dict:
    return {"label": label, "total_chf": total, "asset_class": asset_class, "as_of": "2026-12-10", "stale": False, **extra}


class TestWindow:

    def test_it_is_the_twelve_full_months_before_this_one(self):
        months = window(TODAY)
        assert months[0] == "2025-12" and months[-1] == "2026-11" and len(months) == 12

    def test_it_crosses_a_year_start(self):
        assert window(date(2026, 1, 20))[-1] == "2025-12"


class TestBinanceRewards:

    def test_rewards_are_valued_at_their_month_end_price_and_averaged_over_the_months_read(self, repo):
        reward(repo, "0", "2026-08-10", "SOL", "5")  # the month the record starts in: only partly on record
        reward(repo, "1", "2026-09-10", "SOL", "2")
        reward(repo, "2", "2026-10-10", "SOL", "1")
        month_end_of(repo, "SOL", "2026-08", 10, 900.0)
        month_end_of(repo, "SOL", "2026-09", 10, 1000.0)  # 100 CHF a coin
        month_end_of(repo, "SOL", "2026-10", 10, 1500.0)  # 150 CHF a coin

        income = binance_rewards(repo, TODAY)

        # The first flow is in August: Sep, Oct and Nov are the months read. 2 x 100 + 1 x 150 over 3.
        assert (income.months, income.per_month_chf) == (3, pytest.approx(116.67))
        assert income.note is None

    def test_a_coin_no_month_end_prices_is_valued_at_today_s_price(self, repo):
        reward(repo, "0", "2026-10-02", "ADA", "1")
        reward(repo, "1", "2026-11-10", "ADA", "30")
        repo.replace_coin_balances([{"asset": "ADA", "quantity": 100.0, "value_chf": 50.0}])

        assert binance_rewards(repo, TODAY).per_month_chf == 15.0  # October is only partly on record: Nov alone

    def test_a_reward_no_price_reaches_is_left_out_and_said_so(self, repo):
        reward(repo, "0", "2026-10-02", "GONE", "1")
        reward(repo, "1", "2026-11-10", "GONE", "30")

        income = binance_rewards(repo, TODAY)

        assert income.per_month_chf == 0.0
        assert income.note == "Left out: 1 reward no price could value."

    def test_rewards_outside_the_window_and_dual_investment_payouts_do_not_count(self, repo):
        reward(repo, "1", "2024-01-10", "SOL", "5")
        reward(repo, "2", "2026-11-10", "SOL", "5", info="Dual Investment")
        repo.replace_coin_balances([{"asset": "SOL", "quantity": 10.0, "value_chf": 1000.0}])

        assert binance_rewards(repo, TODAY).per_month_chf == 0.0

    def test_no_stored_history_is_unknown_not_zero(self, repo):
        assert binance_rewards(repo, TODAY) is None

    def test_a_history_that_starts_this_month_has_no_full_month_to_average(self, repo):
        reward(repo, "1", "2026-12-02", "SOL", "1")
        assert binance_rewards(repo, TODAY) is None


class TestWiseInterest:

    def test_interest_is_averaged_over_the_months_with_a_stored_statement_line(self, repo):
        wise_line(repo, "a", "2026-09-30", 4.0, "BALANCE_INTEREST")
        wise_line(repo, "b", "2026-10-31", 6.0, "BALANCE_INTEREST")
        wise_line(repo, "c", "2026-10-12", -20.0)

        income = wise_interest(repo, TODAY)

        assert (income.months, income.per_month_chf) == (2, 5.0)
        assert income.note is not None

    def test_no_stored_statement_means_unknown_interest(self, repo):
        assert wise_interest(repo, TODAY) is None

    def test_statement_lines_without_interest_mean_none_was_paid(self, repo):
        wise_line(repo, "c", "2026-10-12", -20.0)
        assert wise_interest(repo, TODAY).per_month_chf == 0.0


class TestIbkrPayouts:

    def test_dividends_and_interest_less_withholding_tax_are_averaged_since_the_account_opened(self, repo):
        ibkr(repo,
             nav("2026-09-15", 1000.0), nav("2026-11-30", 1000.0),
             cash("2026-10-05", 30.0, kind="Dividends", tid="d1"),
             cash("2026-10-05", -10.0, kind="Withholding Tax", tid="w1"),
             cash("2026-11-03", 1.5, kind="Broker Interest Received", tid="i1"),
             cash("2026-10-01", 500.0, tid="dep"))

        income = ibkr_payouts(repo, TODAY)

        assert (income.months, income.per_month_chf) == (2, pytest.approx(10.75))  # Oct and Nov: Sep is the opening month

    def test_an_account_in_another_currency_counts_at_the_latest_stored_rate(self, repo):
        ibkr(repo, nav("2026-09-15", 1000.0, currency="USD"), cash("2026-10-05", 30.0, kind="Dividends", currency="USD"))
        repo.put_fx_rate("USD", "CHF", "2026-12-01", 0.8)

        assert ibkr_payouts(repo, TODAY).per_month_chf == 12.0

    def test_an_account_in_another_currency_with_no_stored_rate_is_unknown(self, repo):
        ibkr(repo, nav("2026-09-15", 1000.0, currency="USD"), cash("2026-10-05", 30.0, kind="Dividends", currency="USD"))
        assert ibkr_payouts(repo, TODAY) is None

    def test_no_stored_account_is_unknown(self, repo):
        assert ibkr_payouts(repo, TODAY) is None

    def test_an_account_opened_this_month_has_no_full_month(self, repo):
        ibkr(repo, nav("2026-12-02", 1000.0))
        assert ibkr_payouts(repo, TODAY) is None


class TestOverview:

    def test_an_empty_app_knows_nothing_and_names_what_it_does_not_read(self, repo):
        overview = build_overview(repo, {}, 0.0, TODAY)

        assert overview["assets"] == []
        assert overview["passive_income"] == {"per_month_chf": None, "complete": False,
                                              "left_out": ["Interactive Brokers", "Frankly pillar 3a", "UBS fund"]}
        assert overview["spending"] == {"per_month_chf": None, "month": None}
        assert overview["coverage"] == {"pct": None, "gap_chf": None}
        assert [n["label"] for n in overview["not_connected"]] == ["Interactive Brokers", "Frankly pillar 3a", "UBS fund"]

    def test_a_typed_in_holding_has_a_value_and_no_known_income(self, repo):
        overview = build_overview(repo, {"frankly": source("Frankly", 5000.0, "pension", kind="manual")}, 5000.0, TODAY)

        [asset] = overview["assets"]
        assert (asset["value_chf"], asset["income"]) == (5000.0, None)
        assert asset["income_note"] == "It is not tracked for a holding typed in by hand."
        assert "Frankly pillar 3a" not in [n["label"] for n in overview["not_connected"]]

    def test_a_holding_named_like_an_expected_one_is_matched_by_word_only(self, repo):
        overview = build_overview(repo, {"hubspot": source("Hubs UBSX", 100.0, "other")}, 100.0, TODAY)
        assert "UBS fund" in [n["label"] for n in overview["not_connected"]]

    def test_ibkr_stops_being_not_connected_once_it_is_a_shown_source(self, repo):
        overview = build_overview(repo, {"ibkr": source("IBKR", 9000.0, "stock", kind="automatic")}, 9000.0, TODAY)

        assert "Interactive Brokers" not in [n["label"] for n in overview["not_connected"]]
        assert overview["assets"][0]["income_note"] == "IBKR's income cannot be worked out from what is stored."

    def test_known_incomes_add_up_to_a_floor_while_anything_is_unread(self, repo):
        reward(repo, "0", "2026-10-02", "SOL", "0")  # the record opens in October: November is its one full month
        reward(repo, "1", "2026-11-10", "SOL", "2")
        month_end_of(repo, "SOL", "2026-11", 10, 1000.0)
        sources = {"binance": source("Binance", 4000.0, "crypto", kind="automatic"),
                   "wise": source("Wise", 800.0, kind="automatic")}

        overview = build_overview(repo, sources, 4800.0, TODAY)

        assert overview["passive_income"]["per_month_chf"] == 200.0
        assert overview["passive_income"]["complete"] is False
        assert "Wise" in overview["passive_income"]["left_out"]
        assert overview["assets_chf"] == 4800.0

    def test_typed_in_holdings_keep_the_income_a_floor_even_beside_a_read_account(self, repo):
        ibkr(repo, nav("2026-09-15", 1000.0), cash("2026-10-05", 30.0, kind="Dividends", tid="d1"))
        sources = {"ibkr": source("IBKR", 1000.0, "stock", kind="automatic"),
                   "frankly": source("Frankly", 10.0, "pension", kind="manual"),
                   "ubs": source("UBS fund", 10.0, "etf", kind="manual")}

        overview = build_overview(repo, sources, 1020.0, TODAY)

        assert overview["passive_income"]["per_month_chf"] == 15.0
        assert overview["passive_income"]["complete"] is False
        assert overview["passive_income"]["left_out"] == ["Frankly", "UBS fund"]

    def test_last_month_s_spending_against_the_income_gives_the_coverage(self, repo):
        reward(repo, "0", "2026-10-02", "SOL", "0")
        reward(repo, "1", "2026-11-10", "SOL", "2")
        month_end_of(repo, "SOL", "2026-11", 10, 1000.0)
        wise_line(repo, "a", "2026-11-12", -800.0)
        wise_line(repo, "b", "2026-12-03", -50.0)

        overview = build_overview(repo, {"binance": source("Binance", 4000.0, "crypto", kind="automatic")}, 4000.0, TODAY)

        assert overview["spending"] == {"per_month_chf": 800.0, "month": "2026-11"}
        assert overview["coverage"] == {"pct": 25.0, "gap_chf": 600.0}

    def test_a_month_no_bank_feeds_has_no_spending_even_when_this_month_does(self, repo):
        wise_line(repo, "b", "2026-12-03", -50.0)

        assert build_overview(repo, {}, 0.0, TODAY)["spending"]["per_month_chf"] is None

    def test_zero_spending_leaves_the_coverage_unknown(self, repo):
        reward(repo, "0", "2026-10-02", "SOL", "0")
        reward(repo, "1", "2026-11-10", "SOL", "2")
        month_end_of(repo, "SOL", "2026-11", 10, 1000.0)
        wise_line(repo, "a", "2026-11-12", 10.0)

        overview = build_overview(repo, {"binance": source("Binance", 4000.0, "crypto", kind="automatic")}, 4000.0, TODAY)

        assert overview["spending"]["per_month_chf"] == 0.0
        assert overview["coverage"] == {"pct": None, "gap_chf": 0.0}

    def test_income_above_spending_leaves_no_gap(self, repo):
        reward(repo, "0", "2026-10-02", "SOL", "0")
        reward(repo, "1", "2026-11-10", "SOL", "2")
        month_end_of(repo, "SOL", "2026-11", 10, 1000.0)
        wise_line(repo, "a", "2026-11-12", -50.0)

        overview = build_overview(repo, {"binance": source("Binance", 4000.0, "crypto", kind="automatic")}, 4000.0, TODAY)

        assert overview["coverage"] == {"pct": 400.0, "gap_chf": 0.0}

    def test_a_negative_holding_is_a_debt_and_not_an_asset(self, repo):
        sources = {"loan": source("Car loan", -7000.0, "loan", kind="manual"), "wise": source("Wise", 500.0)}

        overview = build_overview(repo, sources, -6500.0, TODAY)

        assert [a["label"] for a in overview["assets"]] == ["Wise"]
        assert overview["liabilities"]["debts"] == [{"source": "loan", "label": "Car loan", "owed_chf": 7000.0}]
        assert (overview["assets_chf"], overview["debts_chf"], overview["total_chf"]) == (500.0, 7000.0, -6500.0)
        assert overview["expenses"] == {"items": [], "per_month_chf": None}

    def test_entered_costs_are_listed_and_totalled_as_expenses(self, repo):
        repo.add_fixed_cost("Phone", 50.0)
        repo.add_fixed_cost("Groceries", 600.0)

        overview = build_overview(repo, {}, 0.0, TODAY)
        costs = overview["expenses"]

        assert overview["liabilities"] == {"debts": []}
        assert costs["items"] == [{"id": 1, "name": "Phone", "per_month_chf": 50.0},
                                  {"id": 2, "name": "Groceries", "per_month_chf": 600.0}]
        assert costs["per_month_chf"] == 650.0

    def test_passive_income_is_set_against_the_entered_costs_not_the_measured_spending(self, repo):
        reward(repo, "0", "2026-10-02", "SOL", "0")
        reward(repo, "1", "2026-11-10", "SOL", "2")
        month_end_of(repo, "SOL", "2026-11", 10, 1000.0)
        wise_line(repo, "a", "2026-11-12", -800.0)
        repo.add_fixed_cost("Rent", 1000.0)

        overview = build_overview(repo, {"binance": source("Binance", 4000.0, "crypto", kind="automatic")}, 4000.0, TODAY)

        assert overview["spending"] == {"per_month_chf": 800.0, "month": "2026-11"}
        assert overview["coverage"] == {"pct": 20.0, "gap_chf": 800.0}

    def test_entered_costs_give_a_coverage_even_when_no_bank_feeds_last_month(self, repo):
        reward(repo, "0", "2026-10-02", "SOL", "0")
        reward(repo, "1", "2026-11-10", "SOL", "2")
        month_end_of(repo, "SOL", "2026-11", 10, 1000.0)
        repo.add_fixed_cost("Rent", 1000.0)

        overview = build_overview(repo, {"binance": source("Binance", 4000.0, "crypto", kind="automatic")}, 4000.0, TODAY)

        assert overview["spending"]["per_month_chf"] is None
        assert overview["coverage"] == {"pct": 20.0, "gap_chf": 800.0}

    def test_wallets_and_exchanges_known_to_hold_something_are_listed_as_not_read(self, repo):
        repo.replace_crypto_places([
            {"key": "w1", "kind": "wallet", "name": "Old wallet", "access": "lost", "holding": "held_unmeasured"},
            {"key": "x1", "kind": "exchange", "name": "Kraken", "access": "open", "holding": "empty"}])

        rows = build_overview(repo, {}, 0.0, TODAY)["not_connected"]

        assert [(r["label"], r["note"]) for r in rows if r["key"].startswith("place-")] == [("Old wallet", "Access lost.")]

    def test_a_place_checked_and_found_to_hold_next_to_nothing_is_not_listed(self, repo):
        repo.replace_crypto_places([
            {"key": "w1", "kind": "wallet", "name": "Dust wallet", "access": "open", "holding": "negligible"},
            {"key": "w2", "kind": "wallet", "name": "Unread wallet", "access": "open", "holding": "held_unmeasured"}])

        overview = build_overview(repo, {}, 0.0, TODAY)

        assert [r["label"] for r in overview["not_connected"] if r["key"].startswith("place-")] == ["Unread wallet"]
        assert "Dust wallet" not in overview["passive_income"]["left_out"]


class TestOverviewEndpoint:

    @pytest.fixture
    def client(self, monkeypatch):
        with TemporaryDirectory() as tmp:
            monkeypatch.setattr("backend.api.load_config",
                                lambda: AppConfig(project_root=Path(tmp), database_file=Path(tmp) / "test.db"))
            with TestClient(app) as c:
                yield c

    def test_a_fresh_install_answers_with_nothing_known(self, client):
        with freeze_time("2026-12-14 09:00:00"):
            data = client.get("/overview").json()

        assert data["total_chf"] == 0
        assert data["passive_income"]["per_month_chf"] is None
        assert len(data["not_connected"]) == 3

    def test_amounts_follow_the_chosen_currency_and_nothing_else_does(self, client):
        client.post("/holdings", json={"label": "Frankly", "asset_class": "pension", "amount": 1000})
        client.post("/holdings", json={"label": "Car loan", "asset_class": "loan", "amount": -400})
        app.state.repository.put_fx_rate("CHF", "USD", "2026-12-14", 2.0)

        with freeze_time("2026-12-14 09:00:00"):
            data = client.get("/overview", params={"currency": "usd"}).json()

        assert data["_fx"]["currency"] == "USD"
        assert (data["assets_chf"], data["debts_chf"]) == (2000.0, 800.0)
        assert data["assets"][0]["value_chf"] == 2000.0
        assert data["passive_income"]["complete"] is False

    def test_entered_costs_follow_the_chosen_currency(self, client):
        client.post("/fixed-costs", json={"name": "Phone", "per_month_chf": 50})
        app.state.repository.put_fx_rate("CHF", "USD", "2026-12-14", 2.0)

        with freeze_time("2026-12-14 09:00:00"):
            costs = client.get("/overview", params={"currency": "usd"}).json()["expenses"]

        assert (costs["items"][0]["per_month_chf"], costs["per_month_chf"]) == (100.0, 100.0)


class TestFixedCostsEndpoint:

    @pytest.fixture
    def client(self, monkeypatch):
        with TemporaryDirectory() as tmp:
            monkeypatch.setattr("backend.api.load_config",
                                lambda: AppConfig(project_root=Path(tmp), database_file=Path(tmp) / "test.db"))
            with TestClient(app) as c:
                yield c

    def test_a_cost_can_be_added_changed_and_deleted(self, client):
        added = client.post("/fixed-costs", json={"name": "  Phone ", "per_month_chf": 49.999}).json()["fixed_cost"]
        assert added == {"id": added["id"], "name": "Phone", "per_month_chf": 50.0}

        changed = client.put(f"/fixed-costs/{added['id']}", json={"name": "Mobile plan", "per_month_chf": 45}).json()
        assert changed["fixed_cost"] == {"id": added["id"], "name": "Mobile plan", "per_month_chf": 45.0}
        assert client.get("/fixed-costs").json()["fixed_costs"] == [changed["fixed_cost"]]

        assert client.delete(f"/fixed-costs/{added['id']}").json() == {"deleted": added["id"]}
        assert client.get("/fixed-costs").json()["fixed_costs"] == []

    @pytest.mark.parametrize("body", [
        {"name": "", "per_month_chf": 50},
        {"name": "   ", "per_month_chf": 50},
        {"name": "Phone", "per_month_chf": 0},
        {"name": "Phone", "per_month_chf": -5},
    ])
    def test_a_cost_without_a_name_or_a_positive_amount_is_refused(self, client, body):
        assert client.post("/fixed-costs", json=body).status_code == 400
        assert client.get("/fixed-costs").json()["fixed_costs"] == []

    def test_a_refused_change_leaves_the_cost_as_it_was(self, client):
        cost = client.post("/fixed-costs", json={"name": "Phone", "per_month_chf": 50}).json()["fixed_cost"]

        assert client.put(f"/fixed-costs/{cost['id']}", json={"name": "Phone", "per_month_chf": 0}).status_code == 400
        assert client.get("/fixed-costs").json()["fixed_costs"] == [cost]

    def test_changing_or_deleting_a_cost_that_is_not_there_is_a_404(self, client):
        assert client.put("/fixed-costs/9", json={"name": "Phone", "per_month_chf": 50}).status_code == 404
        assert client.delete("/fixed-costs/9").status_code == 404
