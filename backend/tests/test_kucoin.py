"""KuCoin: every account the read-only key sees, valued in CHF, over IPv4 and by GET only.

KuCoin is mocked with answers shaped like its API; every key, secret, passphrase and amount is made up.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import socket
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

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
from backend.sources import kucoin
from backend.sources.ipv4 import IPv4Adapter
from backend.sync import engine

FAKE_KEY, FAKE_SECRET, FAKE_PASSPHRASE = "kc_fake_key", "fake-secret", "fake-passphrase"
USD_CHF = 0.9
FUTURES_HOST = "api-futures.kucoin.com"
SPOT_HOST = "api.kucoin.com"

ACCOUNTS = [
    {"id": "1", "currency": "USDT", "type": "main", "balance": "10", "available": "10", "holds": "0"},
    {"id": "2", "currency": "SOL", "type": "trade", "balance": "2", "available": "1.5", "holds": "0.5"},
    {"id": "3", "currency": "OBSCURE", "type": "trade", "balance": "5", "available": "5", "holds": "0"},
    {"id": "4", "currency": "BTC", "type": "trade", "balance": "0.0000000004", "available": "0.0000000004", "holds": "0"},
    {"id": "5", "currency": "ETH", "type": "trade", "balance": "0", "available": "0", "holds": "0"},
    {"id": "6", "currency": "ETH", "type": "margin", "balance": "0.1", "available": "0.1", "holds": "0"},
    {"id": "7", "currency": "USDT", "type": "trade_hf", "balance": "20", "available": "20", "holds": "0"},
    {"id": "8", "currency": "USDT", "type": "pool", "balance": "30", "available": "30", "holds": "0"},
]
TICKERS = {"time": 1, "ticker": [
    {"symbol": "SOL-USDT", "last": "200"},
    {"symbol": "ETH-USDT", "last": "3000"},
    {"symbol": "BTC-USDT", "last": "60000"},
    {"symbol": "NOPRICE-USDT", "last": None},
    {"symbol": "ZERO-USDT", "last": "0"},
]}


def futures(currency: str, equity: float) -> dict:
    return {"accountEquity": equity, "unrealisedPNL": 0.0, "availableBalance": equity, "currency": currency}


ANSWERS = {
    (SPOT_HOST, kucoin.ACCOUNTS): ACCOUNTS,
    (SPOT_HOST, kucoin.TICKERS): TICKERS,
    (FUTURES_HOST, kucoin.FUTURES_OVERVIEW, "currency=USDT"): futures("USDT", 250.0),
    (FUTURES_HOST, kucoin.FUTURES_OVERVIEW, "currency=USDC"): futures("USDC", 0.0),
    (FUTURES_HOST, kucoin.FUTURES_OVERVIEW, "currency=XBT"): futures("XBT", 0.001),
}


class Answer:
    """A KuCoin answer: a JSON body (None for a page that is not JSON) and an HTTP status."""

    def __init__(self, body, status: int = 200) -> None:
        self.body, self.status = body, status

    def response(self, request: requests.PreparedRequest) -> requests.Response:
        response = requests.Response()
        response.status_code = self.status
        response.url = request.url
        response._content = b"<html>bad gateway</html>" if self.body is None else json.dumps(self.body).encode()
        return response


def ok(data) -> Answer:
    return Answer({"code": "200000", "data": data})


class MockFXClient:
    def fetch_rate(self, base, quote, valuation_date):
        return USD_CHF


@pytest.fixture(autouse=True)
def kucoin_keys(monkeypatch):
    monkeypatch.setenv("KUCOIN_API_KEY", FAKE_KEY)
    monkeypatch.setenv("KUCOIN_API_SECRET", FAKE_SECRET)
    monkeypatch.setenv("KUCOIN_API_PASSPHRASE", FAKE_PASSPHRASE)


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
    """The requests KuCoin's session sent, as prepared requests."""

    @property
    def paths(self) -> list[str]:
        return [urlsplit(request.url).path for request in self]


def kucoin_says(answers: dict | None = None):
    """Serve each KuCoin request from `answers` (by default the made-up account); yields what was sent."""
    served = {**ANSWERS, **(answers or {})}
    sent = Sent()

    def fake_send(adapter, request, **kwargs):
        sent.append(request)
        url = urlsplit(request.url)
        answer = served[(url.hostname, url.path, url.query)] if (url.hostname, url.path, url.query) in served \
            else served[(url.hostname, url.path)]
        return (answer if isinstance(answer, Answer) else ok(answer)).response(request)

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
    return {h["label"]: h for h in repo.list_holdings() if h["source"] == "kucoin"}


