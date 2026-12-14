"""BloFin: every account the read-only key sees and its whole history, over GET only.

BloFin is mocked with answers shaped like its API; every key, secret, passphrase and amount is made up.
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
from backend.history import blofin as history
from backend.history import reconstruct
from backend.history.engine import MS_PER_DAY
from backend.overview import build_overview
from backend.sources import blofin
from backend.sources.ipv4 import IPv4Adapter
from backend.sync import engine

FAKE_KEY, FAKE_SECRET, FAKE_PASSPHRASE = "blofin_fake_key", "fake-secret", "fake-passphrase"
USD_CHF = 0.9
HOST = "openapi.blofin.com"
NOW = "2024-04-20 12:00:00"

FUTURES = {"ts": "1", "totalEquity": "62.5", "isolatedEquity": "0", "details": [
    {"currency": "USDT", "equity": "62.5", "equityUsd": "62.4", "available": "60"},
    {"currency": "BTC", "equity": "0", "equityUsd": "0"},
]}
SPOT = [
    {"currency": "DOGE", "balance": "250", "available": "250", "frozen": "0"},
    {"currency": "USDT", "balance": "0.0000000005", "available": "0", "frozen": "0"},
    {"currency": "OBSCURE", "balance": "5", "available": "5", "frozen": "0"},
    {"currency": "ETH", "balance": "0", "available": "0", "frozen": "0"},
]
FUNDING_ACCOUNT = [{"currency": "USDT", "balance": "10", "available": "10", "frozen": "0"}]
EARN = [{"currency": "DOGE", "balance": "50"}]
COPY_TRADING = [{"currency": "USDT", "balance": "20"}]
TICKERS = [
    {"instId": "DOGE-USDT", "last": "0.2"},
    {"instId": "DOGE-USD", "last": "0.19"},
    {"instId": "NOPRICE-USDT", "last": ""},
]
DEPOSITS = [
    {"depositId": "d2", "currency": "USDT", "amount": "75", "state": "1", "ts": "1712140877857"},   # 2024-04-03 10:41
    {"depositId": "d1", "currency": "USDT", "amount": "25", "state": "1", "ts": "1712134791427"},
]
WITHDRAWALS = [{"withdrawId": "w1", "currency": "SOL", "amount": "0.3", "fee": "0.01", "state": "3", "ts": "1713724174558"}]
POSITIONS = [{"historyId": "p1", "instId": "POPCAT-USDT", "realizedPnl": "-5", "fee": "-0.1", "liquidationPositions": "0",
              "updateTime": "1713000000000"}]
FILLS = [{"tradeId": "t1", "instId": "POPCAT-USDT", "fillPnl": "3", "fee": "0.5", "ts": "1713000000000"}]
FUNDING_FEES = [{"billId": "f1", "instId": "POPCAT-USDT", "currency": "USDT", "fundingFee": "-0.25", "ts": "1713100000000"}]

ASSET_ACCOUNTS = {"spot": SPOT, "funding": FUNDING_ACCOUNT, "earn": EARN, "copy_trading": COPY_TRADING}
TOTAL_CHF = 62.4 * 0.9 + 250 * 0.2 * 0.9 + 10 * 0.9 + 50 * 0.2 * 0.9 + 20 * 0.9


class Answer:
    """A BloFin answer: a JSON body (None for a page that is not JSON) and an HTTP status."""

    def __init__(self, body, status: int = 200, headers: dict | None = None) -> None:
        self.body, self.status, self.headers = body, status, headers or {}

    def response(self, request: requests.PreparedRequest) -> requests.Response:
        response = requests.Response()
        response.status_code = self.status
        response.url = request.url
        response.headers.update(self.headers)
        response._content = b"<html>bad gateway</html>" if self.body is None else json.dumps(self.body).encode()
        return response


def ok(data) -> Answer:
    return Answer({"code": "0", "msg": "success", "data": data})


def listing(rows: list[dict], id_field: str):
    """A BloFin listing: newest first, the records older than `after`, at most `limit`."""
    def serve(request):
        query = parse_qs(urlsplit(request.url).query)
        older = rows[[r[id_field] for r in rows].index(query["after"][0]) + 1:] if "after" in query else rows
        return older[:int(query["limit"][0])]
    return serve


def funding_in_window(rows: list[dict]):
    def serve(request):
        query = parse_qs(urlsplit(request.url).query)
        begin, end = int(query["begin"][0]), int(query["end"][0])
        return [r for r in rows if begin <= int(r["ts"]) <= end][:int(query["limit"][0])]
    return serve


def by_account_type(request):
    return ASSET_ACCOUNTS[parse_qs(urlsplit(request.url).query)["accountType"][0]]


ANSWERS = {
    blofin.FUTURES_BALANCE: FUTURES,
    blofin.ASSET_BALANCES: by_account_type,
    blofin.TICKERS: TICKERS,
    history.DEPOSIT_HISTORY: listing(DEPOSITS, "depositId"),
    history.WITHDRAWAL_HISTORY: listing(WITHDRAWALS, "withdrawId"),
    history.POSITIONS_HISTORY: listing(POSITIONS, "historyId"),
    history.FILLS_HISTORY: listing(FILLS, "tradeId"),
    history.FUNDING_FEES: funding_in_window(FUNDING_FEES),
}


class MockFXClient:
    def fetch_rate(self, base, quote, valuation_date):
        return USD_CHF


@pytest.fixture(autouse=True)
def blofin_keys(monkeypatch):
    monkeypatch.setenv("BLOFIN_API_KEY", FAKE_KEY)
    monkeypatch.setenv("BLOFIN_API_SECRET", FAKE_SECRET)
    monkeypatch.setenv("BLOFIN_API_PASSPHRASE", FAKE_PASSPHRASE)


@pytest.fixture(autouse=True)
def no_pause_between_calls(monkeypatch):
    monkeypatch.setattr(history, "MIN_INTERVAL", 0)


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
    """The requests BloFin's session sent, as prepared requests."""

    @property
    def paths(self) -> list[str]:
        return [urlsplit(request.url).path for request in self]


