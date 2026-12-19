"""OKX: every account the key sees, valued in CHF, over IPv4, by GET only but for the one request for a file of bills,
and its past rebuilt from those bills.

OKX is mocked with answers shaped like its API; every key, secret, passphrase, id and amount is made up.
"""
from __future__ import annotations

import ast
import base64
import csv
import gzip
import hashlib
import hmac
import io
import json
import logging
import re
import zipfile
from datetime import date, datetime, timezone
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
from backend import okx_history as okx_command
from backend.database import PARTLY_UNEXPLAINED
from backend.history import okx as okx_history
from backend.history import reconstruct
from backend.history.engine import date_to_ms
from backend.overview import build_overview
from backend.snapshots import monthly_history
from backend.sources import okx
from backend.sources.ipv4 import IPv4Adapter
from backend.sync import engine

FAKE_KEY, FAKE_SECRET, FAKE_PASSPHRASE = "okx_fake_key", "fake-secret", "fake-passphrase"
USD_CHF = 0.9
HOST = "www.okx.com"
FILE_HOST = "files.example.com"


def trading(details: list[dict]) -> list[dict]:
    return [{"totalEq": "0", "uTime": "1", "details": details}]


def coin(ccy: str, eq: str, eq_usd: str) -> dict:
    return {"ccy": ccy, "eq": eq, "cashBal": eq, "availBal": eq, "frozenBal": "0", "eqUsd": eq_usd, "upl": "0"}


TRADING_BALANCE = trading([
    coin("SOL", "2", "400"),
    coin("USDT", "10", "9.99"),
    coin("ETH", "0.1", ""),                  # OKX gives no USD value: the public price is used
    coin("OBSCURE", "5", ""),                # no value and no pair: left out
    coin("BTC", "0.0000000004", "0.00002"),  # a few billionths of a coin left behind is not held
    coin("XRP", "0", "0"),
])
FUNDING_BALANCE = [
    {"ccy": "USDT", "bal": "20", "availBal": "15", "frozenBal": "5"},
    {"ccy": "SOL", "bal": "1", "availBal": "1", "frozenBal": "0"},
]
SAVINGS_BALANCE = [{"ccy": "BTC", "amt": "0.001", "earnings": "0.00001", "loanAmt": "0.001", "pendingAmt": "0", "rate": "0.01"}]
STAKING_ORDERS = [
    {"ordId": "1", "protocolType": "staking", "state": "8", "investData": [{"ccy": "ETH", "amt": "0.5", "minAmt": "0.1", "maxAmt": "10"}],
     "earningData": [{"ccy": "ETH", "earningType": "0", "earnings": "0.001"}]},
    {"ordId": "2", "protocolType": "defi", "state": "8"},
]
TICKERS = [
    {"instId": "SOL-USDT", "last": "200"},
    {"instId": "SOL-EUR", "last": "180"},
    {"instId": "ETH-USDT", "last": "3000"},
    {"instId": "BTC-USDT", "last": "60000"},
    {"instId": "NOPRICE-USDT", "last": ""},
    {"instId": "ZERO-USDT", "last": "0"},
]
VALUATION = [{"totalBal": "2500", "ts": "1", "details": {"classic": "0", "earn": "1500", "funding": "200", "trading": "640"}}]

ANSWERS = {
    okx.TRADING_BALANCE: TRADING_BALANCE,
    okx.FUNDING_BALANCE: FUNDING_BALANCE,
    okx.SAVINGS_BALANCE: SAVINGS_BALANCE,
    okx.STAKING_ORDERS: STAKING_ORDERS,
    okx.ASSET_VALUATION: VALUATION,
    okx.TICKERS: TICKERS,
    okx_history.DEPOSIT_HISTORY: [],
    okx_history.WITHDRAWAL_HISTORY: [],
}
TOTAL_CHF = 2240.99


class Answer:
    """An OKX answer: a JSON body (None for a page that is not JSON, bytes for a file) and an HTTP status."""

    def __init__(self, body, status: int = 200) -> None:
        self.body, self.status = body, status

    def response(self, request: requests.PreparedRequest) -> requests.Response:
        response = requests.Response()
        response.status_code = self.status
        response.url = request.url
        response.request = request
        if isinstance(self.body, bytes):
            response._content = self.body
        else:
            response._content = b"<html>bad gateway</html>" if self.body is None else json.dumps(self.body).encode()
        return response


def ok(data) -> Answer:
    return Answer({"code": "0", "msg": "", "data": data})


class MockFXClient:
    def fetch_rate(self, base, quote, valuation_date):
        return USD_CHF


@pytest.fixture(autouse=True)
def okx_keys(monkeypatch):
    monkeypatch.setenv("OKX_API_KEY", FAKE_KEY)
    monkeypatch.setenv("OKX_API_SECRET", FAKE_SECRET)
    monkeypatch.setenv("OKX_API_PASSPHRASE", FAKE_PASSPHRASE)


@pytest.fixture(autouse=True)
def no_pause_between_history_pages(monkeypatch):
    monkeypatch.setattr(okx_history, "MIN_INTERVAL", 0)
    monkeypatch.setattr(okx_history, "FUNDING_INTERVAL", 0)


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
    """The requests OKX's session sent, as prepared requests."""

    @property
    def paths(self) -> list[str]:
        return [urlsplit(request.url).path for request in self]


def okx_says(answers: dict | None = None):
    """Serve each OKX request from `answers` (by default the made-up account), by path, by method and path for one
    that is not a GET, and by host for a file; yields what was sent."""
    served = {**ANSWERS, **(answers or {})}
    sent = Sent()

    def fake_send(adapter, request, **kwargs):
        sent.append(request)
        url = urlsplit(request.url)
        if url.hostname == FILE_HOST:
            return Answer(served[FILE_HOST](request)).response(request)
        assert url.hostname == HOST
        answer = served[url.path] if request.method == "GET" else served[(request.method, url.path)]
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


# The made-up account's bills, oldest first: USDC deposited, put into Simple Earn and taken out with 10 more, moved to
# the trading account, half of it into an isolated margin position and back, then swapped for TON.
def ms(at: str) -> str:
    return str(int(datetime.fromisoformat(at).replace(tzinfo=timezone.utc).timestamp() * 1000))


def funding_bill(bill_id: int, at: str, kind: str, ccy: str, change: str, balance: str) -> dict:
    return {"billId": str(bill_id), "ts": ms(at), "type": kind, "ccy": ccy, "balChg": change, "bal": balance,
            "clientId": "", "notes": ""}


def trading_bill(bill_id: int, at: str, sub_type: str, ccy: str, change: str, balance: str, inst_id: str = "",
                 position_change: str = "0", position: str = "0") -> dict:
    return {"instType": "MARGIN" if inst_id else "SPOT", "billId": str(bill_id), "subType": sub_type, "ts": ms(at),
            "balChg": change, "posBalChg": position_change, "bal": balance, "posBal": position, "sz": "1", "px": "",
            "ccy": ccy, "pnl": "0", "fee": "0", "mgnMode": "isolated" if inst_id else "cash", "instId": inst_id}


