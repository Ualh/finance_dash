"""MEXC: the spot and futures accounts the read-only key sees, valued in CHF, over IPv4 and by GET only.

MEXC is mocked with answers shaped like its API; every key, secret and amount is made up.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import socket
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from fastapi.testclient import TestClient
from freezegun import freeze_time
from requests.adapters import HTTPAdapter

from backend.api import app
from backend.database import SQLiteRepository
from backend.freshness import source_freshness
from backend.history import reconstruct
from backend.overview import build_overview
from backend.snapshots import monthly_history
from backend.sources import mexc
from backend.sources.ipv4 import IPv4Adapter
from backend.sync import engine
from backend.tests import test_kucoin

FAKE_KEY, FAKE_SECRET = "mx0_fake_key", "fake-secret"
USD_CHF = 0.9
SPOT_HOST = "api.mexc.com"
FUTURES_HOST = "contract.mexc.com"

BALANCES = {"canTrade": True, "canWithdraw": True, "accountType": "SPOT", "permissions": ["SPOT"], "balances": [
    {"asset": "USDT", "free": "10", "locked": "0", "available": "10"},
    {"asset": "SOL", "free": "1.5", "locked": "0.5", "available": "1.5"},
    {"asset": "OBSCURE", "free": "5", "locked": "0", "available": "5"},
    {"asset": "BTC", "free": "0.0000000004", "locked": "0", "available": "0.0000000004"},
    {"asset": "ETH", "free": "0", "locked": "0", "available": "0"},
    {"asset": "DEGEN", "free": "100", "locked": "0", "available": "100"},
]}
PRICES = [
    {"symbol": "SOLUSDT", "price": "200"},
    {"symbol": "DEGENUSDT", "price": "0.01"},
    {"symbol": "BTCUSDT", "price": "60000"},
    {"symbol": "NOPRICEUSDT", "price": None},
    {"symbol": "ZEROUSDT", "price": "0"},
]


def futures_row(currency: str, equity: float) -> dict:
    return {"currency": currency, "equity": equity, "cashBalance": equity, "availableBalance": equity,
            "positionMargin": 0, "frozenBalance": 0, "unrealized": 0, "bonus": 0}


FUTURES = [futures_row("USDT", 250.0), futures_row("USDC", 0), futures_row("SOL", 0.5)]

ANSWERS = {
    (SPOT_HOST, mexc.ACCOUNT): BALANCES,
    (SPOT_HOST, mexc.TICKER_PRICES): PRICES,
    (FUTURES_HOST, mexc.FUTURES_ASSETS): {"success": True, "code": 0, "data": FUTURES},
}


class Answer:
    """A MEXC answer: a JSON body (None for a page that is not JSON) and an HTTP status."""

    def __init__(self, body, status: int = 200) -> None:
        self.body, self.status = body, status

    def response(self, request: requests.PreparedRequest) -> requests.Response:
        response = requests.Response()
        response.status_code = self.status
        response.url = request.url
        response._content = b"<html>bad gateway</html>" if self.body is None else json.dumps(self.body).encode()
        return response


class MockFXClient:
    def fetch_rate(self, base, quote, valuation_date):
        return USD_CHF


@pytest.fixture(autouse=True)
def mexc_keys(monkeypatch):
    monkeypatch.setenv("MEXC_API_KEY", FAKE_KEY)
    monkeypatch.setenv("MEXC_API_SECRET", FAKE_SECRET)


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


class Sent(list):
    """The requests MEXC's session sent, as prepared requests."""

    @property
    def paths(self) -> list[str]:
        return [urlsplit(request.url).path for request in self]


def mexc_says(answers: dict | None = None):
    """Serve each MEXC request from `answers` (by default the made-up account); yields what was sent."""
    served = {**ANSWERS, **(answers or {})}
    sent = Sent()

    def fake_send(adapter, request, **kwargs):
        sent.append(request)
        url = urlsplit(request.url)
        answer = served[(url.hostname, url.path)]
        return (answer if isinstance(answer, Answer) else Answer(answer)).response(request)

    return _Serving(patch.object(HTTPAdapter, "send", autospec=True, side_effect=fake_send), sent)