class TestConfiguration:

    def test_it_needs_the_key_the_secret_and_the_passphrase(self, monkeypatch):
        assert kucoin.is_configured()
        for name in ("KUCOIN_API_KEY", "KUCOIN_API_SECRET", "KUCOIN_API_PASSPHRASE"):
            monkeypatch.setenv(name, "  ")
            assert not kucoin.is_configured()
            monkeypatch.setenv(name, "fake")

    def test_a_request_without_keys_is_refused_before_it_is_sent(self, monkeypatch):
        monkeypatch.delenv("KUCOIN_API_PASSPHRASE")
        with kucoin_says() as sent, pytest.raises(RuntimeError, match="KUCOIN_API_PASSPHRASE"):
            kucoin.get_account_quantities()
        assert sent == []


class TestRequests:

    def test_a_request_is_signed_with_the_timestamp_method_and_path_and_names_itself(self):
        with kucoin_says() as sent, freeze_time("2026-06-16 12:00:00"):
            kucoin.get_account_quantities()

        headers = sent[0].headers
        signed = b"1781611200000GET/api/v1/accounts"
        sign = base64.b64encode(hmac.new(FAKE_SECRET.encode(), signed, hashlib.sha256).digest()).decode()
        passphrase = base64.b64encode(hmac.new(FAKE_SECRET.encode(), FAKE_PASSPHRASE.encode(), hashlib.sha256).digest()).decode()
        assert {name: headers[name] for name in ("KC-API-KEY", "KC-API-SIGN", "KC-API-TIMESTAMP", "KC-API-PASSPHRASE",
                                                  "KC-API-KEY-VERSION", "User-Agent")} == {
            "KC-API-KEY": FAKE_KEY, "KC-API-SIGN": sign, "KC-API-TIMESTAMP": "1781611200000",
            "KC-API-PASSPHRASE": passphrase, "KC-API-KEY-VERSION": "2", "User-Agent": "finance-dash"}
        assert FAKE_PASSPHRASE not in headers.values() and FAKE_SECRET not in headers.values()

    def test_the_query_is_part_of_what_is_signed(self):
        with kucoin_says() as sent, freeze_time("2026-06-16 12:00:00"):
            kucoin.get_account_quantities()

        usdt = next(request for request in sent if request.url.endswith("currency=USDT"))
        signed = b"1781611200000GET/api/v1/account-overview?currency=USDT"
        assert usdt.headers["KC-API-SIGN"] == base64.b64encode(
            hmac.new(FAKE_SECRET.encode(), signed, hashlib.sha256).digest()).decode()

    def test_the_prices_are_read_without_keys_but_with_a_user_agent(self):
        with kucoin_says() as sent:
            kucoin.get_tickers()

        assert sent[0].headers["User-Agent"] == "finance-dash"
        assert not any(name.startswith("KC-API") for name in sent[0].headers)

    def test_a_pair_with_no_price_is_left_out_of_the_tickers(self):
        with kucoin_says():
            assert kucoin.get_tickers() == {"SOLUSDT": 200.0, "ETHUSDT": 3000.0, "BTCUSDT": 60000.0}

    @pytest.mark.parametrize("code", sorted(kucoin.KEY_REFUSED_CODES))
    def test_a_refused_key_is_told_apart_from_other_failures(self, code):
        refused = Answer({"code": code, "msg": "no"}, status=401)
        with kucoin_says({(SPOT_HOST, kucoin.ACCOUNTS): refused}), pytest.raises(kucoin.KeyRefused):
            kucoin.get_account_quantities()

    def test_any_other_code_is_a_failure_even_when_the_http_answer_is_fine(self):
        busy = Answer({"code": "400100", "msg": "pageSize should not be less than 10"})
        with kucoin_says({(SPOT_HOST, kucoin.ACCOUNTS): busy}), pytest.raises(requests.HTTPError, match="400100"):
            kucoin.get_account_quantities()

    def test_an_error_page_that_is_not_json_is_an_http_failure(self):
        with kucoin_says({(SPOT_HOST, kucoin.ACCOUNTS): Answer(None, status=502)}), pytest.raises(requests.HTTPError):
            kucoin.get_account_quantities()


