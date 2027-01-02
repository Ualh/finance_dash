"""The Crypto page's coins: each coin once, over every place that holds it, adding up to the crypto headline.

Every amount, address and transaction id is made up.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from backend.api import app
from backend.config import AppConfig
from backend.crypto_holdings import crypto_holdings
from backend.database import SQLiteRepository
from backend.history import swissborg as swissborg_history
from backend.history.balances import Entry
from backend.tests.test_bitcoin_wallets import FIRST, wallet
from backend.tests.test_wallet_cost import binance as binance_with_withdrawals
from backend.tests.test_wallet_cost import chain, withdrawal


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


def coin_line(label: str, coin: str, quantity: float, worth_chf: float) -> dict:
    return {"label": label, "asset_class": "crypto", "value_chf": worth_chf, "native_amount": quantity,
            "native_currency": coin}


def binance_coins(repo: SQLiteRepository, *coins: tuple[str, float, float | None], wallets_chf: float | None = None,
                  costs: dict[str, float] | None = None) -> None:
    """Binance's coins as its sync stores them, its wallet total (the coins' sum unless given), and each coin's cost."""
    repo.replace_coin_balances([{"asset": a, "quantity": q, "value_chf": v} for a, q, v in coins])
    total = wallets_chf if wallets_chf is not None else sum(v or 0.0 for _, _, v in coins)
    repo.replace_source_holdings("binance", "api", [{"label": "Binance Spot", "asset_class": "crypto", "value_chf": total,
                                                     "native_amount": 0.01, "native_currency": "BTC"}])
    repo.replace_coin_history([{"asset": a, "quantity": q, "cost_chf": cost, "flows": {"bought": q}}
                               for a, q, _ in coins if (cost := (costs or {}).get(a)) is not None])


def held(repo: SQLiteRepository, source: str, *lines: dict, source_type: str = "api") -> None:
    repo.replace_source_holdings(source, source_type, list(lines))


def by_ticker(result: dict) -> dict[str, list[dict]]:
    found: dict[str, list[dict]] = {}
    for coin in result["coins"]:
        found.setdefault(coin["ticker"], []).append(coin)
    return found


def adds_up(result: dict) -> float:
    return round(sum(c["worth_chf"] or 0.0 for c in result["coins"]) + sum(p["worth_chf"] for p in result["not_split"]), 2)