class _Serving:
    def __init__(self, patcher, sent: Sent) -> None:
        self.patcher, self.sent = patcher, sent

    def __enter__(self) -> Sent:
        self.patcher.start()
        return self.sent

    def __exit__(self, *exc) -> None:
        self.patcher.stop()


def lines(repo) -> dict[str, dict]:
    return {h["label"]: h for h in repo.list_holdings() if h["source"] == "mexc"}


def hex_signature(message: str) -> str:
    return hmac.new(FAKE_SECRET.encode(), message.encode(), hashlib.sha256).hexdigest()


class TestConfiguration:

    def test_it_needs_the_key_and_the_secret(self, monkeypatch):
        assert mexc.is_configured()
        for name in ("MEXC_API_KEY", "MEXC_API_SECRET"):
            monkeypatch.setenv(name, "  ")
            assert not mexc.is_configured()
            monkeypatch.setenv(name, "fake")

    def test_a_request_without_keys_is_refused_before_it_is_sent(self, monkeypatch):
        monkeypatch.delenv("MEXC_API_SECRET")
        with mexc_says() as sent, pytest.raises(RuntimeError, match="MEXC_API_SECRET"):
            mexc.get_account_quantities()
        assert sent == []


class TestRequests:

    def test_a_spot_request_is_signed_over_its_query_and_names_itself(self):
        with mexc_says() as sent, freeze_time("2026-06-16 12:00:00"):
            mexc.get_account_quantities()

        spot = sent[0]
        url = urlsplit(spot.url)
        assert url.path == "/api/v3/account"
        query = parse_qs(url.query)
        assert query["timestamp"] == ["1781611200000"] and query["recvWindow"] == ["10000"]
        assert url.query == f"timestamp=1781611200000&recvWindow=10000&signature={hex_signature('timestamp=1781611200000&recvWindow=10000')}"
        assert {name: spot.headers[name] for name in ("X-MEXC-APIKEY", "User-Agent")} == {
            "X-MEXC-APIKEY": FAKE_KEY, "User-Agent": "finance-dash"}
        assert FAKE_SECRET not in spot.url and FAKE_SECRET not in spot.headers.values()

    def test_a_futures_request_is_signed_over_the_key_and_the_time(self):
        with mexc_says() as sent, freeze_time("2026-06-16 12:00:00"):
            mexc.get_account_quantities()

        futures = sent[1]
        assert urlsplit(futures.url).path == "/api/v1/private/account/assets"
        assert {name: futures.headers[name] for name in ("ApiKey", "Request-Time", "Signature", "User-Agent")} == {
            "ApiKey": FAKE_KEY, "Request-Time": "1781611200000",
            "Signature": hex_signature(f"{FAKE_KEY}1781611200000"), "User-Agent": "finance-dash"}
        assert FAKE_SECRET not in futures.headers.values()

    def test_the_prices_are_read_without_keys_but_with_a_user_agent(self):
        with mexc_says() as sent:
            mexc.get_tickers()

        assert sent[0].headers["User-Agent"] == "finance-dash"
        assert not {"X-MEXC-APIKEY", "ApiKey", "Signature"} & set(sent[0].headers)
        assert urlsplit(sent[0].url).query == ""

    def test_a_pair_with_no_price_is_left_out_of_the_tickers(self):
        with mexc_says():
            assert mexc.get_tickers() == {"SOLUSDT": 200.0, "DEGENUSDT": 0.01, "BTCUSDT": 60000.0}

    @pytest.mark.parametrize("code", sorted(mexc.SPOT_KEY_REFUSED_CODES))
    def test_a_refused_spot_key_is_told_apart_from_other_failures(self, code):
        refused = Answer({"code": int(code), "msg": "no"}, status=400)
        with mexc_says({(SPOT_HOST, mexc.ACCOUNT): refused}), pytest.raises(mexc.KeyRefused):
            mexc.get_account_quantities()

    @pytest.mark.parametrize("code", sorted(mexc.FUTURES_KEY_REFUSED_CODES))
    def test_a_refused_futures_key_is_told_apart_even_though_mexc_answers_http_200(self, code):
        refused = Answer({"success": False, "code": int(code), "message": "Confirming signature failed"})
        with mexc_says({(FUTURES_HOST, mexc.FUTURES_ASSETS): refused}), pytest.raises(mexc.KeyRefused):
            mexc.get_account_quantities()

    def test_any_other_spot_code_is_a_failure_even_when_the_http_answer_is_fine(self):
        busy = Answer({"code": 700003, "msg": "Timestamp outside of the recvWindow"})
        with mexc_says({(SPOT_HOST, mexc.ACCOUNT): busy}), pytest.raises(requests.HTTPError, match="700003"):
            mexc.get_account_quantities()

    def test_a_futures_answer_that_is_not_a_success_is_a_failure(self):
        failed = Answer({"success": False, "code": 500, "message": "Internal error. Please try again."})
        with mexc_says({(FUTURES_HOST, mexc.FUTURES_ASSETS): failed}), pytest.raises(requests.HTTPError, match="500"):
            mexc.get_account_quantities()

    def test_a_futures_answer_that_is_not_an_object_is_a_failure(self):
        with mexc_says({(FUTURES_HOST, mexc.FUTURES_ASSETS): Answer([])}), pytest.raises(requests.HTTPError, match="none"):
            mexc.get_account_quantities()

    @pytest.mark.parametrize("host_and_path", [(SPOT_HOST, mexc.ACCOUNT), (FUTURES_HOST, mexc.FUTURES_ASSETS)])
    def test_an_error_page_that_is_not_json_is_an_http_failure(self, host_and_path):
        with mexc_says({host_and_path: Answer(None, status=502)}), pytest.raises(requests.HTTPError):
            mexc.get_account_quantities()


