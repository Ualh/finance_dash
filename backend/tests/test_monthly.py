"""Per-source freshness, hidden sources, cash withdrawals, spending, and the curve."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient
from freezegun import freeze_time

from backend.api import app
from backend.config import AppConfig
from backend.database import SQLiteRepository

FIXTURES = Path(__file__).parent / "fixtures"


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


def upload_neon(client, name="2026_5_account_statements_neon.csv"):
    content = (FIXTURES / name).read_bytes()
    return client.post("/holdings/neon/upload", files={"file": (name, content, "text/csv")})


def add_manual(client, value, label="Frankly"):
    return client.post("/holdings", json={"label": label, "asset_class": "pension", "amount": value})


def add_wise_tx(ref, date, amount, detail_type="CARD"):
    repo().import_wise_transactions([{
        "reference_number": ref, "currency": "CHF", "date": date, "amount": amount,
        "amount_chf": amount, "detail_type": detail_type, "description": ref,
    }])


class TestFreshness:

    def test_nothing_is_listed_before_a_source_is_configured_or_entered(self, client):
        with freeze_time("2026-11-01 06:00:00"):
            data = client.get("/freshness").json()
        assert data["stale_after_days"] == 35
        assert data["stale"] == []
        assert data["sources"] == []
        assert data["actions"] == []

    def test_stored_neon_and_finpension_figures_are_not_listed(self, client):
        with freeze_time("2026-06-26 09:00:00"):
            upload_neon(client)
            client.post("/holdings/finpension", json={"value_chf": 40_000})
            add_manual(client, 100)
        with freeze_time("2026-11-01 06:00:00"):
            data = client.get("/freshness").json()
        assert [s["source"] for s in data["sources"]] == ["frankly"]
        assert data["stale"] == ["frankly"]
        assert data["actions"] == ["Update Frankly on the Update page"]

    def test_stale_threshold_is_35_days(self, client):
        with freeze_time("2026-10-01 06:00:00"):
            add_manual(client, 40_000)
        with freeze_time("2026-11-05 06:00:00"):
            entry = client.get("/freshness").json()["sources"][0]
        assert (entry["age_days"], entry["stale"]) == (35, False)
        assert (entry["kind"], entry["as_of"]) == ("manual", "2026-10-01")
        with freeze_time("2026-11-06 06:00:00"):
            entry = client.get("/freshness").json()["sources"][0]
        assert (entry["age_days"], entry["stale"]) == (36, True)

    def test_configured_automatic_source_is_listed_before_its_first_sync(self, client, monkeypatch):
        monkeypatch.setenv("BINANCE_API_KEY", "k")
        monkeypatch.setenv("BINANCE_API_SECRET", "s")
        with freeze_time("2026-11-01 06:00:00"):
            sources = client.get("/freshness").json()["sources"]
        binance = next(s for s in sources if s["source"] == "binance")
        assert binance["kind"] == "automatic"
        assert binance["stale"] is True

    def test_dashboard_sources_carry_freshness(self, client):
        with freeze_time("2026-10-01 06:00:00"):
            client.post("/holdings", json={"label": "UBS Fund", "asset_class": "etf", "amount": 5000})
        with freeze_time("2026-11-20 06:00:00"):
            sources = client.get("/dashboard").json()["sources"]
        assert sources["ubs_fund"]["label"] == "UBS Fund"
        assert sources["ubs_fund"]["stale"] is True
        assert sources["ubs_fund"]["total_chf"] == 5000.0
        assert list(sources) == ["ubs_fund"]


    def test_wise_row_carries_a_note_that_transactions_are_not_available(self, client):
        repo().replace_source_holdings("wise", "api", [{
            "label": "Wise CHF", "asset_class": "cash", "value_chf": 100.0,
            "native_amount": 100.0, "native_currency": "CHF"}])
        sources = client.get("/dashboard").json()["sources"]
        assert "not available through the API" in sources["wise"]["note"]
        assert "neon" not in sources

    def test_dashboard_shows_the_last_sync_and_no_neon_import(self, client):
        d = client.get("/dashboard").json()
        assert d["last_sync_at"] is None

        with freeze_time("2026-06-26 09:00:00"):
            upload_neon(client)
        repo().log_sync_start("binance", "2026-11-04T06:00:00+00:00")
        repo().log_sync_end("binance", "error", "API unreachable", "2026-11-04T06:00:00+00:00")
        repo().log_sync_start("wise", "2026-11-04T06:00:01+00:00")

        d = client.get("/dashboard").json()
        assert "last_neon_import_at" not in d
        # Only a sync that worked counts: a failed or running one says nothing about the figures.
        assert d["last_sync_at"] is None


class TestHiddenSources:
    """Neon and Finpension stay stored but are neither counted nor shown."""

    def seed(self, client):
        upload_neon(client)
        client.post("/holdings/finpension", json={"value_chf": 40_000})

    def test_they_are_left_out_of_the_total_the_rows_and_the_holdings_list(self, client):
        self.seed(client)
        add_manual(client, 1_000)
        d = client.get("/dashboard").json()
        assert d["total_chf"] == 1_000.0
        assert d["buckets"] == {"available": 0.0, "invested": 0.0, "locked": 1_000.0}
        assert list(d["sources"]) == ["frankly"]
        assert [h["source"] for h in client.get("/holdings").json()["holdings"]] == ["frankly"]

    def test_their_stored_rows_are_kept(self, client):
        self.seed(client)
        client.get("/dashboard")
        assert {h["source"] for h in repo().list_holdings()} == {"neon", "finpension"}
        assert repo().get_neon_transaction_count() > 0
        assert {"neon", "finpension"} <= {s["source"] for s in repo().list_snapshots()}

    @pytest.mark.parametrize("label", ["Neon", " finpension "])
    def test_a_hand_entry_under_a_hidden_name_is_refused_not_silently_hidden(self, client, label):
        resp = add_manual(client, 10, label)
        assert resp.status_code == 400
        assert repo().list_holdings() == []

    def test_dropping_them_is_not_a_loss_since_last_month(self, client):
        # November was recorded with Neon in the stored total, as the app did before they were hidden.
        with freeze_time("2026-11-30 06:00:00"):
            self.seed(client)
            add_manual(client, 1_000)
        with freeze_time("2026-12-01 06:00:00"):
            add_manual(client, 1_100)
            d = client.get("/dashboard").json()
        assert d["change_since_last_month"] == {"amount_chf": 100.0, "since": "2026-11-30", "pct": 10.0, "left_out": []}
        assert [p["total_chf"] for p in d["history"]] == [1_000.0, 1_100.0]

    def test_a_month_that_only_they_recorded_is_not_on_the_curve(self, client):
        with freeze_time("2026-10-25 06:00:00"):
            self.seed(client)
        with freeze_time("2026-12-01 06:00:00"):
            add_manual(client, 1_000)
            d = client.get("/dashboard").json()
        assert [p["month"] for p in d["history"]] == ["2026-12"]
        assert d["change_since_last_month"] is None

    def test_their_rebuilt_past_and_gaps_are_left_out(self, client):
        repo().replace_reconstruction(
            [{"date": "2026-09-30", "source": source, "total_chf": value, "available_chf": value,
              "invested_chf": 0.0, "locked_chf": 0.0} for source, value in [("neon", 700.0), ("wise", 300.0)]],
            [{"source": "neon", "start": None, "end": "2026-04-30", "reason": "no statement"}],
        )
        with freeze_time("2026-10-05 06:00:00"):
            d = client.get("/dashboard").json()
        assert [p["total_chf"] for p in d["history"]] == [300.0, 0]
        assert d["history_gaps"] == []

class TestCashWithdrawals:

    def test_record_list_and_delete(self, client):
        resp = client.post("/cash-withdrawals", json={"amount_chf": 200, "date": "2026-11-02", "note": "  market "})
        assert resp.status_code == 200
        w = resp.json()["withdrawal"]
        assert (w["amount_chf"], w["date"], w["note"]) == (200.0, "2026-11-02", "market")

        assert [x["id"] for x in client.get("/cash-withdrawals").json()["withdrawals"]] == [w["id"]]
        assert client.delete(f"/cash-withdrawals/{w['id']}").status_code == 200
        assert client.get("/cash-withdrawals").json()["withdrawals"] == []
        assert client.delete(f"/cash-withdrawals/{w['id']}").status_code == 404

    @pytest.mark.parametrize("body", [
        {"amount_chf": 0, "date": "2026-11-02"},
        {"amount_chf": -5, "date": "2026-11-02"},
        {"amount_chf": 20, "date": "not-a-date"},
    ])
    def test_invalid_input_is_rejected(self, client, body):
        assert client.post("/cash-withdrawals", json=body).status_code in (400, 422)

    def test_cash_does_not_change_net_worth(self, client):
        add_manual(client, 10_000)
        before = client.get("/dashboard").json()["total_chf"]
        client.post("/cash-withdrawals", json={"amount_chf": 300, "date": "2026-11-02"})
        assert client.get("/dashboard").json()["total_chf"] == before


class TestSpending:

    def spending(self, client, today="2026-05-31 12:00:00"):
        with freeze_time(today):
            return {m["month"]: m for m in client.get("/dashboard").json()["spending"]}

    def bank_line(self):
        """Money coming in: the bank feeds May without adding to its spending."""
        add_wise_tx("IN-0", "2026-05-01", 900.0, "DEPOSIT")

    def test_hidden_neon_statements_are_not_spending(self, client):
        upload_neon(client)
        assert self.spending(client) == {}
        assert repo().get_neon_transaction_count() > 0

    def test_no_month_is_reported_without_bank_data(self, client):
        client.post("/cash-withdrawals", json={"amount_chf": 200, "date": "2026-05-25"})
        assert self.spending(client) == {}

    def test_only_the_months_a_bank_feeds_are_returned_newest_first(self, client):
        add_wise_tx("CARD-1", "2026-05-10", -40.0)
        assert list(self.spending(client, "2026-06-03 12:00:00")) == ["2026-05"]
        add_wise_tx("CARD-2", "2026-06-01", -5.0)
        assert list(self.spending(client, "2026-06-03 12:00:00")) == ["2026-06", "2026-05"]

    def test_a_fed_month_with_nothing_spent_reads_zero(self, client):
        self.bank_line()
        may = self.spending(client)["2026-05"]
        assert (may["total_chf"], may["cash_chf"]) == (0.0, 0.0)

    def test_wise_debits_count_but_internal_moves_do_not(self, client):
        add_wise_tx("CARD-1", "2026-05-10", -40.0)
        add_wise_tx("CONV-1", "2026-05-11", -500.0, "CONVERSION")
        add_wise_tx("XBAL-1", "2026-05-12", -100.0, "OUTGOING_CROSS_BALANCE")
        add_wise_tx("IN-1", "2026-05-13", 900.0, "DEPOSIT")
        assert self.spending(client)["2026-05"]["total_chf"] == 40.0

    def test_cash_without_a_matching_bank_line_counts_as_spending(self, client):
        self.bank_line()
        client.post("/cash-withdrawals", json={"amount_chf": 200, "date": "2026-05-25"})
        may = self.spending(client)["2026-05"]
        assert (may["total_chf"], may["cash_chf"]) == (200.0, 200.0)

    def test_cash_matching_an_atm_debit_is_counted_once(self, client):
        client.post("/cash-withdrawals", json={"amount_chf": 200, "date": "2026-05-24", "note": "ATM"})
        add_wise_tx("ATM-1", "2026-05-25", -200.0)
        add_wise_tx("CARD-1", "2026-05-10", -40.0)
        may = self.spending(client)["2026-05"]
        assert may["total_chf"] == 240.0  # same as without the cash record
        assert may["cash_chf"] == 200.0

    def test_two_withdrawals_cannot_share_one_debit(self, client):
        add_wise_tx("ATM-1", "2026-05-25", -200.0)
        client.post("/cash-withdrawals", json={"amount_chf": 200, "date": "2026-05-25"})
        client.post("/cash-withdrawals", json={"amount_chf": 200, "date": "2026-05-26"})
        may = self.spending(client)["2026-05"]
        assert may["total_chf"] == 400.0
        assert may["cash_chf"] == 400.0


class TestCurveFollowsEveryChange:

    def test_manual_entry_writes_todays_snapshot(self, client):
        with freeze_time("2026-10-31 20:00:00"):
            add_manual(client, 40_000)
        with freeze_time("2026-11-01 08:00:00"):
            add_manual(client, 41_500)
            d = client.get("/dashboard").json()
        assert d["history"] == [
            {"month": "2026-10", "date": "2026-10-31", "total_chf": 40_000.0, "reconstructed": False, "missing": [], "partly_unexplained": []},
            {"month": "2026-11", "date": "2026-11-01", "total_chf": 41_500.0, "reconstructed": False, "missing": [], "partly_unexplained": []},
        ]
        assert d["change_since_last_month"]["amount_chf"] == 1_500.0

    def test_history_reaches_back_to_the_first_snapshot(self, client):
        for day, total in [("2022-01-28", 100.0), ("2024-06-30", 2_000.0), ("2026-10-31", 40_000.0)]:
            for source in ("frankly", "total"):
                repo().upsert_snapshot(day, source, total, total, 0.0, 0.0)
        with freeze_time("2026-11-20 08:00:00"):
            d = client.get("/dashboard").json()
        assert [p["month"] for p in d["history"]] == ["2022-01", "2024-06", "2026-10", "2026-11"]
        assert d["history"][0] == {"month": "2022-01", "date": "2022-01-28", "total_chf": 100.0, "reconstructed": False, "missing": [], "partly_unexplained": []}

    def test_neon_upload_writes_todays_snapshot(self, client):
        with freeze_time("2026-06-26 09:00:00"):
            upload_neon(client)
        snaps = [s for s in repo().list_snapshots() if s["source"] == "total"]
        assert snaps == [{"snapshot_date": "2026-06-26", "source": "total", "total_chf": 615.0, "reconstructed": False,
                          "asset_class": None}]

    def test_history_converts_to_display_currency(self, client):
        with freeze_time("2026-10-31 20:00:00"):
            add_manual(client, 40_000)
        repo().put_fx_rate("CHF", "USD", "2026-11-01", 1.25)
        with freeze_time("2026-11-01 08:00:00"):
            d = client.get("/dashboard?currency=USD").json()
        assert [p["total_chf"] for p in d["history"]] == [50_000.0, 50_000.0]
        assert d["change_since_last_month"]["amount_chf"] == 0.0


def test_existing_database_is_migrated(tmp_path):
    """The live database predates the Spaces flag and the Wise/cash tables."""
    import sqlite3

    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE neon_uploads (id INTEGER PRIMARY KEY, file_hash TEXT UNIQUE, filename TEXT, uploaded_at TEXT);
        CREATE TABLE neon_transactions (id INTEGER PRIMARY KEY, date TEXT, amount REAL, upload_id INTEGER);
        INSERT INTO neon_uploads VALUES (1, 'h', 'may.csv', '2026-06-25');
        INSERT INTO neon_transactions VALUES (1, '2026-05-02', -12.5, 1);
    """)
    conn.commit()
    conn.close()

    migrated = SQLiteRepository(db)
    migrated.initialise_schema()
    debits = migrated.list_bank_debits("2026-05-01", "2026-05-31", frozenset())
    assert debits == [{"source": "neon", "date": "2026-05-02", "amount_chf": -12.5}]
    assert migrated.list_cash_withdrawals() == []