class TestEachCoinOnce:

    def test_bitcoin_at_binance_in_a_wallet_and_at_swissborg_is_one_coin_held_in_three_places(self, repo):
        binance_coins(repo, ("BTC", 0.002, 80.0))
        repo.replace_crypto_places([wallet()])
        held(repo, "bitcoin_wallets", coin_line("Bitcoin hardware wallet", "BTC", 0.05, 2000.0))
        held(repo, "swissborg", coin_line("SwissBorg Wallet BTC", "BTC", 0.01, 400.0), source_type="statement")

        [btc] = crypto_holdings(repo)["coins"]

        assert (btc["ticker"], btc["quantity"], btc["worth_chf"]) == ("BTC", pytest.approx(0.062), 2480.0)
        assert [(p["place_name"], p["quantity"], p["worth_chf"]) for p in btc["places"]] == [
            ("Bitcoin hardware wallet", 0.05, 2000.0), ("SwissBorg", 0.01, 400.0), ("Binance", 0.002, 80.0)]
        assert btc["same_ticker_elsewhere"] == []

    def test_every_exchange_holding_a_coin_counts_under_it_largest_coin_first(self, repo):
        binance_coins(repo, ("SOL", 1.0, 50.0), ("TRX", 300.0, 90.0))
        held(repo, "bitget", coin_line("Bitget Spot SOL", "SOL", 0.75, 37.5), coin_line("Bitget Spot AVAX", "AVAX", 1.0, 5.0))
        held(repo, "kucoin", coin_line("KuCoin Trade ORCA", "ORCA", 7.0, 5.5))
        held(repo, "okx", coin_line("OKX Trading GRAM", "GRAM", 27.0, 16.0), coin_line("OKX Funding GRAM", "GRAM", 3.0, 2.0))

        result = crypto_holdings(repo)

        assert [(c["ticker"], c["worth_chf"]) for c in result["coins"]] == [
            ("TRX", 90.0), ("SOL", 87.5), ("GRAM", 18.0), ("ORCA", 5.5), ("AVAX", 5.0)]
        gram = by_ticker(result)["GRAM"][0]
        assert [(p["place_name"], p["quantity"]) for p in gram["places"]] == [("OKX", 30.0)]

    def test_a_coin_a_statement_holds_but_no_market_prices_still_appears_without_a_worth(self, repo):
        held(repo, "swissborg", coin_line("SwissBorg Wallet ETH", "ETH", 0.5, 1000.0), source_type="statement")
        swissborg_history.store(repo, [
            Entry("2026-01-02T10:00:00", "Wallet", "Deposit", "ETH", Decimal("0.5"), Decimal("0.5")),
            Entry("2026-01-03T10:00:00", "Wallet", "Deposit", "NOPRICE", Decimal("40"), Decimal("40"))])

        coins = by_ticker(crypto_holdings(repo))

        assert coins["NOPRICE"][0]["worth_chf"] is None
        assert [(p["place_name"], p["quantity"], p["worth_chf"]) for p in coins["NOPRICE"][0]["places"]] == [
            ("SwissBorg", 40.0, None)]
        assert coins["ETH"][0]["worth_chf"] == 1000.0

    def test_the_binance_part_keeps_how_it_got_there(self, repo):
        binance_coins(repo, ("SOL", 1.0, 50.0), costs={"SOL": 40.0})
        held(repo, "bitget", coin_line("Bitget Spot SOL", "SOL", 3.0, 150.0))
        held(repo, "kucoin", coin_line("KuCoin Trade ORCA", "ORCA", 7.0, 5.5))

        coins = by_ticker(crypto_holdings(repo))

        assert coins["SOL"][0]["story"] == {"flows": {"bought": 1.0}, "unrecorded": 0.0}
        assert coins["ORCA"][0]["story"] is None

    def test_a_binance_coin_no_market_prices_appears_without_a_worth(self, repo):
        binance_coins(repo, ("SOL", 1.0, 50.0), ("ETHW", 0.4, None))

        assert by_ticker(crypto_holdings(repo))["ETHW"][0]["worth_chf"] is None

    def test_cash_stocks_and_hidden_sources_are_not_coins(self, repo):
        held(repo, "wise", {"label": "Wise CHF", "asset_class": "cash", "value_chf": 900.0, "native_amount": 900.0,
                            "native_currency": "CHF"})
        held(repo, "ibkr", {"label": "IBKR", "asset_class": "stock", "value_chf": 5000.0, "native_amount": 5000.0,
                            "native_currency": "CHF"})

        assert crypto_holdings(repo) == {"crypto_chf": 0.0, "coins": [], "not_split": [], "places": []}