FUNDING_BILLS = [
    funding_bill(1, "2024-02-10T10:00:00", "1", "USDC", "100", "100"),
    funding_bill(2, "2024-02-12T10:00:00", "75", "USDC", "-100", "0"),
    funding_bill(3, "2024-03-15T10:00:00", "76", "USDC", "110", "110"),
    funding_bill(4, "2024-03-15T10:00:01", "131", "USDC", "-110", "0"),
]
TRADING_Q1 = [
    trading_bill(11, "2024-03-15T10:00:02", "11", "USDC", "110", "110"),
    trading_bill(12, "2024-03-20T10:00:00", "160", "USDC", "-50", "60", "BTC-USDC", "50", "50"),
]
TRADING_Q2 = [
    trading_bill(13, "2024-04-05T10:00:00", "161", "USDC", "50", "110", "BTC-USDC", "-50", "0"),
    trading_bill(14, "2024-04-06T10:00:00", "2", "USDC", "-110", "0"),
    trading_bill(15, "2024-04-06T10:00:00", "1", "TON", "20", "20"),
]
RECENT_TRADING = [trading_bill(16, "2024-07-02T10:00:00", "2", "TON", "-5", "15"),
                  trading_bill(17, "2024-07-02T10:00:00", "1", "USDT", "25", "25")]
# OKX's index of TON in USD by month: [ts, open, high, low, close, confirm], newest first; July's has not closed.
# TON became GRAM: OKX keeps the index's past under the old ticker.
TON_INDEX = [[ms("2024-07-01T00:00:00"), "6", "6", "6", "6.5", "0"]] + [
    [ms(f"2024-{month:02d}-01T00:00:00"), "5", "5", "5", "5", "1"] for month in (6, 5, 4, 3)]
LOADING_PATHS = frozenset({okx_history.FUNDING_BILLS, okx_history.TRADING_BILLS, okx_history.BILLS_ARCHIVE,
                           okx.INDEX_CANDLES})
LOADED_AT = "2024-07-10 12:00:00"


def archive_file(bills: list[dict]) -> bytes:
    """A quarter's file as OKX sends it: one CSV in a zip, newest first, its ids behind a quote."""
    text = io.StringIO()
    writer = csv.DictWriter(text, fieldnames=list(trading_bill(0, "2024-01-01T00:00:00", "1", "X", "0", "0")))
    writer.writeheader()
    for bill in reversed(bills):
        writer.writerow({**bill, "billId": "'" + bill["billId"]})
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        archive.writestr("made-up/bills_history_archive.csv", text.getvalue())
    return content.getvalue()


def query(request) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(urlsplit(request.url).query).items()}


def newest_first(bills: list[dict], request) -> Answer:
    asked = query(request)
    rows = sorted(bills, key=lambda bill: -int(bill["billId"]))
    rows = [r for r in rows if "after" not in asked or int(r["billId"]) < int(asked["after"])]
    rows = [r for r in rows if "begin" not in asked or int(r["ts"]) >= int(asked["begin"])]
    return ok(rows[:int(asked["limit"])])


class FakeBills:
    """OKX's bills of the made-up account. A quarter's file is ready once OKX was asked for it and its link was looked
    at `looks_to_ready` times more."""

    def __init__(self, funding=None, files=None, recent=None, looks_to_ready: int = 1, asked=()) -> None:
        self.funding = FUNDING_BILLS if funding is None else funding
        self.files = {"2024Q1": TRADING_Q1, "2024Q2": TRADING_Q2} if files is None else files
        self.recent = RECENT_TRADING if recent is None else recent
        self.looks_to_ready = looks_to_ready
        self.looks_left = {quarter: 0 for quarter in asked}
        self.applied: list[str] = []
        self.failed: set[str] = set()

    def answers(self) -> dict:
        return {okx_history.FUNDING_BILLS: lambda request: newest_first(self.funding, request),
                okx_history.TRADING_BILLS: lambda request: newest_first(self.recent, request),
                okx_history.BILLS_ARCHIVE: self.link, ("POST", okx_history.BILLS_ARCHIVE): self.apply,
                okx.INDEX_CANDLES: self.index, FILE_HOST: self.file}

    def link(self, request) -> Answer:
        quarter = query(request)["year"] + query(request)["quarter"]
        if quarter not in self.looks_left:
            return Answer({"code": okx_history.NOT_APPLIED, "msg": "Initiate a download request first", "data": []})
        if quarter in self.failed:
            self.failed.discard(quarter)
            return ok([{"fileHref": "", "state": "failed", "ts": "1"}])
        if self.looks_left[quarter] > 0:
            self.looks_left[quarter] -= 1
            return ok([{"fileHref": "", "state": "ongoing", "ts": "1"}])
        return ok([{"fileHref": f"https://{FILE_HOST}/{quarter}.zip?signed=made-up", "state": "finished", "ts": "1"}])

    def apply(self, request) -> Answer:
        asked = json.loads(request.body)
        quarter = asked["year"] + asked["quarter"]
        self.applied.append(quarter)
        self.looks_left[quarter] = self.looks_to_ready
        return ok([{"result": "false", "ts": "1"}])

    def file(self, request) -> bytes:
        return archive_file(self.files[urlsplit(request.url).path.strip("/").removesuffix(".zip")])

    def index(self, request) -> Answer:
        if query(request)["instId"] == "TON-USD":
            return ok(TON_INDEX)
        return Answer({"code": okx.NO_SUCH_INDEX, "msg": "Instrument ID doesn't exist", "data": []})


class FakePrices:
    """The market: no TON (OKX quotes it), BTC at 50000, USD/CHF known every month."""

    def usd_price(self, asset, day):
        if asset in reconstruct.USD_STABLECOINS:
            return 1.0
        return {"BTC": 50000.0}.get(asset)

    def chf_rate(self, currency, day):
        return USD_CHF if currency == "USD" else None


def load(repo, bills: FakeBills, wait_s: float = 3600.0) -> okx_history.Loaded:
    """Load the made-up bills on LOADED_AT, never pausing."""
    with okx_says(bills.answers()), freeze_time(LOADED_AT), patch("time.sleep"):
        return okx.load_bills(repo, wait_s=wait_s)


def lines(repo) -> dict[str, dict]:
    return {h["label"]: h for h in repo.list_holdings() if h["source"] == "okx"}


MONEY_MOVING_SEGMENT = re.compile(r"^(order|orders|batch-orders|order-algo|cancel-.*|amend-.*|close-position|.*transfer.*|"
                                  r"withdrawal|withdraw(?!al-history$).*|purchase|redeem|convert.*)$")


def moves_money(path: str) -> bool:
    """Whether a path has a segment naming an order, a transfer, a withdrawal, a purchase, a redemption or a conversion."""
    return any(MONEY_MOVING_SEGMENT.match(segment) for segment in path.split("/"))


def signature(message: str) -> str:
    return base64.b64encode(hmac.new(FAKE_SECRET.encode(), message.encode(), hashlib.sha256).digest()).decode()


class TestConfiguration:

    def test_it_needs_the_key_the_secret_and_the_passphrase(self, monkeypatch):
        assert okx.is_configured()
        for name in ("OKX_API_KEY", "OKX_API_SECRET", "OKX_API_PASSPHRASE"):
            monkeypatch.setenv(name, "  ")
            assert not okx.is_configured()
            monkeypatch.setenv(name, "fake")

    def test_a_request_without_keys_is_refused_before_it_is_sent(self, monkeypatch):
        monkeypatch.delenv("OKX_API_PASSPHRASE")
        with okx_says() as sent, pytest.raises(RuntimeError, match="OKX_API_PASSPHRASE"):
            okx.get_held()
        assert sent == []


