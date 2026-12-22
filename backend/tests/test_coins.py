"""Where each coin stands: what the history says it cost, what is held now, and how the two meet."""
from __future__ import annotations

import json
from datetime import date
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from freezegun import freeze_time

from backend.api import app
from backend.coins import coin_histories, coin_month_ends, coin_pnl, coin_positions, rebuild_coins
from backend.config import AppConfig
from backend.database import SQLiteRepository
from backend.history import reconstruct
from backend.sources import binance
from backend.sync import engine

USD_CHF = 0.8


class Prices:
    """Every month: BTC 50'000, ETH 3'000, ADA 2 USD; USD at 0.8 CHF, EUR at 0.95 CHF."""

    usd = {"BTC": 50_000.0, "ETH": 3_000.0, "ADA": 2.0}
    chf = {"USD": USD_CHF, "EUR": 0.95}

    def usd_price(self, asset, day):
        return 1.0 if asset in reconstruct.USD_STABLECOINS else self.usd.get(asset)

    def chf_rate(self, currency, day):
        return 1.0 if currency == "CHF" else self.chf.get(currency)


# One small account, oldest first: (day, dataset, payload).
ACCOUNT = [
    ("2022-01-10", "fiat_buys", {"cryptoCurrency": "BTC", "fiatCurrency": "CHF", "sourceAmount": "100",
                                 "obtainAmount": "0.002", "paymentMethod": "Credit Card", "status": "Completed"}),
    ("2022-02-10", "deposits", {"coin": "ETH", "amount": "1", "status": 1}),
    ("2022-03-10", "converts", {"fromAsset": "BTC", "fromAmount": "0.001", "toAsset": "SOL", "toAmount": "50",
                                "orderStatus": "SUCCESS"}),
    ("2022-04-10", "dividends", {"asset": "SOL", "amount": "5", "enInfo": "Flexible"}),
    ("2022-05-10", "withdrawals", {"coin": "SOL", "amount": "10", "transactionFee": "1", "status": 6}),
    ("2022-06-10", "converts", {"fromAsset": "ADA", "fromAmount": "0.5", "toAsset": "USDT", "toAmount": "1",
                                "orderStatus": "SUCCESS"}),
    ("2022-07-10", "fiat_deposits", {"fiatCurrency": "EUR", "amount": "200", "totalFee": "0", "status": "Successful"}),
    ("2022-08-10", "fiat_buys", {"cryptoCurrency": "BTC", "fiatCurrency": "EUR", "sourceAmount": "100",
                                 "obtainAmount": "0.004", "paymentMethod": "Cash Balance", "status": "Completed"}),
]


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


def store(repo: SQLiteRepository, flows: list[tuple[str, str, dict]]) -> dict[str, list[dict]]:
    for i, (day, dataset, payload) in enumerate(flows):
        repo.save_history_batch("binance", dataset, [
            {"record_id": str(i), "occurred_at": f"{day}T12:00:00+00:00", "payload": json.dumps(payload)}])
    return reconstruct.binance_history(repo)


def by_asset(rows: list[dict]) -> dict[str, dict]:
    return {r["asset"]: r for r in rows}