class TestOnlyTheSameCoinMerges:

    def test_one_ticker_at_two_exchanges_without_proof_of_one_coin_stays_two_lines_naming_each_other(self, repo):
        binance_coins(repo, ("SUI", 10.0, 30.0))
        held(repo, "kucoin", coin_line("KuCoin Trade SUI", "SUI", 4.0, 12.0))

        suis = by_ticker(crypto_holdings(repo))["SUI"]

        assert [([p["place_name"] for p in c["places"]], c["same_ticker_elsewhere"]) for c in suis] == [
            (["Binance"], ["KuCoin"]), (["KuCoin"], ["Binance"])]

    def test_a_coin_a_statement_values_at_binances_price_is_binances_coin(self, repo):
        binance_coins(repo, ("LINK", 2.0, 30.0))
        held(repo, "coinex", coin_line("CoinEx Spot LINK", "LINK", 1.0, 15.0), source_type="statement")

        [link] = by_ticker(crypto_holdings(repo))["LINK"]

        assert [p["place_name"] for p in link["places"]] == ["Binance", "CoinEx"]

    def test_a_coin_priced_at_coingeckos_id_does_not_merge_with_a_ticker_elsewhere(self, repo):
        held(repo, "swissborg", coin_line("SwissBorg Wallet ATH", "ATH", 100.0, 4.0), source_type="statement")
        held(repo, "mexc", coin_line("MEXC Spot ATH", "ATH", 50.0, 2.0))

        assert len(by_ticker(crypto_holdings(repo))["ATH"]) == 2

    def test_staked_and_forked_versions_stay_apart_from_their_coin(self, repo):
        binance_coins(repo, ("ETH", 0.01, 30.0), ("BETH", 0.01, 29.0), ("ETHW", 0.4, 0.5))
        held(repo, "swissborg", coin_line("SwissBorg Wallet ETH", "ETH", 0.5, 1500.0), source_type="statement")

        coins = by_ticker(crypto_holdings(repo))

        assert [p["place_name"] for p in coins["ETH"][0]["places"]] == ["SwissBorg", "Binance"]
        assert len(coins["BETH"]) == len(coins["ETHW"]) == 1

    def test_a_stablecoin_merges_over_every_exchange(self, repo):
        held(repo, "blofin", coin_line("BloFin Futures USDT", "USDT", 60.0, 50.0))
        held(repo, "bybit", coin_line("Bybit degenm Funding USDT", "USDT", 22.0, 18.0))

        [usdt] = crypto_holdings(repo)["coins"]

        assert [p["place_name"] for p in usdt["places"]] == ["BloFin", "Bybit"]


class TestTheListAddsUpToTheHeadline:

    def test_coins_and_the_sources_that_give_only_a_total_make_the_crypto_headline(self, repo):
        binance_coins(repo, ("SOL", 1.0, 50.0), ("TRX", 300.0, 90.0), wallets_chf=140.17)
        held(repo, "bitget", coin_line("Bitget Spot SOL", "SOL", 0.5, 25.0),
             {"label": "Bitget Futures", "asset_class": "crypto", "value_chf": 12.0, "native_amount": 15.0,
              "native_currency": "USDT"},
             {"label": "Bitget Earn", "asset_class": "crypto", "value_chf": 3.0, "native_amount": 3.75,
              "native_currency": "USDT"})
        held(repo, "capital_com", {"label": "Capital.com", "asset_class": "crypto", "value_chf": 10.0,
                                   "native_amount": 12.5, "native_currency": "USD"}, source_type="statement")

        result = crypto_holdings(repo)

        assert result["crypto_chf"] == 190.17
        assert adds_up(result) == result["crypto_chf"]
        assert [(p["name"], p["worth_chf"], p["why"], p["accounts"]) for p in result["not_split"]] == [
            ("Bitget", 15.0, "total_only", ["Futures", "Earn"]),
            ("Capital.com", 10.0, "total_only", []),
            ("Binance", 0.17, "binance_rest", [])]

    def test_binance_valuing_its_wallets_below_its_coins_is_a_negative_line_so_the_list_still_adds_up(self, repo):
        binance_coins(repo, ("SOL", 1.0, 50.0), ("TRX", 300.0, 90.0), wallets_chf=139.5)

        result = crypto_holdings(repo)

        assert [(p["name"], p["worth_chf"]) for p in result["not_split"]] == [("Binance", -0.5)]
        assert adds_up(result) == result["crypto_chf"] == 139.5

    def test_what_rounding_each_coin_to_a_centime_can_add_up_to_is_not_a_line(self, repo):
        coins = [(f"COIN{n}", 1.0, 2.0) for n in range(9)]
        binance_coins(repo, *coins, wallets_chf=17.96)

        result = crypto_holdings(repo)

        assert result["not_split"] == []
        assert [p["not_split_chf"] for p in result["places"]] == [None]
        assert result["crypto_chf"] == 17.96

    def test_an_amount_beyond_what_rounding_explains_stays_a_line(self, repo):
        coins = [(f"COIN{n}", 1.0, 2.0) for n in range(9)]
        binance_coins(repo, *coins, ("ETHW", 0.4, None), wallets_chf=18.06)

        assert [(p["name"], p["worth_chf"]) for p in crypto_holdings(repo)["not_split"]] == [("Binance", 0.06)]

    def test_binance_before_its_coins_are_read_is_its_whole_total_not_split(self, repo):
        held(repo, "binance", {"label": "Binance Spot", "asset_class": "crypto", "value_chf": 400.0,
                               "native_amount": 0.005, "native_currency": "BTC"})

        result = crypto_holdings(repo)

        assert (result["coins"], [(p["name"], p["worth_chf"], p["why"]) for p in result["not_split"]]) == (
            [], [("Binance", 400.0, "binance_rest")])

    def test_a_crypto_holding_typed_by_hand_is_one_line_with_only_its_total(self, repo):
        repo.upsert_holding("cold_storage", "manual", "crypto", 250.0, "Cold storage", 250.0, "CHF")

        result = crypto_holdings(repo)

        assert [(p["name"], p["worth_chf"], p["why"]) for p in result["not_split"]] == [
            ("Cold storage", 250.0, "total_only")]
        assert adds_up(result) == result["crypto_chf"] == 250.0

    def test_an_emptied_account_at_zero_is_not_a_line(self, repo):
        held(repo, "bybit", {"label": "Bybit Unified", "asset_class": "crypto", "value_chf": 0.0, "native_amount": 0.0,
                             "native_currency": "USDT"})

        assert crypto_holdings(repo)["not_split"] == []


