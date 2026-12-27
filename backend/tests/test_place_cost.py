"""The cost of the coins held at SwissBorg: worked out from its stored statement at average cost, with what a Binance
withdrawal took out of Binance's cost handed to the deposit it proven became.

Every amount, time, address and transaction id here is made up.
"""
from __future__ import annotations

import json
from decimal import Decimal

import pytest
import requests
from freezegun import freeze_time

from backend import swissborg
from backend.crypto_holdings import crypto_holdings
from backend.database import SQLiteRepository
from backend.history import coinex as coinex_history
from backend.history import swissborg as swissborg_history
from backend.history.balances import Entry, store_ledger
from backend.place_cost import rebuild_place_costs
from backend.sync import engine
from backend.tests.test_bitcoin_wallets import wallet
from backend.tests.test_coins import Prices
from backend.tests.test_swissborg import FakeFX, FakePrices, tickers
from backend.tests.test_swissborg import row as sb_row
from backend.tests.test_swissborg import statement as sb_statement
from backend.tests.test_wallet_cost import binance as binance_with_withdrawals
from backend.tests.test_wallet_cost import chain, withdrawal

SWISSBORG = "swissborg"


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


def statement(repo: SQLiteRepository, *rows: tuple[str, str, str, str]) -> None:
    """Store SwissBorg's statement as its import does: (time in UTC, operation, coin, change) each, oldest first."""
    balances: dict[str, Decimal] = {}
    entries = []
    for at, operation, coin, change in rows:
        balances[coin] = balances.get(coin, Decimal(0)) + Decimal(change)
        entries.append(Entry(at, swissborg_history.ACCOUNT, operation, coin, Decimal(change), balances[coin]))
    swissborg_history.store(repo, entries)


def worth(repo: SQLiteRepository, **coins: tuple[float, float]) -> None:
    """SwissBorg's holdings as its import values them: coin -> (quantity held, worth in CHF)."""
    repo.replace_source_holdings(SWISSBORG, "statement", [
        {"label": f"SwissBorg Wallet {coin}", "asset_class": "crypto", "value_chf": chf, "native_amount": quantity,
         "native_currency": coin} for coin, (quantity, chf) in coins.items()])


def coin(repo: SQLiteRepository, ticker: str) -> dict:
    rebuild_place_costs(repo, Prices())
    return next(c for c in crypto_holdings(repo)["coins"] if c["ticker"] == ticker)


def at_swissborg(found: dict) -> dict:
    return next(p for p in found["places"] if p["place"] == SWISSBORG)


