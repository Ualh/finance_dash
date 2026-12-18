"""A Bitcoin wallet's cost: what Binance's BTC withdrawals to its addresses took out of Binance's cost.

Every address and transaction id is made up; the explorer and the price are stand-ins.
"""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient

from backend.api import app
from backend.coins import rebuild_coins
from backend.database import SQLiteRepository
from backend.history.bitcoin import MOVEMENTS, SOURCE
from backend.sources import bitcoin_wallets
from backend.tests.test_bitcoin_wallets import FIRST, SECOND, Explorer, transaction, wallet
from backend.tests.test_coins import Prices
from backend.wallet_cost import wallet_costs

ELSEWHERE = "bc1qmadeupelsewhere"
# Binance's BTC: 0.004 bought for CHF 200 by card, so each BTC that leaves takes CHF 50'000 of cost with it.
BOUGHT = {"cryptoCurrency": "BTC", "fiatCurrency": "CHF", "sourceAmount": "200", "obtainAmount": "0.004",
          "paymentMethod": "Credit Card", "status": "Completed"}


def withdrawal(key: str, amount: str, address: str = FIRST, tx: str = "tx-binance", status: int = 6, coin: str = "BTC") -> dict:
    """A Binance withdrawal of `amount` (received), its 0.0001 fee on top."""
    return {"id": key, "coin": coin, "amount": amount, "transactionFee": "0.0001", "address": address, "txId": tx,
            "status": status, "network": "BTC"}


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    repo.replace_crypto_places([wallet()])
    yield repo
    repo.close()


def binance(repo: SQLiteRepository, *withdrawals: tuple[str, dict]) -> None:
    """Store the card buy and the withdrawals, then rebuild the coins as every sync does."""
    repo.save_history_batch("binance", "fiat_buys", [
        {"record_id": "buy", "occurred_at": "2022-01-10T12:00:00+00:00", "payload": json.dumps(BOUGHT)}])
    repo.save_history_batch("binance", "withdrawals", [
        {"record_id": row["id"], "occurred_at": f"{day}T12:00:00+00:00", "payload": json.dumps(row)} for day, row in withdrawals])
    rebuild_coins(repo, Prices())


def chain(repo: SQLiteRepository, *movements: tuple[str, str, int], worth_chf: float) -> None:
    """The wallet's movements as the sync stores them (`txid`, day, sats added), and its reading now."""
    repo.replace_history_groups(SOURCE, MOVEMENTS, {"btc-hardware-wallet": [
        {"record_id": f"btc-hardware-wallet:{txid}", "occurred_at": f"{day}T10:00:00+00:00", "payload": json.dumps({"sats": sats})}
        for txid, day, sats in movements]})
    btc = sum(sats for _, _, sats in movements) / 100_000_000
    repo.upsert_holding(SOURCE, "api", "crypto", worth_chf, "Bitcoin hardware wallet", btc, "BTC")


def only_wallet(repo: SQLiteRepository) -> dict:
    [found] = wallet_costs(repo)["wallets"]
    return found


class TestWithdrawalCost:

    def test_every_rebuild_keeps_what_each_withdrawal_took_out_of_binance_fee_included(self, repo):
        binance(repo, ("2022-02-01", withdrawal("w1", "0.0009")), ("2022-03-01", withdrawal("w2", "0.0004", status=1)))

        # 0.0009 sent and 0.0001 fee: a quarter of 0.004 BTC, a quarter of CHF 200. The cancelled one took nothing.
        assert repo.withdrawal_costs() == {"w1": {"quantity": pytest.approx(0.001), "cost_chf": pytest.approx(50.0)}}
        assert next(c for c in repo.list_coin_history() if c["asset"] == "BTC")["cost_chf"] == 150.0

    def test_a_rebuild_replaces_the_costs_it_kept(self, repo):
        repo.replace_coin_history([], [], [{"withdrawal_id": "old", "quantity": 1.0, "cost_chf": 1.0}])
        binance(repo, ("2022-02-01", withdrawal("w1", "0.0009")))

        assert set(repo.withdrawal_costs()) == {"w1"}

    def test_more_leaving_than_the_history_held_takes_only_the_cost_it_had(self, repo):
        binance(repo, ("2022-02-01", withdrawal("w1", "0.0049")))

        # 0.005 left, 0.004 of it held at CHF 200. Binance's own cost never had the rest, so no cost leaves for it.
        assert repo.withdrawal_costs() == {"w1": {"quantity": pytest.approx(0.004), "cost_chf": pytest.approx(200.0)}}
        assert next(c for c in repo.list_coin_history() if c["asset"] == "BTC")["cost_chf"] == 0.0