class TestProfitAndLossOfAMergedCoin:

    def test_a_coin_with_a_cost_at_every_place_has_a_whole_cost(self, repo):
        binance_coins(repo, ("SOL", 1.0, 50.0), costs={"SOL": 40.0})

        [sol] = crypto_holdings(repo)["coins"]

        assert sol["cost"] == {"cost_chf": 40.0, "worth_chf": 50.0, "quantity": 1.0, "whole": True}

    def test_a_cost_known_at_one_place_only_is_the_cost_of_that_part_never_of_the_whole(self, repo):
        binance_coins(repo, ("SOL", 1.0, 50.0), costs={"SOL": 40.0})
        held(repo, "bitget", coin_line("Bitget Spot SOL", "SOL", 3.0, 150.0))

        [sol] = crypto_holdings(repo)["coins"]

        assert sol["cost"] == {"cost_chf": 40.0, "worth_chf": 50.0, "quantity": 1.0, "whole": False}
        assert [p["cost_chf"] for p in sol["places"]] == [None, 40.0]

    def test_no_cost_anywhere_is_an_unknown_cost(self, repo):
        held(repo, "kucoin", coin_line("KuCoin Trade ORCA", "ORCA", 7.0, 5.5))

        assert crypto_holdings(repo)["coins"][0]["cost"] is None

    def test_a_binance_coin_mostly_not_in_history_has_no_cost(self, repo):
        binance_coins(repo, ("SOL", 10.0, 500.0), costs={"SOL": 40.0})
        repo.replace_coin_history([{"asset": "SOL", "quantity": 1.0, "cost_chf": 40.0, "flows": {"bought": 1.0}}])

        assert crypto_holdings(repo)["coins"][0]["cost"] is None

    def test_bitcoin_sent_from_binance_to_a_wallet_carries_its_cost_once_and_is_not_a_gain(self, repo):
        """0.004 BTC bought for CHF 200 at Binance; 0.001 of it (fee included) sent to the wallet takes CHF 50."""
        repo.replace_crypto_places([wallet()])
        binance_with_withdrawals(repo, ("2022-02-01", withdrawal("w1", "0.0009", tx="tx-binance")))
        chain(repo, ("tx-binance", "2022-02-01", 90_000), ("tx-elsewhere", "2022-03-01", 10_000), worth_chf=100.0)
        held_at_binance = repo.list_coin_history()[0]["quantity"]
        binance_coins(repo, ("BTC", held_at_binance, 150.0), costs={"BTC": repo.list_coin_history()[0]["cost_chf"]})

        [btc] = crypto_holdings(repo)["coins"]

        # Binance keeps 0.003 BTC at CHF 150; the wallet's 0.0009 from Binance brings the CHF 50 the withdrawal took,
        # its fee included, so the known cost is still the CHF 200 paid. The 0.0001 from elsewhere has no cost and is
        # left out of the known part.
        assert btc["cost"]["cost_chf"] == pytest.approx(200.0)
        assert btc["cost"]["quantity"] == pytest.approx(0.0039)
        assert btc["cost"]["worth_chf"] == pytest.approx(150.0 + 90.0)
        assert btc["cost"]["whole"] is False