def blofin_says(answers: dict | None = None):
    """Serve each BloFin request from `answers` (by default the made-up account); yields what was sent."""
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
    return {h["label"]: h for h in repo.list_holdings() if h["source"] == "blofin"}


def stored(repo, dataset: str) -> dict[str, dict]:
    return {r["record_id"]: json.loads(r["payload"]) for r in repo.list_history_records("blofin", dataset)}


MONEY_MOVING_SEGMENT = re.compile(r"^(order|orders|batch-orders|cancel-.*|close-position|.*transfer.*|"
                                  r"withdrawal|withdraw(?!al-history$).*|purchase|redeem|convert.*|place-order|.*-order)$")


def moves_money(path: str) -> bool:
    """Whether a path has a segment naming an order, a transfer, a withdrawal, a purchase, a redemption or a conversion."""
    return any(MONEY_MOVING_SEGMENT.match(segment) for segment in path.split("/"))


def signature(message: str) -> str:
    """BloFin's signature: the hex HMAC-SHA256 of the message, written as base64 text."""
    hex_digest = hmac.new(FAKE_SECRET.encode(), message.encode(), hashlib.sha256).hexdigest()
    return base64.b64encode(hex_digest.encode()).decode()


class TestConfiguration:

    def test_it_needs_the_key_the_secret_and_the_passphrase(self, monkeypatch):
        assert blofin.is_configured()
        for name in ("BLOFIN_API_KEY", "BLOFIN_API_SECRET", "BLOFIN_API_PASSPHRASE"):
            monkeypatch.setenv(name, "  ")
            assert not blofin.is_configured()
            monkeypatch.setenv(name, "fake")

    def test_a_request_without_keys_is_refused_before_it_is_sent(self, monkeypatch):
        monkeypatch.delenv("BLOFIN_API_PASSPHRASE")
        with blofin_says() as sent, pytest.raises(RuntimeError, match="BLOFIN_API_PASSPHRASE"):
            blofin.get_held()
        assert sent == []


