"""KuCoin: every account the read-only key sees, valued in CHF, over IPv4 and by GET only, and its past rebuilt from
its ledger.

KuCoin is mocked with answers shaped like its API (the ledger's rows like the ones it served on 19 December 2026, in
`fixtures/kucoin_ledger.json`); every key, secret, passphrase, id and amount is made up.
"""
from __future__ import annotations

import ast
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
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from fastapi.testclient import TestClient
from freezegun import freeze_time
from requests.adapters import HTTPAdapter

from backend import kucoin_history as kucoin_command
from backend.api import app
from backend.database import SQLiteRepository
from backend.freshness import source_freshness
from backend.history import kucoin as kucoin_history
from backend.history import reconstruct
from backend.history.engine import MS_PER_DAY, date_to_ms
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
        response.request = request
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
        if callable(answer):
            answer = answer(request)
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


LOADING_PATHS = {kucoin_history.LEDGERS, kucoin.CANDLES}
LEDGER = json.loads((Path(__file__).parent / "fixtures" / "kucoin_ledger.json").read_text())
LOADED_AT = "2024-07-10 12:00:00"
# What the accounts hold once the made-up ledger has happened: what replaying it from the empty account gives.
HELD = [
    {"id": "11", "currency": "USDT", "type": "trade", "balance": "70.01", "available": "70.01", "holds": "0"},
    {"id": "12", "currency": "SOL", "type": "trade", "balance": "2", "available": "2", "holds": "0"},
    {"id": "13", "currency": "ABC", "type": "trade", "balance": "2", "available": "2", "holds": "0"},
]
NO_FUTURES = {(FUTURES_HOST, kucoin.FUTURES_OVERVIEW, f"currency={coin}"): futures(coin, 0.0)
              for coin in kucoin.FUTURES_SETTLEMENT_COINS}
# KuCoin's daily ABC-USDT candles: [start (s), open, close, high, low, volume, turnover]; none in May.
ABC_DAYS = {"2024-03-27": "1.5", "2024-03-30": "2", "2024-04-15": "3", "2024-06-30": "4", "2024-07-05": "9"}


def query(request) -> dict[str, str]:
    return {name: values[0] for name, values in parse_qs(urlsplit(request.url).query).items()}


def ledger_of(ledger: list[dict]):
    def ledger_day(request) -> dict:
        """The rows between startAt and endAt, newest first, at most pageSize of them, as KuCoin pages them."""
        asked = query(request)
        start, end, size = int(asked["startAt"]), int(asked["endAt"]), int(asked["pageSize"])
        assert end - start < MS_PER_DAY, "KuCoin serves at most one day per request"
        rows = sorted((row for row in ledger if start <= row["createdAt"] <= end), key=lambda row: -row["createdAt"])
        return {"currentPage": 1, "pageSize": size, "totalNum": len(rows), "totalPage": 1, "items": rows[:size]}

    return ledger_day