class TestReadOnly:

    def test_a_whole_sync_sends_only_get_requests_to_read_paths(self, repo):
        with mexc_says() as sent:
            mexc.sync_mexc(repo, fx_client=MockFXClient())

        assert {request.method for request in sent} == {"GET"}
        assert set(sent.paths) == mexc.READ_ONLY_PATHS - {mexc.KLINES}  # the klines are read for the past only
        assert not any(word in path.lower() for path in sent.paths for word in ("order", "transfer", "withdraw"))

    def test_no_path_that_moves_money_is_a_read_path(self):
        assert not any(word in path.lower() for path in mexc.READ_ONLY_PATHS
                       for word in ("order", "transfer", "withdraw", "deposit", "sub-", "capital"))

    @pytest.mark.parametrize("path", ["/api/v3/order", "/api/v3/capital/transfer", "/api/v3/capital/withdraw",
                                      "/api/v1/private/order/submit"])
    def test_a_path_that_is_not_a_read_path_is_never_sent(self, path):
        with mexc_says() as sent, pytest.raises(ValueError, match="not a path"):
            mexc._get(mexc.MEXC_API_BASE, path, {})
        assert sent == []


class TestMonthCloses:

    AUGUST_TO_DECEMBER = [  # MEXC's monthly klines: open time, open, high, low, close, volume, close time, quote volume
        [1785542400000, "1", "1", "1", "230.4", "1", 1788134400000, "1"],
        [1788220800000, "1", "1", "1", "300.9", "1", 1790812800000, "1"],
        [1790812800000, "1", "1", "1", "236.9", "1", 1793404800000, "1"],
        [1793491200000, "1", "1", "1", "183.2", "1", 1796083200000, "1"],
        [1796083200000, "1", "1", "1", "164.0", "1", 1798675200000, "1"],
    ]

    def test_the_close_of_each_month_that_has_ended_is_read_without_the_key(self):
        with mexc_says({(SPOT_HOST, mexc.KLINES): Answer(self.AUGUST_TO_DECEMBER)}) as sent, \
                freeze_time("2026-12-22 09:00:00"):
            closes = mexc.get_month_closes("TAO")

        assert closes == {"2026-08": 230.4, "2026-09": 300.9, "2026-10": 236.9, "2026-11": 183.2}  # December has not ended
        assert [(request.method, urlsplit(request.url).path, urlsplit(request.url).query) for request in sent] == [
            ("GET", mexc.KLINES, "symbol=TAOUSDT&interval=1M&limit=500")]
        assert not {"X-MEXC-APIKEY", "ApiKey", "Signature"} & set(sent[0].headers)
        assert sent[0].headers["User-Agent"] == "finance-dash"

    def test_a_pair_mexc_does_not_list_has_no_closes(self):
        unknown = Answer({"msg": "Invalid symbol.", "code": -1121}, status=400)
        with mexc_says({(SPOT_HOST, mexc.KLINES): unknown}):
            assert mexc.get_month_closes("NOPE") == {}

    @pytest.mark.parametrize("answer", [Answer(None, status=502), Answer({"code": 700003, "msg": "busy"}),
                                        Answer({"code": -1100, "msg": "Illegal characters"}, status=400),
                                        Answer([], status=429)])
    def test_any_other_failure_to_read_the_closes_is_raised(self, answer):
        with mexc_says({(SPOT_HOST, mexc.KLINES): answer}), pytest.raises(requests.HTTPError):
            mexc.get_month_closes("TAO")

    def test_the_klines_are_a_read_path_and_name_no_order_transfer_or_withdrawal(self):
        assert mexc.KLINES in mexc.READ_ONLY_PATHS and mexc.KLINES == "/api/v3/klines"


