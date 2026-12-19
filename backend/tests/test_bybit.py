"""Bybit: every account the key can read, valued in CHF, only ever read, and the past it cannot give.

Bybit is mocked with answers shaped like its v5 API; every key, secret and amount is made up.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import pytest
import requests
from fastapi.testclient import TestClient
from freezegun import freeze_time

from backend.api import app
from backend.database import SQLiteRepository
from backend.freshness import source_freshness
from backend.history import reconstruct
from backend.overview import build_overview
from backend.sources import bybit
from backend.sync import engine

FAKE_KEY, FAKE_SECRET = "by_fake_key", "fake-secret"
USD_CHF = 0.9

UNIFIED = {"list": [{"accountType": "UNIFIED", "totalEquity": "999", "coin": [
    {"coin": "USDT", "walletBalance": "10", "equity": "10", "usdValue": "10"},
    {"coin": "SOL", "walletBalance": "1.5", "equity": "2", "usdValue": "400"},   # 0.5 SOL gained in a position
    {"coin": "OBSCURE", "walletBalance": "5", "equity": "5", "usdValue": "0"},
    {"coin": "BTC", "walletBalance": "0.0000000004", "equity": "0.0000000004", "usdValue": "0"},
    {"coin": "ETH", "walletBalance": "0", "equity": "0", "usdValue": "0"},
    {"coin": "DOGE", "walletBalance": "0", "equity": "-3", "usdValue": "-1"},
]}]}
FUNDING = {"memberId": "1", "accountType": "FUND", "balance": [
    {"coin": "ETH", "transferBalance": "0.4", "walletBalance": "0.6", "bonus": ""},
    {"coin": "USDT", "transferBalance": "0", "walletBalance": "0", "bonus": ""},
]}
SAVINGS = {"list": [{"coin": "USDT", "productId": "1", "amount": "100", "category": "FlexibleSaving"},
                    {"coin": "SOL", "productId": "2", "amount": "1", "category": "FlexibleSaving"}]}
STAKING = {"list": [{"coin": "SOL", "productId": "3", "amount": "0.5", "category": "OnChain"}]}
TICKERS = {"category": "spot", "list": [
    {"symbol": "SOLUSDT", "lastPrice": "200"},
    {"symbol": "ETHUSDT", "lastPrice": "3000"},
    {"symbol": "BTCUSDT", "lastPrice": "60000"},
    {"symbol": "NOPRICEUSDT", "lastPrice": "0"},
]}
SUB_UID = "200"
SUB_MEMBERS = {"subMembers": [{"uid": SUB_UID, "username": "sidepot", "memberType": 1, "status": 1}]}
SUB_OVERVIEW = {"totalEquity": "40", "list": [
    {"totalEquity": "20", "valuationCurrency": "USD", "accountType": "FundingAccount",
     "coinDetail": [{"coin": "USDT", "equity": "20"}]},
    {"totalEquity": "20", "valuationCurrency": "USD", "accountType": "UnifiedTradingAccount",
     "coinDetail": [{"coin": "SOL", "equity": "0.1"}, {"coin": "ETH", "equity": "0"}]},
    {"totalEquity": "0", "valuationCurrency": "USD", "accountType": "CopyTrading"}]}
ANSWERS = {
    (bybit.SUB_MEMBERS, None): SUB_MEMBERS,
    (bybit.ASSET_OVERVIEW, None, SUB_UID): SUB_OVERVIEW,
    (bybit.WALLET_BALANCE, "UNIFIED"): UNIFIED,
    (bybit.FUNDING_BALANCE, "FUND"): FUNDING,
    (bybit.EARN_POSITIONS, "FlexibleSaving"): SAVINGS,
    (bybit.EARN_POSITIONS, "OnChain"): STAKING,
    (bybit.TICKERS, "spot"): TICKERS,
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


def ok(result) -> Answer:
    return Answer({"retCode": 0, "retMsg": "OK", "result": result})


class MockFXClient:
    def fetch_rate(self, base, quote, valuation_date):
        return USD_CHF


@pytest.fixture(autouse=True)
def bybit_keys(monkeypatch):
    monkeypatch.setenv("BYBIT_API_KEY", FAKE_KEY)
    monkeypatch.setenv("BYBIT_API_SECRET", FAKE_SECRET)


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


def answer_key(url: str) -> tuple:
    """How an answer is found: by path and the account type or category asked for, and the sub-account if one is named."""
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    key = (parts.path, query.get("accountType") or query.get("category"))
    return key + (query["memberId"],) if "memberId" in query else key


def bybit_says(answers: dict | None = None):
    """A `requests.get` that serves each Bybit read from `answers` (by default the made-up accounts)."""
    served = {**ANSWERS, **(answers or {})}

    def fake_get(url, headers=None, params=None, timeout=None):
        answer = served[answer_key(url)]
        return answer if isinstance(answer, Answer) else ok(answer)

    return patch("backend.sources.bybit.requests.get", side_effect=fake_get)


def lines(repo) -> dict[str, dict]:
    return {h["label"]: h for h in repo.list_holdings() if h["source"] == "bybit"}


class TestConfiguration:

    def test_it_needs_the_key_and_the_secret(self, monkeypatch):
        assert bybit.is_configured()
        for name in ("BYBIT_API_KEY", "BYBIT_API_SECRET"):
            monkeypatch.setenv(name, "  ")
            assert not bybit.is_configured()
            monkeypatch.setenv(name, "fake")

    def test_a_request_without_keys_is_refused_before_it_is_sent(self, monkeypatch):
        monkeypatch.delenv("BYBIT_API_SECRET")
        with bybit_says() as get, pytest.raises(RuntimeError, match="BYBIT_API_SECRET"):
            bybit.get_unified_quantities()
        get.assert_not_called()


class TestRequests:

    def test_a_request_is_signed_over_the_timestamp_key_window_and_query_and_names_itself(self):
        with bybit_says() as get, freeze_time("2026-06-16 12:00:00"):
            bybit.get_unified_quantities()

        url, sent = get.call_args.args[0], get.call_args.kwargs["headers"]
        signed = f"1781611200000{FAKE_KEY}5000accountType=UNIFIED".encode()
        assert url == "https://api.bybit.com/v5/account/wallet-balance?accountType=UNIFIED"
        assert sent == {"X-BAPI-API-KEY": FAKE_KEY, "X-BAPI-SIGN": hmac.new(FAKE_SECRET.encode(), signed, hashlib.sha256).hexdigest(),
                        "X-BAPI-TIMESTAMP": "1781611200000", "X-BAPI-RECV-WINDOW": "5000", "User-Agent": "finance-dash"}

    def test_the_prices_are_read_without_keys_but_with_a_user_agent(self):
        with bybit_says() as get:
            bybit.get_tickers()

        assert get.call_args.args[0] == "https://api.bybit.com/v5/market/tickers?category=spot"
        assert get.call_args.kwargs["headers"] == {"User-Agent": "finance-dash"}

    def test_a_pair_with_no_price_is_left_out_of_the_tickers(self):
        with bybit_says():
            assert bybit.get_tickers() == {"SOLUSDT": 200.0, "ETHUSDT": 3000.0, "BTCUSDT": 60000.0}

    @pytest.mark.parametrize("code", sorted(bybit.KEY_REFUSED_CODES))
    def test_a_refused_key_is_told_apart_from_other_failures(self, code):
        refused = Answer({"retCode": code, "retMsg": "no", "result": {}})
        with bybit_says({(bybit.WALLET_BALANCE, "UNIFIED"): refused}), pytest.raises(bybit.KeyRefused):
            bybit.get_unified_quantities()

    def test_any_other_code_is_a_failure_even_when_the_http_answer_is_fine(self):
        busy = Answer({"retCode": 10016, "retMsg": "server error", "result": {}})
        with bybit_says({(bybit.WALLET_BALANCE, "UNIFIED"): busy}), pytest.raises(requests.HTTPError, match="10016"):
            bybit.get_unified_quantities()

    def test_an_error_page_that_is_not_json_is_an_http_failure(self):
        with bybit_says({(bybit.WALLET_BALANCE, "UNIFIED"): Answer(None, status=502)}), pytest.raises(requests.HTTPError):
            bybit.get_unified_quantities()

    def test_an_answer_with_no_code_is_a_failure(self):
        with bybit_says({(bybit.WALLET_BALANCE, "UNIFIED"): Answer([])}), pytest.raises(requests.HTTPError, match="none"):
            bybit.get_unified_quantities()


class TestAccounts:

    def test_the_unified_account_is_read_at_its_equity_without_empty_or_negative_coins(self):
        with bybit_says():
            assert bybit.get_unified_quantities() == {"USDT": 10.0, "SOL": 2.0, "OBSCURE": 5.0, "BTC": 0.0000000004}

    def test_the_funding_account_is_read_at_its_wallet_balance(self):
        with bybit_says():
            assert bybit.get_funding_quantities() == {"ETH": 0.6}

    def test_both_earn_categories_are_added_up_by_coin(self):
        with bybit_says():
            assert bybit.get_earn_quantities() == {"USDT": 100.0, "SOL": 1.5}

    def test_every_account_of_each_sub_account_is_read_from_its_overview_at_equity(self):
        with bybit_says() as get:
            assert bybit.get_sub_account_quantities() == {"sidepot Funding": {"USDT": 20.0}, "sidepot Unified": {"SOL": 0.1},
                                                          "sidepot CopyTrading": {}}

        assert [call.args[0] for call in get.call_args_list] == [
            "https://api.bybit.com/v5/user/query-sub-members",
            "https://api.bybit.com/v5/asset/asset-overview?memberId=200"]

    def test_a_master_with_no_sub_account_reads_none(self):
        with bybit_says({(bybit.SUB_MEMBERS, None): {"subMembers": []}}) as get:
            assert bybit.get_sub_account_quantities() == {}

        get.assert_called_once()

    def test_a_refused_sub_account_list_fails_the_read(self):
        refused = Answer({"retCode": 10005, "retMsg": "permission denied", "result": {}})
        with bybit_says({(bybit.SUB_MEMBERS, None): refused}), pytest.raises(bybit.KeyRefused):
            bybit.get_sub_account_quantities()


class TestSync:

    def test_every_account_is_stored_coin_by_coin_at_bybits_prices(self, repo):
        with bybit_says(), freeze_time("2026-06-16 12:00:00"):
            assert bybit.sync_bybit(repo, fx_client=MockFXClient()) == 7

        stored = lines(repo)
        assert {label: (h["value_chf"], h["native_amount"], h["native_currency"]) for label, h in stored.items()} == {
            "Bybit Unified USDT": (9.0, 10.0, "USDT"),
            "Bybit Unified SOL": (360.0, 2.0, "SOL"),    # 2 SOL at 200 USDT
            "Bybit Funding ETH": (1620.0, 0.6, "ETH"),   # 0.6 ETH at 3000 USDT
            "Bybit Earn USDT": (90.0, 100.0, "USDT"),
            "Bybit Earn SOL": (270.0, 1.5, "SOL"),
            "Bybit sidepot Unified SOL": (18.0, 0.1, "SOL"),
            "Bybit sidepot Funding USDT": (18.0, 20.0, "USDT"),
        }
        assert all(h["source_type"] == "api" and h["asset_class"] == "crypto" for h in stored.values())

    def test_a_coin_no_pair_prices_is_named_in_the_log_and_left_out(self, repo, caplog):
        with bybit_says(), caplog.at_level(logging.WARNING):
            bybit.sync_bybit(repo, fx_client=MockFXClient())

        assert "Bybit Unified coins no pair prices, left out: OBSCURE" in caplog.text
        assert not any("OBSCURE" in label for label in lines(repo))

    def test_the_lines_stored_before_are_replaced(self, repo):
        repo.upsert_holding("bybit", "api", "crypto", 5.0, "Bybit Unified DOGE", 5.0, "DOGE")
        repo.upsert_holding("wise", "api", "cash", 7.0, "Wise CHF")

        with bybit_says():
            bybit.sync_bybit(repo, fx_client=MockFXClient())

        assert "Bybit Unified DOGE" not in lines(repo)
        assert [h["label"] for h in repo.list_holdings() if h["source"] == "wise"] == ["Wise CHF"]

    def test_accounts_holding_nothing_are_still_read_as_one_zero_line(self, repo):
        empty = {(bybit.WALLET_BALANCE, "UNIFIED"): {"list": []},
                 (bybit.FUNDING_BALANCE, "FUND"): {"balance": []},
                 (bybit.EARN_POSITIONS, "FlexibleSaving"): {"list": []},
                 (bybit.EARN_POSITIONS, "OnChain"): {"list": []},
                 (bybit.SUB_MEMBERS, None): {"subMembers": []}}
        with bybit_says(empty):
            assert bybit.sync_bybit(repo, fx_client=MockFXClient()) == 1

        assert {label: h["value_chf"] for label, h in lines(repo).items()} == {"Bybit Unified": 0.0}

    def test_a_failed_read_leaves_what_was_stored(self, repo):
        repo.upsert_holding("bybit", "api", "crypto", 5.0, "Bybit Earn USDT", 5.0, "USDT")

        with bybit_says({(bybit.TICKERS, "spot"): Answer(None, status=503)}), pytest.raises(requests.HTTPError):
            bybit.sync_bybit(repo, fx_client=MockFXClient())

        assert set(lines(repo)) == {"Bybit Earn USDT"}


class TestOnlyReads:
    """The key can also trade and move money. The reader must never ask it to."""

    FORBIDDEN = ("order", "transfer/inter", "universal-transfer", "withdraw", "cancel", "create", "/set-", "position/")

    def sent_during_a_sync(self, repo) -> list[tuple[str, str]]:
        """Every (method, URL) the sync sends, caught below `requests` so no helper can slip past."""
        sent: list[tuple[str, str]] = []

        def adapter_send(adapter, request, **kwargs):
            sent.append((request.method, urlsplit(request.url).path))
            body = ANSWERS[answer_key(request.url)]
            response = requests.Response()
            response.status_code = 200
            response._content = json.dumps({"retCode": 0, "retMsg": "OK", "result": body}).encode()
            return response

        with patch("requests.adapters.HTTPAdapter.send", adapter_send):
            bybit.sync_bybit(repo, fx_client=MockFXClient())
        return sent

    def test_a_sync_sends_only_get_requests_to_the_read_endpoints(self, repo):
        sent = self.sent_during_a_sync(repo)

        assert {method for method, _ in sent} == {"GET"}
        assert {path for _, path in sent} == bybit.READ_ENDPOINTS

    def test_no_endpoint_the_reader_knows_can_place_an_order_or_move_money(self):
        for endpoint in bybit.READ_ENDPOINTS:
            assert not any(word in endpoint for word in self.FORBIDDEN), endpoint

    @pytest.mark.parametrize("endpoint", ["/v5/order/create", "/v5/asset/transfer/inter-transfer",
                                          "/v5/asset/transfer/universal-transfer", "/v5/asset/withdraw/create",
                                          "/v5/position/set-leverage"])
    def test_an_endpoint_that_trades_or_moves_money_is_refused_before_it_is_sent(self, endpoint):
        with bybit_says() as get, pytest.raises(ValueError, match="not a Bybit read endpoint"):
            bybit._get(endpoint, {}, signed=True)
        get.assert_not_called()

    def test_the_source_calls_no_requests_function_that_writes(self):
        source = Path(bybit.__file__).read_text()

        assert [call for call in ("requests.post", "requests.put", "requests.patch", "requests.delete",
                                  "requests.request", "Session(") if call in source] == []


class TestSyncAll:

    def test_the_daily_sync_reads_bybit_and_records_it_under_crypto(self, client):
        repo = app.state.repository
        with bybit_says(), patch("backend.fx.service.FrankfurterClient", return_value=MockFXClient()):
            resp = client.post("/sync/all")

        assert resp.json() == {"ok": ["bybit"], "error": []}
        assert sum(h["value_chf"] for h in lines(repo).values()) == pytest.approx(2385.0)
        assert repo.get_last_sync_log("bybit")["status"] == "ok"
        assert source_freshness(repo)[0]["label"] == "Bybit"

    def test_without_keys_bybit_is_not_read(self, client, monkeypatch):
        monkeypatch.delenv("BYBIT_API_KEY")
        with bybit_says() as get:
            resp = client.post("/sync/all")

        assert resp.json() == {"ok": [], "error": []}
        get.assert_not_called()

    def test_a_refused_key_is_reported_as_such_and_the_secrets_stay_out_of_the_log(self, client, caplog):
        refused = Answer({"retCode": 10003, "retMsg": "API key is invalid.", "result": {}})
        with bybit_says({(bybit.WALLET_BALANCE, "UNIFIED"): refused}), caplog.at_level(logging.INFO):
            resp = client.post("/sync/all")

        assert resp.status_code == 502
        log = app.state.repository.get_last_sync_log("bybit")
        assert (log["status"], log["message"]) == ("error", engine.KEY_REFUSED)
        assert all(secret not in caplog.text for secret in (FAKE_KEY, FAKE_SECRET))

    def test_an_unreachable_bybit_is_reported_as_no_connection(self, client):
        with patch("backend.sources.bybit.requests.get", side_effect=requests.ConnectionError("no route")):
            client.post("/sync/all")

        assert app.state.repository.get_last_sync_log("bybit")["message"] == engine.NO_CONNECTION


class TestPast:

    def test_the_past_before_the_first_read_is_a_gap_not_a_value(self, repo):
        with bybit_says(), freeze_time("2026-12-14 06:00:00"):
            bybit.sync_bybit(repo, fx_client=MockFXClient())
            repo.upsert_snapshot("2026-12-14", "bybit", 2349.0, 0.0, 0.0, 0.0, asset_class="crypto")

            bybit.refresh_past(repo)

        assert [(g["source"], g["start"], g["end"], g["reason"]) for g in repo.list_history_gaps()] == [
            ("bybit", None, "2026-12-13", reconstruct.BYBIT_GAP)]
        assert [s for s in repo.list_snapshots() if s["reconstructed"]] == []

    def test_an_account_never_read_has_no_gap(self, repo):
        reconstruct.rebuild_bybit(repo, today=date(2026, 12, 14))

        assert repo.list_history_gaps() == []

    def test_the_full_rebuild_keeps_both_exchanges_gaps_apart(self, repo):
        for source in ("bitget", "bybit"):
            repo.upsert_snapshot("2026-12-14", source, 50.0, 0.0, 50.0, 0.0, asset_class="crypto")
            repo.upsert_holding(source, "api", "crypto", 50.0, f"{source} line")

        summary = reconstruct.rebuild(repo, prices=object(), today=date(2026, 12, 14))

        assert "bybit: nothing reconstructed; gap start to 2026-12-13" in summary
        assert sorted(g["source"] for g in repo.list_history_gaps()) == ["bitget", "bybit"]

    def test_a_failure_to_note_the_gap_never_fails_the_sync(self, repo, caplog):
        with bybit_says(), patch("backend.sources.bybit.rebuild_bybit", side_effect=RuntimeError("boom")):
            assert bybit.sync_bybit(repo, fx_client=MockFXClient()) == 7

        assert "noting Bybit's missing past failed" in caplog.text


class TestOverview:

    def places(self, repo) -> None:
        repo.replace_crypto_places([
            {"key": "bybit", "kind": "exchange", "name": "Bybit", "access": "open", "holding": "held_unmeasured"},
            {"key": "okx", "kind": "exchange", "name": "OKX", "access": "open", "holding": "held_unmeasured"}])

    def not_connected(self, overview) -> list[str]:
        return [r["label"] for r in overview["not_connected"] if r["key"].startswith("place-")]

    def source(self, total) -> dict:
        return {"bybit": {"label": "Bybit", "total_chf": total, "asset_class": "crypto", "as_of": "2026-12-14",
                          "stale": False}}

    def test_bybit_is_not_connected_until_a_reading_of_it_is_stored(self, repo):
        self.places(repo)

        overview = build_overview(repo, self.source(None), 0.0, date(2026, 12, 14))

        assert self.not_connected(overview) == ["Bybit", "OKX"]

    def test_once_read_bybit_is_an_asset_with_its_balance_and_only_the_other_exchange_is_not_connected(self, repo):
        self.places(repo)

        overview = build_overview(repo, self.source(2349.0), 2349.0, date(2026, 12, 14))

        assert [(a["source"], a["value_chf"], a["asset_class"]) for a in overview["assets"]] == [
            ("bybit", 2349.0, "crypto")]
        assert overview["assets"][0]["income_note"] == "Bybit's income cannot be worked out from what is stored."
        assert self.not_connected(overview) == ["OKX"]
