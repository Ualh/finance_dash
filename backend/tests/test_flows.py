"""Money put into each exchange place: flows, transfers between the owner's places, put in, profit and its explanation."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
import requests
from fastapi.testclient import TestClient
from freezegun import freeze_time

from backend import flows
from backend.api import app
from backend.database import SQLiteRepository
from backend.flows import Flow
from backend.place_profit import place_profits
from backend.tests.rate_site import ANSWERS_WITHOUT_RATES, rate_site, usd_in_chf

USD_CHF = 0.9
PRICES_USD = {"SOL": 100.0}  # every stablecoin is one USD; a coin not here has no market price


class FakePrices:
    def usd_price(self, asset: str, day: date):
        return 1.0 if asset in ("USDT", "USDC") else PRICES_USD.get(asset)

    def chf_rate(self, currency: str, day: date):
        return USD_CHF if currency == "USD" else None


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


def store(repo, source: str, dataset: str, rows: list[dict], id_field: str, at_field: str) -> None:
    """Store `rows` as the history backfill does: keyed by the exchange's id, timed from its own field."""
    repo.save_history_batch(source, dataset, [
        {"record_id": row[id_field], "occurred_at": f"{row[at_field]}T12:00:00+00:00", "payload": json.dumps(row)}
        for row in rows])


def blofin_deposit(id_: str, coin: str, amount: str, day: str, state: str = "1") -> dict:
    return {"depositId": id_, "currency": coin, "amount": amount, "state": state, "day": day}


def blofin_withdrawal(id_: str, coin: str, amount: str, day: str, state: str = "3", fee: str = "0") -> dict:
    return {"withdrawId": id_, "currency": coin, "amount": amount, "fee": fee, "state": state, "day": day}


def binance_withdrawal(id_: str, coin: str, amount: str, day: str, fee: str = "1", status: int = 6) -> dict:
    return {"id": id_, "coin": coin, "amount": amount, "transactionFee": fee, "status": status, "day": day}


def binance_deposit(id_: str, coin: str, amount: str, day: str, status: int = 1) -> dict:
    return {"id": id_, "coin": coin, "amount": amount, "status": status, "day": day}


def blofin(repo, deposits=(), withdrawals=()) -> None:
    store(repo, "blofin", "deposits", list(deposits), "depositId", "day")
    store(repo, "blofin", "withdrawals", list(withdrawals), "withdrawId", "day")


class TestFlowsOfAPlace:

    def test_only_a_deposit_that_was_credited_and_a_withdrawal_that_completed_count(self, repo):
        blofin(repo,
               deposits=[blofin_deposit("d1", "usdt", "100", "2024-04-03"), blofin_deposit("d2", "USDT", "50", "2024-04-04", state="0")],
               withdrawals=[blofin_withdrawal("w1", "USDT", "30", "2024-05-01", fee="1"),
                            blofin_withdrawal("w2", "USDT", "20", "2024-05-02", state="1")])

        assert flows.place_flows(repo) == {"blofin": [
            Flow("blofin", "2024-04-03", "USDT", 100.0), Flow("blofin", "2024-05-01", "USDT", -30.0, fee=1.0)]}

    def test_okx_credits_a_deposit_in_state_one_or_two_and_completes_a_withdrawal_in_two(self, repo):
        store(repo, "okx", "deposits", [{"depId": "a", "ccy": "USDC", "amt": "90", "state": "2", "day": "2024-02-27"},
                                        {"depId": "b", "ccy": "USDT", "amt": "5", "state": "1", "day": "2024-02-28"},
                                        {"depId": "c", "ccy": "USDT", "amt": "9", "state": "0", "day": "2024-02-28"}], "depId", "day")
        store(repo, "okx", "withdrawals", [{"wdId": "w", "ccy": "USDT", "amt": "3", "fee": "0.1", "state": "2", "day": "2024-03-01"}],
              "wdId", "day")

        assert flows.place_flows(repo)["okx"] == [
            Flow("okx", "2024-02-27", "USDC", 90.0), Flow("okx", "2024-02-28", "USDT", 5.0),
            Flow("okx", "2024-03-01", "USDT", -3.0, fee=0.1)]

    def test_a_place_with_no_stored_flow_is_absent(self, repo):
        assert flows.place_flows(repo) == {}

    def test_a_record_without_a_time_is_left_out(self, repo):
        repo.save_history_batch("blofin", "deposits", [
            {"record_id": "d", "occurred_at": None, "payload": json.dumps(blofin_deposit("d", "USDT", "5", "2024-01-01"))}])

        assert flows.place_flows(repo) == {}