class TestTrades:

    def test_a_coin_bought_with_francs_costs_the_francs_it_took(self, repo):
        statement(repo,
                  ("2024-01-02 08:00:00", "Deposit", "CHF", "500"),
                  ("2024-01-03 09:00:00", "Sell", "CHF", "-200"),
                  ("2024-01-03 09:00:00", "Buy", "BTC", "0.005"))
        worth(repo, CHF=(300, 300.0), BTC=(0.005, 260.0))

        btc = coin(repo, "BTC")

        assert btc["cost"] == {"cost_chf": 200.0, "worth_chf": 260.0, "quantity": 0.005, "whole": True}
        assert at_swissborg(btc)["cost_chf"] == 200.0

    def test_a_swap_hands_the_cost_of_what_left_to_what_came_in(self, repo):
        statement(repo,
                  ("2024-01-02 08:00:00", "Deposit", "CHF", "400"),
                  ("2024-01-03 09:00:00", "Sell", "CHF", "-400"),
                  ("2024-01-03 09:00:00", "Buy", "ETH", "0.2"),
                  ("2024-02-01 10:00:00", "Sell", "ETH", "-0.05"),
                  ("2024-02-01 10:00:00", "Buy", "SOL", "1.5"))
        worth(repo, ETH=(0.15, 330.0), SOL=(1.5, 90.0))

        assert coin(repo, "ETH")["cost"]["cost_chf"] == 300.0
        assert coin(repo, "SOL")["cost"]["cost_chf"] == 100.0

    def test_trades_in_one_second_pair_each_sell_with_the_buy_in_the_row_after_it(self, repo):
        statement(repo,
                  ("2024-01-02 08:00:00", "Deposit", "CHF", "300"),
                  ("2024-01-03 09:00:00", "Sell", "CHF", "-100"),
                  ("2024-01-03 09:00:00", "Buy", "ADA", "200"),
                  ("2024-01-03 09:00:00", "Sell", "CHF", "-200"),
                  ("2024-01-03 09:00:00", "Buy", "DOT", "30"))
        worth(repo, ADA=(200, 110.0), DOT=(30, 190.0))

        assert coin(repo, "ADA")["cost"]["cost_chf"] == 100.0
        assert coin(repo, "DOT")["cost"]["cost_chf"] == 200.0

    def test_francs_a_sale_brings_in_cost_their_amount_and_the_sold_coin_s_cost_leaves(self, repo):
        statement(repo,
                  ("2024-01-02 08:00:00", "Deposit", "CHF", "100"),
                  ("2024-01-03 09:00:00", "Sell", "CHF", "-100"),
                  ("2024-01-03 09:00:00", "Buy", "BTC", "0.002"),
                  ("2024-06-03 09:00:00", "Sell", "BTC", "-0.002"),
                  ("2024-06-03 09:00:00", "Buy", "CHF", "300"),
                  ("2024-06-04 09:00:00", "Sell", "CHF", "-300"),
                  ("2024-06-04 09:00:00", "Buy", "ETH", "0.1"))
        worth(repo, ETH=(0.1, 320.0))

        assert coin(repo, "ETH")["cost"]["cost_chf"] == 300.0

    def test_euros_a_sale_brings_in_cost_the_ecb_rate_of_their_day(self, repo):
        statement(repo,
                  ("2024-01-02 08:00:00", "Deposit", "ETH", "0.1"),
                  ("2024-01-03 09:00:00", "Sell", "ETH", "-0.1"),
                  ("2024-01-03 09:00:00", "Buy", "EUR", "200"))
        worth(repo, EUR=(200, 190.0))

        assert coin(repo, "EUR")["cost"] == {"cost_chf": 190.0, "worth_chf": 190.0, "quantity": 200.0, "whole": True}

    def test_a_buy_with_no_sell_right_before_it_has_no_known_cost(self, repo):
        statement(repo,
                  ("2024-01-02 08:00:00", "Deposit", "CHF", "300"),
                  ("2024-01-03 09:00:00", "Sell", "CHF", "-100"),
                  ("2024-01-03 09:00:01", "Buy", "ADA", "200"))
        worth(repo, ADA=(200, 110.0))

        assert coin(repo, "ADA")["cost"] is None
        assert at_swissborg(coin(repo, "ADA"))["cost_chf"] is None


class TestUnpriced:

    def test_a_coin_no_market_prices_still_shows_the_cost_its_statement_proves(self, repo):
        statement(repo,
                  ("2024-01-02 08:00:00", "Deposit", "CHF", "500"),
                  ("2024-01-03 09:00:00", "Sell", "CHF", "-50"),
                  ("2024-01-03 09:00:00", "Buy", "XYZ", "10"))
        worth(repo, CHF=(450, 450.0))

        line = at_swissborg(coin(repo, "XYZ"))

        assert (line["worth_chf"], line["cost_chf"], line["costed_quantity"]) == (None, 50.0, 10.0)