class TestIPv4:

    def test_the_mexc_session_never_connects_over_ipv6_even_when_the_resolver_lists_it_first(self):
        session = requests.Session()
        session.mount("http://", type(mexc._SESSION.get_adapter("https://api.mexc.com/"))())

        families = test_kucoin.TestIPv4().served_over(session, [
            (socket.AF_INET6, lambda port: ("::1", port, 0, 0)), (socket.AF_INET, lambda port: ("127.0.0.1", port))])

        assert families == [socket.AF_INET]

    @pytest.mark.parametrize("url", ["https://api.mexc.com/api/v3/account",
                                     "https://contract.mexc.com/api/v1/private/account/assets"])
    def test_the_mexc_session_uses_the_ipv4_adapter_for_both_hosts(self, url):
        assert isinstance(mexc._SESSION.get_adapter(url), IPv4Adapter)

    def test_other_sessions_are_left_as_they_were(self):
        assert not isinstance(requests.Session().get_adapter("https://api.bitget.com/"), IPv4Adapter)


class TestSync:

    def test_every_account_is_stored_coin_by_coin_valued_at_mexcs_prices(self, repo):
        with mexc_says(), freeze_time("2026-06-16 12:00:00"):
            assert mexc.sync_mexc(repo, fx_client=MockFXClient()) == 5

        stored = lines(repo)
        assert {label: (h["value_chf"], h["native_amount"], h["native_currency"]) for label, h in stored.items()} == {
            "MEXC Spot USDT": (9.0, 10.0, "USDT"),
            "MEXC Spot SOL": (360.0, 2.0, "SOL"),               # free and in an order: 2 SOL at 200 USDT
            "MEXC Spot DEGEN": (0.9, 100.0, "DEGEN"),
            "MEXC Futures USDT": (225.0, 250.0, "USDT"),
            "MEXC Futures SOL": (90.0, 0.5, "SOL"),             # futures equity is in the settlement coin
        }

    def test_the_stored_lines_are_crypto_read_by_api(self, repo):
        with mexc_says():
            mexc.sync_mexc(repo, fx_client=MockFXClient())

        assert all(h["source_type"] == "api" and h["asset_class"] == "crypto" for h in lines(repo).values())

    def test_it_reads_the_spot_account_the_futures_account_and_the_prices_once(self, repo):
        with mexc_says() as sent:
            mexc.sync_mexc(repo, fx_client=MockFXClient())

        assert sorted(f"{urlsplit(r.url).hostname}{urlsplit(r.url).path}" for r in sent) == [
            "api.mexc.com/api/v3/account", "api.mexc.com/api/v3/ticker/price",
            "contract.mexc.com/api/v1/private/account/assets"]

    def test_a_coin_no_pair_prices_is_named_in_the_log_and_left_out(self, repo, caplog):
        with mexc_says(), caplog.at_level(logging.WARNING):
            mexc.sync_mexc(repo, fx_client=MockFXClient())

        assert "MEXC Spot coins no pair prices, left out: OBSCURE" in caplog.text
        assert not any("OBSCURE" in label for label in lines(repo))

    def test_a_few_billionths_of_a_coin_is_not_held(self, repo):
        with mexc_says():
            mexc.sync_mexc(repo, fx_client=MockFXClient())

        assert not any(label.endswith(" BTC") for label in lines(repo))

    def test_the_lines_stored_before_are_replaced(self, repo):
        repo.upsert_holding("mexc", "api", "crypto", 5.0, "MEXC Spot OLD", 5.0, "USDT")
        repo.upsert_holding("wise", "api", "cash", 7.0, "Wise CHF")

        with mexc_says():
            mexc.sync_mexc(repo, fx_client=MockFXClient())

        assert "MEXC Spot OLD" not in lines(repo)
        assert [h["label"] for h in repo.list_holdings() if h["source"] == "wise"] == ["Wise CHF"]

    def test_an_account_holding_nothing_is_still_read_as_a_zero_line(self, repo):
        empty = {(SPOT_HOST, mexc.ACCOUNT): {"balances": []},
                 (FUTURES_HOST, mexc.FUTURES_ASSETS): {"success": True, "code": 0, "data": [futures_row("USDT", 0)]}}
        with mexc_says(empty):
            assert mexc.sync_mexc(repo, fx_client=MockFXClient()) == 1

        assert {label: h["value_chf"] for label, h in lines(repo).items()} == {"MEXC Spot": 0.0}

    def test_a_failed_read_leaves_what_was_stored(self, repo):
        repo.upsert_holding("mexc", "api", "crypto", 5.0, "MEXC Spot OLD", 5.0, "USDT")

        with mexc_says({(SPOT_HOST, mexc.TICKER_PRICES): Answer(None, status=503)}), pytest.raises(requests.HTTPError):
            mexc.sync_mexc(repo, fx_client=MockFXClient())

        assert set(lines(repo)) == {"MEXC Spot OLD"}