class TestWalletCost:

    def test_a_binance_withdrawal_that_lands_hands_its_cost_to_the_wallet(self, repo):
        binance(repo, ("2022-02-01", withdrawal("w1", "0.0009")))
        chain(repo, ("tx-binance", "2022-02-01", 90_000), worth_chf=72.0)

        found = only_wallet(repo)
        assert (found["key"], found["name"], found["quantity_btc"], found["worth_chf"]) == (
            "btc-hardware-wallet", "Bitcoin hardware wallet", 0.0009, 72.0)
        assert (found["costed_btc"], found["cost_chf"], found["costed_worth_chf"], found["profit_chf"]) == (0.0009, 50.0, 72.0, 22.0)
        assert found["elsewhere_btc"] == 0.0
        assert found["from_binance"] == [{"day": "2022-02-01", "btc": 0.0009, "costed_btc": 0.0009, "cost_chf": 50.0}]
        assert found["not_in_history_btc"] == 0.0

    def test_coins_from_anywhere_else_are_named_and_left_out_of_the_profit(self, repo):
        binance(repo, ("2022-02-01", withdrawal("w1", "0.0009")))
        chain(repo, ("tx-gift", "2022-01-20", 10_000), ("tx-binance", "2022-02-01", 90_000), worth_chf=80.0)

        found = only_wallet(repo)
        # Nine tenths of the coins came from Binance: CHF 72 of the CHF 80, against their CHF 50.
        assert (found["costed_btc"], found["elsewhere_btc"]) == (0.0009, 0.0001)
        assert (found["costed_worth_chf"], found["cost_chf"], found["profit_chf"]) == (72.0, 50.0, 22.0)

    def test_a_wallet_no_binance_withdrawal_reached_has_no_cost_and_no_profit(self, repo):
        binance(repo, ("2022-02-01", withdrawal("w1", "0.0009", address=ELSEWHERE)))
        chain(repo, ("tx-binance", "2022-02-01", 90_000), worth_chf=72.0)

        found = only_wallet(repo)
        # The withdrawal's transaction paid this wallet too, but Binance sent it to another address.
        assert (found["cost_chf"], found["costed_worth_chf"], found["profit_chf"]) == (None, None, None)
        assert (found["costed_btc"], found["elsewhere_btc"], found["from_binance"]) == (0.0, 0.0009, [])

    @pytest.mark.parametrize("sent", [
        withdrawal("w1", "0.0009", tx="tx-never-mined"),  # a transaction the wallet's chain does not hold
        withdrawal("w1", "0.0009", status=5),  # failed: it never left Binance
        withdrawal("w1", "0.0009", coin="ETH"),  # not Bitcoin
    ])
    def test_a_withdrawal_that_did_not_land_hands_nothing_over(self, repo, sent):
        binance(repo, ("2022-02-01", sent))
        chain(repo, ("tx-binance", "2022-02-01", 90_000), worth_chf=72.0)

        assert only_wallet(repo)["cost_chf"] is None

    def test_bitcoin_binance_sent_without_a_recorded_cost_is_named_and_left_out(self, repo):
        binance(repo, ("2022-02-01", withdrawal("w1", "0.0049")))
        chain(repo, ("tx-binance", "2022-02-01", 490_000), worth_chf=392.0)

        found = only_wallet(repo)
        # Four fifths of what left Binance had a cost (0.004 of 0.005): four fifths of the 0.0049 sent, at CHF 200.
        assert (found["costed_btc"], found["not_in_history_btc"], found["elsewhere_btc"]) == (
            pytest.approx(0.00392), pytest.approx(0.00098), 0.0)
        assert (found["costed_worth_chf"], found["cost_chf"], found["profit_chf"]) == (313.6, 200.0, 113.6)
        assert found["from_binance"] == [{"day": "2022-02-01", "btc": 0.0049, "costed_btc": pytest.approx(0.00392), "cost_chf": 200.0}]

    def test_coins_that_leave_take_their_share_of_the_cost(self, repo):
        binance(repo, ("2022-02-01", withdrawal("w1", "0.0009")))
        chain(repo, ("tx-gift", "2022-01-20", 10_000), ("tx-binance", "2022-02-01", 90_000), ("tx-spent", "2022-05-01", -50_000),
              worth_chf=40.0)

        found = only_wallet(repo)
        # Half of everything left: half the Binance coins, half the others, half the cost.
        assert (found["costed_btc"], found["elsewhere_btc"]) == (pytest.approx(0.00045), pytest.approx(0.00005))
        assert (found["cost_chf"], found["costed_worth_chf"], found["profit_chf"]) == (25.0, 36.0, 11.0)

    def test_an_emptied_wallet_has_nothing_left_to_cost(self, repo):
        binance(repo, ("2022-02-01", withdrawal("w1", "0.0009")))
        chain(repo, ("tx-binance", "2022-02-01", 90_000), ("tx-spent", "2022-05-01", -90_000), ("tx-dust", "2022-06-01", -1),
              worth_chf=0.0)

        found = only_wallet(repo)
        assert (found["costed_btc"], found["elsewhere_btc"], found["cost_chf"]) == (0.0, 0.0, None)

    def test_more_arriving_than_binance_sent_came_from_elsewhere(self, repo):
        binance(repo, ("2022-02-01", withdrawal("w1", "0.0009")), ("2022-02-01", withdrawal("w2", "0.0001", address=SECOND)))
        chain(repo, ("tx-binance", "2022-02-01", 120_000), worth_chf=96.0)

        found = only_wallet(repo)
        # One transaction paid both addresses: both withdrawals' cost (CHF 50, then 0.0002 of the 0.003 BTC left
        # and its CHF 150); the 0.0002 BTC beyond what Binance sent came from elsewhere.
        assert (found["costed_btc"], found["elsewhere_btc"]) == (0.001, pytest.approx(0.0002))
        assert found["from_binance"] == [{"day": "2022-02-01", "btc": 0.001, "costed_btc": 0.001, "cost_chf": 60.0}]
        assert found["cost_chf"] == 60.0

    def test_each_wallet_gets_only_what_reached_its_own_addresses(self, repo):
        repo.replace_crypto_places([wallet(), wallet("cold-wallet", "Cold wallet", ELSEWHERE)])
        binance(repo, ("2022-02-01", withdrawal("w1", "0.0009")))
        chain(repo, ("tx-binance", "2022-02-01", 90_000), worth_chf=72.0)
        repo.replace_history_groups(SOURCE, MOVEMENTS, {"cold-wallet": [
            {"record_id": "cold-wallet:tx-binance", "occurred_at": "2022-02-01T10:00:00+00:00", "payload": json.dumps({"sats": 5_000})}]},
            kept=["btc-hardware-wallet"])
        repo.upsert_holding(SOURCE, "api", "crypto", 4.0, "Cold wallet", 0.00005, "BTC")

        hot, cold = wallet_costs(repo)["wallets"]
        assert (hot["name"], hot["cost_chf"], hot["elsewhere_btc"]) == ("Bitcoin hardware wallet", 50.0, 0.0)
        # The same transaction paid the cold wallet too, but Binance's withdrawal named the other's address.
        assert (cold["name"], cold["cost_chf"], cold["elsewhere_btc"]) == ("Cold wallet", None, 0.00005)

    def test_a_wallet_that_was_never_read_is_not_listed(self, repo):
        binance(repo, ("2022-02-01", withdrawal("w1", "0.0009")))

        assert wallet_costs(repo) == {"wallets": []}