class TestReadOnly:

    def test_a_whole_sync_sends_only_get_requests_to_read_paths(self, repo):
        with kucoin_says() as sent:
            kucoin.sync_kucoin(repo, fx_client=MockFXClient())

        assert {request.method for request in sent} == {"GET"}
        assert set(sent.paths) == kucoin.READ_ONLY_PATHS
        assert not any(word in path for path in sent.paths for word in ("order", "transfer", "withdraw"))

    def test_no_path_that_moves_money_is_a_read_path(self):
        assert not any(word in path.lower() for path in kucoin.READ_ONLY_PATHS
                       for word in ("order", "transfer", "withdraw", "deposit", "sub-"))

    @pytest.mark.parametrize("path", ["/api/v1/orders", "/api/v2/accounts/inner-transfer", "/api/v1/withdrawals"])
    def test_a_path_that_is_not_a_read_path_is_never_sent(self, path):
        with kucoin_says() as sent, pytest.raises(ValueError, match="not a path"):
            kucoin._get(path)
        assert sent == []


class TestIPv4:

    def served_over(self, session: requests.Session, getaddrinfo_answer: list) -> list[int]:
        """The address families the session connected with, to a local server that its resolver offers after an IPv6 address."""

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        families: list[int] = []
        original_connect = socket.socket.connect

        def recording_connect(sock, address):
            families.append(sock.family)
            return original_connect(sock, address)

        resolved = [(family, socket.SOCK_STREAM, 6, "", address(port)) for family, address in getaddrinfo_answer]
        try:
            with patch("socket.getaddrinfo", return_value=resolved), \
                    patch.object(socket.socket, "connect", recording_connect):
                assert session.get(f"http://kucoin.test:{port}/", timeout=5).text == "ok"
        finally:
            server.shutdown()
            server.server_close()
        return families

    def test_the_session_never_connects_over_ipv6_even_when_the_resolver_lists_it_first(self):
        session = requests.Session()
        session.mount("http://", IPv4Adapter())

        families = self.served_over(session, [(socket.AF_INET6, lambda port: ("::1", port, 0, 0)),
                                              (socket.AF_INET, lambda port: ("127.0.0.1", port))])

        assert families == [socket.AF_INET]

    def test_the_kucoin_session_uses_that_adapter_for_https(self):
        assert isinstance(kucoin._SESSION.get_adapter("https://api.kucoin.com/api/v1/accounts"), IPv4Adapter)

    def test_other_sessions_are_left_as_they_were(self):
        assert not isinstance(requests.Session().get_adapter("https://api.bitget.com/"), IPv4Adapter)