class TestRequests:

    def test_a_request_is_signed_with_path_method_timestamp_and_nonce_as_base64_of_the_hex(self):
        with blofin_says() as sent, freeze_time("2026-06-16 12:00:00.123456"):
            blofin.get_held()

        headers = sent[0].headers
        timestamp, nonce = headers["ACCESS-TIMESTAMP"], headers["ACCESS-NONCE"]
        assert timestamp == "1781611200123"
        assert re.fullmatch(r"[0-9a-f-]{36}", nonce)
        assert headers["ACCESS-SIGN"] == signature(f"{blofin.FUTURES_BALANCE}GET{timestamp}{nonce}")
        assert {name: headers[name] for name in ("ACCESS-KEY", "ACCESS-PASSPHRASE", "User-Agent")} == {
            "ACCESS-KEY": FAKE_KEY, "ACCESS-PASSPHRASE": FAKE_PASSPHRASE, "User-Agent": "finance-dash"}
        assert FAKE_SECRET not in headers.values()

    def test_every_request_has_its_own_nonce(self):
        with blofin_says() as sent:
            blofin.get_held()

        assert len({request.headers["ACCESS-NONCE"] for request in sent}) == len(sent)

    def test_the_query_is_part_of_what_is_signed(self):
        with blofin_says() as sent:
            blofin.get_held()

        spot = next(r for r in sent if "accountType=spot" in r.url)
        assert spot.headers["ACCESS-SIGN"] == signature(
            f"{blofin.ASSET_BALANCES}?accountType=spotGET{spot.headers['ACCESS-TIMESTAMP']}{spot.headers['ACCESS-NONCE']}")

    def test_the_prices_are_read_without_keys_but_with_a_user_agent(self):
        with blofin_says() as sent:
            blofin.get_tickers()

        assert sent[0].url.endswith("/api/v1/market/tickers")
        assert sent[0].headers["User-Agent"] == "finance-dash"
        assert not any(name.startswith("ACCESS") for name in sent[0].headers)

    def test_a_pair_with_no_price_is_left_out_of_the_tickers(self):
        with blofin_says():
            assert blofin.get_tickers() == {"DOGEUSDT": 0.2, "DOGEUSD": 0.19}

    @pytest.mark.parametrize("code", sorted(blofin.KEY_REFUSED_CODES))
    def test_a_refused_key_is_told_apart_from_other_failures(self, code):
        refused = Answer({"code": code, "msg": "no"})
        with blofin_says({blofin.FUTURES_BALANCE: refused}), pytest.raises(blofin.KeyRefused):
            blofin.get_held()

    def test_any_other_code_is_a_failure_even_when_the_http_answer_is_fine(self):
        busy = Answer({"code": "152002", "msg": "Parameter accountType error"})
        with blofin_says({blofin.FUTURES_BALANCE: busy}), pytest.raises(requests.HTTPError, match="152002"):
            blofin.get_held()

    def test_an_error_page_that_is_not_json_is_an_http_failure(self):
        with blofin_says({blofin.FUTURES_BALANCE: Answer(None, status=502)}), pytest.raises(requests.HTTPError):
            blofin.get_held()


class TestReadOnly:

    def test_a_whole_sync_sends_only_get_requests_to_read_paths(self, repo):
        with blofin_says() as sent, freeze_time(NOW):
            blofin.sync_blofin(repo, fx_client=MockFXClient())

        assert {request.method for request in sent} == {"GET"}
        assert set(sent.paths) == blofin.READ_ENDPOINTS
        assert not any(moves_money(path) for path in sent.paths)
        assert all(request.body is None for request in sent)

    def test_no_path_that_moves_money_is_a_read_path(self):
        assert not any(moves_money(path) for path in blofin.READ_ENDPOINTS)

    @pytest.mark.parametrize("path", ["/api/v1/trade/order", "/api/v1/trade/batch-orders", "/api/v1/asset/transfer",
                                      "/api/v1/asset/withdrawal", "/api/v1/trade/cancel-order",
                                      "/api/v1/trade/close-position", "/api/v1/copytrading/trade/place-order"])
    def test_the_money_moving_check_catches_the_endpoints_it_stands_guard_against(self, path):
        assert moves_money(path)

    @pytest.mark.parametrize("path", ["/api/v1/trade/order", "/api/v1/asset/transfer", "/api/v1/asset/withdrawal",
                                      "/api/v1/trade/cancel-order"])
    def test_a_path_that_is_not_a_read_path_is_never_sent(self, path):
        with blofin_says() as sent, pytest.raises(ValueError, match="not a path"):
            blofin._get(path)
        assert sent == []


class TestIPv4:

    def test_the_blofin_session_binds_its_sockets_to_ipv4_for_https(self):
        adapter = blofin._SESSION.get_adapter("https://openapi.blofin.com/api/v1/account/balance")

        assert isinstance(adapter, IPv4Adapter)
        assert adapter.poolmanager.connection_pool_kw["source_address"] == ("0.0.0.0", 0)