def test_the_daily_sync_stores_what_the_cost_is_matched_by(repo, monkeypatch):
    """The movements and the reading come from the wallet sync itself, keyed as it keys them."""
    monkeypatch.setattr(bitcoin_wallets, "get_btc_usdt_price", lambda: 100_000.0)
    monkeypatch.setattr(bitcoin_wallets, "get_fx_rate", lambda *_: {"rate": 0.8, "stale": False, "source": "cache"})
    monkeypatch.setattr(bitcoin_wallets, "refresh_past", lambda repo: None)
    Explorer(monkeypatch, {FIRST: (90_000, 0), SECOND: (0, 0)},
             {FIRST: [transaction("tx-binance", "2022-02-01", pays={FIRST: 90_000})]})
    bitcoin_wallets.sync_bitcoin_wallets(repo)
    binance(repo, ("2022-02-01", withdrawal("w1", "0.0009")))

    found = only_wallet(repo)
    assert (found["worth_chf"], found["cost_chf"], found["profit_chf"]) == (72.0, 50.0, 22.0)


def test_the_crypto_page_reads_each_wallet_s_cost_and_profit(monkeypatch):
    with TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "test.db"
        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(db_path))
        app.state.repository = repo = SQLiteRepository(db_path)
        repo.initialise_schema()
        repo.replace_crypto_places([wallet()])
        binance(repo, ("2022-02-01", withdrawal("w1", "0.0009")))
        chain(repo, ("tx-binance", "2022-02-01", 90_000), worth_chf=72.0)
        with TestClient(app) as client:
            body = client.get("/crypto/wallets").json()

    assert [(w["name"], w["cost_chf"], w["profit_chf"]) for w in body["wallets"]] == [("Bitcoin hardware wallet", 50.0, 22.0)]
