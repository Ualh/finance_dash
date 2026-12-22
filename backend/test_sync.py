from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
import requests
from fastapi.testclient import TestClient
from freezegun import freeze_time

from backend.api import app


@pytest.fixture
def client(monkeypatch):
    with TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "test.db"
        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(db_path))
        app.state.repository = _make_repo(db_path)
        with TestClient(app) as c:
            yield c


def _make_repo(db_path: Path):
    from backend.database import SQLiteRepository
    repo = SQLiteRepository(db_path)
    repo.initialise_schema()
    return repo


def _response(status: int) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    return response


def seed_holding(repo, source: str, source_type: str, asset_class: str, value_chf: float, label: str | None = None):
    repo.upsert_holding(source, source_type, asset_class, value_chf, label)


class TestSyncAll:

    def test_sync_writes_snapshot_per_source(self, client):
        repo = app.state.repository
        seed_holding(repo, "frankly", "api", "pension", 100_000)
        seed_holding(repo, "postfinance", "api", "cash", 10_000)

        with freeze_time("2026-06-16 08:00:00"):
            resp = client.post("/sync/all")

        assert resp.status_code == 200
        data = resp.json()
        # Manual sources have nothing to sync; they are still snapshotted.
        assert data == {"ok": [], "error": []}

        rows = repo._connection.execute(
            "SELECT snapshot_date, source, total_chf FROM nw_snapshots ORDER BY source"
        ).fetchall()
        snapshots = {r["source"]: r for r in rows}
        assert "frankly" in snapshots
        assert snapshots["frankly"]["total_chf"] == 100_000.0
        assert "postfinance" in snapshots
        assert snapshots["postfinance"]["total_chf"] == 10_000.0
        assert "total" in snapshots
        assert snapshots["total"]["total_chf"] == 110_000.0

    def test_second_call_same_day_is_idempotent(self, client):
        repo = app.state.repository
        seed_holding(repo, "frankly", "api", "pension", 100_000)
        with freeze_time("2026-06-16 08:00:00"):
            client.post("/sync/all")
            client.post("/sync/all")

        rows = repo._connection.execute(
            "SELECT COUNT(*) as cnt FROM nw_snapshots WHERE snapshot_date = '2026-06-16'"
        ).fetchall()
        assert rows[0]["cnt"] == 2

    def test_error_source_logged_without_blocking_others(self, client, monkeypatch):
        from backend.sync import engine

        def broken(repo):
            raise RuntimeError("API unreachable")

        monkeypatch.setattr(engine, "AUTOMATIC_SOURCES", [
            engine.AutomaticSource("alpha", lambda repo: True, broken),
            engine.AutomaticSource("beta", lambda repo: True, lambda repo: None),
            engine.AutomaticSource("gamma", lambda repo: False, broken),
        ])
        repo = app.state.repository

        with freeze_time("2026-06-16 08:00:00"):
            resp = client.post("/sync/all")

        assert resp.status_code == 200
        assert resp.json() == {"ok": ["beta"], "error": ["alpha"]}

        log = repo._connection.execute(
            "SELECT source, status, message FROM sync_log ORDER BY source"
        ).fetchall()
        statuses = {r["source"]: (r["status"], r["message"]) for r in log}
        assert statuses == {"alpha": ("error", "failed unexpectedly (see the app log)"), "beta": ("ok", "sync completed")}

    def test_sync_fails_when_every_source_fails(self, client, monkeypatch):
        """The timer's curl --fail exits non-zero, so systemd tries the sync again later that day."""
        from backend.sync import engine

        def offline(repo):
            raise requests.ConnectionError("Failed to resolve 'api.example.com'")

        monkeypatch.setattr(engine, "AUTOMATIC_SOURCES", [
            engine.AutomaticSource("alpha", lambda repo: True, offline),
            engine.AutomaticSource("beta", lambda repo: True, offline),
        ])

        resp = client.post("/sync/all")

        assert resp.status_code == 502
        assert resp.json() == {"ok": [], "error": ["alpha", "beta"]}

    @pytest.mark.parametrize("failure, reason", [
        (requests.ConnectionError("Failed to resolve 'api.binance.com'"), "could not connect (no network?)"),
        (requests.ConnectTimeout("connect timed out"), "took too long to answer"),
        (requests.HTTPError(response=_response(401)), "refused the API key"),
        (requests.HTTPError(response=_response(429)), "asked to slow down"),
        (requests.HTTPError(response=_response(503)), "had a problem on its side"),
        (requests.HTTPError("no response"), "failed unexpectedly (see the app log)"),
        (RuntimeError("signed https://api.binance.com/?signature=abc"), "failed unexpectedly (see the app log)"),
    ])
    def test_failed_sync_logs_a_plain_reason_not_the_raw_error(self, client, monkeypatch, failure, reason):
        from backend.sync import engine

        def broken(repo):
            raise failure

        monkeypatch.setattr(engine, "AUTOMATIC_SOURCES", [engine.AutomaticSource("alpha", lambda repo: True, broken)])
        repo = app.state.repository

        client.post("/sync/all")

        assert repo.get_last_sync_log("alpha")["message"] == reason

    def test_sync_writes_snapshot_for_manual_sources(self, client):
        repo = app.state.repository
        seed_holding(repo, "frankly", "manual", "pension", 80_000)
        seed_holding(repo, "csv_upload", "manual", "cash", 20_000)

        with freeze_time("2026-06-16 08:00:00"):
            client.post("/sync/all")

        snapshots = repo._connection.execute(
            "SELECT source, total_chf FROM nw_snapshots WHERE source != 'total'"
        ).fetchall()
        sources = {r["source"]: r["total_chf"] for r in snapshots}
        assert sources["frankly"] == 80_000.0
        assert sources["csv_upload"] == 20_000.0

    def test_dashboard_change_since_last_month(self, client):
        repo = app.state.repository
        seed_holding(repo, "frankly", "manual", "pension", 90_000)
        with freeze_time("2026-05-20 08:00:00"):
            client.post("/sync/all")

        seed_holding(repo, "frankly", "manual", "pension", 100_000)
        with freeze_time("2026-05-31 08:00:00"):
            client.post("/sync/all")

        with freeze_time("2026-06-16 08:00:00"):
            seed_holding(repo, "frankly", "manual", "pension", 120_000)
            client.post("/sync/all")
            d = client.get("/dashboard").json()

        assert d["total_chf"] == 120_000.0
        # Compared with the last snapshot of May, not with yesterday.
        assert d["change_since_last_month"] == {"amount_chf": 20_000.0, "since": "2026-05-31", "pct": 20.0, "left_out": []}
        assert d["history"] == [
            {"month": "2026-05", "date": "2026-05-31", "total_chf": 100_000.0, "reconstructed": False, "missing": [], "partly_unexplained": []},
            {"month": "2026-06", "date": "2026-06-16", "total_chf": 120_000.0, "reconstructed": False, "missing": [], "partly_unexplained": []},
        ]

    def test_dashboard_change_is_null_without_a_previous_month(self, client):
        repo = app.state.repository
        seed_holding(repo, "frankly", "manual", "pension", 100_000)
        with freeze_time("2026-06-16 08:00:00"):
            client.post("/sync/all")
            d = client.get("/dashboard").json()
        assert d["change_since_last_month"] is None
        assert [p["month"] for p in d["history"]] == ["2026-06"]