class TestBalances:

    def test_every_account_is_stored_coin_by_coin(self, repo):
        with blofin_says(), freeze_time(NOW):
            assert blofin.sync_blofin(repo, fx_client=MockFXClient()) == 5

        stored_lines = lines(repo)
        assert {label: (h["value_chf"], h["native_amount"], h["native_currency"]) for label, h in stored_lines.items()} == {
            "BloFin Futures USDT": (56.16, 62.5, "USDT"),             # at BloFin's own value: 62.4 USD
            "BloFin Spot DOGE": (45.0, 250.0, "DOGE"),                # 250 at 0.2 USDT; the dust USDT is not held
            "BloFin Funding USDT": (9.0, 10.0, "USDT"),
            "BloFin Earn DOGE": (9.0, 50.0, "DOGE"),
            "BloFin Copy trading USDT": (18.0, 20.0, "USDT"),
        }
        assert all(h["source_type"] == "api" and h["asset_class"] == "crypto" for h in stored_lines.values())
        assert sum(h["value_chf"] for h in stored_lines.values()) == pytest.approx(TOTAL_CHF)

    def test_a_coin_no_pair_prices_is_named_in_the_log_and_left_out(self, repo, caplog):
        with blofin_says(), freeze_time(NOW):
            blofin.sync_blofin(repo, fx_client=MockFXClient())

        assert "BloFin Spot coins no pair prices, left out: OBSCURE" in caplog.text
        assert not any("OBSCURE" in label for label in lines(repo))

    def test_the_lines_stored_before_are_replaced(self, repo):
        repo.upsert_holding("blofin", "api", "crypto", 5.0, "BloFin Spot OLD")
        with blofin_says(), freeze_time(NOW):
            blofin.sync_blofin(repo, fx_client=MockFXClient())

        assert "BloFin Spot OLD" not in lines(repo)

    def test_an_account_holding_nothing_is_still_read_as_a_zero_line(self, repo):
        empty = {blofin.FUTURES_BALANCE: {"details": []}, blofin.ASSET_BALANCES: []}
        with blofin_says(empty), freeze_time(NOW):
            assert blofin.sync_blofin(repo, fx_client=MockFXClient()) == 1

        assert {label: h["value_chf"] for label, h in lines(repo).items()} == {"BloFin Futures": 0.0}

    def test_a_failed_read_leaves_what_was_stored(self, repo):
        repo.upsert_holding("blofin", "api", "crypto", 5.0, "BloFin Spot DOGE")
        with blofin_says({blofin.ASSET_BALANCES: Answer(None, status=502)}), pytest.raises(requests.HTTPError):
            blofin.sync_blofin(repo, fx_client=MockFXClient())

        assert lines(repo)["BloFin Spot DOGE"]["value_chf"] == 5.0