class TestTransfersBetweenThePlaces:

    def test_a_binance_withdrawal_that_an_exchange_credited_is_tagged_on_both_sides(self, repo):
        store(repo, "binance", "withdrawals", [binance_withdrawal("b1", "USDT", "75", "2024-04-03")], "id", "day")
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "75", "2024-04-03"), blofin_deposit("d2", "USDT", "60", "2024-08-05")])

        by_place = flows.place_flows(repo)

        assert by_place["blofin"] == [Flow("blofin", "2024-04-03", "USDT", 75.0, counterparty="binance", priced_on="2024-04-03"),
                                      Flow("blofin", "2024-08-05", "USDT", 60.0)]
        assert "binance" not in by_place

    def test_the_amount_may_be_short_by_the_withdrawal_fee_and_no_more(self):
        out = Flow("binance", "2024-04-03", "USDT", -100.0, fee=1.0)

        assert [f.counterparty for f in flows.link_transfers([out, Flow("blofin", "2024-04-03", "USDT", 99.0)])] == ["blofin", "binance"]
        assert [f.counterparty for f in flows.link_transfers([out, Flow("blofin", "2024-04-03", "USDT", 98.0)])] == [None, None]
        assert [f.counterparty for f in flows.link_transfers([out, Flow("blofin", "2024-04-03", "USDT", 100.5)])] == [None, None]

    def test_it_must_be_the_same_coin_within_a_day_and_another_place(self):
        out = Flow("binance", "2024-04-03", "USDT", -100.0)

        assert flows.link_transfers([out, Flow("blofin", "2024-04-04", "USDT", 100.0)])[1].counterparty == "binance"
        assert flows.link_transfers([out, Flow("blofin", "2024-04-05", "USDT", 100.0)])[1].counterparty is None
        assert flows.link_transfers([out, Flow("blofin", "2024-04-03", "USDC", 100.0)])[1].counterparty is None
        assert flows.link_transfers([out, Flow("binance", "2024-04-03", "USDT", 100.0)])[1].counterparty is None

    def test_two_transfers_of_one_size_pair_up_one_to_one(self):
        both = [Flow("binance", "2024-04-03", "USDT", -50.0), Flow("binance", "2024-04-03", "USDT", -50.0),
                Flow("okx", "2024-04-03", "USDT", 50.0)]

        linked = flows.link_transfers(both)

        assert [f.counterparty for f in linked] == ["okx", None, "binance"]

    def test_a_withdrawal_two_places_could_have_received_is_matched_to_neither(self):
        out = Flow("binance", "2018-04-03", "USDT", -50.0)

        linked = flows.link_transfers([out, Flow("okx", "2018-04-03", "USDT", 50.0), Flow("blofin", "2018-04-03", "USDT", 50.0)])

        assert [f.counterparty for f in linked] == [None, None, None]

    def test_what_arrived_is_priced_on_the_day_it_left_so_both_sides_count_the_same(self):
        out = Flow("binance", "2018-03-31", "SOL", -1.0)

        linked = flows.link_transfers([out, Flow("okx", "2018-04-01", "SOL", 1.0)])

        assert (linked[1].day, linked[1].priced_on) == ("2018-04-01", "2018-03-31")

        class MonthCloses(FakePrices):
            def usd_price(self, asset, day):
                return 100.0 if day.month == 3 else 120.0

        assert flows.put_in(linked, MonthCloses()).put_in_chf == 0.0

    def test_a_withdrawal_to_binance_is_matched_from_the_exchange_side_too(self, repo):
        store(repo, "binance", "deposits", [binance_deposit("b1", "USDT", "80", "2024-10-08")], "id", "day")
        blofin(repo, deposits=[blofin_deposit("d", "USDT", "1000", "2024-04-03")],
               withdrawals=[blofin_withdrawal("w", "USDT", "80", "2024-10-08", fee="5")])

        assert flows.place_flows(repo)["blofin"][1] == Flow("blofin", "2024-10-08", "USDT", -80.0, fee=5.0, counterparty="binance")

    def test_a_binance_transfer_that_was_rejected_or_never_credited_matches_nothing(self, repo):
        store(repo, "binance", "withdrawals", [binance_withdrawal("b1", "USDT", "75", "2024-04-03", status=3)], "id", "day")
        store(repo, "binance", "deposits", [binance_deposit("b2", "USDT", "75", "2024-04-03", status=0)], "id", "day")
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "75", "2024-04-03")],
               withdrawals=[blofin_withdrawal("w1", "USDT", "75", "2024-04-03")])

        assert [f.counterparty for f in flows.place_flows(repo)["blofin"]] == [None, None]



def export_row(day: str, operation: str, coin: str, change: str, time: str = "12:00:00") -> dict:
    """One row of Binance's Transaction History export, as `backend.binance_export` stores it."""
    return {"occurred_at": f"{day}T{time}+00:00", "account": "Spot", "operation": operation, "coin": coin, "change": change}


def binance_export(repo, rows: list[dict]) -> None:
    repo.replace_history_groups("binance", "transaction_history", {"export": [
        {"record_id": f"export:{i:06d}", "occurred_at": row["occurred_at"],
         "payload": json.dumps({k: v for k, v in row.items() if k != "occurred_at"})} for i, row in enumerate(rows)]})


def ledger(repo, source: str, dataset: str, rows: list[tuple[str, str, str, str]]) -> None:
    """An exported ledger (CoinEx), stored as `backend.history.balances.store_ledger` does: (day, operation, coin, change)."""
    repo.replace_history_groups(source, dataset, {"export": [
        {"record_id": f"export:{i:06d}", "occurred_at": f"{day} 12:00:00",
         "payload": json.dumps({"at": f"{day} 12:00:00", "account": "Spot Account", "operation": operation, "coin": coin,
                                "change": change, "balance": "0"})} for i, (day, operation, coin, change) in enumerate(rows)]})


