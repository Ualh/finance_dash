"""Money put into each exchange place: flows, transfers between the owner's places, put in, profit and its explanation."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend import flows
from backend.api import app
from backend.database import SQLiteRepository
from backend.flows import Flow
from backend.place_profit import place_profits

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

        assert by_place["blofin"] == [Flow("blofin", "2024-04-03", "USDT", 75.0, counterparty="binance"),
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