class TestRequests:

    def test_a_request_is_signed_with_the_timestamp_method_and_path_and_names_itself(self):
        with okx_says() as sent, freeze_time("2026-06-16 12:00:00.123456"):
            okx.get_held()

        headers = sent[0].headers
        assert {name: headers[name] for name in ("OK-ACCESS-KEY", "OK-ACCESS-SIGN", "OK-ACCESS-TIMESTAMP",
                                                  "OK-ACCESS-PASSPHRASE", "User-Agent")} == {
            "OK-ACCESS-KEY": FAKE_KEY,
            "OK-ACCESS-SIGN": signature("2026-06-16T12:00:00.123Z" + "GET" + okx.TRADING_BALANCE),
            "OK-ACCESS-TIMESTAMP": "2026-06-16T12:00:00.123Z",
            "OK-ACCESS-PASSPHRASE": FAKE_PASSPHRASE,
            "User-Agent": "finance-dash"}
        assert FAKE_SECRET not in headers.values()

    def test_the_query_is_part_of_what_is_signed(self):
        with okx_says() as sent, freeze_time("2026-06-16 12:00:00"):
            okx.get_valuation_usd()

        assert sent[0].url.endswith("/api/v5/asset/asset-valuation?ccy=USD")
        assert sent[0].headers["OK-ACCESS-SIGN"] == signature("2026-06-16T12:00:00.000Z" + "GET" + "/api/v5/asset/asset-valuation?ccy=USD")

    def test_the_prices_are_read_without_keys_but_with_a_user_agent(self):
        with okx_says() as sent:
            okx.get_tickers()

        assert sent[0].url.endswith("/api/v5/market/tickers?instType=SPOT")
        assert sent[0].headers["User-Agent"] == "finance-dash"
        assert not any(name.startswith("OK-ACCESS") for name in sent[0].headers)

    def test_a_pair_with_no_price_is_left_out_of_the_tickers(self):
        with okx_says():
            assert okx.get_tickers() == {"SOLUSDT": 200.0, "SOLEUR": 180.0, "ETHUSDT": 3000.0, "BTCUSDT": 60000.0}

    def test_an_account_valued_at_nothing_has_no_valuation(self):
        with okx_says({okx.ASSET_VALUATION: []}):
            assert okx.get_valuation_usd() == {}

    @pytest.mark.parametrize("code", sorted(okx.KEY_REFUSED_CODES))
    def test_a_refused_key_is_told_apart_from_other_failures(self, code):
        refused = Answer({"code": code, "msg": "no", "data": []}, status=401)
        with okx_says({okx.TRADING_BALANCE: refused}), pytest.raises(okx.KeyRefused):
            okx.get_held()

    def test_any_other_code_is_a_failure_even_when_the_http_answer_is_fine(self):
        busy = Answer({"code": "50011", "msg": "Too many requests", "data": []})
        with okx_says({okx.TRADING_BALANCE: busy}), pytest.raises(requests.HTTPError, match="50011"):
            okx.get_held()

    def test_an_error_page_that_is_not_json_is_an_http_failure(self):
        with okx_says({okx.TRADING_BALANCE: Answer(None, status=502)}), pytest.raises(requests.HTTPError):
            okx.get_held()


class TestReadOnly:

    def test_a_whole_sync_sends_only_get_requests_to_read_paths(self, repo):
        with okx_says() as sent:
            okx.sync_okx(repo, fx_client=MockFXClient())

        assert {request.method for request in sent} == {"GET"}
        assert set(sent.paths) == okx.READ_ONLY_PATHS - LOADING_PATHS
        assert not any(moves_money(path) for path in sent.paths)
        assert all(request.body is None for request in sent)

    def test_loading_the_bills_sends_gets_to_read_paths_and_no_other_request_than_the_one_post(self, repo):
        bills = FakeBills()
        with okx_says(bills.answers()) as sent, freeze_time(LOADED_AT), patch("time.sleep"):
            assert okx.load_bills(repo, wait_s=3600).whole
            reconstruct.rebuild_okx(repo, prices=reconstruct.OkxPrices(FakePrices()), today=date(2024, 7, 10))

        to_okx = [r for r in sent if urlsplit(r.url).hostname == HOST]
        assert {(r.method, urlsplit(r.url).path) for r in to_okx if r.method != "GET"} == {("POST", okx_history.BILLS_ARCHIVE)}
        assert {urlsplit(r.url).path for r in to_okx if r.method == "GET"} == LOADING_PATHS
        assert all(r.body is None for r in to_okx if r.method == "GET")
        assert [json.loads(r.body) for r in to_okx if r.method == "POST"] == [
            {"year": "2024", "quarter": "Q1"}, {"year": "2024", "quarter": "Q2"}]
        files = [r for r in sent if urlsplit(r.url).hostname == FILE_HOST]
        assert {r.method for r in files} == {"GET"} and len(files) == 2
        assert not any(name.startswith("OK-ACCESS") for r in files for name in r.headers)

    def test_the_client_sends_no_other_method_than_get_but_the_one_post_for_a_file_of_bills(self):
        sending = {"post", "put", "patch", "delete", "request", "send", "head", "options"}
        calls = []
        for module in (okx, okx_history, okx_command):
            tree = ast.parse(Path(module.__file__).read_text())
            inside = {}  # each node of the module: the innermost function it is in
            for function in ast.walk(tree):
                if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    inside.update({id(node): getattr(function, "name", "<lambda>") for node in ast.walk(function)})
            calls += [(inside.get(id(node), "<module>"), node.func.attr, [ast.unparse(a) for a in node.args])
                      for node in ast.walk(tree) if isinstance(node, ast.Call)
                      and isinstance(node.func, ast.Attribute) and node.func.attr in sending]

        assert calls == [("apply_for_bills_archive", "post", ["f'{OKX_API_BASE}{history.BILLS_ARCHIVE}'"])]

    def test_the_one_post_asks_only_for_a_quarter_s_file_and_is_signed_over_its_body(self):
        with okx_says({("POST", okx_history.BILLS_ARCHIVE): [{"result": "false", "ts": "1"}]}) as sent, \
                freeze_time("2026-06-16 12:00:00"):
            assert okx.apply_for_bills_archive(2024, "Q1") == {"result": "false", "ts": "1"}

        [request] = sent
        body = '{"year":"2024","quarter":"Q1"}'
        assert (request.method, request.url) == ("POST", f"https://{HOST}{okx_history.BILLS_ARCHIVE}")
        assert request.body == body and json.loads(body) == {"year": "2024", "quarter": "Q1"}
        assert request.headers["Content-Type"] == "application/json"
        assert request.headers["OK-ACCESS-SIGN"] == signature(
            "2026-06-16T12:00:00.000Z" + "POST" + okx_history.BILLS_ARCHIVE + body)

    @pytest.mark.parametrize("year, quarter", [(2020, "Q4"), (10000, "Q1"), (2024, "Q5"), (2024, "q1"),
                                               (2024, "Q1&type=1")])
    def test_the_one_post_is_never_sent_for_anything_but_a_year_and_a_quarter(self, year, quarter):
        with okx_says() as sent, pytest.raises(ValueError, match="not a quarter"):
            okx.apply_for_bills_archive(year, quarter)
        assert sent == []

    def test_the_one_post_is_never_sent_without_keys(self, monkeypatch):
        monkeypatch.delenv("OKX_API_KEY")
        with okx_says() as sent, pytest.raises(RuntimeError):
            okx.apply_for_bills_archive(2024, "Q1")
        assert sent == []

    def test_a_file_is_downloaded_without_the_key(self):
        with okx_says({FILE_HOST: lambda request: b"bills"}) as sent:
            assert okx.download_bills_file(f"https://{FILE_HOST}/q.zip?signed=made-up") == b"bills"

        [request] = sent
        assert request.method == "GET"
        assert not any(name.startswith("OK-ACCESS") for name in request.headers)

    def test_a_link_that_is_not_https_is_never_downloaded(self):
        with okx_says() as sent, pytest.raises(ValueError, match="https"):
            okx.download_bills_file(f"http://{FILE_HOST}/q.zip")
        assert sent == []

    def test_no_path_that_moves_money_is_a_read_path(self):
        assert not any(moves_money(path) for path in okx.READ_ONLY_PATHS)

    @pytest.mark.parametrize("path", ["/api/v5/trade/order", "/api/v5/trade/batch-orders", "/api/v5/asset/transfer",
                                      "/api/v5/asset/withdrawal", "/api/v5/finance/staking-defi/purchase",
                                      "/api/v5/trade/cancel-order", "/api/v5/asset/convert/estimate-quote"])
    def test_the_money_moving_check_catches_the_endpoints_it_stands_guard_against(self, path):
        assert moves_money(path)

    @pytest.mark.parametrize("path", ["/api/v5/trade/order", "/api/v5/asset/transfer", "/api/v5/asset/withdrawal",
                                      "/api/v5/finance/staking-defi/purchase"])
    def test_a_path_that_is_not_a_read_path_is_never_sent(self, path):
        with okx_says() as sent, pytest.raises(ValueError, match="not a path"):
            okx._get(path)
        assert sent == []