class TestHistory:

    def sync(self, repo, answers=None):
        with blofin_says(answers) as sent, freeze_time(NOW):
            blofin.sync_blofin(repo, fx_client=MockFXClient())
        return sent

    def test_deposits_withdrawals_positions_fills_and_funding_are_stored_by_the_exchanges_own_ids(self, repo):
        self.sync(repo)

        assert set(stored(repo, "deposits")) == {"d1", "d2"}
        assert set(stored(repo, "withdrawals")) == {"w1"}
        assert set(stored(repo, "positions")) == {"p1"}
        assert set(stored(repo, "fills")) == {"t1"}
        assert set(stored(repo, "funding_fees")) == {"f1"}
        assert [r["occurred_at"] for r in repo.list_history_records("blofin", "deposits")] == [
            "2024-04-03T08:59:51+00:00", "2024-04-03T10:41:17+00:00"]

    def test_reading_it_again_stores_nothing_twice(self, repo):
        self.sync(repo)
        self.sync(repo)

        assert [len(repo.list_history_records("blofin", d)) for d in
                ("deposits", "withdrawals", "positions", "fills", "funding_fees")] == [2, 1, 1, 1, 1]

    def test_a_full_page_asks_for_the_records_older_than_its_last(self, repo):
        fills = [{"tradeId": f"t{n}", "instId": "POPCAT-USDT", "fillPnl": "0", "fee": "0", "ts": str(1713000000000 - n)}
                 for n in range(150)]
        sent = self.sync(repo, {history.FILLS_HISTORY: listing(fills, "tradeId")})

        assert len(stored(repo, "fills")) == 150
        queries = [parse_qs(urlsplit(r.url).query) for r in sent if r.url.find("fills-history") > 0]
        assert [q.get("after") for q in queries] == [None, ["t99"]]

    def test_funding_is_read_in_windows_of_seven_days_from_a_week_before_the_first_deposit(self, repo):
        sent = self.sync(repo)

        windows = [(int(q["begin"][0]), int(q["end"][0])) for q in
                   (parse_qs(urlsplit(r.url).query) for r in sent if r.url.find("funding-fees") > 0)]
        first_deposit = 1712134791000  # BloFin's millisecond is dropped when the time is stored
        assert windows[0][0] == first_deposit - 7 * MS_PER_DAY
        assert all(end - begin < 7 * MS_PER_DAY for begin, end in windows)
        assert all(a[1] + 1 == b[0] for a, b in zip(windows, windows[1:]))

    def test_a_window_that_returns_a_full_page_is_split_so_no_funding_row_is_lost(self, repo):
        crowded = [{"billId": f"f{n}", "currency": "USDT", "fundingFee": "-0.01", "ts": str(1712500000000 + n * 1000)}
                   for n in range(130)]
        self.sync(repo, {history.FUNDING_FEES: funding_in_window(crowded)})

        assert len(stored(repo, "funding_fees")) == 130

    def test_an_account_with_no_deposit_has_no_funding_to_read(self, repo):
        sent = self.sync(repo, {history.DEPOSIT_HISTORY: []})

        assert not any("funding-fees" in r.url for r in sent)

    def test_a_dataset_that_fails_keeps_the_others_and_the_balances(self, repo, caplog):
        with caplog.at_level(logging.INFO):
            self.sync(repo, {history.FILLS_HISTORY: Answer(None, status=502)})

        assert "blofin.fills: error" in caplog.text
        assert set(stored(repo, "deposits")) == {"d1", "d2"}
        assert len(lines(repo)) == 5

    def test_a_failure_outside_a_dataset_is_logged_and_never_fails_the_sync(self, repo, caplog):
        with blofin_says(), freeze_time(NOW), patch("backend.sources.blofin.history.refresh", side_effect=RuntimeError("boom")):
            assert blofin.sync_blofin(repo, fx_client=MockFXClient()) == 5

        assert "reading BloFin's history failed" in caplog.text

    def test_a_rate_limited_page_is_retried_after_the_wait_it_asked_for(self, repo):
        slow = []

        def limited_once(request):
            if not slow:
                slow.append(1)
                return Answer({"code": "0", "data": []}, status=429, headers={"Retry-After": "0"})
            return listing(DEPOSITS, "depositId")(request)

        self.sync(repo, {history.DEPOSIT_HISTORY: limited_once})

        assert set(stored(repo, "deposits")) == {"d1", "d2"}


class TestBackfill:

    def test_the_history_command_stores_what_blofin_serves_and_prints_a_line_per_dataset(self, repo, capsys, monkeypatch, tmp_path):
        from backend.history.__main__ import main

        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(tmp_path / "command.db"))
        with blofin_says(), freeze_time(NOW):
            assert main(["--source", "blofin", "--since", "2024-04-01"]) == 0

        printed = capsys.readouterr().out
        assert "blofin.deposits: ok, 2 fetched, 2 new" in printed
        assert "blofin.funding_fees: ok, 1 fetched, 1 new" in printed
        assert "binance: skipped" not in printed

    def test_a_since_day_is_where_the_funding_windows_start(self, repo):
        with blofin_says() as sent, freeze_time(NOW):
            blofin.backfill_blofin(repo, since_ms=1712534400000)  # 2024-04-08

        funding = [parse_qs(urlsplit(r.url).query) for r in sent if "funding-fees" in r.url]
        assert int(funding[0]["begin"][0]) == 1712534400000