class TestDashboard:

    def test_dashboard_includes_sync_error_flag(self, client):
        repo = app.state.repository
        seed_holding(repo, "frankly", "api", "pension", 100_000)

        repo.log_sync_start("frankly", "2026-06-16T07:00:00")
        repo.log_sync_end("frankly", "error", "API unreachable", "2026-06-16T07:00:00")

        dash = client.get("/dashboard")
        assert dash.status_code == 200
        d = dash.json()
        assert d["sources"]["frankly"]["sync_error"] is True
        assert d["sources"]["frankly"]["last_sync"] is not None

    def test_dashboard_shows_a_plain_reason_for_an_older_raw_error(self, client):
        repo = app.state.repository
        seed_holding(repo, "frankly", "api", "pension", 100_000)
        repo.log_sync_start("frankly", "2026-12-10T06:01:00")
        repo.log_sync_end("frankly", "error", "HTTPSConnectionPool: url=/?signature=abc", "2026-12-10T06:01:00")

        source = client.get("/dashboard").json()["sources"]["frankly"]

        assert source["sync_message"] == "failed unexpectedly (see the app log)"

    def test_dashboard_last_sync_is_the_last_good_one(self, client):
        repo = app.state.repository
        with freeze_time("2026-12-09 06:01:30"):
            repo.log_sync_start("binance", "2026-12-09T06:01:00+00:00")
            repo.log_sync_end("binance", "ok", "sync completed", "2026-12-09T06:01:00+00:00")
        with freeze_time("2026-12-10 06:01:30"):
            repo.log_sync_start("binance", "2026-12-10T06:01:00+00:00")
            repo.log_sync_end("binance", "error", "could not connect (no network?)", "2026-12-10T06:01:00+00:00")

        d = client.get("/dashboard").json()

        assert d["last_sync_at"] == "2026-12-09T06:01:30+00:00"