class TestCoinHistory:

    def test_every_coin_keeps_what_it_cost_and_how_it_moved(self, repo):
        coins = by_asset(coin_histories(store(repo, ACCOUNT), Prices()))

        # CHF 100 for 0.002 BTC; half of it became SOL; then EUR 100 of 200 (CHF 95 of 190) bought 0.004.
        assert coins["BTC"] == {"asset": "BTC", "quantity": pytest.approx(0.005), "cost_chf": 145.0,
                                "flows": pytest.approx({"bought": 0.006, "converted": -0.001})}
        # A coin deposit costs its month close: 1 ETH at 3'000 USD, 0.8 CHF per USD.
        assert coins["ETH"]["cost_chf"] == 2400.0
        assert coins["ETH"]["flows"] == {"deposited": 1.0}
        # The reward is free; the withdrawal (fee included) takes 11 of 55 SOL and a fifth of the cost.
        assert coins["SOL"]["quantity"] == pytest.approx(44)
        assert coins["SOL"]["cost_chf"] == 40.0
        assert coins["SOL"]["flows"] == {"converted": 50.0, "rewards": 5.0, "withdrawn": -11.0}
        # The card buy paid from the cash balance spent EUR: the fiat side is a conversion.
        assert coins["EUR"]["cost_chf"] == 95.0
        assert coins["EUR"]["flows"] == {"deposited": 200.0, "converted": -100.0}

    def test_a_coin_that_leaves_without_having_come_in_hands_on_its_market_value(self, repo):
        coins = by_asset(coin_histories(store(repo, ACCOUNT), Prices()))

        # 0.5 ADA the history never saw arrive, worth 2 USD each: USDT got 0.8 CHF of cost.
        assert coins["USDT"]["cost_chf"] == 0.8
        assert coins["ADA"] == {"asset": "ADA", "quantity": 0.0, "cost_chf": 0.0, "flows": {"converted": -0.5}}

    def test_a_token_swap_hands_the_old_coin_s_cost_to_the_new_one(self, repo):
        flows = ACCOUNT[:1] + [
            ("2022-02-10", "converts", {"fromAsset": "BTC", "fromAmount": "0.002", "toAsset": "STG", "toAmount": "20",
                                        "orderStatus": "SUCCESS"}),
            ("2022-03-10", "dividends", {"asset": "ZRO", "amount": "5", "enInfo": "Token swap distribution for STG"}),
        ]
        coins = by_asset(coin_histories(store(repo, flows), Prices()))
        assert coins["ZRO"] == {"asset": "ZRO", "quantity": 5.0, "cost_chf": 100.0, "flows": {"converted": 5.0}}
        # Converted in, swapped out: nothing left, nothing moved on balance.
        assert coins["STG"] == {"asset": "STG", "quantity": 0.0, "cost_chf": 0.0, "flows": {}}

    def test_a_coin_no_market_prices_carries_no_cost(self, repo):
        flows = [("2022-01-10", "deposits", {"coin": "XYZ", "amount": "3", "status": 1})]
        assert by_asset(coin_histories(store(repo, flows), Prices()))["XYZ"]["cost_chf"] == 0.0

    def test_a_sale_to_the_card_takes_its_share_of_the_cost_out(self, repo):
        flows = ACCOUNT[:1] + [("2022-02-10", "fiat_sells", {
            "cryptoCurrency": "BTC", "fiatCurrency": "CHF", "sourceAmount": "0.0005", "obtainAmount": "20",
            "paymentMethod": "Credit Card", "status": "Completed"})]
        btc = by_asset(coin_histories(store(repo, flows), Prices()))["BTC"]
        assert (btc["cost_chf"], btc["flows"]) == (75.0, {"bought": 0.002, "sold": -0.0005})

    def test_a_rebuild_replaces_the_stored_stories(self, repo):
        store(repo, ACCOUNT)
        repo.replace_coin_history([{"asset": "OLD", "quantity": 1.0, "cost_chf": 1.0, "flows": {}}])

        assert rebuild_coins(repo, Prices()) == "coins: 6 with a Binance history"

        stored = by_asset(repo.list_coin_history())
        assert "OLD" not in stored
        assert stored["SOL"]["flows"] == {"converted": 50.0, "rewards": 5.0, "withdrawn": -11.0}