class TestSync:

    def test_every_account_is_stored_coin_by_coin_with_futures_in_the_coin_it_is_settled_in(self, repo):
        with kucoin_says(), freeze_time("2026-06-16 12:00:00"):
            assert kucoin.sync_kucoin(repo, fx_client=MockFXClient()) == 7

        stored = lines(repo)
        assert {label: (h["value_chf"], h["native_amount"], h["native_currency"]) for label, h in stored.items()} == {
            "KuCoin Main USDT": (9.0, 10.0, "USDT"),
            "KuCoin Trade SOL": (360.0, 2.0, "SOL"),            # free and in an order: 2 SOL at 200 USDT
            "KuCoin Margin ETH": (270.0, 0.1, "ETH"),
            "KuCoin High-frequency USDT": (18.0, 20.0, "USDT"),
            "KuCoin Pool USDT": (27.0, 30.0, "USDT"),           # an account type the app does not know by name
            "KuCoin Futures USDT": (225.0, 250.0, "USDT"),
            "KuCoin Futures BTC": (54.0, 0.001, "BTC"),         # XBT is Bitcoin: 0.001 BTC at 60000 USDT
        }
        assert all(h["source_type"] == "api" and h["asset_class"] == "crypto" for h in stored.values())

    def test_it_reads_each_account_list_and_futures_coin_once(self, repo):
        with kucoin_says() as sent:
            kucoin.sync_kucoin(repo, fx_client=MockFXClient())

        assert sorted(f"{urlsplit(r.url).hostname}{urlsplit(r.url).path}?{urlsplit(r.url).query}" for r in sent) == [
            "api-futures.kucoin.com/api/v1/account-overview?currency=USDC",
            "api-futures.kucoin.com/api/v1/account-overview?currency=USDT",
            "api-futures.kucoin.com/api/v1/account-overview?currency=XBT",
            "api.kucoin.com/api/v1/accounts?",
            "api.kucoin.com/api/v1/market/allTickers?"]

    def test_a_coin_no_pair_prices_is_named_in_the_log_and_left_out(self, repo, caplog):
        with kucoin_says(), caplog.at_level(logging.WARNING):
            kucoin.sync_kucoin(repo, fx_client=MockFXClient())

        assert "KuCoin Trade coins no pair prices, left out: OBSCURE" in caplog.text
        assert not any("OBSCURE" in label for label in lines(repo))

    def test_the_lines_stored_before_are_replaced(self, repo):
        repo.upsert_holding("kucoin", "api", "crypto", 5.0, "KuCoin Trade OLD", 5.0, "USDT")
        repo.upsert_holding("wise", "api", "cash", 7.0, "Wise CHF")

        with kucoin_says():
            kucoin.sync_kucoin(repo, fx_client=MockFXClient())

        assert "KuCoin Trade OLD" not in lines(repo)
        assert [h["label"] for h in repo.list_holdings() if h["source"] == "wise"] == ["Wise CHF"]

    def test_an_account_holding_nothing_is_still_read_as_a_zero_line(self, repo):
        empty = {(SPOT_HOST, kucoin.ACCOUNTS): [], (FUTURES_HOST, kucoin.FUTURES_OVERVIEW, "currency=USDT"): futures("USDT", 0.0),
                 (FUTURES_HOST, kucoin.FUTURES_OVERVIEW, "currency=XBT"): futures("XBT", 0.0)}
        with kucoin_says(empty):
            assert kucoin.sync_kucoin(repo, fx_client=MockFXClient()) == 1

        assert {label: h["value_chf"] for label, h in lines(repo).items()} == {"KuCoin Trade": 0.0}

    def test_a_failed_read_leaves_what_was_stored(self, repo):
        repo.upsert_holding("kucoin", "api", "crypto", 5.0, "KuCoin Trade OLD", 5.0, "USDT")

        with kucoin_says({(SPOT_HOST, kucoin.TICKERS): Answer(None, status=503)}), pytest.raises(requests.HTTPError):
            kucoin.sync_kucoin(repo, fx_client=MockFXClient())

        assert set(lines(repo)) == {"KuCoin Trade OLD"}


class TestSyncAll:

    def test_the_daily_sync_reads_kucoin_and_records_it_under_crypto(self, client):
        repo = app.state.repository
        with kucoin_says(), patch("backend.fx.service.FrankfurterClient", return_value=MockFXClient()):
            resp = client.post("/sync/all")

        assert resp.json() == {"ok": ["kucoin"], "error": []}
        assert sum(h["value_chf"] for h in lines(repo).values()) == pytest.approx(963.0)
        assert repo.get_last_sync_log("kucoin")["status"] == "ok"
        assert source_freshness(repo)[0]["label"] == "KuCoin"

    def test_without_keys_kucoin_is_not_read(self, client, monkeypatch):
        monkeypatch.delenv("KUCOIN_API_KEY")
        with kucoin_says() as sent:
            resp = client.post("/sync/all")

        assert resp.json() == {"ok": [], "error": []}
        assert sent == []

    def test_a_refused_key_is_reported_as_such_and_the_secrets_stay_out_of_the_log(self, client, caplog):
        refused = Answer({"code": "400006", "msg": "Invalid request ip"}, status=401)
        with kucoin_says({(SPOT_HOST, kucoin.ACCOUNTS): refused}), caplog.at_level(logging.INFO):
            resp = client.post("/sync/all")

        assert resp.status_code == 502
        log = app.state.repository.get_last_sync_log("kucoin")
        assert (log["status"], log["message"]) == ("error", engine.KEY_REFUSED)
        assert all(secret not in caplog.text for secret in (FAKE_KEY, FAKE_SECRET, FAKE_PASSPHRASE))

    def test_an_unreachable_kucoin_is_reported_as_no_connection(self, client):
        with patch.object(HTTPAdapter, "send", side_effect=requests.ConnectionError("no route")):
            client.post("/sync/all")

        assert app.state.repository.get_last_sync_log("kucoin")["message"] == engine.NO_CONNECTION


