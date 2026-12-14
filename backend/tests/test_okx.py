"""OKX: every account the read-only key sees, valued in CHF, over IPv4 and by GET only.

OKX is mocked with answers shaped like its API; every key, secret, passphrase and amount is made up.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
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
from backend.history import okx as okx_history
from backend.history import reconstruct
from backend.overview import build_overview
from backend.snapshots import monthly_history
from backend.sources import okx
from backend.sources.ipv4 import IPv4Adapter
from backend.sync import engine

FAKE_KEY, FAKE_SECRET, FAKE_PASSPHRASE = "okx_fake_key", "fake-secret", "fake-passphrase"
USD_CHF = 0.9
HOST = "www.okx.com"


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
    """An OKX answer: a JSON body (None for a page that is not JSON) and an HTTP status."""

    def __init__(self, body, status: int = 200) -> None:
        self.body, self.status = body, status

    def response(self, request: requests.PreparedRequest) -> requests.Response:
        response = requests.Response()
        response.status_code = self.status
        response.url = request.url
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
    """Serve each OKX request from `answers` (by default the made-up account); yields what was sent."""
    served = {**ANSWERS, **(answers or {})}
    sent = Sent()

    def fake_send(adapter, request, **kwargs):
        sent.append(request)
        url = urlsplit(request.url)
        assert url.hostname == HOST
        answer = served[url.path]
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
        assert set(sent.paths) == okx.READ_ONLY_PATHS
        assert not any(moves_money(path) for path in sent.paths)
        assert all(request.body is None for request in sent)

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

    def test_a_failure_to_note_the_gap_never_fails_the_sync(self, repo, caplog):
        with okx_says(), patch("backend.sources.okx.rebuild_okx", side_effect=RuntimeError("boom")):
            assert okx.sync_okx(repo, fx_client=MockFXClient()) == 7

        assert "noting OKX's missing past failed" in caplog.text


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