class TestMonthEnds:

    def months(self, rows: list[dict], asset: str) -> dict[str, dict]:
        return {r["month"]: r for r in rows if r["asset"] == asset}

    def test_each_coin_at_every_past_month_end_from_its_first_flow(self, repo):
        rows = coin_month_ends(store(repo, ACCOUNT), Prices(), today=date(2022, 4, 15))

        # 0.002 BTC for CHF 100, at 50'000 USD and 0.8 CHF per USD: worth 80; half of it left for SOL in March.
        assert self.months(rows, "BTC") == {
            "2022-01": {"asset": "BTC", "month": "2022-01", "quantity": 0.002, "cost_chf": 100.0, "worth_chf": 80.0},
            "2022-02": {"asset": "BTC", "month": "2022-02", "quantity": 0.002, "cost_chf": 100.0, "worth_chf": 80.0},
            "2022-03": {"asset": "BTC", "month": "2022-03", "quantity": 0.001, "cost_chf": 50.0, "worth_chf": 40.0},
        }
        assert list(self.months(rows, "ETH")) == ["2022-02", "2022-03"]  # nothing before its deposit, nor April's
        # No market prices SOL here: its worth is unknown, its cost is not.
        assert self.months(rows, "SOL")["2022-03"]["worth_chf"] is None
        assert self.months(rows, "SOL")["2022-03"]["cost_chf"] == 50.0

    def test_a_coin_no_longer_held_is_worth_nothing_and_costs_nothing(self, repo):
        rows = coin_month_ends(store(repo, ACCOUNT), Prices(), today=date(2022, 7, 1))
        assert self.months(rows, "ADA")["2022-06"] == {"asset": "ADA", "month": "2022-06", "quantity": 0.0,
                                                       "cost_chf": 0.0, "worth_chf": 0.0}

    def test_a_month_without_a_usd_rate_has_no_worth(self, repo):
        class NoRate(Prices):
            def chf_rate(self, currency, day):
                return None

        rows = coin_month_ends(store(repo, ACCOUNT[:1]), NoRate(), today=date(2022, 2, 1))
        assert [(r["month"], r["worth_chf"]) for r in rows] == [("2022-01", None)]

    def test_no_history_no_months(self, repo):
        assert coin_month_ends({}, Prices(), today=date(2022, 4, 15)) == []

    def test_a_rebuild_replaces_the_stored_month_ends(self, repo):
        store(repo, ACCOUNT)
        repo.replace_coin_history([], [{"asset": "BTC", "month": "2021-12", "quantity": 1.0, "cost_chf": 1.0,
                                        "worth_chf": 1.0}])

        rebuild_coins(repo, Prices(), today=date(2022, 3, 1))

        assert [m["month"] for m in repo.list_coin_months("BTC")] == ["2022-01", "2022-02"]
        assert repo.list_coin_months("BTC")[0] == {"month": "2022-01", "quantity": 0.002, "cost_chf": 100.0,
                                                   "worth_chf": 80.0}

    def test_replacing_only_the_stories_keeps_the_month_ends(self, repo):
        repo.replace_coin_history([], [{"asset": "BTC", "month": "2022-01", "quantity": 1.0, "cost_chf": 1.0,
                                        "worth_chf": 2.0}])
        repo.replace_coin_history([])
        assert len(repo.list_coin_months("BTC")) == 1



class TestSyncFillsMonthEnds:
    """The regular sync, not only `python -m backend.history`, keeps the month ends the P&L line draws."""

    @pytest.fixture(autouse=True)
    def no_sources(self, monkeypatch):
        monkeypatch.setattr(engine, "AUTOMATIC_SOURCES", [])

    def test_a_sync_writes_every_past_month_end_from_the_stored_history(self, repo, monkeypatch):
        store(repo, ACCOUNT)
        monkeypatch.setattr("backend.coins.MarketPrices", lambda repo: Prices())
        assert repo.list_coin_months("BTC") == []

        with freeze_time("2022-04-15 08:00:00"):
            engine.run_sync_all(repo)

        assert [m["month"] for m in repo.list_coin_months("BTC")] == ["2022-01", "2022-02", "2022-03"]
        assert repo.list_coin_months("BTC")[0] == {"month": "2022-01", "quantity": 0.002, "cost_chf": 100.0,
                                                   "worth_chf": 80.0}
        assert by_asset(repo.list_coin_history())["BTC"]["cost_chf"] == 145.0  # the August EUR buy too

    def test_the_next_month_s_sync_adds_its_month_end(self, repo, monkeypatch):
        store(repo, ACCOUNT)
        monkeypatch.setattr("backend.coins.MarketPrices", lambda repo: Prices())
        with freeze_time("2022-04-15 08:00:00"):
            engine.run_sync_all(repo)
        with freeze_time("2022-05-02 08:00:00"):
            engine.run_sync_all(repo)
        assert repo.list_coin_months("BTC")[-1]["month"] == "2022-04"

    def test_a_failed_rebuild_keeps_the_last_month_ends_and_the_sync(self, repo, monkeypatch):
        store(repo, ACCOUNT)
        kept = [{"asset": "BTC", "month": "2022-01", "quantity": 1.0, "cost_chf": 1.0, "worth_chf": 2.0}]
        repo.replace_coin_history([], kept)

        def offline(repo):
            raise RuntimeError("market unreachable")

        monkeypatch.setattr("backend.coins.MarketPrices", offline)
        assert engine.run_sync_all(repo) == {"ok": [], "error": []}
        assert repo.list_coin_months("BTC") == [{k: v for k, v in kept[0].items() if k != "asset"}]


def sol(**over) -> dict:
    return {"asset": "SOL", "quantity": 1.0, "worth_chf": 55.0, "cost_chf": 58.0, "flows": {}, "unrecorded": 0.0, **over}