def kucoin_row(id_: str, biz: str, direction: str, coin: str, amount: str, day: str, fee: str = "0") -> dict:
    return {"id": id_, "bizType": biz, "direction": direction, "currency": coin, "amount": amount, "fee": fee,
            "accountType": "MAIN", "day": day}


def wallet_movement(repo, txid: str, sats: int, day: str, wallet: str = "cold") -> None:
    repo.save_history_batch("bitcoin_wallets", "movements", [
        {"record_id": f"{wallet}:{txid}", "occurred_at": f"{day}T12:00:00+00:00", "payload": json.dumps({"sats": sats})}])


class TestAccountsWithWholeRecords:
    """`account_flows`: every account whose deposits and withdrawals are all stored, the exchanges' and these too."""

    def test_binance_counts_from_its_export_what_came_from_outside_and_what_went_out(self, repo):
        binance_export(repo, [
            export_row("2019-01-09", "Deposit", "CHF", "120"),
            export_row("2019-03-11", "Fiat OCBS - Add Fiat and Fees", "CHF", "70"),
            export_row("2019-03-11", "Buy Crypto With Card", "CHF", "-70"),
            export_row("2019-03-11", "Buy Crypto With Card", "BTC", "0.002"),
            export_row("2019-04-07", "P2P Trading", "USDT", "40"),
            export_row("2019-05-01", "Simple Earn Flexible Interest", "USDT", "0.5"),
            export_row("2019-05-02", "Withdraw", "USDT", "-21"),
        ])

        assert flows.account_flows(repo)["binance"] == [
            Flow("binance", "2019-01-09", "CHF", 120.0), Flow("binance", "2019-03-11", "CHF", 70.0),
            Flow("binance", "2019-04-07", "USDT", 40.0), Flow("binance", "2019-05-02", "USDT", -21.0)]

    def test_a_binance_withdrawal_is_what_was_sent_when_the_api_records_its_fee(self, repo):
        binance_export(repo, [export_row("2019-05-13", "Withdraw", "BTC", "-0.0153")])
        store(repo, "binance", "withdrawals", [{**binance_withdrawal("w1", "BTC", "0.015", "2019-05-13", fee="0.0003"),
                                                "txId": "tx1"}], "id", "day")

        assert flows.account_flows(repo)["binance"] == [
            Flow("binance", "2019-05-13", "BTC", -0.015, fee=0.0003, transaction="tx1")]

    def test_after_the_exports_last_day_binance_counts_the_apis_records(self, repo):
        binance_export(repo, [export_row("2019-05-02", "Deposit", "USDT", "10")])
        store(repo, "binance", "deposits", [binance_deposit("d1", "USDT", "10", "2019-05-02"),
                                            binance_deposit("d2", "USDT", "30", "2019-06-01")], "id", "day")
        store(repo, "binance", "withdrawals", [binance_withdrawal("w1", "USDT", "5", "2019-06-02")], "id", "day")

        assert flows.account_flows(repo)["binance"] == [
            Flow("binance", "2019-05-02", "USDT", 10.0), Flow("binance", "2019-06-01", "USDT", 30.0),
            Flow("binance", "2019-06-02", "USDT", -5.0, fee=1.0)]

    def test_after_the_export_a_card_buy_brings_what_it_took_a_fiat_deposit_its_amount_less_fees_a_withdrawal_its_amount(self, repo):
        binance_export(repo, [export_row("2019-05-02", "Deposit", "USDT", "10")])
        store(repo, "binance", "fiat_buys", [
            {"orderNo": "c1", "fiatCurrency": "EUR", "sourceAmount": "50", "cryptoCurrency": "BTC", "obtainAmount": "0.001",
             "status": "Completed", "paymentMethod": "Card", "day": "2019-06-03"},
            {"orderNo": "c2", "fiatCurrency": "EUR", "sourceAmount": "20", "cryptoCurrency": "BTC", "obtainAmount": "0.0004",
             "status": "Completed", "paymentMethod": "Cash Balance", "day": "2019-06-04"}], "orderNo", "day")
        store(repo, "binance", "fiat_deposits", [
            {"orderNo": "f1", "fiatCurrency": "CHF", "amount": "100", "totalFee": "1", "status": "Successful", "day": "2019-06-05"},
            {"orderNo": "f2", "fiatCurrency": "CHF", "amount": "100", "totalFee": "0", "status": "Failed", "day": "2019-06-06"}],
            "orderNo", "day")
        store(repo, "binance", "fiat_withdrawals", [
            {"orderNo": "o1", "fiatCurrency": "CHF", "amount": "40", "status": "Successful", "day": "2019-06-07"}],
            "orderNo", "day")

        assert flows.account_flows(repo)["binance"][1:] == [
            Flow("binance", "2019-06-03", "EUR", 50.0), Flow("binance", "2019-06-05", "CHF", 99.0),
            Flow("binance", "2019-06-07", "CHF", -40.0)]

    def test_a_withdrawal_on_the_exports_last_day_recorded_by_the_api_the_next_day_counts_once(self, repo):
        binance_export(repo, [export_row("2019-05-02", "Withdraw", "USDT", "-11", time="23:59:00")])
        store(repo, "binance", "withdrawals", [binance_withdrawal("w1", "USDT", "10", "2019-05-03")], "id", "day")

        assert flows.account_flows(repo)["binance"] == [Flow("binance", "2019-05-02", "USDT", -10.0, fee=1.0)]

    def test_without_an_export_binance_is_not_an_account_with_whole_records(self, repo):
        store(repo, "binance", "deposits", [binance_deposit("d1", "USDT", "10", "2019-05-02")], "id", "day")

        assert "binance" not in flows.account_flows(repo)

    def test_kucoin_counts_its_deposits_and_what_its_withdrawals_sent_not_its_moves_inside(self, repo):
        store(repo, "kucoin", "ledgers", [
            kucoin_row("a", "Deposit", "in", "USDT", "100", "2018-03-26"),
            kucoin_row("b", "Transfer", "out", "USDT", "100", "2018-03-27"),
            kucoin_row("c", "Transfer", "in", "USDT", "100", "2018-03-27"),
            kucoin_row("d", "Withdrawal", "out", "USDT", "31", "2018-04-01", fee="1"),
        ], "id", "day")

        assert flows.account_flows(repo)["kucoin"] == [
            Flow("kucoin", "2018-03-26", "USDT", 100.0), Flow("kucoin", "2018-04-01", "USDT", -30.0, fee=1.0)]

    def test_coinex_counts_its_deposits_and_withdrawals_and_its_withdrawal_fee_is_a_cost(self, repo):
        ledger(repo, "coinex", "balance_history", [("2018-02-14", "Deposit", "USDT", "200"),
                                                   ("2018-03-27", "Transaction", "USDT", "-60"),
                                                   ("2018-05-01", "Withdrawal", "USDT", "-20"),
                                                   ("2018-05-01", "Withdrawal fee", "USDT", "-1")])

        assert flows.account_flows(repo)["coinex"] == [
            Flow("coinex", "2018-02-14", "USDT", 200.0), Flow("coinex", "2018-05-01", "USDT", -20.0)]

    def test_a_card_payment_counts_what_the_card_paid_where_the_api_records_its_fee(self, repo):
        binance_export(repo, [export_row("2019-03-11", "Fiat OCBS - Add Fiat and Fees", "CHF", "68.67"),
                              export_row("2019-03-12", "Deposit", "CHF", "29.43"),
                              export_row("2019-04-11", "Fiat OCBS - Add Fiat and Fees", "CHF", "9.81")])
        store(repo, "binance", "fiat_buys", [
            {"orderNo": f"c{paid}", "fiatCurrency": "CHF", "sourceAmount": str(paid), "totalFee": fee, "cryptoCurrency": "BTC",
             "obtainAmount": "0.001", "status": "Completed", "paymentMethod": "Card", "day": day}
            for paid, fee, day in ((70, "1.4", "2019-03-11"), (30, "0.6", "2019-03-12"))], "orderNo", "day")

        assert [(f.day, f.amount) for f in flows.account_flows(repo)["binance"]] == [
            ("2019-03-11", 70.0), ("2019-03-12", 30.0), ("2019-04-11", 9.81)]

    def test_swissborg_counts_its_deposits_and_what_its_withdrawals_sent_not_its_fees(self, repo):
        ledger(repo, "swissborg", "account_statement", [
            ("2018-02-14", "Deposit", "CHF", "200"), ("2018-02-15", "Sell", "CHF", "-200"),
            ("2018-03-01", "Withdrawal", "USDC", "-20"), ("2018-03-01", "Fee", "USDC", "-1"),
            ("2018-04-01", "Fee", "USDC", "-0.5")])

        assert flows.account_flows(repo)["swissborg"] == [
            Flow("swissborg", "2018-02-14", "CHF", 200.0), Flow("swissborg", "2018-03-01", "USDC", -20.0)]

    def test_a_swissborg_statement_stored_before_fees_were_told_apart_gives_no_flow(self, repo):
        ledger(repo, "swissborg", "account_statement", [("2018-02-14", "Deposit", "CHF", "200"),
                                                        ("2018-03-01", "Withdrawal", "USDC", "-21")])

        assert "swissborg" not in flows.account_flows(repo)

    def test_a_bitcoin_wallet_counts_each_confirmed_movement_in_bitcoin(self, repo):
        wallet_movement(repo, "tx1", 1_000_000, "2020-01-15")
        wallet_movement(repo, "tx2", -250_000, "2020-06-01")

        assert flows.account_flows(repo)["bitcoin_wallets"] == [
            Flow("bitcoin_wallets", "2020-01-15", "BTC", 0.01, transaction="tx1"),
            Flow("bitcoin_wallets", "2020-06-01", "BTC", -0.0025, transaction="tx2")]

    def test_a_binance_withdrawal_and_the_wallet_movement_of_its_transaction_are_one_transfer(self, repo):
        binance_export(repo, [export_row("2020-01-14", "Withdraw", "BTC", "-0.0061"),
                              export_row("2020-01-14", "Withdraw", "BTC", "-0.0041", time="12:01:00")])
        store(repo, "binance", "withdrawals", [
            {**binance_withdrawal("w1", "BTC", "0.006", "2020-01-14", fee="0.0001"), "txId": "tx1"},
            {**binance_withdrawal("w2", "BTC", "0.004", "2020-01-14", fee="0.0001"), "txId": "tx1"}], "id", "day")
        wallet_movement(repo, "tx1", 1_000_000, "2020-01-15")

        accounts = flows.account_flows(repo)

        assert [f.counterparty for f in accounts["binance"]] == ["bitcoin_wallets", "bitcoin_wallets"]
        assert [f.counterparty for f in accounts["bitcoin_wallets"]] == ["binance"]

    def test_a_wallet_sending_to_binance_is_one_transfer_by_the_transaction_the_api_records(self, repo):
        binance_export(repo, [export_row("2020-03-01", "Deposit", "BTC", "0.02")])
        store(repo, "binance", "deposits", [{**binance_deposit("d1", "BTC", "0.02", "2020-03-01"), "txId": "tx1"}], "id", "day")
        wallet_movement(repo, "tx1", -2_001_000, "2020-02-29")

        accounts = flows.account_flows(repo)

        assert accounts["binance"] == [Flow("binance", "2020-03-01", "BTC", 0.02, counterparty="bitcoin_wallets",
                                            transaction="tx1", priced_on="2020-02-29")]
        assert [f.counterparty for f in accounts["bitcoin_wallets"]] == ["binance"]

    def test_the_exchanges_are_accounts_with_whole_records_too(self, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2018-04-03")])

        assert flows.account_flows(repo)["blofin"] == [Flow("blofin", "2018-04-03", "USDT", 100.0)]


class TestPutIn:

    def test_it_is_deposits_less_withdrawals_each_at_its_days_value_in_chf(self):
        money = flows.put_in([Flow("blofin", "2024-04-03", "USDC", 200.0), Flow("blofin", "2024-05-01", "USDT", -50.0),
                              Flow("blofin", "2024-05-02", "SOL", -0.5)], FakePrices())

        assert (money.put_in_chf, money.deposited_chf, money.withdrawn_chf, money.unpriced) == (
            round((200 - 50 - 50) * USD_CHF, 2), 180.0, 90.0, ())

    def test_a_flow_no_market_prices_makes_it_unknown_never_zero_and_is_named(self):
        obscure = Flow("blofin", "2024-10-08", "OBSCURE", -500.0)

        money = flows.put_in([Flow("blofin", "2024-04-03", "USDT", 100.0), obscure], FakePrices())

        assert money.put_in_chf is None
        assert (money.deposited_chf, money.withdrawn_chf, money.unpriced) == (90.0, 0.0, (obscure,))

    def test_a_day_with_no_exchange_rate_makes_it_unknown(self):
        class NoRate(FakePrices):
            def chf_rate(self, currency, day):
                return None

        assert flows.put_in([Flow("okx", "2024-02-27", "USDC", 90.0)], NoRate()).put_in_chf is None

    def test_a_place_with_nothing_moved_has_put_in_nothing(self):
        assert flows.put_in([], FakePrices()).put_in_chf == 0.0

    def test_money_that_moved_between_the_owners_places_is_not_external(self):
        everything = [Flow("blofin", "2024-04-03", "USDT", 75.0, counterparty="binance"),
                      Flow("blofin", "2024-08-05", "USDT", 110.0)]

        assert flows.external(everything) == [everything[1]]
        assert flows.put_in(flows.external(everything), FakePrices()).put_in_chf == 99.0


def trading(repo) -> None:
    store(repo, "blofin", "fills", [
        {"tradeId": "t1", "instId": "POPCAT-USDT", "fillPnl": "10", "fee": "0.5", "day": "2024-04-14"},
        {"tradeId": "t2", "instId": "ETH-USDT", "fillPnl": "-4", "fee": "1.5", "day": "2024-04-14"}], "tradeId", "day")
    store(repo, "blofin", "funding_fees", [
        {"billId": "f1", "currency": "USDT", "fundingFee": "-3", "day": "2024-04-15"},
        {"billId": "f2", "currency": "USDT", "fundingFee": "1", "day": "2024-04-16"}], "billId", "day")
    store(repo, "blofin", "positions", [
        {"historyId": "p1", "liquidationPositions": "0", "day": "2024-12-19"},
        {"historyId": "p2", "liquidationPositions": "12", "day": "2024-12-20"}], "historyId", "day")


class TestExplanation:

    def test_it_is_realised_profit_fees_paid_and_funding_each_at_its_days_rate(self, repo):
        trading(repo)

        assert flows.blofin_explanation(repo, FakePrices()) == {
            "realised_pnl_chf": round(6 * USD_CHF, 2),
            "trading_fees_chf": round(-2 * USD_CHF, 2),
            "funding_fees_chf": round(-2 * USD_CHF, 2),
            "fills": 2, "closed_positions": 2, "liquidated_positions": 1}

    def test_a_figure_no_rate_reaches_is_unknown_not_zero(self, repo):
        trading(repo)

        class NoRate(FakePrices):
            def chf_rate(self, currency, day):
                return None

        assert flows.blofin_explanation(repo, NoRate())["realised_pnl_chf"] is None

    def test_a_quote_coin_no_market_prices_is_unknown_not_zero(self, repo):
        store(repo, "blofin", "fills", [{"tradeId": "t", "instId": "FOO-XYZ", "fillPnl": "1", "fee": "0", "day": "2024-04-14"}],
              "tradeId", "day")

        assert flows.blofin_explanation(repo, FakePrices())["realised_pnl_chf"] is None

    def test_an_account_with_no_trading_stored_has_none(self, repo):
        assert flows.blofin_explanation(repo, FakePrices()) is None


class TestPlaceProfit:

    def worth(self, repo, source: str, value: float) -> None:
        repo.upsert_holding(source, "api", "crypto", value, f"{source} line")

    def test_profit_is_worth_less_put_in_and_a_transfer_between_places_counts_once(self, repo):
        store(repo, "binance", "withdrawals", [binance_withdrawal("b1", "USDT", "100", "2024-04-03")], "id", "day")
        store(repo, "okx", "deposits", [{"depId": "a", "ccy": "USDT", "amt": "100", "state": "2", "day": "2024-04-03"}], "depId", "day")
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "50", "2024-05-01")])
        self.worth(repo, "okx", 20.0)
        self.worth(repo, "blofin", 30.0)

        report = place_profits(repo, FakePrices())

        by_key = {p["key"]: p for p in report["places"]}
        assert (by_key["okx"]["put_in_chf"], by_key["okx"]["worth_chf"], by_key["okx"]["profit_chf"]) == (90.0, 20.0, -70.0)
        assert by_key["okx"]["from_other_places_chf"] == 90.0
        assert (by_key["blofin"]["put_in_chf"], by_key["blofin"]["profit_chf"], by_key["blofin"]["from_other_places_chf"]) == (45.0, -15.0, 0.0)
        # The 100 USDT that went from Binance to OKX is not money from outside: only BloFin's own 50 is.
        assert report["external_put_in_chf"] == 45.0

    def test_a_place_not_read_yet_has_put_in_but_no_worth_or_profit(self, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "50", "2024-05-01")])

        place = place_profits(repo, FakePrices())["places"][0]

        assert (place["put_in_chf"], place["worth_chf"], place["profit_chf"]) == (45.0, None, None)

    def test_a_withdrawn_token_no_market_prices_leaves_the_profit_unknown_with_a_floor(self, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2024-04-03")],
               withdrawals=[blofin_withdrawal("w1", "USDT", "20", "2024-05-01"), blofin_withdrawal("w2", "OBSCURE", "500", "2024-10-08")])
        self.worth(repo, "blofin", 30.0)

        report = place_profits(repo, FakePrices())
        place = report["places"][0]

        assert (place["put_in_chf"], place["profit_chf"]) == (None, None)
        assert place["profit_at_least_chf"] == round(30 - (90 - 18), 2)
        assert place["unpriced"] == [{"coin": "OBSCURE", "amount": -500.0, "day": "2024-10-08"}]
        assert (place["deposited_chf"], place["withdrawn_chf"]) == (90.0, 18.0)
        assert report["external_put_in_chf"] is None

    def test_a_deposit_no_market_prices_gives_no_floor(self, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "OBSCURE", "500", "2024-04-03")])
        self.worth(repo, "blofin", 30.0)

        place = place_profits(repo, FakePrices())["places"][0]

        assert (place["put_in_chf"], place["profit_chf"], place["profit_at_least_chf"]) == (None, None, None)

    def test_the_trading_is_explained_beside_the_profit_and_never_part_of_it(self, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2024-04-03")])
        trading(repo)
        self.worth(repo, "blofin", 80.0)

        place = place_profits(repo, FakePrices())["places"][0]

        assert place["profit_chf"] == -10.0                      # worth 80 less put in 90, whatever the trading says
        explained = place["explanation"]
        assert explained["realised_pnl_chf"] + explained["trading_fees_chf"] + explained["funding_fees_chf"] == pytest.approx(2 * USD_CHF)
        assert explained["unexplained_chf"] == round(-10.0 - 2 * USD_CHF, 2)

    def test_okx_has_no_trading_to_explain(self, repo):
        store(repo, "okx", "deposits", [{"depId": "a", "ccy": "USDT", "amt": "100", "state": "2", "day": "2024-04-03"}], "depId", "day")

        assert place_profits(repo, FakePrices())["places"][0]["explanation"] is None

    def test_with_no_flows_there_is_nothing_to_report(self, repo):
        assert place_profits(repo, FakePrices()) == {"places": [], "external_put_in_chf": None}


class SilentPrices(FakePrices):
    """A price book whose source does not answer for these coins and currencies."""

    def __init__(self, *silent: str):
        self.silent = silent

    def usd_price(self, asset: str, day: date):
        self._answer(asset)
        return super().usd_price(asset, day)

    def chf_rate(self, currency: str, day: date):
        self._answer(currency)
        return super().chf_rate(currency, day)

    def _answer(self, name: str) -> None:
        if name in self.silent:
            raise requests.ConnectionError("no answer")


class TestAPriceSourceThatDoesNotAnswer:

    def test_only_the_coin_it_did_not_answer_for_is_unanswered_and_one_no_market_prices_stays_apart(self, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2024-04-03")],
               withdrawals=[blofin_withdrawal("w1", "SOL", "1", "2024-05-01"), blofin_withdrawal("w2", "OBSCURE", "500", "2024-10-08")])
        repo.upsert_holding("blofin", "api", "crypto", 30.0, "blofin line")

        place = place_profits(repo, SilentPrices("SOL"))["places"][0]

        assert place["unanswered"] == [{"coin": "SOL", "amount": -1.0, "day": "2024-05-01"}]
        assert place["unpriced"] == [{"coin": "OBSCURE", "amount": -500.0, "day": "2024-10-08"}]
        assert (place["put_in_chf"], place["profit_chf"], place["profit_at_least_chf"]) == (None, None, -60.0)

    def test_a_coin_no_market_prices_is_not_said_to_be_priced_later_while_the_rate_is_missing_too(self, repo):
        blofin(repo, withdrawals=[blofin_withdrawal("w1", "OBSCURE", "500", "2024-10-08")])

        place = place_profits(repo, SilentPrices("USD"))["places"][0]

        assert (place["unpriced"], place["unanswered"]) == ([{"coin": "OBSCURE", "amount": -500.0, "day": "2024-10-08"}], [])

    @freeze_time("2024-04-20")
    def test_a_coin_moved_this_month_waits_for_its_close_not_for_the_source_but_a_stablecoin_waits_for_the_rate(self, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "SOL", "1", "2024-04-03"), blofin_deposit("d2", "USDT", "40", "2024-04-09")])

        place = place_profits(repo, SilentPrices("SOL", "USD"))["places"][0]

        assert place["unpriced"] == [{"coin": "SOL", "amount": 1.0, "day": "2024-04-03"}]
        assert place["unanswered"] == [{"coin": "USDT", "amount": 40.0, "day": "2024-04-09"}]

    def test_francs_need_no_price_source(self, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "CHF", "100", "2024-04-03")])

        place = place_profits(repo, SilentPrices("CHF", "USD"))["places"][0]

        assert (place["put_in_chf"], place["unanswered"]) == (100.0, [])

    def test_deposits_none_of_which_has_a_price_have_an_unknown_total_and_no_withdrawal_is_zero(self, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "SOL", "1", "2024-04-03")])

        place = place_profits(repo, SilentPrices("SOL"))["places"][0]

        assert (place["deposited_chf"], place["withdrawn_chf"]) == (None, 0.0)

    def test_what_the_trading_made_is_unknown_and_says_the_rate_went_unanswered(self, repo):
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2024-04-03")])
        trading(repo)

        silent = place_profits(repo, SilentPrices("USD"))["places"][0]
        answered = place_profits(repo, FakePrices())["places"][0]

        assert [silent["explanation"][k] for k in ("realised_pnl_chf", "trading_fees_chf", "funding_fees_chf", "unexplained_chf")] == [None] * 4
        assert (silent["explanation"]["closed_positions"], silent["explanation_unanswered"], answered["explanation_unanswered"]) == (2, True, False)

    def test_the_log_names_the_source_once_whatever_the_number_of_movements(self, repo, caplog):
        blofin(repo, deposits=[blofin_deposit(f"d{i}", "USDT", "5", f"2024-04-0{i}") for i in range(1, 4)])

        place_profits(repo, SilentPrices("USD"))

        assert [r.getMessage() for r in caplog.records] == ["No price source answered for USD: no answer"]