class TestIPv4:

    def test_the_okx_session_binds_its_sockets_to_ipv4_for_https(self):
        adapter = okx._SESSION.get_adapter("https://www.okx.com/api/v5/account/balance")

        assert isinstance(adapter, IPv4Adapter)
        assert adapter.poolmanager.connection_pool_kw["source_address"] == ("0.0.0.0", 0)

    def test_other_sessions_are_left_as_they_were(self):
        assert not isinstance(requests.Session().get_adapter("https://api.bitget.com/"), IPv4Adapter)


class TestSync:

    def test_every_account_is_stored_coin_by_coin(self, repo):
        with okx_says(), freeze_time("2026-06-16 12:00:00"):
            assert okx.sync_okx(repo, fx_client=MockFXClient()) == 7

        stored = lines(repo)
        assert {label: (h["value_chf"], h["native_amount"], h["native_currency"]) for label, h in stored.items()} == {
            "OKX Trading SOL": (360.0, 2.0, "SOL"),              # at OKX's own value: 400 USD
            "OKX Trading USDT": (8.99, 10.0, "USDT"),
            "OKX Trading ETH": (270.0, 0.1, "ETH"),              # no OKX value: 0.1 ETH at 3000 USDT
            "OKX Funding USDT": (18.0, 20.0, "USDT"),            # free and frozen
            "OKX Funding SOL": (180.0, 1.0, "SOL"),              # at the public price: 200 USDT, not the EUR pair
            "OKX Earn BTC": (54.0, 0.001, "BTC"),
            "OKX Staking ETH": (1350.0, 0.5, "ETH"),             # an order without invested coins adds nothing
        }
        assert all(h["source_type"] == "api" and h["asset_class"] == "crypto" for h in stored.values())
        assert sum(h["value_chf"] for h in stored.values()) == pytest.approx(TOTAL_CHF)

    def test_it_reads_each_account_and_the_prices_once(self, repo):
        with okx_says() as sent:
            okx.sync_okx(repo, fx_client=MockFXClient())

        assert sorted(request.url.removeprefix("https://www.okx.com") for request in sent) == [
            "/api/v5/account/balance",
            "/api/v5/asset/asset-valuation?ccy=USD",
            "/api/v5/asset/balances",
            "/api/v5/asset/deposit-history?limit=100",
            "/api/v5/asset/withdrawal-history?limit=100",
            "/api/v5/finance/savings/balance",
            "/api/v5/finance/staking-defi/orders-active",
            "/api/v5/market/tickers?instType=SPOT"]

    def test_a_coin_no_pair_prices_is_named_in_the_log_and_left_out(self, repo, caplog):
        with okx_says(), caplog.at_level(logging.WARNING):
            okx.sync_okx(repo, fx_client=MockFXClient())

        assert "OKX Trading coins no pair prices, left out: OBSCURE" in caplog.text
        assert not any("OBSCURE" in label for label in lines(repo))

    def test_a_coin_held_in_two_places_of_one_account_is_one_line(self, repo):
        savings = [{"ccy": "BTC", "amt": "0.001"}, {"ccy": "BTC", "amt": "0.002"}]
        with okx_says({okx.SAVINGS_BALANCE: savings}):
            okx.sync_okx(repo, fx_client=MockFXClient())

        assert (lines(repo)["OKX Earn BTC"]["native_amount"], lines(repo)["OKX Earn BTC"]["value_chf"]) == (0.003, 162.0)

    def test_a_part_okx_values_above_zero_that_nothing_was_read_in_is_named_in_the_log(self, repo, caplog):
        valuation = [{"details": {"classic": "12.5", "earn": "1500", "funding": "200", "trading": "640"}}]
        with okx_says({okx.ASSET_VALUATION: valuation, okx.STAKING_ORDERS: [], okx.SAVINGS_BALANCE: []}), \
                caplog.at_level(logging.WARNING):
            okx.sync_okx(repo, fx_client=MockFXClient())

        assert "OKX values its classic account at 12.50 USD, but nothing was read there" in caplog.text
        assert "OKX values its earn account at 1500.00 USD, but nothing was read there" in caplog.text
        assert "funding account" not in caplog.text and "trading account" not in caplog.text

    def test_nothing_is_said_when_every_part_okx_values_was_read(self, repo, caplog):
        with okx_says(), caplog.at_level(logging.WARNING):
            okx.sync_okx(repo, fx_client=MockFXClient())

        assert "but nothing was read there" not in caplog.text

    def test_the_lines_stored_before_are_replaced(self, repo):
        repo.upsert_holding("okx", "api", "crypto", 5.0, "OKX Trading OLD", 5.0, "USDT")
        repo.upsert_holding("wise", "api", "cash", 7.0, "Wise CHF")

        with okx_says():
            okx.sync_okx(repo, fx_client=MockFXClient())

        assert "OKX Trading OLD" not in lines(repo)
        assert [h["label"] for h in repo.list_holdings() if h["source"] == "wise"] == ["Wise CHF"]

    def test_an_account_holding_nothing_is_still_read_as_a_zero_line(self, repo):
        empty = {okx.TRADING_BALANCE: trading([]), okx.FUNDING_BALANCE: [], okx.SAVINGS_BALANCE: [], okx.STAKING_ORDERS: []}
        with okx_says(empty):
            assert okx.sync_okx(repo, fx_client=MockFXClient()) == 1

        assert {label: h["value_chf"] for label, h in lines(repo).items()} == {"OKX Trading": 0.0}

    def test_a_failed_read_leaves_what_was_stored(self, repo):
        repo.upsert_holding("okx", "api", "crypto", 5.0, "OKX Trading OLD", 5.0, "USDT")

        with okx_says({okx.TICKERS: Answer(None, status=503)}), pytest.raises(requests.HTTPError):
            okx.sync_okx(repo, fx_client=MockFXClient())

        assert set(lines(repo)) == {"OKX Trading OLD"}