class TestProfitAndLoss:

    MONTHS = [
        {"month": "2025-10", "quantity": 1.0, "cost_chf": 60.0, "worth_chf": 150.0},
        {"month": "2025-11", "quantity": 1.0, "cost_chf": 60.0, "worth_chf": None},
        {"month": "2025-12", "quantity": 1.0, "cost_chf": 58.0, "worth_chf": 40.0},
    ]

    def test_worth_minus_cost_at_each_priced_month_end_then_at_the_last_sync(self):
        pnl = coin_pnl(sol(), self.MONTHS, "2026-01-05T06:00:00+00:00")
        assert pnl["status"] == "ok"
        assert pnl["points"] == [
            {"date": "2025-10-31", "worth_chf": 150.0, "cost_chf": 60.0, "pnl_chf": 90.0, "now": False},
            {"date": "2025-12-31", "worth_chf": 40.0, "cost_chf": 58.0, "pnl_chf": -18.0, "now": False},
            {"date": "2026-01-05T06:00:00+00:00", "worth_chf": 55.0, "cost_chf": 58.0, "pnl_chf": -3.0, "now": True},
        ]

    def test_a_coin_whose_cost_is_unknown_has_no_line(self):
        assert coin_pnl(sol(cost_chf=None), self.MONTHS, "2026-01-05") == {"asset": "SOL", "status": "cost_unknown",
                                                                              "points": []}

    def test_a_coin_no_market_prices_has_no_line(self):
        assert coin_pnl(sol(worth_chf=None), self.MONTHS, "2026-01-05")["status"] == "no_price"


HISTORIES = [
    {"asset": "SOL", "quantity": 44.0, "cost_chf": 40.0, "flows": {"converted": 50.0, "rewards": 5.0, "withdrawn": -11.0}},
    {"asset": "ETH", "quantity": 1.0, "cost_chf": 2400.0, "flows": {"deposited": 1.0}},
    {"asset": "BTC", "quantity": 0.0, "cost_chf": 0.0, "flows": {"bought": 0.001, "withdrawn": -0.002}},
]


class TestPositions:

    def positions(self, balances):
        return by_asset(coin_positions(balances, HISTORIES))

    def test_held_more_than_recorded_counts_the_extra_as_free(self):
        sol = self.positions([{"asset": "SOL", "quantity": 50.0, "value_chf": 4000.0}])["SOL"]
        assert (sol["cost_chf"], sol["worth_chf"]) == (40.0, 4000.0)
        assert sol["unrecorded"] == pytest.approx(6.0)
        assert sol["flows"] == HISTORIES[0]["flows"]

    def test_held_less_than_recorded_keeps_only_the_cost_of_what_is_left(self):
        eth = self.positions([{"asset": "ETH", "quantity": 0.25, "value_chf": 600.0}])["ETH"]
        assert eth["cost_chf"] == 600.0
        assert eth["unrecorded"] == pytest.approx(-0.75)

    def test_a_coin_mostly_missing_from_the_history_has_no_cost(self):
        coins = self.positions([
            {"asset": "BTC", "quantity": 0.002, "value_chf": 90.0},
            {"asset": "ABC", "quantity": 120.0, "value_chf": 0.5},
        ])
        assert coins["BTC"]["cost_chf"] is None and coins["BTC"]["unrecorded"] == pytest.approx(0.003)
        assert coins["ABC"] == {"asset": "ABC", "quantity": 120.0, "worth_chf": 0.5, "cost_chf": None,
                                "flows": {}, "unrecorded": 120.0}

    def test_exactly_recorded_has_nothing_unrecorded(self):
        eth = self.positions([{"asset": "ETH", "quantity": 1.0 + 1e-12, "value_chf": 2400.0}])["ETH"]
        assert eth["unrecorded"] == 0.0

    def test_largest_first_and_unpriced_last(self):
        rows = coin_positions([
            {"asset": "ETHW", "quantity": 7.0, "value_chf": None},
            {"asset": "SOL", "quantity": 1.0, "value_chf": 80.0},
            {"asset": "ETH", "quantity": 1.0, "value_chf": 2400.0},
        ], HISTORIES)
        assert [r["asset"] for r in rows] == ["ETH", "SOL", "ETHW"]


TICKERS = [
    {"symbol": "BTCUSDT", "price": "60000"},
    {"symbol": "ADABTC", "price": "0.00001"},
    {"symbol": "RENDERUSDC", "price": "5"},
    {"symbol": "SOLUSDT", "price": "100"},
]


