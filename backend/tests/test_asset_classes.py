"""Each asset class on its own: the breakdown, its accounts, and its monthly history."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient
from freezegun import freeze_time

from backend.api import app
from backend.config import AppConfig
from backend.database import SQLiteRepository


@pytest.fixture
def client(monkeypatch):
    with TemporaryDirectory() as tmp:
        monkeypatch.setattr(
            "backend.api.load_config",
            lambda: AppConfig(project_root=Path(tmp), database_file=Path(tmp) / "test.db"),
        )
        repo = SQLiteRepository(Path(tmp) / "test.db")
        repo.initialise_schema()
        app.state.repository = repo
        with TestClient(app) as c:
            yield c


def repo() -> SQLiteRepository:
    return app.state.repository


def hold(client, label, asset_class, amount):
    resp = client.post("/holdings", json={"label": label, "asset_class": asset_class, "amount": amount})
    assert resp.status_code == 200


def view(dashboard, asset_class):
    return next(v for v in dashboard["classes"] if v["asset_class"] == asset_class)


def rebuilt(day, source, value, asset_class):
    return {"date": day, "source": source, "total_chf": value, "available_chf": 0.0, "invested_chf": value,
            "locked_chf": 0.0, "asset_class": asset_class}


class TestBreakdown:

    def test_each_class_totals_its_accounts_in_a_fixed_order(self, client):
        hold(client, "Frankly", "pension", 2_000)
        hold(client, "Ledger", "crypto", 500)
        hold(client, "Savings", "cash", 1_000)
        d = client.get("/dashboard").json()
        assert [(v["asset_class"], v["total_chf"]) for v in d["classes"]] == [
            ("cash", 1_000.0), ("crypto", 500.0), ("pension", 2_000.0)]
        assert sum(v["total_chf"] for v in d["classes"]) == d["total_chf"]
        assert {s: info["asset_class"] for s, info in d["sources"].items()} == {
            "frankly": "pension", "ledger": "crypto", "savings": "cash"}

    def test_hidden_sources_have_no_class_view(self, client):
        client.post("/holdings/finpension", json={"value_chf": 40_000})
        hold(client, "Ledger", "crypto", 500)
        d = client.get("/dashboard").json()
        assert [v["asset_class"] for v in d["classes"]] == ["crypto"]

    def test_an_account_with_nothing_yet_takes_the_class_its_holdings_always_are(self, client, monkeypatch):
        monkeypatch.setenv("BINANCE_API_KEY", "k")
        monkeypatch.setenv("BINANCE_API_SECRET", "s")
        hold(client, "Savings", "cash", 1_000)
        d = client.get("/dashboard").json()
        assert d["sources"]["binance"]["asset_class"] == "crypto"
        assert view(d, "crypto")["total_chf"] == 0.0

    def test_an_account_of_several_classes_counts_under_its_largest(self, client):
        repo().upsert_holding("broker", "manual", "cash", 100.0, label="Broker cash")
        repo().upsert_holding("broker", "manual", "stock", 900.0, label="Broker shares")
        d = client.get("/dashboard").json()
        assert [(v["asset_class"], v["total_chf"]) for v in d["classes"]] == [("stock", 1_000.0)]

    def test_class_views_convert_to_the_display_currency(self, client):
        with freeze_time("2026-10-31 20:00:00"):
            hold(client, "Ledger", "crypto", 400)
        repo().put_fx_rate("CHF", "USD", "2026-11-01", 1.25)
        with freeze_time("2026-11-01 08:00:00"):
            hold(client, "Ledger", "crypto", 500)
            crypto = view(client.get("/dashboard?currency=USD").json(), "crypto")
        assert crypto["total_chf"] == 625.0
        assert [p["total_chf"] for p in crypto["history"]] == [500.0, 625.0]
        assert crypto["change_since_last_month"]["amount_chf"] == 125.0


class TestClassStoredOnSnapshots:

    def test_each_account_row_stores_its_class_and_the_total_row_none(self, client):
        with freeze_time("2026-11-01 08:00:00"):
            hold(client, "Ledger", "crypto", 500)
            hold(client, "Savings", "cash", 1_000)
        classes = {s["source"]: s["asset_class"] for s in repo().list_snapshots()}
        assert classes == {"ledger": "crypto", "savings": "cash", "total": None}

    def test_rebuilt_points_store_their_class(self, client):
        repo().replace_reconstruction([rebuilt("2026-09-30", "binance", 300.0, "crypto")], [])
        assert [s["asset_class"] for s in repo().list_snapshots()] == ["crypto"]


class TestClassHistory:

    def test_a_class_curve_counts_only_its_accounts(self, client):
        with freeze_time("2026-10-31 20:00:00"):
            hold(client, "Ledger", "crypto", 400)
            hold(client, "Savings", "cash", 1_000)
        with freeze_time("2026-11-02 08:00:00"):
            hold(client, "Ledger", "crypto", 500)
            d = client.get("/dashboard").json()
        crypto, cash = view(d, "crypto"), view(d, "cash")
        assert [(p["month"], p["total_chf"]) for p in crypto["history"]] == [("2026-10", 400.0), ("2026-11", 500.0)]
        assert crypto["change_since_last_month"] == {"amount_chf": 100.0, "since": "2026-10-31", "pct": 25.0, "left_out": []}
        assert [p["total_chf"] for p in cash["history"]] == [1_000.0, 1_000.0]
        assert [p["total_chf"] for p in d["history"]] == [1_400.0, 1_500.0]

    def test_an_account_with_no_value_last_month_is_left_out_of_the_change(self, client):
        """Regression: four exchanges first read in December counted as new money since November."""
        with freeze_time("2026-11-30 20:00:00"):
            hold(client, "Ledger", "crypto", 400)
            hold(client, "Savings", "cash", 1_000)
        repo().replace_reconstruction([], [{"source": "kraken", "start": None, "end": None,
                                            "reason": "not read before", "kind": "unknown"}])
        with freeze_time("2026-12-02 08:00:00"):
            hold(client, "Ledger", "crypto", 300)
            hold(client, "Kraken", "crypto", 60)
            d = client.get("/dashboard").json()
        assert d["total_chf"] == 1_360.0
        assert d["history"][0]["missing"] == ["kraken"]
        assert d["change_since_last_month"] == {"amount_chf": -100.0, "since": "2026-11-30", "pct": -7.14,
                                                "left_out": ["kraken"]}
        assert view(d, "crypto")["change_since_last_month"] == {"amount_chf": -100.0, "since": "2026-11-30",
                                                                "pct": -25.0, "left_out": ["kraken"]}
        assert view(d, "cash")["change_since_last_month"]["left_out"] == []

    def test_an_account_emptied_since_last_month_counts_as_a_loss(self, client):
        with freeze_time("2026-11-30 20:00:00"):
            hold(client, "Ledger", "crypto", 400)
            hold(client, "Savings", "cash", 1_000)
        with freeze_time("2026-12-02 08:00:00"):
            repo().replace_source_holdings("ledger", "manual", [])
            d = client.get("/dashboard").json()
        assert d["total_chf"] == 1_000.0
        assert d["change_since_last_month"] == {"amount_chf": -400.0, "since": "2026-11-30", "pct": -28.57,
                                                "left_out": []}

    def test_a_class_curve_starts_when_the_class_is_first_held(self, client):
        with freeze_time("2026-09-30 20:00:00"):
            hold(client, "Savings", "cash", 1_000)
        with freeze_time("2026-10-31 20:00:00"):
            hold(client, "Ledger", "crypto", 400)
        with freeze_time("2026-11-02 08:00:00"):
            d = client.get("/dashboard").json()
        assert [p["month"] for p in view(d, "crypto")["history"]] == ["2026-10", "2026-11"]
        assert [p["month"] for p in view(d, "cash")["history"]] == ["2026-09", "2026-10", "2026-11"]

    def test_rebuilt_months_and_gaps_belong_to_their_class(self, client):
        repo().replace_reconstruction(
            [rebuilt("2026-08-31", "binance", 300.0, "crypto"), rebuilt("2026-09-30", "wise", 700.0, "cash")],
            [{"source": "binance", "start": "2026-09-01", "end": "2026-09-30", "reason": "missing activity"},
             {"source": "wise", "start": None, "end": "2026-08-31", "reason": "no feed"}],
        )
        with freeze_time("2026-10-05 06:00:00"):
            hold(client, "Ledger", "crypto", 450)
            d = client.get("/dashboard").json()
        crypto = view(d, "crypto")
        assert [(p["month"], p["total_chf"], p["reconstructed"]) for p in crypto["history"]] == [
            ("2026-08", 300.0, True), ("2026-09", None, False), ("2026-10", 450.0, False)]
        assert crypto["history"][1]["missing"] == ["binance"]
        assert [g["source"] for g in crypto["history_gaps"]] == ["binance"]
        assert crypto["history_gaps"][0]["label"] == "Binance"
        assert [g["source"] for g in d["history_gaps"]] == ["wise", "binance"]

    def test_a_row_stored_before_classes_counts_under_the_accounts_class_now(self, client):
        for source in ("ledger", "total"):
            repo().upsert_snapshot("2026-10-31", source, 400.0, 0.0, 400.0, 0.0)
        with freeze_time("2026-11-02 08:00:00"):
            hold(client, "Ledger", "crypto", 500)
            d = client.get("/dashboard").json()
        assert [p["total_chf"] for p in view(d, "crypto")["history"]] == [400.0, 500.0]

    def test_the_class_stored_on_a_row_wins_over_the_accounts_class_now(self, client):
        for source, asset_class in (("ledger", "cash"), ("total", None)):
            repo().upsert_snapshot("2026-10-31", source, 400.0, 400.0, 0.0, 0.0, asset_class=asset_class)
        with freeze_time("2026-11-02 08:00:00"):
            hold(client, "Ledger", "crypto", 500)
            d = client.get("/dashboard").json()
        assert [p["month"] for p in view(d, "crypto")["history"]] == ["2026-11"]
        assert view(d, "crypto")["change_since_last_month"] is None