class TestSyncAll:

    def test_the_daily_sync_reads_mexc_and_records_it_under_crypto(self, client):
        repo = app.state.repository
        with mexc_says(), patch("backend.fx.service.FrankfurterClient", return_value=MockFXClient()):
            resp = client.post("/sync/all")

        assert resp.json() == {"ok": ["mexc"], "error": []}
        assert sum(h["value_chf"] for h in lines(repo).values()) == pytest.approx(684.9)
        assert repo.get_last_sync_log("mexc")["status"] == "ok"
        assert source_freshness(repo)[0]["label"] == "MEXC"

    def test_without_keys_mexc_is_not_read(self, client, monkeypatch):
        monkeypatch.delenv("MEXC_API_KEY")
        with mexc_says() as sent:
            resp = client.post("/sync/all")

        assert resp.json() == {"ok": [], "error": []}
        assert sent == []

    def test_a_refused_key_is_reported_as_such_and_the_secrets_stay_out_of_the_log(self, client, caplog):
        refused = Answer({"code": 700006, "msg": "IP not in the white list"}, status=400)
        with mexc_says({(SPOT_HOST, mexc.ACCOUNT): refused}), caplog.at_level(logging.INFO):
            resp = client.post("/sync/all")

        assert resp.status_code == 502
        log = app.state.repository.get_last_sync_log("mexc")
        assert (log["status"], log["message"]) == ("error", engine.KEY_REFUSED)
        assert all(secret not in caplog.text for secret in (FAKE_KEY, FAKE_SECRET))

    def test_an_unreachable_mexc_is_reported_as_no_connection(self, client):
        with patch.object(HTTPAdapter, "send", side_effect=requests.ConnectionError("no route")):
            client.post("/sync/all")

        assert app.state.repository.get_last_sync_log("mexc")["message"] == engine.NO_CONNECTION