class TestSyncAll:

    def test_the_daily_sync_reads_okx_and_records_it_under_crypto(self, client):
        repo = app.state.repository
        with okx_says(), patch("backend.fx.service.FrankfurterClient", return_value=MockFXClient()):
            resp = client.post("/sync/all")

        assert resp.json() == {"ok": ["okx"], "error": []}
        assert sum(h["value_chf"] for h in lines(repo).values()) == pytest.approx(TOTAL_CHF)
        assert repo.get_last_sync_log("okx")["status"] == "ok"
        assert source_freshness(repo)[0]["label"] == "OKX"

    def test_without_keys_okx_is_not_read(self, client, monkeypatch):
        monkeypatch.delenv("OKX_API_KEY")
        with okx_says() as sent:
            resp = client.post("/sync/all")

        assert resp.json() == {"ok": [], "error": []}
        assert sent == []

    def test_a_refused_key_is_reported_as_such_and_the_secrets_stay_out_of_the_log(self, client, caplog):
        refused = Answer({"code": "50110", "msg": "Your IP 203.0.113.9 is not included in your API key's IP whitelist.", "data": []},
                         status=401)
        with okx_says({okx.TRADING_BALANCE: refused}), caplog.at_level(logging.INFO):
            resp = client.post("/sync/all")

        assert resp.status_code == 502
        log = app.state.repository.get_last_sync_log("okx")
        assert (log["status"], log["message"]) == ("error", engine.KEY_REFUSED)
        assert all(secret not in caplog.text for secret in (FAKE_KEY, FAKE_SECRET, FAKE_PASSPHRASE, "203.0.113.9"))

    def test_an_unreachable_okx_is_reported_as_no_connection(self, client):
        with patch.object(HTTPAdapter, "send", side_effect=requests.ConnectionError("no route")):
            client.post("/sync/all")

        assert app.state.repository.get_last_sync_log("okx")["message"] == engine.NO_CONNECTION


class TestPast:

    def test_the_past_before_the_first_read_is_a_gap_not_a_value(self, repo):
        with okx_says(), freeze_time("2026-12-14 06:00:00"):
            okx.sync_okx(repo, fx_client=MockFXClient())
            repo.upsert_snapshot("2026-12-14", "okx", TOTAL_CHF, 0.0, 0.0, 0.0, asset_class="crypto")

            okx.refresh_past(repo)

        assert [(g["source"], g["start"], g["end"], g["reason"]) for g in repo.list_history_gaps()] == [
            ("okx", None, "2026-12-13", reconstruct.OKX_GAP)]
        assert [s for s in repo.list_snapshots() if s["reconstructed"]] == []

    def test_an_account_never_read_has_no_gap(self, repo):
        reconstruct.rebuild_okx(repo, today=date(2026, 12, 14))

        assert repo.list_history_gaps() == []

    def test_the_dashboard_curve_says_okx_is_missing_before_it_was_read(self, repo):
        repo.upsert_snapshot("2026-10-31", "binance", 100.0, 0.0, 100.0, 0.0, asset_class="crypto")
        repo.upsert_snapshot("2026-10-31", "total", 100.0, 0.0, 100.0, 0.0)
        repo.upsert_snapshot("2026-12-14", "okx", 50.0, 0.0, 50.0, 0.0, asset_class="crypto")
        repo.replace_reconstruction([], [{"source": "okx", "start": None, "end": "2026-12-13", "reason": "r"}], source="okx")

        history = monthly_history(repo, 150.0, date(2026, 12, 14), "crypto")

        assert [(m["month"], m["missing"]) for m in history["months"]] == [
            ("2026-10", ["okx"]), ("2026-11", ["okx"]), ("2026-12", [])]

    def test_the_full_rebuild_keeps_the_gap_beside_the_other_accounts(self, repo):
        repo.upsert_snapshot("2026-12-14", "okx", 50.0, 0.0, 50.0, 0.0, asset_class="crypto")
        repo.upsert_holding("okx", "api", "crypto", 50.0, "OKX Trading")

        summary = reconstruct.rebuild(repo, prices=object(), today=date(2026, 12, 14))

        assert "okx: nothing reconstructed; gap start to 2026-12-13" in summary
        assert [g["source"] for g in repo.list_history_gaps()] == ["okx"]

    def test_a_failure_to_rebuild_the_past_never_fails_the_sync(self, repo, caplog):
        with okx_says(), patch("backend.sources.okx.rebuild_okx", side_effect=RuntimeError("boom")):
            assert okx.sync_okx(repo, fx_client=MockFXClient()) == 7

        assert "rebuilding OKX's past failed" in caplog.text


DEPOSIT_ROWS = [
    {"depId": "d2", "ccy": "USDT", "amt": "75.5", "state": "2", "ts": "1711469406000", "chain": "USDT-Optimism"},
    {"depId": "d1", "ccy": "USDC", "amt": "90", "state": "2", "ts": "1709023907000", "chain": "USDC-Solana"},
]


class TestHistory:

    def stored(self, repo, dataset):
        return {r["record_id"]: json.loads(r["payload"]) for r in repo.list_history_records("okx", dataset)}

    def test_the_deposits_and_withdrawals_okx_serves_are_stored_by_its_own_ids(self, repo):
        withdrawal = {"wdId": "w1", "ccy": "USDT", "amt": "20", "fee": "1", "state": "2", "ts": "1711999999000"}
        with okx_says({okx_history.DEPOSIT_HISTORY: DEPOSIT_ROWS, okx_history.WITHDRAWAL_HISTORY: [withdrawal]}):
            okx.sync_okx(repo, fx_client=MockFXClient())

        assert set(self.stored(repo, "deposits")) == {"d1", "d2"}
        assert set(self.stored(repo, "withdrawals")) == {"w1"}
        assert [r["occurred_at"] for r in repo.list_history_records("okx", "deposits")] == [
            "2024-02-27T08:51:47+00:00", "2024-03-26T16:10:06+00:00"]

    def test_reading_them_again_stores_nothing_twice(self, repo):
        with okx_says({okx_history.DEPOSIT_HISTORY: DEPOSIT_ROWS}):
            okx.sync_okx(repo, fx_client=MockFXClient())
            okx.sync_okx(repo, fx_client=MockFXClient())

        assert len(repo.list_history_records("okx", "deposits")) == 2

    def test_a_full_page_asks_for_the_records_older_than_its_last(self, repo):
        newest_first = [{"depId": f"d{n}", "ccy": "USDT", "amt": "1", "state": "2", "ts": str(1_700_000_000_000 - n)}
                        for n in range(120)]

        def page(request):
            after = parse_qs(urlsplit(request.url).query).get("after")
            older = [r for r in newest_first if not after or int(r["ts"]) < int(after[0])]
            return ok(older[:okx_history.PAGE])

        with okx_says({okx_history.DEPOSIT_HISTORY: page}) as sent:
            okx.sync_okx(repo, fx_client=MockFXClient())

        assert len(self.stored(repo, "deposits")) == 120
        assert [parse_qs(urlsplit(r.url).query).get("after") for r in sent if r.url.find("deposit-history") > 0] == [
            None, [newest_first[99]["ts"]]]

    def test_a_failed_read_of_them_never_fails_the_balances(self, repo, caplog):
        with okx_says({okx_history.DEPOSIT_HISTORY: Answer(None, status=502)}), caplog.at_level(logging.INFO):
            assert okx.sync_okx(repo, fx_client=MockFXClient()) == 7

        assert "okx.deposits: error" in caplog.text
        assert len(lines(repo)) == 7

    def test_a_failure_outside_a_dataset_is_logged_and_never_fails_the_sync(self, repo, caplog):
        with okx_says(), patch("backend.sources.okx.history.refresh", side_effect=RuntimeError("boom")):
            assert okx.sync_okx(repo, fx_client=MockFXClient()) == 7

        assert "reading OKX's deposits and withdrawals failed" in caplog.text