class TestOtherOperations:

    def test_payouts_arrive_at_no_cost_as_binance_rewards_do(self, repo):
        statement(repo,
                  ("2024-01-02 08:00:00", "Deposit", "CHF", "300"),
                  ("2024-01-03 09:00:00", "Sell", "CHF", "-300"),
                  ("2024-01-03 09:00:00", "Buy", "ETH", "0.1"),
                  ("2024-03-01 08:00:00", "Payouts", "ETH", "0.01"))
        worth(repo, ETH=(0.11, 330.0))

        assert coin(repo, "ETH")["cost"] == {"cost_chf": 300.0, "worth_chf": 330.0, "quantity": pytest.approx(0.11),
                                             "whole": True}

    def test_a_withdrawal_or_a_fee_takes_its_share_of_the_cost_out(self, repo):
        statement(repo,
                  ("2024-01-02 08:00:00", "Deposit", "CHF", "400"),
                  ("2024-01-03 09:00:00", "Sell", "CHF", "-400"),
                  ("2024-01-03 09:00:00", "Buy", "SOL", "4"),
                  ("2024-02-01 08:00:00", "Withdrawal", "SOL", "-1"),
                  ("2024-03-01 08:00:00", "Withdrawal", "SOL", "-1"),
                  ("2024-04-01 08:00:00", "Deposit", "CHF", "300"),
                  ("2024-04-02 09:00:00", "Sell", "CHF", "-300"),
                  ("2024-04-02 09:00:00", "Buy", "SOL", "2"))
        worth(repo, SOL=(4, 520.0))

        assert coin(repo, "SOL")["cost"]["cost_chf"] == 500.0

    def test_a_deposit_of_francs_costs_its_amount_and_one_of_euros_the_ecb_rate_of_its_day(self, repo):
        statement(repo,
                  ("2024-01-02 08:00:00", "Deposit", "EUR", "100"),
                  ("2024-01-03 09:00:00", "Sell", "EUR", "-100"),
                  ("2024-01-03 09:00:00", "Buy", "BTC", "0.002"))
        worth(repo, BTC=(0.002, 100.0))

        assert coin(repo, "BTC")["cost"]["cost_chf"] == 95.0

    def test_a_currency_no_rate_reaches_brings_no_known_cost(self, repo):
        statement(repo,
                  ("2024-01-02 08:00:00", "Deposit", "GBP", "100"),
                  ("2024-01-03 09:00:00", "Sell", "GBP", "-100"),
                  ("2024-01-03 09:00:00", "Buy", "BTC", "0.002"))
        worth(repo, BTC=(0.002, 100.0))

        assert coin(repo, "BTC")["cost"] is None

    def test_a_coin_deposited_from_where_no_record_says_has_no_known_cost(self, repo):
        statement(repo, ("2024-01-02 08:00:00", "Deposit", "ETH", "0.5"))
        worth(repo, ETH=(0.5, 1200.0))

        assert coin(repo, "ETH")["cost"] is None

    def test_a_coin_with_a_known_cost_for_part_of_it_keeps_that_part_apart(self, repo):
        statement(repo,
                  ("2024-01-02 08:00:00", "Deposit", "CHF", "300"),
                  ("2024-01-03 09:00:00", "Sell", "CHF", "-300"),
                  ("2024-01-03 09:00:00", "Buy", "ETH", "0.1"),
                  ("2024-01-04 08:00:00", "Deposit", "ETH", "0.3"),
                  ("2024-02-01 08:00:00", "Withdrawal", "ETH", "-0.2"),
                  ("2024-03-01 08:00:00", "Deposit", "CHF", "300"),
                  ("2024-03-02 09:00:00", "Sell", "CHF", "-300"),
                  ("2024-03-02 09:00:00", "Buy", "ETH", "0.1"))
        worth(repo, ETH=(0.3, 900.0))

        eth = coin(repo, "ETH")

        assert eth["cost"] == {"cost_chf": 450.0, "worth_chf": 450.0, "quantity": pytest.approx(0.15), "whole": False}
        assert at_swissborg(eth)["costed_quantity"] == pytest.approx(0.15)


# 100 USDC bought for CHF 80, put in an Alpha deal that trades it for TOAD and back, as the stored statement keeps
# such a deal: its own trades of USDC and its entry fee with no amount.
DEAL = [
    ("2025-02-01 08:00:00", "Deposit", "CHF", "80"),
    ("2025-02-03 08:00:00", "Sell", "CHF", "-80"),
    ("2025-02-03 08:00:00", "Buy", "USDC", "100"),
    ("2025-02-04 08:00:00", "Subscription", "USDC", "-100"),
    ("2025-02-04 09:00:00", "Sell", "USDC", "0"),
    ("2025-02-04 09:00:00", "Buy", "TOAD", "49"),
    ("2025-02-05 08:00:00", "Withdrawal", "USDC", "0"),
]
TOAD_SOLD = [
    ("2025-03-02 07:00:00", "Sell", "TOAD", "-49"),
    ("2025-03-02 07:00:00", "Buy", "USDC", "0"),
]