class TestPast:

    def test_the_past_before_the_first_read_is_a_gap_not_a_value(self, repo):
        with mexc_says(), freeze_time("2026-12-14 06:00:00"):
            mexc.sync_mexc(repo, fx_client=MockFXClient())
            repo.upsert_snapshot("2026-12-14", "mexc", 684.9, 0.0, 0.0, 0.0, asset_class="crypto")

            mexc.refresh_past(repo)

        assert [(g["source"], g["start"], g["end"], g["reason"]) for g in repo.list_history_gaps()] == [
            ("mexc", None, "2026-12-13", reconstruct.MEXC_GAP)]
        assert [s for s in repo.list_snapshots() if s["reconstructed"]] == []

    def test_an_account_never_read_has_no_gap(self, repo):
        reconstruct.rebuild_mexc(repo, today=date(2026, 12, 14))

        assert repo.list_history_gaps() == []

    def test_the_dashboard_curve_says_mexc_is_missing_before_it_was_read(self, repo):
        repo.upsert_snapshot("2026-10-31", "binance", 100.0, 0.0, 100.0, 0.0, asset_class="crypto")
        repo.upsert_snapshot("2026-10-31", "total", 100.0, 0.0, 100.0, 0.0)
        repo.upsert_snapshot("2026-12-14", "mexc", 50.0, 0.0, 50.0, 0.0, asset_class="crypto")
        repo.replace_reconstruction([], [{"source": "mexc", "start": None, "end": "2026-12-13", "reason": "r"}],
                                    source="mexc")

        history = monthly_history(repo, 150.0, date(2026, 12, 14), "crypto")

        assert [(m["month"], m["missing"]) for m in history["months"]] == [
            ("2026-10", ["mexc"]), ("2026-11", ["mexc"]), ("2026-12", [])]

    def test_the_full_rebuild_keeps_the_gap_beside_the_other_accounts(self, repo):
        repo.upsert_snapshot("2026-12-14", "mexc", 50.0, 0.0, 50.0, 0.0, asset_class="crypto")
        repo.upsert_holding("mexc", "api", "crypto", 50.0, "MEXC Spot")

        summary = reconstruct.rebuild(repo, prices=object(), today=date(2026, 12, 14))

        assert "mexc: nothing reconstructed; gap start to 2026-12-13" in summary
        assert [g["source"] for g in repo.list_history_gaps()] == ["mexc"]

    def test_a_failure_to_note_the_gap_never_fails_the_sync(self, repo, caplog):
        with mexc_says(), patch("backend.sources.mexc.rebuild_mexc", side_effect=RuntimeError("boom")):
            assert mexc.sync_mexc(repo, fx_client=MockFXClient()) == 5

        assert "noting MEXC's missing past failed" in caplog.text


class TestOverview:

    def places(self, repo) -> None:
        repo.replace_crypto_places([
            {"key": "mexc", "kind": "exchange", "name": "MEXC", "access": "open", "holding": "held_unmeasured"},
            {"key": "bybit", "kind": "exchange", "name": "Bybit", "access": "open", "holding": "held_unmeasured"}])

    def not_connected(self, overview) -> list[str]:
        return [r["label"] for r in overview["not_connected"] if r["key"].startswith("place-")]

    def source(self, total) -> dict:
        return {"mexc": {"label": "MEXC", "total_chf": total, "asset_class": "crypto", "as_of": "2026-12-14",
                         "stale": False}}

    def test_mexc_is_not_connected_until_a_reading_of_it_is_stored(self, repo):
        self.places(repo)

        overview = build_overview(repo, self.source(None), 0.0, date(2026, 12, 14))

        assert self.not_connected(overview) == ["Bybit", "MEXC"]

    def test_once_read_mexc_is_an_asset_with_its_balance_and_only_the_other_exchange_is_not_connected(self, repo):
        self.places(repo)

        overview = build_overview(repo, self.source(684.9), 684.9, date(2026, 12, 14))

        assert [(a["source"], a["value_chf"], a["asset_class"]) for a in overview["assets"]] == [
            ("mexc", 684.9, "crypto")]
        assert overview["assets"][0]["income_note"] == "MEXC's income cannot be worked out from what is stored."
        assert self.not_connected(overview) == ["Bybit"]