class TestOverview:

    def places(self, repo) -> None:
        repo.replace_crypto_places([
            {"key": "okx", "kind": "exchange", "name": "OKX", "access": "open", "holding": "held_unmeasured"},
            {"key": "bybit", "kind": "exchange", "name": "Bybit", "access": "open", "holding": "held_unmeasured"}])

    def not_connected(self, overview) -> list[str]:
        return [r["label"] for r in overview["not_connected"] if r["key"].startswith("place-")]

    def source(self, total) -> dict:
        return {"okx": {"label": "OKX", "total_chf": total, "asset_class": "crypto", "as_of": "2026-12-14", "stale": False}}

    def test_okx_is_not_connected_until_a_reading_of_it_is_stored(self, repo):
        self.places(repo)

        overview = build_overview(repo, self.source(None), 0.0, date(2026, 12, 14))

        assert self.not_connected(overview) == ["Bybit", "OKX"]

    def test_once_read_okx_is_an_asset_with_its_balance_and_only_the_other_exchange_is_not_connected(self, repo):
        self.places(repo)

        overview = build_overview(repo, self.source(TOTAL_CHF), TOTAL_CHF, date(2026, 12, 14))

        assert [(a["source"], a["value_chf"], a["asset_class"]) for a in overview["assets"]] == [("okx", TOTAL_CHF, "crypto")]
        assert overview["assets"][0]["income_note"] == "OKX's income cannot be worked out from what is stored."
        assert self.not_connected(overview) == ["Bybit"]


class TestBills:

    def stored(self, repo, dataset) -> list[str]:
        return [r["record_id"] for r in repo.list_history_records("okx", dataset)]

    def test_every_bill_is_stored_under_its_own_id_and_the_bills_are_marked_whole(self, repo):
        loaded = load(repo, FakeBills())

        assert loaded.whole
        assert self.stored(repo, okx_history.FUNDING_DATASET) == ["1", "2", "3", "4"]
        assert self.stored(repo, okx_history.TRADING_DATASET) == ["11", "12", "13", "14", "15", "16", "17"]
        assert okx_history.stored_ledger(repo).whole_until == "2024-07-10"
        assert loaded.lines[-1] == "bills whole and checked up to 2024-07-10: 15 balances"

    def test_each_quarter_before_this_one_is_asked_for_once_and_downloaded_once_ready(self, repo):
        bills = FakeBills(looks_to_ready=2)

        loaded = load(repo, bills)

        assert bills.applied == ["2024Q1", "2024Q2"]
        assert loaded.lines[1:5] == ["trading bills of 2024 Q1: asked OKX to prepare the file",
                                     "trading bills of 2024 Q2: asked OKX to prepare the file",
                                     "trading bills of 2024 Q1: 2 stored", "trading bills of 2024 Q2: 3 stored"]

    def test_no_more_quarters_are_asked_for_in_a_run_than_okx_takes_in_a_day(self, repo):
        bills = FakeBills(funding=[funding_bill(1, "2021-01-05T10:00:00", "1", "USDC", "5", "5")], looks_to_ready=99)

        loaded = load(repo, bills, wait_s=0)

        assert len(okx_history.ended_quarters(date(2021, 1, 5), date(2024, 7, 10))) == 14
        assert bills.applied == [f"{year}Q{n}" for year in (2021, 2022, 2023) for n in (1, 2, 3, 4)]
        assert loaded.lines[-1].startswith("OKX is still preparing the trading bills of 2021 Q1,")
        assert "2024 Q2: run this again later" in loaded.lines[-1]

    def test_a_quarter_already_asked_for_is_not_asked_for_again(self, repo):
        bills = FakeBills(asked=["2024Q1", "2024Q2"])

        assert load(repo, bills).whole
        assert bills.applied == []

    def test_a_quarter_okx_failed_to_prepare_is_asked_for_again(self, repo):
        bills = FakeBills(asked=["2024Q1", "2024Q2"])
        bills.failed = {"2024Q2"}

        assert load(repo, bills).whole
        assert bills.applied == ["2024Q2"]

    def test_files_not_ready_in_time_leave_the_bills_unmarked_and_are_named(self, repo):
        bills = FakeBills(looks_to_ready=99)

        loaded = load(repo, bills, wait_s=600)

        assert not loaded.whole
        assert loaded.lines[-1].startswith("OKX is still preparing the trading bills of 2024 Q1, 2024 Q2: run this again")
        assert okx_history.stored_ledger(repo) is None
        assert bills.applied == ["2024Q1", "2024Q2"]

    def test_a_quarter_stored_is_not_read_again(self, repo):
        load(repo, FakeBills())
        again = FakeBills()
        with okx_says(again.answers()) as sent, freeze_time(LOADED_AT), patch("time.sleep"):
            assert okx.load_bills(repo).whole

        assert okx_history.BILLS_ARCHIVE not in sent.paths and again.applied == []

    def test_the_trading_bills_of_this_quarter_are_read_from_its_first_day_page_by_page(self, repo, monkeypatch):
        monkeypatch.setattr(okx_history, "PAGE", 1)
        with okx_says(FakeBills().answers()) as sent, freeze_time(LOADED_AT), patch("time.sleep"):
            okx.load_bills(repo, wait_s=3600)

        asked = [query(r) for r in sent if urlsplit(r.url).path == okx_history.TRADING_BILLS]
        assert [(q["begin"], q.get("after")) for q in asked] == [(str(date_to_ms("2024-07-01")), None),
                                                                 (str(date_to_ms("2024-07-01")), "17"),
                                                                 (str(date_to_ms("2024-07-01")), "16")]

    def test_bills_found_not_whole_on_a_later_load_are_no_longer_rebuilt_from(self, repo):
        load(repo, FakeBills())
        late = trading_bill(18, "2024-07-03T10:00:00", "2", "USDT", "-5", "1")

        with pytest.raises(okx_history.BillsError, match="does not follow"):
            load(repo, FakeBills(recent=[*RECENT_TRADING, late]))
        assert okx_history.stored_ledger(repo) is None

    def test_a_coin_renamed_one_for_one_keeps_its_balance_without_a_bill_for_the_rename(self, repo):
        after_rename = trading_bill(16, "2024-07-02T10:00:00", "2", "GRAM", "-5", "15")

        assert load(repo, FakeBills(recent=[after_rename, RECENT_TRADING[1]])).whole
        assert {(e.coin, e.balance) for e in okx_history.stored_ledger(repo).entries if e.account == "Trading"
                and e.coin in ("TON", "GRAM")} == {("GRAM", 20), ("GRAM", 15)}

    def test_a_missing_bill_is_found_and_nothing_is_marked_whole(self, repo):
        bills = FakeBills(files={"2024Q1": TRADING_Q1[:1], "2024Q2": TRADING_Q2})

        with pytest.raises(okx_history.BillsError, match="USDC balance 110 does not follow from 110 \\+50; OKX's ledger is missing rows"):
            load(repo, bills)
        assert okx_history.stored_ledger(repo) is None

    def test_a_move_into_a_product_the_bills_cannot_follow_is_refused_by_its_type(self, repo):
        dual = funding_bill(5, "2024-03-16T10:00:00", "160", "USDC", "0", "0")

        with pytest.raises(okx_history.BillsError, match="bill types 160"):
            load(repo, FakeBills(funding=[*FUNDING_BILLS, dual]))
        assert okx_history.stored_ledger(repo) is None

    def test_any_other_failure_to_read_a_file_s_link_stops_the_load(self, repo):
        bills = FakeBills()
        busy = Answer({"code": "50011", "msg": "Too many requests", "data": []})
        with okx_says({**bills.answers(), okx_history.BILLS_ARCHIVE: busy}), freeze_time(LOADED_AT), \
                patch("time.sleep"), pytest.raises(okx.OkxError, match="50011"):
            okx.load_bills(repo)

        assert bills.applied == [] and okx_history.stored_ledger(repo) is None

    def test_an_account_without_a_funding_bill_has_nothing_to_load(self, repo):
        loaded = load(repo, FakeBills(funding=[]))

        assert not loaded.whole and loaded.lines[-1] == "OKX's funding account has no bill: nothing to rebuild from"

    def test_a_failed_read_of_the_funding_bills_stops_before_any_file_is_asked_for(self, repo):
        bills = FakeBills()
        answers = {**bills.answers(), okx_history.FUNDING_BILLS: Answer(None, status=502)}
        with okx_says(answers), freeze_time(LOADED_AT), patch("time.sleep"):
            loaded = okx.load_bills(repo)

        assert not loaded.whole and loaded.lines[0].startswith("okx.funding_bills: error")
        assert bills.applied == []

    @pytest.mark.parametrize("first, today, quarters", [
        (date(2024, 2, 27), date(2024, 3, 1), []),
        (date(2024, 2, 27), date(2024, 4, 1), [(2024, "Q1")]),
        (date(2024, 11, 2), date(2025, 7, 9), [(2024, "Q4"), (2025, "Q1"), (2025, "Q2")]),
    ])
    def test_the_quarters_okx_keeps_a_file_of_are_the_ended_ones_from_the_first(self, first, today, quarters):
        assert okx_history.ended_quarters(first, today) == quarters