class TestPlaces:

    def test_each_exchange_and_each_wallet_is_a_place_with_its_coins_and_what_it_gives_only_a_total_for(self, repo):
        binance_coins(repo, ("SOL", 1.0, 50.0))
        repo.replace_crypto_places([wallet()])
        held(repo, "bitcoin_wallets", coin_line("Bitcoin hardware wallet", "BTC", 0.05, 2000.0))
        held(repo, "bitget", coin_line("Bitget Spot SOL", "SOL", 0.5, 25.0),
             {"label": "Bitget Futures", "asset_class": "crypto", "value_chf": 12.0, "native_amount": 15.0,
              "native_currency": "USDT"})
        repo.upsert_holding("cold_storage", "manual", "crypto", 250.0, "Cold storage", 250.0, "CHF")

        places = crypto_holdings(repo)["places"]

        assert [(p["key"], p["name"], p["kind"], p["worth_chf"], p["not_split_chf"]) for p in places] == [
            ("btc-hardware-wallet", "Bitcoin hardware wallet", "wallet", 2000.0, None),
            ("cold_storage", "Cold storage", "other", 250.0, 250.0),
            ("binance", "Binance", "exchange", 50.0, None),
            ("bitget", "Bitget", "exchange", 37.0, 12.0),
        ]
        assert [(c["ticker"], c["quantity"]) for c in places[3]["coins"]] == [("SOL", 0.5)]

    def test_a_place_has_the_cost_known_of_its_coins_and_it_is_whole_only_when_nothing_is_left_out(self, repo):
        binance_coins(repo, ("SOL", 1.0, 50.0), ("TRX", 300.0, 90.0), costs={"SOL": 40.0, "TRX": 100.0})
        held(repo, "kucoin", coin_line("KuCoin Trade ORCA", "ORCA", 7.0, 5.5))
        whole = {p["key"]: p["cost"] for p in crypto_holdings(repo)["places"]}
        binance_coins(repo, ("SOL", 1.0, 50.0), ("TRX", 300.0, 90.0), wallets_chf=141.0, costs={"SOL": 40.0, "TRX": 100.0})
        rest = {p["key"]: p["cost"] for p in crypto_holdings(repo)["places"]}

        assert whole == {"binance": {"cost_chf": 140.0, "worth_chf": 140.0, "whole": True},
                         "kucoin": None}
        assert rest["binance"]["whole"] is False

    def test_a_wallet_never_shows_its_addresses(self, repo):
        repo.replace_crypto_places([wallet()])
        held(repo, "bitcoin_wallets", coin_line("Bitcoin hardware wallet", "BTC", 0.05, 2000.0))

        assert FIRST not in repr(crypto_holdings(repo))


class TestCryptoHoldingsEndpoint:

    @pytest.fixture
    def client(self, monkeypatch, tmp_path):
        monkeypatch.setattr("backend.api.load_config",
                            lambda: AppConfig(project_root=tmp_path, database_file=tmp_path / "api.db"))
        with TestClient(app) as c:
            yield c

    def test_the_headline_is_the_dashboards_crypto_class_and_the_list_adds_up_to_it(self, client):
        repo = app.state.repository
        binance_coins(repo, ("SOL", 1.0, 50.0), wallets_chf=52.0)
        held(repo, "bitcoin_wallets", coin_line("Ledger", "BTC", 0.03, 2300.0))
        held(repo, "wise", {"label": "Wise", "asset_class": "cash", "value_chf": 900.0, "native_amount": 900.0,
                            "native_currency": "CHF"})

        body = client.get("/crypto/holdings").json()

        classes = {view["asset_class"]: view["total_chf"] for view in client.get("/dashboard").json()["classes"]}
        assert body["crypto_chf"] == classes["crypto"] == 2352.0
        assert adds_up(body) == body["crypto_chf"]