class TestPast:

    def test_the_past_before_the_first_read_is_a_gap_not_a_value(self, repo):
        with kucoin_says(), freeze_time("2026-12-14 06:00:00"):
            kucoin.sync_kucoin(repo, fx_client=MockFXClient())
            repo.upsert_snapshot("2026-12-14", "kucoin", 963.0, 0.0, 0.0, 0.0, asset_class="crypto")

            kucoin.refresh_past(repo)

        assert [(g["source"], g["start"], g["end"], g["reason"]) for g in repo.list_history_gaps()] == [
            ("kucoin", None, "2026-12-13", reconstruct.KUCOIN_GAP)]
        assert [s for s in repo.list_snapshots() if s["reconstructed"]] == []

    def test_an_account_never_read_has_no_gap(self, repo):
        reconstruct.rebuild_kucoin(repo, today=date(2026, 12, 14))

        assert repo.list_history_gaps() == []

    def test_the_dashboard_curve_says_kucoin_is_missing_before_it_was_read(self, repo):
        repo.upsert_snapshot("2026-10-31", "binance", 100.0, 0.0, 100.0, 0.0, asset_class="crypto")
        repo.upsert_snapshot("2026-10-31", "total", 100.0, 0.0, 100.0, 0.0)
        repo.upsert_snapshot("2026-12-14", "kucoin", 50.0, 0.0, 50.0, 0.0, asset_class="crypto")
        repo.replace_reconstruction([], [{"source": "kucoin", "start": None, "end": "2026-12-13", "reason": "r"}],
                                    source="kucoin")

        history = monthly_history(repo, 150.0, date(2026, 12, 14), "crypto")

        assert [(m["month"], m["missing"]) for m in history["months"]] == [
            ("2026-10", ["kucoin"]), ("2026-11", ["kucoin"]), ("2026-12", [])]

    def test_the_full_rebuild_keeps_the_gap_beside_the_other_accounts(self, repo):
        repo.upsert_snapshot("2026-12-14", "kucoin", 50.0, 0.0, 50.0, 0.0, asset_class="crypto")
        repo.upsert_holding("kucoin", "api", "crypto", 50.0, "KuCoin Trade")

        summary = reconstruct.rebuild(repo, prices=object(), today=date(2026, 12, 14))

        assert "kucoin: nothing reconstructed; gap start to 2026-12-13" in summary
        assert [g["source"] for g in repo.list_history_gaps()] == ["kucoin"]

    def test_a_failure_to_note_the_gap_never_fails_the_sync(self, repo, caplog):
        with kucoin_says(), patch("backend.sources.kucoin.rebuild_kucoin", side_effect=RuntimeError("boom")):
            assert kucoin.sync_kucoin(repo, fx_client=MockFXClient()) == 7

        assert "noting KuCoin's missing past failed" in caplog.text


class TestOverview:

    def places(self, repo) -> None:
        repo.replace_crypto_places([
            {"key": "kucoin", "kind": "exchange", "name": "KuCoin", "access": "open", "holding": "held_unmeasured"},
            {"key": "bybit", "kind": "exchange", "name": "Bybit", "access": "open", "holding": "held_unmeasured"}])

    def not_connected(self, overview) -> list[str]:
        return [r["label"] for r in overview["not_connected"] if r["key"].startswith("place-")]

    def source(self, total) -> dict:
        return {"kucoin": {"label": "KuCoin", "total_chf": total, "asset_class": "crypto", "as_of": "2026-12-14",
                           "stale": False}}

    def test_kucoin_is_not_connected_until_a_reading_of_it_is_stored(self, repo):
        self.places(repo)

        overview = build_overview(repo, self.source(None), 0.0, date(2026, 12, 14))

        assert self.not_connected(overview) == ["Bybit", "KuCoin"]

    def test_once_read_kucoin_is_an_asset_with_its_balance_and_only_the_other_exchange_is_not_connected(self, repo):
        self.places(repo)

        overview = build_overview(repo, self.source(963.0), 963.0, date(2026, 12, 14))

        assert [(a["source"], a["value_chf"], a["asset_class"]) for a in overview["assets"]] == [
            ("kucoin", 963.0, "crypto")]
        assert overview["assets"][0]["income_note"] == "KuCoin's income cannot be worked out from what is stored."
        assert self.not_connected(overview) == ["Bybit"]