class TestArchiveFile:

    def csv_text(self, rows: list[dict]) -> str:
        text = io.StringIO()
        writer = csv.DictWriter(text, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
        return text.getvalue()

    def test_a_zipped_file_is_read_and_the_quotes_before_its_numbers_dropped(self):
        bills = okx_history.read_archive_file(archive_file(TRADING_Q1))

        assert [(b["billId"], b["ccy"], b["balChg"], b["bal"], b["posBal"]) for b in bills] == [
            ("12", "USDC", "-50", "60", "50"), ("11", "USDC", "110", "110", "0")]

    def test_a_gzipped_or_plain_file_is_read_too(self):
        text = self.csv_text(TRADING_Q2)

        assert len(okx_history.read_archive_file(gzip.compress(text.encode()))) == 3
        assert len(okx_history.read_archive_file(text.encode())) == 3

    def test_an_empty_quarter_has_no_bill(self):
        assert okx_history.read_archive_file(b"instType,billId,subType,ts,balChg,bal,ccy\n") == []

    @pytest.mark.parametrize("change, message", [("lots", "balChg 'lots' is not a number"),
                                                 ("NaN", "balChg 'NaN' is not a number")])
    def test_a_bill_whose_balance_is_not_a_number_is_refused(self, change, message):
        with pytest.raises(okx_history.BillsError, match=message):
            okx_history.read_archive_file(self.csv_text([{**TRADING_Q1[0], "balChg": change}]).encode())

    def test_a_bill_without_a_time_is_refused(self):
        with pytest.raises(okx_history.BillsError, match="no time, id or coin"):
            okx_history.read_archive_file(self.csv_text([{**TRADING_Q1[0], "ts": ""}]).encode())

    def test_a_file_without_the_balance_columns_is_refused(self):
        with pytest.raises(okx_history.BillsError, match="no bal column"):
            okx_history.read_archive_file(b"billId,ts,ccy,balChg\n1,1,USDT,1\n")

    def test_a_zip_without_one_csv_is_refused(self):
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w") as archive:
            archive.writestr("a.csv", "x")
            archive.writestr("b.csv", "y")

        with pytest.raises(okx_history.BillsError, match="one CSV"):
            okx_history.read_archive_file(content.getvalue())


class TestPastFromBills:

    def rebuilt(self, repo, today=date(2024, 7, 10), recorded: str | None = None) -> str:
        if recorded:
            repo.upsert_snapshot(recorded, "okx", 1.0, 0.0, 1.0, 0.0, asset_class="crypto")
        with okx_says(FakeBills().answers()):
            return reconstruct.rebuild_okx(repo, prices=reconstruct.OkxPrices(FakePrices()), today=today)

    def values(self, repo) -> dict[str, float]:
        return {s["snapshot_date"]: s["total_chf"] for s in repo.list_snapshots() if s["reconstructed"]}

    def test_each_month_end_is_what_the_bills_say_was_held_valued_at_okx_s_closes(self, repo):
        load(repo, FakeBills())

        line = self.rebuilt(repo, recorded="2024-07-01")

        assert self.values(repo) == {
            "2024-02-29": 90.0,  # 100 USDC in Simple Earn, at 1 USD and 0.9 CHF
            "2024-03-31": 99.0,  # 60 USDC in the trading account and 50 in a margin position
            "2024-04-30": 90.0,  # 20 TON at OKX's close of 5 USDT
            "2024-05-31": 90.0,
            "2024-06-30": 90.0,
        }
        assert line.startswith("okx: 5 months reconstructed, 2024-02-29 to 2024-06-30")

    def test_months_an_undated_earn_reward_may_be_missing_from_are_marked_partly_unexplained(self, repo):
        load(repo, FakeBills())

        self.rebuilt(repo, recorded="2024-07-01")

        assert [(g["start"], g["end"], g["kind"], g["reason"]) for g in repo.list_history_gaps()] == [
            ("2024-02-29", "2024-02-29", PARTLY_UNEXPLAINED, reconstruct.OKX_UNDATED.format(amount=9.0))]

    def test_the_months_after_the_bills_were_loaded_are_a_gap_until_the_first_reading(self, repo):
        load(repo, FakeBills())

        self.rebuilt(repo, today=date(2024, 10, 2), recorded="2024-09-15")

        assert max(self.values(repo)) == "2024-06-30"
        assert [(g["start"], g["end"], g["reason"]) for g in repo.list_history_gaps() if g["kind"] != PARTLY_UNEXPLAINED] == [
            ("2024-07-11", "2024-09-14", reconstruct.OKX_AFTER_BILLS)]

    def test_bills_that_start_with_coins_already_held_leave_the_time_before_unknown(self, repo):
        held = [funding_bill(1, "2024-02-10T10:00:00", "1", "USDC", "100", "130")]
        load(repo, FakeBills(funding=held, files={"2024Q1": [], "2024Q2": []}, recent=[]))

        self.rebuilt(repo, recorded="2024-07-01")

        assert [(g["start"], g["end"], g["reason"]) for g in repo.list_history_gaps()] == [
            (None, "2024-02-09", reconstruct.OKX_HELD_BEFORE)]

    def test_before_the_bills_are_loaded_the_past_is_still_a_gap(self, repo):
        repo.upsert_snapshot("2024-07-01", "okx", 1.0, 0.0, 1.0, 0.0, asset_class="crypto")
        repo.upsert_holding("okx", "api", "crypto", 1.0, "OKX Trading")

        reconstruct.rebuild_okx(repo, prices=object(), today=date(2024, 7, 10))

        assert [(g["start"], g["end"], g["reason"]) for g in repo.list_history_gaps()] == [
            (None, "2024-06-30", reconstruct.OKX_GAP)]

    def test_the_full_rebuild_values_okx_from_its_bills_too(self, repo):
        load(repo, FakeBills())
        repo.upsert_snapshot("2024-07-01", "okx", 1.0, 0.0, 1.0, 0.0, asset_class="crypto")

        with okx_says(FakeBills().answers()):
            summary = reconstruct.rebuild(repo, prices=FakePrices(), today=date(2024, 7, 10))

        assert "okx: 5 months reconstructed, 2024-02-29 to 2024-06-30; partly unexplained 2024-02-29 to 2024-02-29" in summary


class TestOkxPrices:

    def test_a_coin_is_valued_at_okx_s_index_and_at_the_market_s_close_in_a_month_okx_has_none(self):
        prices = reconstruct.OkxPrices(FakePrices(), closes=lambda coin: {"2024-04": 5.0} if coin == "BTC" else {})

        assert prices.usd_price("BTC", date(2024, 4, 30)) == 5.0
        assert prices.usd_price("BTC", date(2024, 5, 31)) == 50000.0

    def test_a_renamed_coin_is_valued_at_the_index_of_its_old_ticker_before_the_rename(self):
        index = {"GRAM": {"2026-07": 2.0}, "TON": {"2026-05": 3.0, "2026-07": 9.0}}
        prices = reconstruct.OkxPrices(FakePrices(), closes=lambda coin: index.get(coin, {}))

        assert prices.usd_price("GRAM", date(2026, 5, 31)) == 3.0
        assert prices.usd_price("GRAM", date(2026, 7, 31)) == 2.0

    def test_a_coin_okx_does_not_quote_is_valued_at_the_market_s_close(self):
        asked = []
        prices = reconstruct.OkxPrices(FakePrices(), closes=lambda coin: asked.append(coin) or {})

        assert prices.usd_price("BTC", date(2024, 4, 30)) == 50000.0
        assert prices.usd_price("BTC", date(2024, 5, 31)) == 50000.0
        assert asked == ["BTC"]

    def test_stablecoins_are_a_dollar_and_currencies_the_market_s(self):
        prices = reconstruct.OkxPrices(FakePrices(), closes=lambda coin: pytest.fail("no close is needed"))

        assert prices.usd_price("USDC", date(2024, 4, 30)) == 1.0
        assert prices.chf_rate("USD", date(2024, 4, 30)) == USD_CHF

    def test_okx_s_month_closes_are_read_without_the_key_and_only_for_ended_months(self):
        with okx_says(FakeBills().answers()) as sent:
            assert okx.get_month_closes("TON") == {"2024-06": 5.0, "2024-05": 5.0, "2024-04": 5.0, "2024-03": 5.0}
            assert okx.get_month_closes("NOPE") == {}

        assert [query(r)["instId"] for r in sent] == ["TON-USD", "NOPE-USD"]
        assert not any(name.startswith("OK-ACCESS") for r in sent for name in r.headers)

    def test_any_other_failure_to_read_the_closes_is_raised(self):
        busy = Answer({"code": "50011", "msg": "Too many requests", "data": []})
        with okx_says({okx.INDEX_CANDLES: busy}), pytest.raises(okx.OkxError, match="50011"):
            okx.get_month_closes("TON")


class TestLoadCommand:

    def test_it_loads_the_bills_rebuilds_the_past_and_prints_each_request_by_method_and_path(self, monkeypatch, tmp_path,
                                                                                            capsys):
        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(tmp_path / "command.db"))
        with okx_says(FakeBills().answers()), freeze_time(LOADED_AT), patch("time.sleep"), \
                patch.object(reconstruct, "MarketPrices", lambda repo: FakePrices()):
            assert okx_command.main(["--wait-minutes", "60"]) == 0

        out = capsys.readouterr().out
        assert "OKX request: POST /api/v5/account/bills-history-archive -> HTTP 200" in out
        assert f"OKX request: GET file from {FILE_HOST} -> HTTP 200" in out
        assert "signed=made-up" not in out
        assert "past: okx: 5 months reconstructed" in out
        assert okx._SESSION.hooks["response"] == []

    def test_files_not_ready_yet_end_it_with_a_failure_to_run_again(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(tmp_path / "command.db"))
        with okx_says(FakeBills(looks_to_ready=99).answers()), freeze_time(LOADED_AT), patch("time.sleep"):
            assert okx_command.main(["--wait-minutes", "0"]) == 1

        assert "run this again later" in capsys.readouterr().out

    def test_a_missing_bill_ends_it_with_a_failure(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(tmp_path / "command.db"))
        bills = FakeBills(files={"2024Q1": TRADING_Q1[:1], "2024Q2": TRADING_Q2})
        with okx_says(bills.answers()), freeze_time(LOADED_AT), patch("time.sleep"):
            assert okx_command.main([]) == 1

        assert "not rebuilt: " in capsys.readouterr().err

    def test_a_failure_to_rebuild_keeps_what_is_stored_and_says_to_run_it_again(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(tmp_path / "command.db"))
        with okx_says(FakeBills().answers()), freeze_time(LOADED_AT), patch("time.sleep"), \
                patch.object(okx_command, "rebuild_okx", side_effect=reconstruct.PriceUnavailable("no USD/CHF rate")):
            assert okx_command.main([]) == 1

        assert "run it again: what is stored is kept" in capsys.readouterr().err

    def test_without_keys_nothing_is_loaded(self, monkeypatch, capsys):
        monkeypatch.delenv("OKX_API_SECRET")
        with okx_says() as sent:
            assert okx_command.main([]) == 1

        assert sent == [] and "must be set" in capsys.readouterr().err