class FX:
    def fetch_rate(self, base, quote, valuation_date):
        return {"USD": 0.9, "EUR": 0.95}.get(base)


def fake_signed(endpoint, params=None, base_url=None):
    if endpoint == "/sapi/v1/asset/wallet/balance":
        return [{"balance": "0.01", "walletName": "Spot"}]
    if endpoint == "/api/v3/account":
        return {"balances": [
            {"asset": "BTC", "free": "0.001", "locked": "0.001"},
            {"asset": "LDADA", "free": "38", "locked": "0"},  # flexible Earn without its interest
            {"asset": "RNDR", "free": "2", "locked": "0"},
            {"asset": "XYZ", "free": "5", "locked": "0"},
            {"asset": "SUI", "free": "7", "locked": "0"},
            {"asset": "ETHW", "free": "7", "locked": "0"},
            {"asset": "CHF", "free": "10", "locked": "0"},
            {"asset": "EUR", "free": "20", "locked": "0"},
            {"asset": "USDT", "free": "0", "locked": "0"},
        ]}
    if endpoint == "/sapi/v1/simple-earn/flexible/position":
        assert params["size"] == 100
        return {"total": 1, "rows": [{"asset": "ADA", "totalAmount": "39.5"}] if params["current"] == 1 else []}
    if endpoint == "/sapi/v1/simple-earn/locked/position":
        return {"total": 1, "rows": [{"asset": "SOL", "amount": "1"}] if params["current"] == 1 else []}
    raise AssertionError(f"unexpected endpoint {endpoint}")


def fake_public(endpoint, params=None, base_url=None):
    if endpoint == "/api/v3/ticker/price" and params == {"symbol": "BTCUSDT"}:
        return {"symbol": "BTCUSDT", "price": "60000"}
    assert endpoint == "/api/v3/ticker/price" and params is None
    return TICKERS


class TestCoinBalances:

    @pytest.fixture(autouse=True)
    def keys(self, monkeypatch):
        monkeypatch.setenv("BINANCE_API_KEY", "k")
        monkeypatch.setenv("BINANCE_API_SECRET", "s")

    def sync(self, repo, signed=fake_signed):
        with (patch("backend.sources.binance._signed_request", side_effect=signed),
              patch("backend.sources.binance._public_request", side_effect=fake_public)):
            return binance.sync_binance(repo, FX())

    def test_every_coin_in_spot_and_earn_is_stored_with_its_value(self, repo):
        self.sync(repo)
        coins = by_asset(repo.list_coin_balances())

        assert sorted(coins) == ["ADA", "BTC", "CHF", "ETHW", "EUR", "RENDER", "SOL", "SUI", "XYZ"]
        assert coins["BTC"]["value_chf"] == 108.0  # 0.002 x 60'000 x 0.9
        assert coins["ADA"]["quantity"] == 39.5  # the Earn position, not the LD coin
        assert coins["ADA"]["value_chf"] == 21.33  # through ADABTC: 39.5 x 0.6 x 0.9
        assert coins["RENDER"]["value_chf"] == 9.0  # RNDR is RENDER, priced through USDC
        assert coins["SOL"]["value_chf"] == 90.0  # locked Earn
        assert (coins["CHF"]["value_chf"], coins["EUR"]["value_chf"]) == (10.0, 19.0)
        assert coins["XYZ"]["value_chf"] is None
        assert coins["ETHW"]["value_chf"] is None  # no pair, and not a currency the ECB could quote
        assert coins["SUI"]["value_chf"] is None  # no pair and no ECB rate: not 1 CHF each

    def test_a_coin_read_failure_keeps_the_wallet_sync_and_the_last_coins(self, repo):
        repo.replace_coin_balances([{"asset": "BTC", "quantity": 1.0, "value_chf": 50_000.0}])

        def no_account(endpoint, params=None, base_url=None):
            if endpoint == "/api/v3/account":
                raise RuntimeError("HTTP 500")
            return fake_signed(endpoint, params, base_url)

        assert self.sync(repo, no_account) == 1
        assert [h["label"] for h in repo.list_holdings()] == ["Binance Spot"]
        assert repo.list_coin_balances()[0]["quantity"] == 1.0

    def test_earn_positions_are_read_page_by_page(self):
        pages = []

        def two_pages(endpoint, params=None, base_url=None):
            pages.append(params["current"])
            return {"rows": [{"asset": "ADA", "totalAmount": "1"}] * (100 if params["current"] == 1 else 3)}

        with patch("backend.sources.binance._signed_request", side_effect=two_pages):
            held = binance._earn_positions("/sapi/v1/simple-earn/flexible/position", "totalAmount")
        assert (pages, held) == ([1, 2], {"ADA": 103.0})

    def test_btc_quoted_coin_without_a_btc_price_has_no_price(self):
        assert binance.usd_price("ADA", {"ADABTC": 0.00001}) is None
        assert binance.usd_price("FDUSD", {}) == 1.0