class TestAlphaDeals:

    def test_money_put_in_a_deal_comes_back_with_its_cost_and_what_it_earned_at_no_cost(self, repo):
        statement(repo, *DEAL, *TOAD_SOLD, ("2025-03-02 08:00:00", "Redemption", "USDC", "110"))
        worth(repo, USDC=(110, 88.0))

        assert coin(repo, "USDC")["cost"] == {"cost_chf": 80.0, "worth_chf": 88.0, "quantity": 110.0, "whole": True}

    def test_a_redemption_while_the_deal_still_holds_what_it_bought_brings_back_that_part_of_its_cost(self, repo):
        statement(repo, *DEAL,
                  ("2025-02-10 08:00:00", "Redemption", "USDC", "60"),
                  ("2025-03-03 08:00:00", "Deposit", "CHF", "20"),
                  ("2025-03-03 09:00:00", "Sell", "CHF", "-20"),
                  ("2025-03-03 09:00:00", "Buy", "USDC", "20"))
        worth(repo, USDC=(80, 64.0), TOAD=(49, 40.0))

        assert coin(repo, "USDC")["cost"]["cost_chf"] == 68.0

    def test_a_deal_that_lost_shows_its_loss_once_it_holds_nothing_it_bought(self, repo):
        statement(repo, *DEAL,
                  ("2025-02-10 08:00:00", "Redemption", "USDC", "30"),
                  *TOAD_SOLD,
                  ("2025-03-02 08:00:00", "Redemption", "USDC", "30"))
        worth(repo, USDC=(60, 48.0))

        assert coin(repo, "USDC")["cost"] == {"cost_chf": 80.0, "worth_chf": 48.0, "quantity": 60.0, "whole": True}

    def test_a_coin_a_deal_bought_with_money_the_stored_row_no_longer_gives_has_no_known_cost(self, repo):
        statement(repo, *DEAL)
        worth(repo, TOAD=(49, 40.0))

        assert coin(repo, "TOAD")["cost"] is None

    def test_a_redemption_that_releases_coins_already_bought_moves_no_cost(self, repo):
        statement(repo, ("2025-01-05 09:00:00", "Deposit", "CHF", "20"),
                  ("2025-01-06 10:00:00", "Sell", "CHF", "-20"),
                  ("2025-01-06 10:00:00", "Buy", "USDC", "20"),
                  *DEAL, *TOAD_SOLD,
                  ("2025-03-02 08:00:00", "Redemption", "USDC", "0"))
        worth(repo, USDC=(20, 16.0))

        assert coin(repo, "USDC")["cost"]["cost_chf"] == round(100 * 20 / 120, 2)

    def test_a_refund_before_the_deal_bought_anything_brings_back_its_part_of_the_cost(self, repo):
        statement(repo, *DEAL[:4], ("2025-02-04 08:30:00", "Redemption", "USDC", "60"))
        worth(repo, USDC=(60, 48.0))

        assert coin(repo, "USDC")["cost"]["cost_chf"] == 48.0

    def test_a_refund_while_one_deal_waits_takes_its_share_of_the_waiting_one_too(self, repo):
        statement(repo, *DEAL,
                  ("2025-02-10 08:00:00", "Deposit", "CHF", "40"),
                  ("2025-02-10 09:00:00", "Sell", "CHF", "-40"),
                  ("2025-02-10 09:00:00", "Buy", "USDC", "50"),
                  ("2025-02-11 08:00:00", "Subscription", "USDC", "-50"),
                  ("2025-02-12 08:00:00", "Redemption", "USDC", "30"),
                  *TOAD_SOLD,
                  ("2025-03-02 08:00:00", "Redemption", "USDC", "90"))
        worth(repo, USDC=(120, 96.0))

        assert coin(repo, "USDC")["cost"]["cost_chf"] == 88.0

    def test_a_deal_that_is_over_leaves_the_cost_of_one_still_waiting_to_buy_in_the_deals(self, repo):
        statement(repo, *DEAL,
                  ("2025-02-10 08:00:00", "Deposit", "CHF", "40"),
                  ("2025-02-10 09:00:00", "Sell", "CHF", "-40"),
                  ("2025-02-10 09:00:00", "Buy", "USDC", "50"),
                  ("2025-02-11 08:00:00", "Subscription", "USDC", "-50"),
                  *TOAD_SOLD,
                  ("2025-03-02 08:00:00", "Redemption", "USDC", "110"))
        worth(repo, USDC=(110, 88.0))

        assert coin(repo, "USDC")["cost"]["cost_chf"] == 80.0

    def test_one_redemption_of_a_deal_that_is_over_and_all_that_waits_brings_back_both_costs(self, repo):
        statement(repo, *DEAL,
                  ("2025-02-10 08:00:00", "Deposit", "CHF", "40"),
                  ("2025-02-10 09:00:00", "Sell", "CHF", "-40"),
                  ("2025-02-10 09:00:00", "Buy", "USDC", "50"),
                  ("2025-02-11 08:00:00", "Subscription", "USDC", "-50"),
                  *TOAD_SOLD,
                  ("2025-03-02 08:00:00", "Redemption", "USDC", "160"),
                  ("2025-03-05 08:00:00", "Deposit", "CHF", "10"),
                  ("2025-03-05 09:00:00", "Sell", "CHF", "-10"),
                  ("2025-03-05 09:00:00", "Buy", "USDC", "10"),
                  ("2025-03-06 08:00:00", "Subscription", "USDC", "-10"),
                  ("2025-03-06 08:30:00", "Redemption", "USDC", "10"))
        worth(repo, USDC=(170, 136.0))

        assert coin(repo, "USDC")["cost"]["cost_chf"] == 130.0

    def test_the_deal_still_waiting_brings_back_its_own_cost_later(self, repo):
        statement(repo, *DEAL,
                  ("2025-02-10 08:00:00", "Deposit", "CHF", "40"),
                  ("2025-02-10 09:00:00", "Sell", "CHF", "-40"),
                  ("2025-02-10 09:00:00", "Buy", "USDC", "50"),
                  ("2025-02-11 08:00:00", "Subscription", "USDC", "-50"),
                  *TOAD_SOLD,
                  ("2025-03-02 08:00:00", "Redemption", "USDC", "110"),
                  ("2025-03-05 08:00:00", "Redemption", "USDC", "50"))
        worth(repo, USDC=(160, 128.0))

        assert coin(repo, "USDC")["cost"]["cost_chf"] == 120.0


