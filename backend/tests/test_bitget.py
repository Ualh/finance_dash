"""Bitget: every account the read-only key sees, valued in CHF, and the past it cannot give.

Bitget is mocked with answers shaped like its v2 API; every key, secret, passphrase and amount is made up.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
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
from backend.freshness import source_freshness
from backend.history import reconstruct
from backend.overview import build_overview
from backend.snapshots import monthly_history
from backend.sources import bitget
from backend.sync import engine

FAKE_KEY, FAKE_SECRET, FAKE_PASSPHRASE = "bg_fake_key", "fake-secret", "fake-passphrase"
USD_CHF = 0.9

ACCOUNTS = [
    {"accountType": "spot", "usdtBalance": "1000.5"},
    {"accountType": "funding", "usdtBalance": "1800"},
    {"accountType": "futures", "usdtBalance": "250"},
    {"accountType": "earn", "usdtBalance": "100"},
    {"accountType": "bots", "usdtBalance": "0"},
    {"accountType": "margin", "usdtBalance": "0"},
]
SPOT = [
    {"coin": "USDT", "available": "10", "limitAvailable": "0", "frozen": "0", "locked": "0", "uTime": "1"},
    {"coin": "SOL", "available": "1.5", "limitAvailable": "0", "frozen": "0.25", "locked": "0.25", "uTime": "1"},
    {"coin": "OBSCURE", "available": "5", "limitAvailable": "0", "frozen": "0", "locked": "0", "uTime": "1"},
    {"coin": "BTC", "available": "0.0000000004", "limitAvailable": "0", "frozen": "0", "locked": "0", "uTime": "1"},
    {"coin": "ETH", "available": "0", "limitAvailable": "0", "frozen": "0", "locked": "0", "uTime": "1"},
]
FUNDING = [
    {"coin": "ETH", "available": "0.5", "frozen": "0.1", "usdtValue": "1800"},
    {"coin": "BGB", "available": "0", "frozen": "0", "usdtValue": "0"},
]
TICKERS = [
    {"symbol": "SOLUSDT", "lastPr": "200"},
    {"symbol": "ETHUSDT", "lastPr": "3000"},
    {"symbol": "BTCUSDT", "lastPr": "60000"},
    {"symbol": "NOPRICEUSDT", "lastPr": "0"},
]
ANSWERS = {
    bitget.ACCOUNT_BALANCES: ACCOUNTS,
    bitget.COIN_ACCOUNTS["spot"]: SPOT,
    bitget.COIN_ACCOUNTS["funding"]: FUNDING,
    bitget.TICKERS: TICKERS,
}


class Answer:
    def __init__(self, body, status: int = 200) -> None:
        self._body, self.status_code = body, status

    def json(self):
        if self._body is None:
            raise ValueError("not JSON")
        return self._body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error", response=self)


def ok(data) -> Answer:
    return Answer({"code": "00000", "msg": "success", "data": data})


class MockFXClient:
    def fetch_rate(self, base, quote, valuation_date):
        return USD_CHF


@pytest.fixture(autouse=True)
def bitget_keys(monkeypatch):
    monkeypatch.setenv("BITGET_API_KEY", FAKE_KEY)
    monkeypatch.setenv("BITGET_API_SECRET", FAKE_SECRET)
    monkeypatch.setenv("BITGET_API_PASSPHRASE", FAKE_PASSPHRASE)


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


@pytest.fixture
def client(monkeypatch):
    with TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "test.db"
        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(db_path))
        app.state.repository = SQLiteRepository(db_path)
        app.state.repository.initialise_schema()
        with TestClient(app) as c:
            yield c


def bitget_says(answers: dict | None = None):
    """A `requests.get` that serves each Bitget path from `answers` (by default the made-up account)."""
    served = {**ANSWERS, **(answers or {})}

    def fake_get(url, headers=None, params=None, timeout=None):
        answer = served[url.removeprefix(bitget.BITGET_API_BASE)]
        return answer if isinstance(answer, Answer) else ok(answer)

    return patch("backend.sources.bitget.requests.get", side_effect=fake_get)


def lines(repo) -> dict[str, dict]:
    return {h["label"]: h for h in repo.list_holdings() if h["source"] == "bitget"}


class TestConfiguration:

    def test_it_needs_the_key_the_secret_and_the_passphrase(self, monkeypatch):
        assert bitget.is_configured()
        for name in ("BITGET_API_KEY", "BITGET_API_SECRET", "BITGET_API_PASSPHRASE"):
            monkeypatch.setenv(name, "  ")
            assert not bitget.is_configured()
            monkeypatch.setenv(name, "fake")

    def test_a_request_without_keys_is_refused_before_it_is_sent(self, monkeypatch):
        monkeypatch.delenv("BITGET_API_PASSPHRASE")
        with bitget_says() as get, pytest.raises(RuntimeError, match="BITGET_API_PASSPHRASE"):
            bitget.get_account_valuations()
        get.assert_not_called()


class TestRequests:

    def test_a_request_is_signed_with_the_timestamp_method_and_path_and_names_itself(self):
        with bitget_says() as get, freeze_time("2026-06-16 12:00:00"):
            bitget.get_account_valuations()

        sent = get.call_args.kwargs["headers"]
        signed = b"1781611200000GET/api/v2/account/all-account-balance"
        expected = base64.b64encode(hmac.new(FAKE_SECRET.encode(), signed, hashlib.sha256).digest()).decode()
        assert sent == {"ACCESS-KEY": FAKE_KEY, "ACCESS-SIGN": expected, "ACCESS-TIMESTAMP": "1781611200000",
                        "ACCESS-PASSPHRASE": FAKE_PASSPHRASE, "Content-Type": "application/json",
                        "User-Agent": "finance-dash"}

    def test_the_prices_are_read_without_keys_but_with_a_user_agent(self):
        with bitget_says() as get:
            bitget.get_tickers()

        assert get.call_args.kwargs["headers"] == {"User-Agent": "finance-dash"}

    def test_a_pair_with_no_price_is_left_out_of_the_tickers(self):
        with bitget_says():
            assert bitget.get_tickers() == {"SOLUSDT": 200.0, "ETHUSDT": 3000.0, "BTCUSDT": 60000.0}

    @pytest.mark.parametrize("code", sorted(bitget.KEY_REFUSED_CODES))
    def test_a_refused_key_is_told_apart_from_other_failures(self, code):
        refused = Answer({"code": code, "msg": "no", "data": None}, status=400)
        with bitget_says({bitget.ACCOUNT_BALANCES: refused}), pytest.raises(bitget.KeyRefused):
            bitget.get_account_valuations()

    def test_any_other_code_is_a_failure_even_when_the_http_answer_is_fine(self):
        busy = Answer({"code": "40015", "msg": "system error", "data": None})
        with bitget_says({bitget.ACCOUNT_BALANCES: busy}), pytest.raises(requests.HTTPError, match="40015"):
            bitget.get_account_valuations()

    def test_an_error_page_that_is_not_json_is_an_http_failure(self):
        with bitget_says({bitget.ACCOUNT_BALANCES: Answer(None, status=502)}), pytest.raises(requests.HTTPError):
            bitget.get_account_valuations()


class TestSync:

    def test_every_account_is_stored_spot_and_funding_by_coin_the_rest_as_bitget_values_them(self, repo):
        with bitget_says(), freeze_time("2026-06-16 12:00:00"):
            assert bitget.sync_bitget(repo, fx_client=MockFXClient()) == 5

        stored = lines(repo)
        assert {label: (h["value_chf"], h["native_amount"], h["native_currency"]) for label, h in stored.items()} == {
            "Bitget Spot USDT": (9.0, 10.0, "USDT"),
            "Bitget Spot SOL": (360.0, 2.0, "SOL"),      # free, in an order and locked: 2 SOL at 200 USDT
            "Bitget Funding ETH": (1620.0, 0.6, "ETH"),  # 0.6 ETH at 3000 USDT
            "Bitget Futures": (225.0, 250.0, "USDT"),
            "Bitget Earn": (90.0, 100.0, "USDT"),
        }
        assert all(h["source_type"] == "api" and h["asset_class"] == "crypto" for h in stored.values())

    def test_it_reads_each_coin_account_once_and_never_the_empty_accounts(self, repo):
        with bitget_says() as get:
            bitget.sync_bitget(repo, fx_client=MockFXClient())

        paths = [call.args[0].removeprefix(bitget.BITGET_API_BASE) for call in get.call_args_list]
        assert sorted(paths) == sorted(ANSWERS)

    def test_a_coin_no_pair_prices_is_named_in_the_log_and_left_out(self, repo, caplog):
        with bitget_says(), caplog.at_level(logging.WARNING):
            bitget.sync_bitget(repo, fx_client=MockFXClient())

        assert "Bitget spot coins no pair prices, left out: OBSCURE" in caplog.text
        assert not any("OBSCURE" in label for label in lines(repo))

    def test_the_lines_stored_before_are_replaced(self, repo):
        repo.upsert_holding("bitget", "api", "crypto", 5.0, "Bitget Bots", 5.0, "USDT")
        repo.upsert_holding("wise", "api", "cash", 7.0, "Wise CHF")

        with bitget_says():
            bitget.sync_bitget(repo, fx_client=MockFXClient())

        assert "Bitget Bots" not in lines(repo)
        assert [h["label"] for h in repo.list_holdings() if h["source"] == "wise"] == ["Wise CHF"]

    def test_an_account_holding_nothing_is_still_read_as_a_zero_line(self, repo):
        empty = {bitget.ACCOUNT_BALANCES: [{"accountType": "spot", "usdtBalance": "0"}], bitget.COIN_ACCOUNTS["spot"]: []}
        with bitget_says(empty):
            assert bitget.sync_bitget(repo, fx_client=MockFXClient()) == 1

        assert {label: h["value_chf"] for label, h in lines(repo).items()} == {"Bitget Spot": 0.0}

    def test_a_failed_read_leaves_what_was_stored(self, repo):
        repo.upsert_holding("bitget", "api", "crypto", 5.0, "Bitget Earn", 5.0, "USDT")

        with bitget_says({bitget.TICKERS: Answer(None, status=503)}), pytest.raises(requests.HTTPError):
            bitget.sync_bitget(repo, fx_client=MockFXClient())

        assert set(lines(repo)) == {"Bitget Earn"}


class TestSyncAll:

    def test_the_daily_sync_reads_bitget_and_records_it_under_crypto(self, client):
        repo = app.state.repository
        with bitget_says(), patch("backend.fx.service.FrankfurterClient", return_value=MockFXClient()):
            resp = client.post("/sync/all")

        assert resp.json() == {"ok": ["bitget"], "error": []}
        assert sum(h["value_chf"] for h in lines(repo).values()) == pytest.approx(2304.0)
        assert repo.get_last_sync_log("bitget")["status"] == "ok"
        assert source_freshness(repo)[0]["label"] == "Bitget"

    def test_without_keys_bitget_is_not_read(self, client, monkeypatch):
        monkeypatch.delenv("BITGET_API_KEY")
        with bitget_says() as get:
            resp = client.post("/sync/all")

        assert resp.json() == {"ok": [], "error": []}
        get.assert_not_called()

    def test_a_refused_key_is_reported_as_such_and_the_secrets_stay_out_of_the_log(self, client, caplog):
        refused = Answer({"code": "40037", "msg": "Apikey does not exist", "data": None}, status=400)
        with bitget_says({bitget.ACCOUNT_BALANCES: refused}), caplog.at_level(logging.INFO):
            resp = client.post("/sync/all")

        assert resp.status_code == 502
        log = app.state.repository.get_last_sync_log("bitget")
        assert (log["status"], log["message"]) == ("error", engine.KEY_REFUSED)
        assert all(secret not in caplog.text for secret in (FAKE_KEY, FAKE_SECRET, FAKE_PASSPHRASE))

    def test_an_unreachable_bitget_is_reported_as_no_connection(self, client):
        with patch("backend.sources.bitget.requests.get", side_effect=requests.ConnectionError("no route")):
            client.post("/sync/all")

        assert app.state.repository.get_last_sync_log("bitget")["message"] == engine.NO_CONNECTION


class TestPast:

    def test_the_past_before_the_first_read_is_a_gap_not_a_value(self, repo):
        with bitget_says(), freeze_time("2026-12-14 06:00:00"):
            bitget.sync_bitget(repo, fx_client=MockFXClient())
            repo.upsert_snapshot("2026-12-14", "bitget", 2304.0, 0.0, 0.0, 0.0, asset_class="crypto")

            bitget.refresh_past(repo)

        assert [(g["source"], g["start"], g["end"], g["reason"]) for g in repo.list_history_gaps()] == [
            ("bitget", None, "2026-12-13", reconstruct.BITGET_GAP)]
        assert [s for s in repo.list_snapshots() if s["reconstructed"]] == []

    def test_an_account_never_read_has_no_gap(self, repo):
        reconstruct.rebuild_bitget(repo, today=date(2026, 12, 14))

        assert repo.list_history_gaps() == []

    def test_the_dashboard_curve_says_bitget_is_missing_before_it_was_read(self, repo):
        repo.upsert_snapshot("2026-10-31", "binance", 100.0, 0.0, 100.0, 0.0, asset_class="crypto")
        repo.upsert_snapshot("2026-10-31", "total", 100.0, 0.0, 100.0, 0.0)
        repo.upsert_snapshot("2026-12-14", "bitget", 50.0, 0.0, 50.0, 0.0, asset_class="crypto")
        repo.replace_reconstruction([], [{"source": "bitget", "start": None, "end": "2026-12-13", "reason": "r"}],
                                    source="bitget")

        history = monthly_history(repo, 150.0, date(2026, 12, 14), "crypto")

        assert [(m["month"], m["missing"]) for m in history["months"]] == [
            ("2026-10", ["bitget"]), ("2026-11", ["bitget"]), ("2026-12", [])]

    def test_the_full_rebuild_keeps_the_gap_beside_the_other_accounts(self, repo):
        repo.upsert_snapshot("2026-12-14", "bitget", 50.0, 0.0, 50.0, 0.0, asset_class="crypto")
        repo.upsert_holding("bitget", "api", "crypto", 50.0, "Bitget Spot")

        summary = reconstruct.rebuild(repo, prices=object(), today=date(2026, 12, 14))

        assert "bitget: nothing reconstructed; gap start to 2026-12-13" in summary
        assert [g["source"] for g in repo.list_history_gaps()] == ["bitget"]

    def test_a_failure_to_note_the_gap_never_fails_the_sync(self, repo, caplog):
        with bitget_says(), patch("backend.sources.bitget.rebuild_bitget", side_effect=RuntimeError("boom")):
            assert bitget.sync_bitget(repo, fx_client=MockFXClient()) == 5

        assert "noting Bitget's missing past failed" in caplog.text


class TestOverview:

    def places(self, repo) -> None:
        repo.replace_crypto_places([
            {"key": "bitget", "kind": "exchange", "name": "Bitget", "access": "open", "holding": "held_unmeasured"},
            {"key": "bybit", "kind": "exchange", "name": "Bybit", "access": "open", "holding": "held_unmeasured"}])

    def not_connected(self, overview) -> list[str]:
        return [r["label"] for r in overview["not_connected"] if r["key"].startswith("place-")]

    def source(self, total) -> dict:
        return {"bitget": {"label": "Bitget", "total_chf": total, "asset_class": "crypto", "as_of": "2026-12-14",
                           "stale": False}}

    def test_bitget_is_not_connected_until_a_reading_of_it_is_stored(self, repo):
        self.places(repo)

        overview = build_overview(repo, self.source(None), 0.0, date(2026, 12, 14))

        assert self.not_connected(overview) == ["Bitget", "Bybit"]

    def test_once_read_bitget_is_an_asset_with_its_balance_and_only_the_other_exchange_is_not_connected(self, repo):
        self.places(repo)

        overview = build_overview(repo, self.source(2304.0), 2304.0, date(2026, 12, 14))

        assert [(a["source"], a["value_chf"], a["asset_class"]) for a in overview["assets"]] == [
            ("bitget", 2304.0, "crypto")]
        assert overview["assets"][0]["income_note"] == "Bitget's income cannot be worked out from what is stored."
        assert self.not_connected(overview) == ["Bybit"]

    def test_a_wallet_is_never_taken_for_a_read_exchange(self, repo):
        repo.replace_crypto_places([
            {"key": "bitget", "kind": "wallet", "name": "Bitget", "access": "open", "holding": "held_unmeasured"}])

        overview = build_overview(repo, self.source(2304.0), 2304.0, date(2026, 12, 14))

        assert self.not_connected(overview) == ["Bitget"]