class TestCoinsEndpoint:

    @pytest.fixture
    def client(self, monkeypatch, tmp_path):
        monkeypatch.setattr("backend.api.load_config",
                            lambda: AppConfig(project_root=tmp_path, database_file=tmp_path / "api.db"))
        with TestClient(app) as c:
            yield c

    def test_lists_coins_held_with_their_story_and_when_each_half_was_read(self, client):
        repo = app.state.repository
        repo.replace_coin_balances([
            {"asset": "SOL", "quantity": 50.0, "value_chf": 4000.0},
            {"asset": "ETH", "quantity": 0.25, "value_chf": 600.0},
        ])
        repo.replace_coin_history(HISTORIES)

        body = client.get("/coins").json()

        assert [c["asset"] for c in body["coins"]] == ["SOL", "ETH"]
        assert body["coins"][0]["cost_chf"] == 40.0
        assert body["coins"][1]["flows"] == {"deposited": 1.0}
        assert body["synced_at"] is not None and body["rebuilt_at"] is not None

    def test_nothing_synced_yet_is_an_empty_list(self, client):
        assert client.get("/coins").json() == {"crypto_chf": 0.0, "coins": [], "synced_at": None, "rebuilt_at": None}

    def test_the_whole_of_the_crypto_counts_every_crypto_account_not_binance_alone(self, client):
        """Regression: the Crypto page's headline showed Binance alone, a seventh of the crypto held."""
        repo = app.state.repository
        repo.replace_coin_balances([{"asset": "SOL", "quantity": 50.0, "value_chf": 400.0}])
        repo.replace_source_holdings("binance", "api", [{"label": "Binance", "asset_class": "crypto", "value_chf": 400.0,
                                                         "native_amount": 400.0, "native_currency": "CHF"}])
        repo.replace_source_holdings("bitcoin_wallets", "api", [{"label": "Ledger", "asset_class": "crypto",
                                                                 "value_chf": 2300.0, "native_amount": 0.03,
                                                                 "native_currency": "BTC"}])
        repo.replace_source_holdings("wise", "api", [{"label": "Wise", "asset_class": "cash", "value_chf": 900.0,
                                                      "native_amount": 900.0, "native_currency": "CHF"}])
        body = client.get("/coins").json()
        assert body["crypto_chf"] == 2700.0
        classes = {view["asset_class"]: view["total_chf"] for view in client.get("/dashboard").json()["classes"]}
        assert classes["crypto"] == body["crypto_chf"]

    def test_one_coins_profit_and_loss_by_month_then_now(self, client):
        repo = app.state.repository
        repo.replace_coin_balances([{"asset": "SOL", "quantity": 44.0, "value_chf": 100.0}])
        repo.replace_coin_history(HISTORIES, [{"asset": "SOL", "month": "2025-12", "quantity": 44.0,
                                               "cost_chf": 40.0, "worth_chf": 30.0}])

        body = client.get("/coins/sol/pnl").json()

        assert (body["asset"], body["status"]) == ("SOL", "ok")
        assert [(p["date"][:10], p["pnl_chf"], p["now"]) for p in body["points"]] == [
            ("2025-12-31", -10.0, False), (repo.list_coin_balances()[0]["synced_at"][:10], 60.0, True)]

    def test_a_coin_mostly_not_in_history_says_its_cost_is_unknown(self, client):
        app.state.repository.replace_coin_balances([{"asset": "BTC", "quantity": 0.002, "value_chf": 87.0}])
        app.state.repository.replace_coin_history(HISTORIES)
        assert client.get("/coins/BTC/pnl").json() == {"asset": "BTC", "status": "cost_unknown", "points": []}

    def test_a_coin_not_held_is_not_found(self, client):
        response = client.get("/coins/DOGE/pnl")
        assert (response.status_code, response.json()["detail"]) == (404, "No DOGE held")