@pytest.fixture
def client(monkeypatch):
    with TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "test.db"
        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(db_path))
        app.state.repository = SQLiteRepository(db_path)
        app.state.repository.initialise_schema()
        with TestClient(app) as c:
            yield c


class TestApi:

    def test_the_page_reads_each_places_put_in_worth_and_profit(self, client):
        repo = app.state.repository
        store(repo, "okx", "deposits", [{"depId": "a", "ccy": "USDC", "amt": "90", "state": "2", "day": "2024-02-27"}], "depId", "day")
        repo.upsert_holding("okx", "api", "crypto", 22.4, "OKX Trading USDT")

        with patch("backend.api.MarketPrices", return_value=FakePrices()):
            body = client.get("/crypto/places/profit").json()

        assert [(p["key"], p["name"], p["since"], p["put_in_chf"], p["worth_chf"], p["profit_chf"]) for p in body["places"]] == [
            ("okx", "OKX", "2024-02-27", 81.0, 22.4, -58.6)]
        assert body["external_put_in_chf"] == 81.0

    def test_the_page_answers_when_a_rate_is_not_saved_and_the_rate_source_cannot_be_reached(self, client):
        repo = app.state.repository
        store(repo, "okx", "deposits", [{"depId": "a", "ccy": "USDT", "amt": "90", "state": "2", "day": "2024-02-27"}], "depId", "day")
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2024-04-03"), blofin_deposit("d2", "USDT", "40", "2024-04-09")])
        repo.upsert_holding("okx", "api", "crypto", 22.4, "OKX Trading USDT")
        repo.upsert_holding("blofin", "api", "crypto", 70.0, "BloFin Funding USDT")
        repo.put_fx_rates([("USD", "CHF", day, USD_CHF, "frankfurter") for day in ("2024-02-27", "2024-04-03")])

        with patch("backend.history.reconstruct.FrankfurterClient.fetch_series", side_effect=requests.ConnectionError("no answer")):
            response = client.get("/crypto/places/profit")

        assert response.status_code == 200
        places = {p["key"]: p for p in response.json()["places"]}
        assert (places["okx"]["put_in_chf"], places["okx"]["profit_chf"], places["okx"]["unpriced"]) == (81.0, -58.6, [])
        blofin_place = places["blofin"]
        assert (blofin_place["worth_chf"], blofin_place["deposited_chf"]) == (70.0, 90.0)
        assert (blofin_place["put_in_chf"], blofin_place["profit_chf"], blofin_place["profit_at_least_chf"]) == (None, None, None)
        assert blofin_place["unanswered"] == [{"coin": "USDT", "amount": 40.0, "day": "2024-04-09"}]
        assert (places["okx"]["unanswered"], blofin_place["unpriced"]) == ([], [])
        assert response.json()["external_put_in_chf"] is None

    def test_a_transfer_whose_rate_is_missing_on_the_day_it_left_is_unknown_though_the_day_it_arrived_has_one(self, client):
        repo = app.state.repository
        store(repo, "binance", "withdrawals", [binance_withdrawal("b1", "USDT", "70", "2024-04-03")], "id", "day")
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "70", "2024-04-04"), blofin_deposit("d2", "USDT", "30", "2024-04-04")])
        repo.upsert_holding("blofin", "api", "crypto", 55.0, "BloFin Funding USDT")
        repo.put_fx_rates([("USD", "CHF", "2024-04-04", USD_CHF, "frankfurter")])

        with patch("backend.history.reconstruct.FrankfurterClient.fetch_series", side_effect=requests.ConnectionError("no answer")):
            body = client.get("/crypto/places/profit").json()

        place = body["places"][0]
        assert (place["put_in_chf"], place["deposited_chf"], place["from_other_places_chf"]) == (None, 27.0, None)
        assert (place["unanswered"], place["unpriced"]) == ([{"coin": "USDT", "amount": 70.0, "day": "2024-04-04"}], [])
        # The transfer is not money from outside, so what came from outside is still known.
        assert body["external_put_in_chf"] == 27.0