def withdrawn(repo: SQLiteRepository, *withdrawals: tuple[str, dict]) -> None:
    """Binance's 0.004 BTC bought for CHF 200 and its withdrawals, at noon UTC of each day, its coins rebuilt as every
    sync does: each BTC that leaves takes CHF 50'000 of cost with it."""
    binance_with_withdrawals(repo, *withdrawals)


def okx_deposit(repo: SQLiteRepository, tx: str) -> None:
    repo.save_history_batch("okx", "deposits", [{"record_id": "okx-1", "occurred_at": "2024-05-01T12:03:00+00:00",
                                                 "payload": json.dumps({"ccy": "BTC", "amt": "0.002", "state": "2",
                                                                        "txId": tx})}])


def coinex_deposit(repo: SQLiteRepository, at: str, amount: str) -> None:
    store_ledger(repo, coinex_history.SOURCE, coinex_history.DATASET,
                 [Entry(at, "Spot Account", "Deposit", "BTC", Decimal(amount), Decimal(amount))])


class TestHandedOverFromBinance:

    def test_a_binance_withdrawal_that_arrived_hands_its_cost_to_the_deposit(self, repo):
        withdrawn(repo, ("2024-05-01", withdrawal("w1", "0.002", coin="BTC")))
        statement(repo, ("2024-05-01 12:04:00", "Deposit", "BTC", "0.002"))
        worth(repo, BTC=(0.002, 130.0))

        # 0.002 sent and its 0.0001 fee: CHF 105 out of Binance's cost, fee included.
        assert coin(repo, "BTC")["cost"] == {"cost_chf": 105.0, "worth_chf": 130.0, "quantity": 0.002, "whole": True}

    def test_a_deposit_less_than_was_sent_by_at_most_the_fee_is_still_the_same_transfer(self, repo):
        withdrawn(repo, ("2024-05-01", withdrawal("w1", "0.002", coin="BTC")))
        statement(repo, ("2024-05-01 12:04:00", "Deposit", "BTC", "0.00195"))
        worth(repo, BTC=(0.00195, 125.0))

        assert coin(repo, "BTC")["cost"]["cost_chf"] == 105.0

    @pytest.mark.parametrize("at, amount", [
        ("2024-05-01 11:59:00", "0.002"),  # before Binance sent it
        ("2024-05-01 19:00:00", "0.002"),  # long after
        ("2024-05-01 12:04:00", "0.0021"),  # more than was sent
        ("2024-05-01 12:04:00", "0.0018"),  # less than was sent by more than the fee
    ])
    def test_a_deposit_that_is_not_what_binance_sent_keeps_no_known_cost(self, repo, at, amount):
        withdrawn(repo, ("2024-05-01", withdrawal("w1", "0.002", coin="BTC")))
        statement(repo, (at, "Deposit", "BTC", amount))
        worth(repo, BTC=(float(amount), 130.0))

        assert coin(repo, "BTC")["cost"] is None

    def test_a_deposit_two_withdrawals_could_have_been_keeps_no_known_cost(self, repo):
        withdrawn(repo, ("2024-05-01", withdrawal("w1", "0.002", coin="BTC", tx="tx-1")),
                  ("2024-05-01", withdrawal("w2", "0.00201", coin="BTC", tx="tx-2")))
        statement(repo, ("2024-05-01 12:04:00", "Deposit", "BTC", "0.002"))
        worth(repo, BTC=(0.002, 130.0))

        assert coin(repo, "BTC")["cost"] is None

    def test_a_withdrawal_two_deposits_could_have_been_hands_its_cost_to_neither(self, repo):
        withdrawn(repo, ("2024-05-01", withdrawal("w1", "0.002", coin="BTC")))
        statement(repo, ("2024-05-01 12:04:00", "Deposit", "BTC", "0.002"),
                  ("2024-05-01 12:06:00", "Deposit", "BTC", "0.002"))
        worth(repo, BTC=(0.004, 260.0))

        assert coin(repo, "BTC")["cost"] is None

    def test_a_deposit_at_coinex_that_could_have_been_the_same_withdrawal_leaves_it_unmatched(self, repo):
        withdrawn(repo, ("2024-05-01", withdrawal("w1", "0.002", coin="BTC")))
        coinex_deposit(repo, "2024-05-01 12:30:00", "0.002")
        statement(repo, ("2024-05-01 12:04:00", "Deposit", "BTC", "0.002"))
        worth(repo, BTC=(0.002, 130.0))

        assert coin(repo, "BTC")["cost"] is None

    def test_a_withdrawal_whose_transaction_another_place_received_is_never_handed_over_twice(self, repo):
        withdrawn(repo, ("2024-05-01", withdrawal("w1", "0.002", coin="BTC", tx="tx-okx")))
        okx_deposit(repo, "tx-okx")
        statement(repo, ("2024-05-01 12:04:00", "Deposit", "BTC", "0.002"))
        worth(repo, BTC=(0.002, 130.0))

        assert coin(repo, "BTC")["cost"] is None

    def test_a_withdrawal_whose_transaction_a_kucoin_deposit_names_is_kucoin_s(self, repo):
        withdrawn(repo, ("2024-05-01", withdrawal("w1", "0.002", coin="BTC", tx="tx-kucoin")))
        repo.save_history_batch("kucoin", "ledgers", [{
            "record_id": "kucoin-1", "occurred_at": "2024-05-01T12:03:00+00:00",
            "payload": json.dumps({"bizType": "Deposit", "direction": "in", "currency": "BTC", "amount": "0.002",
                                   "context": json.dumps({"txId": "tx-kucoin@made-up-suffix"})})}])
        statement(repo, ("2024-05-01 12:04:00", "Deposit", "BTC", "0.002"))
        worth(repo, BTC=(0.002, 130.0))

        assert coin(repo, "BTC")["cost"] is None

    def test_a_withdrawal_the_last_binance_rebuild_has_not_costed_yet_hands_no_cost(self, repo):
        repo.save_history_batch("binance", "withdrawals", [{
            "record_id": "w1", "occurred_at": "2024-05-01T12:00:00+00:00",
            "payload": json.dumps(withdrawal("w1", "0.002", coin="BTC"))}])
        statement(repo, ("2024-05-01 12:04:00", "Deposit", "BTC", "0.002"))
        worth(repo, BTC=(0.002, 130.0))

        assert coin(repo, "BTC")["cost"] is None

    def test_a_withdrawal_a_wallet_received_stays_the_wallet_s(self, repo):
        repo.replace_crypto_places([wallet()])
        withdrawn(repo, ("2024-05-01", withdrawal("w1", "0.002", coin="BTC", tx="tx-wallet")))
        chain(repo, ("tx-wallet", "2024-05-01", 200_000), worth_chf=130.0)
        statement(repo, ("2024-05-01 12:04:00", "Deposit", "BTC", "0.002"))
        worth(repo, BTC=(0.002, 130.0))

        btc = coin(repo, "BTC")

        assert at_swissborg(btc)["cost_chf"] is None
        assert btc["cost"]["cost_chf"] == 105.0  # the wallet's, counted once

    def test_a_withdrawal_partly_outside_binance_s_history_hands_over_the_cost_of_that_part_only(self, repo):
        withdrawn(repo, ("2024-05-01", withdrawal("w1", "0.0079", coin="BTC")))
        statement(repo, ("2024-05-01 12:04:00", "Deposit", "BTC", "0.0079"))
        worth(repo, BTC=(0.0079, 500.0))

        # 0.008 left Binance, which held 0.004 of it at CHF 200: half the deposit has that cost, half none known.
        assert coin(repo, "BTC")["cost"] == {"cost_chf": 200.0, "worth_chf": 250.0, "quantity": pytest.approx(0.00395),
                                             "whole": False}