class TestSettings:

    def test_get_setting_returns_default_when_missing(self, client):
        resp = client.get("/settings/display_currency")
        assert resp.status_code == 200
        data = resp.json()
        assert data["key"] == "display_currency"
        assert data["value"] is None

    def test_theme_setting_persists(self, client):
        resp = client.put("/settings/theme", json={"value": "dark"})
        assert resp.status_code == 200
        assert resp.json()["value"] == "dark"

        resp = client.get("/settings/theme")
        assert resp.status_code == 200
        assert resp.json()["value"] == "dark"

    def test_theme_setting_idempotent(self, client):
        client.put("/settings/theme", json={"value": "dark"})
        client.put("/settings/theme", json={"value": "dark"})
        resp = client.get("/settings/theme")
        assert resp.json()["value"] == "dark"


class TestManualHoldings:

    def test_list_holdings_empty(self, client):
        resp = client.get("/holdings")
        assert resp.status_code == 200
        assert resp.json()["holdings"] == []

    def test_list_holdings_returns_seeded(self, client):
        repo = app.state.repository
        seed_holding(repo, "frankly", "manual", "pension", 100_000, label="Pillar 3a")

        resp = client.get("/holdings")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["holdings"]) == 1
        assert data["holdings"][0]["value_chf"] == 100_000.0
        assert data["holdings"][0]["label"] == "Pillar 3a"

    def test_update_holding_value_returns_updated(self, client):
        repo = app.state.repository
        seed_holding(repo, "frankly", "manual", "pension", 100_000, label="Pillar 3a")
        h = repo.list_holdings()[0]

        resp = client.put(f"/holdings/{h['id']}", json={"value_chf": 120_000.0})
        assert resp.status_code == 200
        data = resp.json()
        assert data["holding"]["value_chf"] == 120_000.0

        row = repo.get_holding(h["id"])
        assert row["value_chf"] == 120_000.0

    def test_update_holds_no_duplicate(self, client):
        repo = app.state.repository
        seed_holding(repo, "frankly", "manual", "pension", 100_000, label="Pillar 3a")
        h = repo.list_holdings()[0]

        client.put(f"/holdings/{h['id']}", json={"value_chf": 120_000.0})
        rows = repo._connection.execute(
            "SELECT COUNT(*) as cnt FROM holdings WHERE source = 'frankly'"
        ).fetchone()
        assert rows["cnt"] == 1

    def test_update_nonexistent_holding_404(self, client):
        resp = client.put("/holdings/99999", json={"value_chf": 100.0})
        assert resp.status_code == 404

    def test_dashboard_reflects_updated_value(self, client):
        repo = app.state.repository
        seed_holding(repo, "frankly", "manual", "pension", 100_000, label="Pillar 3a")
        h = repo.list_holdings()[0]

        client.put(f"/holdings/{h['id']}", json={"value_chf": 150_000.0})

        dash = client.get("/dashboard")
        assert dash.status_code == 200
        assert dash.json()["total_chf"] == 150_000.0