class TestTheRateSiteAnswersWithoutRates:

    @pytest.fixture
    def exchanges(self, client):
        """OKX's one deposit has its day's rate saved; BloFin's second one has not."""
        repo = app.state.repository
        store(repo, "okx", "deposits", [{"depId": "a", "ccy": "USDT", "amt": "90", "state": "2", "day": "2024-02-27"}], "depId", "day")
        blofin(repo, deposits=[blofin_deposit("d1", "USDT", "100", "2024-04-03"), blofin_deposit("d2", "USDT", "40", "2024-04-09")])
        repo.upsert_holding("okx", "api", "crypto", 22.4, "OKX Trading USDT")
        repo.upsert_holding("blofin", "api", "crypto", 70.0, "BloFin Funding USDT")
        repo.put_fx_rates([("USD", "CHF", day, USD_CHF, "frankfurter") for day in ("2024-02-27", "2024-04-03")])
        return repo

    @pytest.mark.parametrize("body", ANSWERS_WITHOUT_RATES.values(), ids=ANSWERS_WITHOUT_RATES.keys())
    def test_the_page_answers_and_names_the_deposit_it_could_not_price_and_keeps_nothing_of_the_answer(self, client, exchanges, body):
        with rate_site(body):
            response = client.get("/crypto/places/profit")

        assert response.status_code == 200
        places = {p["key"]: p for p in response.json()["places"]}
        assert (places["okx"]["put_in_chf"], places["okx"]["profit_chf"]) == (81.0, -58.6)
        assert (places["blofin"]["deposited_chf"], places["blofin"]["put_in_chf"], places["blofin"]["profit_chf"]) == (90.0, None, None)
        assert places["blofin"]["unanswered"] == [{"coin": "USDT", "amount": 40.0, "day": "2024-04-09"}]
        assert (places["blofin"]["unpriced"], response.json()["external_put_in_chf"]) == ([], None)
        assert exchanges.get_cached_fx_rate("USD", "CHF", "2024-04-09") is None

    def test_the_next_load_asks_again_and_knows_the_figure(self, client, exchanges):
        def blofin_place() -> dict:
            return next(p for p in client.get("/crypto/places/profit").json()["places"] if p["key"] == "blofin")

        with rate_site('{"message": "under maintenance"}'):
            before = blofin_place()
        with rate_site(usd_in_chf(USD_CHF, "2024-04-09")):
            after = blofin_place()

        assert (before["put_in_chf"], len(before["unanswered"])) == (None, 1)
        assert (after["put_in_chf"], after["profit_chf"], after["unanswered"]) == (126.0, -56.0, [])