BOUGHT_WITH_FRANCS = [
    ("2024-01-02 08:00:00", "Deposit", "CHF", "500"),
    ("2024-01-03 09:00:00", "Sell", "CHF", "-200"),
    ("2024-01-03 09:00:00", "Buy", "BTC", "0.005"),
]


def page_cost(repo: SQLiteRepository, ticker: str) -> dict | None:
    """The coin's cost as the Crypto page reads it, without rebuilding anything."""
    return next(c for c in crypto_holdings(repo)["coins"] if c["ticker"] == ticker)["cost"]


class TestRebuilt:

    def test_the_daily_sync_rebuilds_the_costs_after_binance_s(self, repo, monkeypatch):
        rebuilt = []
        monkeypatch.setattr(engine, "rebuild_coins", lambda repo: rebuilt.append("binance") or "coins: none")
        monkeypatch.setattr(engine, "rebuild_place_costs",
                            lambda repo: rebuilt.append("places") or rebuild_place_costs(repo, Prices()))
        statement(repo, *BOUGHT_WITH_FRANCS)
        worth(repo, BTC=(0.005, 260.0))

        engine.refresh_coin_months(repo)

        assert rebuilt == ["binance", "places"]
        assert page_cost(repo, "BTC")["cost_chf"] == 200.0

    def test_a_failed_rebuild_keeps_the_last_costs_and_never_fails_the_sync(self, repo, monkeypatch):
        statement(repo, *BOUGHT_WITH_FRANCS)
        worth(repo, BTC=(0.005, 260.0))
        rebuild_place_costs(repo, Prices())

        def offline(repo):
            raise ConnectionError("no network")

        monkeypatch.setattr(engine, "rebuild_coins", lambda repo: "coins: none")
        monkeypatch.setattr(engine, "rebuild_place_costs", offline)
        engine.refresh_coin_months(repo)

        assert page_cost(repo, "BTC")["cost_chf"] == 200.0

    def test_a_binance_rebuild_that_fails_still_lets_the_costs_be_rebuilt(self, repo, monkeypatch):
        def offline(repo):
            raise ConnectionError("no network")

        monkeypatch.setattr(engine, "rebuild_coins", offline)
        monkeypatch.setattr(engine, "rebuild_place_costs", lambda repo: rebuild_place_costs(repo, Prices()))
        statement(repo, *BOUGHT_WITH_FRANCS)
        worth(repo, BTC=(0.005, 260.0))

        engine.refresh_coin_months(repo)

        assert page_cost(repo, "BTC")["cost_chf"] == 200.0

    @freeze_time("2025-04-20 09:00:00")
    def test_importing_a_statement_rebuilds_the_cost_of_its_coins(self, repo, tmp_path):
        rows = [sb_row("2025-01-05 09:00:00", "Deposit", "CHF", 500.0, 0.0, 500.0),
                sb_row("2025-01-06 10:00:00", "Sell", "CHF", 200.0, 0.0, 200.0, "Exchanged to 0.005 BTC"),
                sb_row("2025-01-06 10:00:00", "Buy", "BTC", 0.005, 0.0, 0.005, "Exchanged from 200 CHF")]

        imported = swissborg.import_export(repo, sb_statement(tmp_path, rows), FakeFX(), tickers({"BTCUSDT": 60000.0}),
                                           FakePrices())

        assert imported.past.endswith("place costs: SwissBorg 2 of 2 coins with a known cost")
        assert page_cost(repo, "BTC") == {"cost_chf": 200.0, "worth_chf": 240.0, "quantity": 0.005, "whole": True}

    def test_an_import_whose_past_cannot_be_rebuilt_still_rebuilds_the_cost_of_its_coins(self, repo, tmp_path,
                                                                                         monkeypatch):
        def unreachable(repo, prices=None):
            raise requests.ConnectionError("klines unreachable")

        monkeypatch.setattr(swissborg, "rebuild_swissborg", unreachable)
        rows = [sb_row("2025-01-05 09:00:00", "Deposit", "CHF", 500.0, 0.0, 500.0),
                sb_row("2025-01-06 10:00:00", "Sell", "CHF", 200.0, 0.0, 200.0, "Exchanged to 0.005 BTC"),
                sb_row("2025-01-06 10:00:00", "Buy", "BTC", 0.005, 0.0, 0.005, "Exchanged from 200 CHF")]

        imported = swissborg.import_export(repo, sb_statement(tmp_path, rows), FakeFX(), tickers({"BTCUSDT": 60000.0}),
                                           FakePrices())

        assert not imported.past_rebuilt
        assert repo.place_costs(SWISSBORG)["BTC"] == {"quantity": 0.005, "costed_quantity": 0.005, "cost_chf": 200.0}

    @freeze_time("2025-04-20 09:00:00")
    def test_an_import_whose_costs_cannot_be_rebuilt_is_still_stored_and_says_so(self, repo, tmp_path, monkeypatch):
        def offline(repo, prices=None):
            raise ConnectionError("no network")

        monkeypatch.setattr(swissborg, "rebuild_place_costs", offline)
        rows = [sb_row("2025-01-05 09:00:00", "Deposit", "USDT", 500.0, 0.0, 500.0)]

        imported = swissborg.import_export(repo, sb_statement(tmp_path, rows), FakeFX(), tickers({}), FakePrices())

        assert imported.past_rebuilt
        assert imported.past.endswith("place costs not rebuilt (no network); the next sync rebuilds them")
        assert [h["native_currency"] for h in repo.list_holdings()] == ["USDT"]

    def test_the_history_command_rebuilds_the_costs_after_binance_s(self, tmp_path, monkeypatch, capsys):
        from backend.history import __main__ as history_command

        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(tmp_path / "command.db"))
        monkeypatch.setattr(history_command, "rebuild", lambda repo: [])
        monkeypatch.setattr(history_command, "rebuild_coins", lambda repo: "coins: none")
        monkeypatch.setattr(history_command, "rebuild_place_costs",
                            lambda repo: "place costs: SwissBorg 0 of 0 coins with a known cost")

        assert history_command.main(["--reconstruct-only"]) == 0

        printed = capsys.readouterr().out.splitlines()
        assert printed[-2:] == ["rebuilt coins: none", "rebuilt place costs: SwissBorg 0 of 0 coins with a known cost"]

    def test_the_history_command_names_a_failed_cost_rebuild_apart_from_the_past(self, tmp_path, monkeypatch, capsys):
        from backend.history import __main__ as history_command

        def offline(repo):
            raise ConnectionError("no network")

        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(tmp_path / "command.db"))
        monkeypatch.setattr(history_command, "rebuild", lambda repo: [])
        monkeypatch.setattr(history_command, "rebuild_coins", lambda repo: "coins: none")
        monkeypatch.setattr(history_command, "rebuild_place_costs", offline)

        assert history_command.main(["--reconstruct-only"]) == 1

        printed = capsys.readouterr().out.splitlines()
        assert printed[-2:] == ["rebuilt coins: none", "place costs: error, no network; the previous costs are kept"]