def candles(request):
    asked = query(request)
    if asked["symbol"] != "ABC-USDT":
        return Answer({"code": kucoin.NO_SUCH_PAIR, "msg": "Unsupported trading pair."})
    start, end = int(asked["startAt"]), int(asked["endAt"])
    days = [(date_to_ms(day) // 1000, close) for day, close in ABC_DAYS.items()]
    return [[str(at), close, close, close, close, "1", "1"] for at, close in sorted(days, reverse=True)
            if start <= at <= end]


def with_ledger(held: list[dict] | None = None, more: dict | None = None) -> dict:
    return {(SPOT_HOST, kucoin_history.LEDGERS): ledger_of(LEDGER), (SPOT_HOST, kucoin.CANDLES): candles,
            (SPOT_HOST, kucoin.ACCOUNTS): HELD if held is None else held, **NO_FUTURES, **(more or {})}


def load(repo, held: list[dict] | None = None, since: str | None = None) -> kucoin_history.Loaded:
    """Walk the made-up ledger on LOADED_AT, never pausing."""
    with kucoin_says(with_ledger(held)), freeze_time(LOADED_AT), patch("time.sleep"):
        return kucoin.load_ledger(repo, since=since)


class FakePrices:
    """The market: SOL at 100, no ABC (KuCoin quotes it), USD/CHF known every month."""

    def usd_price(self, asset, day):
        if asset in reconstruct.USD_STABLECOINS:
            return 1.0
        return {"SOL": 100.0}.get(asset)

    def chf_rate(self, currency, day):
        return USD_CHF if currency == "USD" else None


def kucoin_prices() -> reconstruct.KucoinPrices:
    with kucoin_says(with_ledger()), freeze_time(LOADED_AT):
        closes = {coin: kucoin.get_month_closes(coin) for coin in ("ABC", "SOL")}
    return reconstruct.KucoinPrices(FakePrices(), closes=lambda coin: closes.get(coin, {}))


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
        assert set(sent.paths) == kucoin.READ_ONLY_PATHS - LOADING_PATHS
        assert not any(word in path for path in sent.paths for word in ("order", "transfer", "withdraw"))

    def test_no_path_that_moves_money_is_a_read_path(self):
        assert not any(word in path.lower() for path in kucoin.READ_ONLY_PATHS
                       for word in ("order", "transfer", "withdraw", "deposit", "sub-"))

    def test_walking_the_ledger_and_rebuilding_from_it_sends_only_get_requests_to_read_paths(self, repo):
        with kucoin_says(with_ledger()) as sent, freeze_time(LOADED_AT), patch("time.sleep"), \
                patch.object(reconstruct, "MarketPrices", lambda repo: FakePrices()):
            assert kucoin.load_ledger(repo).whole
            reconstruct.rebuild_kucoin(repo, today=date(2024, 7, 10))

        assert {request.method for request in sent} == {"GET"}
        assert set(sent.paths) == {kucoin.ACCOUNTS, kucoin.FUTURES_OVERVIEW, kucoin.TICKERS, *LOADING_PATHS}
        assert all(request.body is None for request in sent)
        assert not any(name.startswith("KC-API") for r in sent if urlsplit(r.url).path == kucoin.CANDLES
                       for name in r.headers)

    def test_no_kucoin_module_sends_any_other_method_than_get(self):
        sending = {"post", "put", "patch", "delete", "request", "send", "head", "options"}
        calls = [(Path(module.__file__).name, node.func.attr)
                 for module in (kucoin, kucoin_history, kucoin_command)
                 for node in ast.walk(ast.parse(Path(module.__file__).read_text()))
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in sending]
        gets = [node for node in ast.walk(ast.parse(Path(kucoin.__file__).read_text()))
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
                and ast.unparse(node.func.value) == "_SESSION"]

        assert calls == []
        assert len(gets) == 1  # every request goes through `_get`, which sends only to READ_ONLY_PATHS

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

        assert "rebuilding KuCoin's past failed" in caplog.text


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


class TestLedger:

    def stored(self, repo) -> list[str]:
        return [r["record_id"] for r in repo.list_history_records("kucoin", kucoin_history.DATASET)]

    def test_every_row_is_stored_under_its_own_id_one_day_per_request_and_the_ledger_is_marked_whole(self, repo):
        with kucoin_says(with_ledger()) as sent, freeze_time(LOADED_AT), patch("time.sleep"):
            loaded = kucoin.load_ledger(repo)

        assert loaded.whole
        assert sorted(self.stored(repo)) == sorted(row["id"] for row in LEDGER)
        walked = [query(r) for r in sent if urlsplit(r.url).path == kucoin_history.LEDGERS]
        assert len(walked) == 192  # 1 January to 10 July 2024
        assert walked[0]["startAt"] == str(date_to_ms("2024-01-01"))
        assert repo.get_history_cursor(kucoin_history.WHOLE)["position"] == str(date_to_ms("2024-07-10") + MS_PER_DAY // 2)
        assert loaded.lines[-1] == "ledger whole and checked up to 2024-07-10: 9 rows replay to what KuCoin holds"

    def test_walking_it_again_resumes_where_it_stopped_and_stores_nothing_twice(self, repo):
        load(repo)

        with kucoin_says(with_ledger()) as sent, freeze_time("2024-07-12 12:00:00"), patch("time.sleep"):
            assert kucoin.load_ledger(repo).whole

        assert len([r for r in sent if urlsplit(r.url).path == kucoin_history.LEDGERS]) == 5  # from three days before where it stopped
        assert len(self.stored(repo)) == len(LEDGER)

    def test_a_day_asked_for_again_is_walked_from_that_day(self, repo):
        load(repo)

        with kucoin_says(with_ledger()) as sent, freeze_time(LOADED_AT), patch("time.sleep"):
            kucoin.load_ledger(repo, since="2024-07-01")

        walked = [query(r) for r in sent if urlsplit(r.url).path == kucoin_history.LEDGERS]
        assert (len(walked), walked[0]["startAt"]) == (10, str(date_to_ms("2024-07-01")))

    def test_a_full_page_splits_the_day_so_no_row_is_lost(self, repo, monkeypatch):
        monkeypatch.setattr(kucoin_history, "PAGE", 4)  # 27 March 2024 has 7 rows

        assert load(repo).whole
        assert len(self.stored(repo)) == len(LEDGER)

    def test_the_rows_replay_from_the_empty_account_with_each_amount_fee_included(self):
        entries = kucoin_history.replayed(LEDGER)

        assert {key: str(quantity) for key, quantity in kucoin_history.held_on(entries).items()} == {
            ("Main", "USDT"): "0", ("Trade", "USDT"): "70.01", ("Trade", "SOL"): "2", ("Trade", "ABC"): "2"}
        assert [(e.day, e.account, e.operation, e.coin, str(e.change)) for e in entries[:2]] == [
            ("2024-03-27", "Main", "Deposit", "USDT", "100"), ("2024-03-27", "Main", "Transfer", "USDT", "-100")]

    @pytest.mark.parametrize("row", [{"amount": "x"}, {"amount": "-1"}, {"amount": "NaN"}, {"direction": "sideways"}])
    def test_a_row_kucoin_does_not_describe_is_refused(self, row):
        with pytest.raises(kucoin_history.LedgerError, match="ledger row"):
            kucoin_history.replayed([{**LEDGER[0], **row}])

    def test_a_ledger_that_does_not_replay_to_what_kucoin_holds_is_refused_and_the_past_stays_unknown(self, repo):
        held = [{**HELD[0], "balance": "71"}, *HELD[1:]]
        with pytest.raises(kucoin_history.LedgerError, match="Trade USDT: the ledger gives 70.01000000, KuCoin holds "
                                                              "71.00000000"):
            load(repo, held)

        assert repo.get_history_cursor(kucoin_history.WHOLE)["status"] == "error"
        assert kucoin_history.stored_ledger(repo) is None
        assert len(self.stored(repo)) == len(LEDGER)  # kept: a run again only walks the last days

    def test_a_difference_worth_less_than_a_cent_is_kucoin_s_rounding(self, repo):
        held = [{**HELD[0], "balance": "70.00999996"}, {**HELD[1], "balance": "2.00000004"}, HELD[2]]

        assert load(repo, held).whole

    def test_a_difference_in_a_coin_no_pair_prices_must_be_none(self, repo):
        held = [*HELD[:2], {**HELD[2], "balance": "2.0000001"}]
        with pytest.raises(kucoin_history.LedgerError, match="Trade ABC"):
            load(repo, held)

    def test_an_account_older_than_the_walk_fails_even_when_it_ends_at_what_kucoin_holds(self, repo):
        # Walked from 28 March on: the SOL sold on 10 May was bought before, and the SOL bought back in June ends at 0,
        # what KuCoin holds, as if nothing had been held before.
        bought_back = {**LEDGER[4], "id": "made-up-10", "amount": "1", "createdAt": date_to_ms("2024-06-03")}
        answers = with_ledger(held=[{**HELD[0], "balance": "70"}],
                              more={(SPOT_HOST, kucoin_history.LEDGERS): ledger_of([*LEDGER, bought_back])})
        with kucoin_says(answers), freeze_time(LOADED_AT), patch("time.sleep"), \
                pytest.raises(kucoin_history.LedgerError) as refused:
            kucoin.load_ledger(repo, since="2024-03-28")

        assert str(refused.value) == ("the ledger does not replay to what KuCoin holds: "
                                      "Trade SOL: the ledger takes it below zero on 2024-05-10")
        assert repo.get_history_cursor(kucoin_history.WHOLE)["status"] == "error"

    def test_a_coin_leaving_before_it_arrives_within_one_moment_is_not_below_zero(self):
        arrives, leaves = {**LEDGER[4], "id": "b"}, {**LEDGER[4], "id": "a", "direction": "out"}

        assert kucoin_history.overdrawn(kucoin_history.replayed([arrives, leaves])) == []
        assert kucoin_history.overdrawn(kucoin_history.replayed(LEDGER)) == []

    def test_an_account_the_ledger_does_not_cover_fails_the_check(self, repo):
        futures_held = {(FUTURES_HOST, kucoin.FUTURES_OVERVIEW, "currency=USDT"): futures("USDT", 5.0)}
        with kucoin_says(with_ledger(more=futures_held)), freeze_time(LOADED_AT), patch("time.sleep"), \
                pytest.raises(kucoin_history.LedgerError, match="Futures USDT: the ledger gives 0.00000000"):
            kucoin.load_ledger(repo)

    def test_a_check_that_failed_before_no_longer_counts_once_it_holds(self, repo):
        with pytest.raises(kucoin_history.LedgerError):
            load(repo, held=[])

        assert load(repo).whole
        assert kucoin_history.stored_ledger(repo).whole_until == "2024-07-10"

    def test_a_walk_that_stops_is_not_checked_and_keeps_what_it_stored(self, repo):
        busy = Answer({"code": "429000", "msg": "Too many requests"}, status=503)
        with kucoin_says(with_ledger(more={(SPOT_HOST, kucoin_history.LEDGERS): busy})) as sent, \
                freeze_time(LOADED_AT), patch("time.sleep"):
            loaded = kucoin.load_ledger(repo)

        assert not loaded.whole and loaded.lines[0].startswith("kucoin.ledgers: error")
        assert kucoin.ACCOUNTS not in sent.paths
        assert repo.get_history_cursor(kucoin_history.WHOLE) is None

    def test_an_account_type_the_app_does_not_name_keeps_its_own(self):
        assert kucoin_history.account_name("TRADE_HF") == "High-frequency"
        assert kucoin_history.account_name("ISOLATED_V2") == "Isolated V2"


class TestPastFromLedger:

    def rebuilt(self, repo, today=date(2024, 7, 10), recorded: str | None = "2024-07-01") -> str:
        if recorded:
            repo.upsert_snapshot(recorded, "kucoin", 1.0, 0.0, 1.0, 0.0, asset_class="crypto")
        return reconstruct.rebuild_kucoin(repo, prices=kucoin_prices(), today=today)

    def values(self, repo) -> dict[str, float]:
        return {s["snapshot_date"]: s["total_chf"] for s in repo.list_snapshots() if s["reconstructed"]}

    def test_each_month_end_is_what_the_ledger_replays_to_valued_at_kucoin_s_closes(self, repo):
        load(repo)

        line = self.rebuilt(repo)

        assert self.values(repo) == {
            "2024-03-31": 273.61,  # 3 SOL at the market's 100, 2 ABC at KuCoin's 30 March close of 2, 0.01 USDT
            "2024-04-30": 275.41,  # ABC at its 15 April close of 3
            "2024-05-31": 243.01,  # 2 SOL and 70.01 USDT; ABC never traded in May and no market has it: left out
            "2024-06-30": 250.21,  # ABC at its 30 June close of 4
        }
        assert line == ("kucoin: 4 months reconstructed, 2024-03-31 to 2024-06-30; "
                        "no market price, left out: ABC (1 month)")
        assert repo.list_history_gaps() == []

    def test_the_months_after_the_ledger_was_walked_are_a_gap_until_the_first_reading(self, repo):
        load(repo)

        self.rebuilt(repo, today=date(2024, 10, 2), recorded="2024-09-15")

        assert max(self.values(repo)) == "2024-06-30"
        assert [(g["start"], g["end"], g["reason"]) for g in repo.list_history_gaps()] == [
            ("2024-07-11", "2024-09-14", reconstruct.KUCOIN_AFTER_LEDGER)]

    def test_a_ledger_that_failed_its_check_leaves_the_past_unknown(self, repo):
        with pytest.raises(kucoin_history.LedgerError):
            load(repo, held=[])
        repo.upsert_holding("kucoin", "api", "crypto", 1.0, "KuCoin Trade")

        self.rebuilt(repo)

        assert self.values(repo) == {}
        assert [(g["start"], g["end"], g["reason"]) for g in repo.list_history_gaps()] == [
            (None, "2024-06-30", reconstruct.KUCOIN_GAP)]

    def test_the_full_rebuild_values_kucoin_from_its_ledger_too(self, repo):
        load(repo)
        repo.upsert_snapshot("2024-07-01", "kucoin", 1.0, 0.0, 1.0, 0.0, asset_class="crypto")

        with kucoin_says(with_ledger()), freeze_time(LOADED_AT):
            summary = reconstruct.rebuild(repo, prices=FakePrices(), today=date(2024, 7, 10))

        assert "kucoin: 4 months reconstructed, 2024-03-31 to 2024-06-30; no market price, left out: ABC (1 month)" \
            in summary

    def test_the_sync_rebuilds_it_once_the_ledger_is_loaded(self, repo):
        load(repo)
        repo.upsert_snapshot("2024-07-01", "kucoin", 1.0, 0.0, 1.0, 0.0, asset_class="crypto")

        with kucoin_says(with_ledger()), freeze_time(LOADED_AT), \
                patch.object(reconstruct, "MarketPrices", lambda repo: FakePrices()):
            kucoin.refresh_past(repo)

        assert self.values(repo)["2024-06-30"] == 250.21


class TestKucoinPrices:

    def test_the_close_of_the_last_day_each_ended_month_traded_is_read_without_the_key(self):
        with kucoin_says(with_ledger()) as sent, freeze_time(LOADED_AT):
            closes = kucoin.get_month_closes("ABC")

        assert closes == {"2024-03": 2.0, "2024-04": 3.0, "2024-06": 4.0}  # none in May; July has not ended
        asked = [query(r) for r in sent]
        assert [(a["symbol"], a["type"]) for a in asked] == [("ABC-USDT", "1day")] * 2  # back until none
        assert all(int(a["endAt"]) - int(a["startAt"]) <= kucoin.CANDLE_DAYS * kucoin.SECONDS_PER_DAY for a in asked)
        assert int(asked[1]["endAt"]) < int(asked[0]["startAt"])
        assert not any(name.startswith("KC-API") for r in sent for name in r.headers)

    def test_a_pair_kucoin_does_not_list_has_no_closes(self):
        with kucoin_says(with_ledger()):
            assert kucoin.get_month_closes("SOL") == {}

    def test_any_other_failure_to_read_the_closes_is_raised(self):
        busy = Answer({"code": "429000", "msg": "Too many requests"})
        with kucoin_says({(SPOT_HOST, kucoin.CANDLES): busy}), pytest.raises(kucoin.KuCoinError, match="429000"):
            kucoin.get_month_closes("ABC")

    def test_a_month_kucoin_has_no_close_for_is_the_market_s_and_otherwise_unpriced(self):
        prices = kucoin_prices()

        assert prices.usd_price("ABC", date(2024, 4, 30)) == 3.0
        assert prices.usd_price("ABC", date(2024, 5, 31)) is None
        assert prices.usd_price("SOL", date(2024, 5, 31)) == 100.0
        assert prices.usd_price("USDT", date(2024, 5, 31)) == 1.0
        assert prices.chf_rate("USD", date(2024, 5, 31)) == USD_CHF


class TestLoadCommand:

    def run(self, monkeypatch, tmp_path, answers: dict, argv=()) -> int:
        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(tmp_path / "command.db"))
        with kucoin_says(answers), freeze_time(LOADED_AT), patch("time.sleep"), \
                patch.object(reconstruct, "MarketPrices", lambda repo: FakePrices()):
            return kucoin_command.main(list(argv))

    def test_it_walks_the_ledger_rebuilds_the_past_and_prints_each_request_without_the_key(self, monkeypatch, tmp_path,
                                                                                          capsys):
        assert self.run(monkeypatch, tmp_path, with_ledger()) == 0

        out = capsys.readouterr().out
        start = date_to_ms("2024-03-27")
        assert (f"KuCoin request: GET api.kucoin.com{kucoin_history.LEDGERS}?startAt={start}&endAt={start + MS_PER_DAY - 1}"
                f"&pageSize=500&currentPage=1 -> HTTP 200") in out
        assert "KuCoin request: GET api.kucoin.com/api/v1/accounts -> HTTP 200" in out
        assert "ledger whole and checked up to 2024-07-10" in out
        assert ("past: kucoin: 4 months reconstructed, 2024-03-31 to 2024-06-30; no market price, left out: ABC (1 month)"
                in out)
        assert all(secret not in out for secret in (FAKE_KEY, FAKE_SECRET, FAKE_PASSPHRASE))
        assert kucoin._SESSION.hooks["response"] == []

    def test_it_walks_again_from_the_day_asked_for(self, monkeypatch, tmp_path, capsys):
        assert self.run(monkeypatch, tmp_path, with_ledger(), ["--since", "2024-03-27"]) == 0

        out = capsys.readouterr().out
        assert f"startAt={date_to_ms('2024-03-27')}&" in out
        assert f"startAt={date_to_ms('2024-03-26')}&" not in out

    def test_a_ledger_that_does_not_replay_to_what_kucoin_holds_ends_it_with_a_failure(self, monkeypatch, tmp_path,
                                                                                        capsys):
        assert self.run(monkeypatch, tmp_path, with_ledger(held=[])) == 1

        assert "not rebuilt: the ledger does not replay to what KuCoin holds" in capsys.readouterr().err

    def test_a_walk_that_stops_ends_it_with_a_failure(self, monkeypatch, tmp_path, capsys):
        down = {(SPOT_HOST, kucoin_history.LEDGERS): Answer(None, status=502)}
        assert self.run(monkeypatch, tmp_path, with_ledger(more=down)) == 1

        assert "kucoin.ledgers: error" in capsys.readouterr().out

    def test_a_failure_to_rebuild_keeps_what_is_stored_and_says_to_run_it_again(self, monkeypatch, tmp_path, capsys):
        with patch.object(kucoin_command, "rebuild_kucoin", side_effect=reconstruct.PriceUnavailable("no USD/CHF rate")):
            assert self.run(monkeypatch, tmp_path, with_ledger()) == 1

        assert "run it again: what is stored is kept" in capsys.readouterr().err

    def test_without_keys_nothing_is_walked(self, monkeypatch, capsys):
        monkeypatch.delenv("KUCOIN_API_SECRET")
        with kucoin_says() as sent:
            assert kucoin_command.main([]) == 1

        assert sent == [] and "must be set" in capsys.readouterr().err

    def test_a_day_that_is_not_a_date_is_refused(self, capsys):
        with pytest.raises(SystemExit):
            kucoin_command.main(["--since", "yesterday"])