class TestSyncAll:

    def test_the_daily_sync_reads_blofin_and_records_it_under_crypto(self, client):
        repo = app.state.repository
        with blofin_says(), freeze_time(NOW), patch("backend.fx.service.FrankfurterClient", return_value=MockFXClient()):
            resp = client.post("/sync/all")

        assert resp.json() == {"ok": ["blofin"], "error": []}
        assert sum(h["value_chf"] for h in lines(repo).values()) == pytest.approx(TOTAL_CHF)
        assert repo.get_last_sync_log("blofin")["status"] == "ok"
        assert source_freshness(repo)[0]["label"] == "BloFin"

    def test_without_keys_blofin_is_not_read(self, client, monkeypatch):
        monkeypatch.delenv("BLOFIN_API_KEY")
        with blofin_says() as sent:
            resp = client.post("/sync/all")

        assert resp.json() == {"ok": [], "error": []}
        assert sent == []

    def test_a_refused_key_is_reported_as_such_and_the_secrets_stay_out_of_the_log(self, client, caplog):
        refused = Answer({"code": "152408", "msg": "Passphrase error"})
        with blofin_says({blofin.FUTURES_BALANCE: refused}), caplog.at_level(logging.INFO):
            resp = client.post("/sync/all")

        assert resp.status_code == 502
        log = app.state.repository.get_last_sync_log("blofin")
        assert (log["status"], log["message"]) == ("error", engine.KEY_REFUSED)
        assert all(secret not in caplog.text for secret in (FAKE_KEY, FAKE_SECRET, FAKE_PASSPHRASE))

    def test_an_unreachable_blofin_is_reported_as_no_connection(self, client):
        with patch.object(HTTPAdapter, "send", side_effect=requests.ConnectionError("no route")):
            client.post("/sync/all")

        assert app.state.repository.get_last_sync_log("blofin")["message"] == engine.NO_CONNECTION


class TestPast:

    def test_the_past_before_the_first_read_is_a_gap_not_a_value(self, repo):
        with blofin_says(), freeze_time("2026-12-14 06:00:00"):
            blofin.sync_blofin(repo, fx_client=MockFXClient())
            repo.upsert_snapshot("2026-12-14", "blofin", TOTAL_CHF, 0.0, 0.0, 0.0, asset_class="crypto")

            blofin.refresh_past(repo)

        assert [(g["source"], g["start"], g["end"], g["reason"]) for g in repo.list_history_gaps()] == [
            ("blofin", None, "2026-12-13", reconstruct.BLOFIN_GAP)]
        assert [s for s in repo.list_snapshots() if s["reconstructed"]] == []

    def test_an_account_never_read_has_no_gap(self, repo):
        reconstruct.rebuild_blofin(repo, today=date(2026, 12, 14))

        assert repo.list_history_gaps() == []

    def test_the_full_rebuild_keeps_the_gap_beside_the_other_accounts(self, repo):
        repo.upsert_snapshot("2026-12-14", "blofin", 50.0, 0.0, 50.0, 0.0, asset_class="crypto")
        repo.upsert_holding("blofin", "api", "crypto", 50.0, "BloFin Futures USDT")

        summary = reconstruct.rebuild(repo, prices=object(), today=date(2026, 12, 14))

        assert "blofin: nothing reconstructed; gap start to 2026-12-13" in summary

    def test_a_failure_to_note_the_gap_never_fails_the_sync(self, repo, caplog):
        with blofin_says(), freeze_time(NOW), patch("backend.sources.blofin.rebuild_blofin", side_effect=RuntimeError("boom")):
            assert blofin.sync_blofin(repo, fx_client=MockFXClient()) == 5

        assert "noting BloFin's missing past failed" in caplog.text


class TestOverview:

    def places(self, repo) -> None:
        repo.replace_crypto_places([
            {"key": "blofin", "kind": "exchange", "name": "BloFin", "access": "open", "holding": "held_unmeasured"}])

    def source(self, total) -> dict:
        return {"blofin": {"label": "BloFin", "total_chf": total, "asset_class": "crypto", "as_of": "2026-12-14", "stale": False}}

    def test_blofin_is_not_connected_until_a_reading_of_it_is_stored(self, repo):
        self.places(repo)

        overview = build_overview(repo, self.source(None), 0.0, date(2026, 12, 14))

        assert [r["label"] for r in overview["not_connected"] if r["key"].startswith("place-")] == ["BloFin"]

    def test_once_read_blofin_is_an_asset_with_its_balance(self, repo):
        self.places(repo)

        overview = build_overview(repo, self.source(TOTAL_CHF), TOTAL_CHF, date(2026, 12, 14))

        assert [(a["source"], a["asset_class"]) for a in overview["assets"]] == [("blofin", "crypto")]
        assert overview["assets"][0]["income_note"] == "BloFin's income cannot be worked out from what is stored."
        assert [r for r in overview["not_connected"] if r["key"].startswith("place-")] == []
