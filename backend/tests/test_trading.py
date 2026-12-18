"""The trading page's figures: each trading account's put in, result and its parts, months, deals and instruments.

Every row here is made up, in the columns Capital.com's export uses (see test_capital_com).
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend import trading
from backend.api import app
from backend.config import AppConfig
from backend.database import SQLiteRepository
from backend.history import capital_com as history
from backend.tests.test_capital_com import FUNDS, TRADES_COLUMNS, csv_text, deal, load, movement, statement


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


def analytics(repo) -> dict:
    places = trading.trading_places(repo)["places"]
    assert [place["key"] for place in places] == ["capital_com"]
    return places[0]["analytics"]


def swap(exec_id: str, symbol: str, amount: str, at: str) -> dict:
    return {**deal(exec_id, "SWAP", "SYSTEM", "1", "", at), "Instrument Symbol": symbol, "Swap Converted": amount}


def close(exec_id: str, trade_id: str, symbol: str, result: str, at: str, source: str = "USER") -> dict:
    return {**deal(exec_id, "CLOSED", source, "-1", result, at), "Trade Id": trade_id, "Instrument Symbol": symbol,
            "Instrument Name": f"{symbol} name"}


def store_trades(repo, rows: list[dict]) -> None:
    records = history.records(history.read_statement(csv_text(TRADES_COLUMNS, rows)))
    repo.save_history_batch(history.SOURCE, history.TRADES, records, trading=True)


def test_without_a_trading_record_there_is_no_trading_place(repo):
    assert trading.trading_places(repo) == {"places": []}


def test_a_trading_place_no_reader_understands_is_listed_without_analytics(repo):
    repo.save_history_batch("broker", "fills", [{"record_id": "1", "occurred_at": None, "payload": "{}"}], trading=True)

    assert trading.trading_places(repo) == {"places": [{"key": "broker", "name": "broker", "analytics": None}]}


def test_capital_com_without_a_ledger_has_no_analytics(repo):
    store_trades(repo, [close("c1", "t1", "GOLD", "5.00", "2023-01-01 10:00:00")])

    assert trading.trading_places(repo)["places"][0]["analytics"] is None


class TestPutInAndResult:

    def test_put_in_plus_the_result_is_what_is_left_in_the_accounts_currency(self, repo):
        load(repo)

        figures = analytics(repo)

        assert {k: figures[k] for k in ("currency", "first_day", "last_day", "deposited", "withdrawn", "put_in",
                                        "result", "left")} == {
            "currency": "USD", "first_day": "2022-11-02", "last_day": "2023-03-01", "deposited": 100.0,
            "withdrawn": 0.0, "put_in": 100.0, "result": -39.99, "left": 60.01}

    def test_a_withdrawal_takes_from_what_was_put_in_not_from_the_result(self, repo):
        load(repo, statement(funds=[movement("1007", "10.01", "-50.00", "WITHDRAWAL", "2023-04-01 10:00:00"),
                                    *FUNDS]))

        figures = analytics(repo)

        assert (figures["deposited"], figures["withdrawn"], figures["put_in"], figures["result"], figures["left"]) == (
            100.0, 50.0, 50.0, -39.99, 10.01)

    def test_the_result_is_split_into_trades_fees_funding_and_other_with_the_types_in_each(self, repo):
        load(repo, statement(funds=[
            movement("1008", "91.56", "31.25", "CORPORATE_ACTION", "2023-05-01 10:00:00"),
            movement("1007", "60.31", "0.30", "TRADE_CORRECTION", "2023-04-01 10:00:00"),
            *FUNDS]))

        parts = analytics(repo)["parts"]

        assert parts == [
            {"part": "trades", "amount": -39.5, "items": [{"type": "TRADE", "amount": -39.5, "count": 2}]},
            {"part": "fees", "amount": 0.01, "items": [{"type": "REBATE", "amount": 0.01, "count": 1}]},
            {"part": "funding", "amount": -0.5, "items": [{"type": "SWAP", "amount": -0.5, "count": 1}]},
            {"part": "other", "amount": 31.55, "items": [{"type": "CORPORATE_ACTION", "amount": 31.25, "count": 1},
                                                         {"type": "TRADE_CORRECTION", "amount": 0.3, "count": 1}]},
        ]

    def test_every_type_the_trading_makes_is_in_exactly_one_part(self):
        types = [t for _, part in trading.PARTS for t in part]

        assert sorted(types) == sorted(history.MADE_BY_TRADING)

    def test_each_month_from_the_first_movement_to_the_last_carries_what_the_trading_made(self, repo):
        load(repo)

        assert analytics(repo)["months"] == [
            {"month": "2022-11", "result": -59.5, "result_so_far": -59.5, "put_in_so_far": 100.0},
            {"month": "2022-12", "result": 0.0, "result_so_far": -59.5, "put_in_so_far": 100.0},
            {"month": "2023-01", "result": 19.5, "result_so_far": -40.0, "put_in_so_far": 100.0},
            {"month": "2023-02", "result": 0.0, "result_so_far": -40.0, "put_in_so_far": 100.0},
            {"month": "2023-03", "result": 0.01, "result_so_far": -39.99, "put_in_so_far": 100.0},
        ]


class TestDeals:

    def test_the_closes_of_one_deal_make_one_deal_won_lost_or_even_by_its_summed_result(self, repo):
        load(repo)
        store_trades(repo, [
            close("w1", "win", "GOLD", "12.00", "2023-02-01 10:00:00"),
            close("w2", "win", "GOLD", "-2.00", "2023-02-02 10:00:00"),
            close("l1", "loss", "US100", "-30.00", "2023-02-03 10:00:00", source="CLOSE_OUT"),
            close("e1", "even", "US100", "0.00", "2023-02-04 10:00:00"),
        ])

        deals = analytics(repo)["deals"]

        # The statement's own two deals: BTC/USD lost 59.50 (closed out) and won 20.00; its swap row has no amount.
        assert deals == {
            "deals": 5, "wins": 2, "losses": 2, "closed_out": 2, "result": -59.5,
            "biggest_win": {"amount": 20.0, "symbol": "BTC/USD", "day": "2023-01-20"},
            "biggest_loss": {"amount": -59.5, "symbol": "BTC/USD", "day": "2022-11-30"},
            "left_out": 1,
        }

    def test_a_deals_day_is_its_last_close_in_utc(self, repo):
        load(repo, statement(trades=[]))
        store_trades(repo, [{**close("c1", "late", "GOLD", "5.00", "2023-02-01 10:00:00"),
                             "Timestamp (UTC)": "2023-02-01 23:30:00.000000 -02:00"},
                            close("c2", "late", "GOLD", "1.00", "2023-02-01 12:00:00")])

        assert analytics(repo)["deals"]["biggest_win"] == {"amount": 6.0, "symbol": "GOLD", "day": "2023-02-02"}

    def test_without_a_win_or_a_loss_there_is_no_biggest_one(self, repo):
        load(repo, statement(trades=[]))

        deals = analytics(repo)["deals"]

        assert (deals["deals"], deals["biggest_win"], deals["biggest_loss"]) == (0, None, None)

    def test_a_close_or_a_swap_whose_amount_is_not_a_number_is_left_out_and_counted(self, repo):
        load(repo, statement(trades=[]))
        store_trades(repo, [
            close("x1", "broken", "GOLD", "5.00", "2023-02-01 10:00:00"),
            {**close("x2", "broken", "GOLD", "5.00", "2023-02-02 10:00:00"), "Rpl Converted": "-"},
            swap("s1", "GOLD", "", "2023-02-01 22:00:00"),
        ])

        figures = analytics(repo)

        assert (figures["deals"]["deals"], figures["deals"]["left_out"]) == (0, 3)
        assert figures["instruments"] == []


class TestInstruments:

    def test_each_instrument_has_its_deals_swaps_and_dividends_the_largest_net_either_way_first(self, repo):
        load(repo, statement(trades=[]))
        store_trades(repo, [
            close("g1", "g-a", "GOLD", "10.00", "2023-02-01 10:00:00"),
            close("g2", "g-b", "GOLD", "-4.00", "2023-02-02 10:00:00", source="CLOSE_OUT"),
            swap("g3", "GOLD", "-1.50", "2023-02-01 22:00:00"),
            close("u1", "u-a", "US100", "-20.00", "2023-02-03 10:00:00"),
            {**deal("d1", "DIVIDEND", "SYSTEM", "1", "3.00", "2023-02-05 10:00:00"), "Instrument Symbol": "SW20",
             "Instrument Name": "Switzerland 20"},
            swap("o1", "OIL", "-0.25", "2023-02-06 22:00:00"),
        ])

        instruments = analytics(repo)["instruments"]

        assert [(i["symbol"], i["net"]) for i in instruments] == [
            ("US100", -20.0), ("GOLD", 4.5), ("SW20", 3.0), ("OIL", -0.25)]
        gold = instruments[1]
        assert gold == {
            "symbol": "GOLD", "name": "GOLD name", "deals": 2, "wins": 1, "losses": 1, "closed_out": 1, "result": 6.0,
            "biggest_win": {"amount": 10.0, "symbol": "GOLD", "day": "2023-02-01"},
            "biggest_loss": {"amount": -4.0, "symbol": "GOLD", "day": "2023-02-02"},
            "swaps": -1.5, "dividends": 0.0, "net": 4.5,
        }
        assert (instruments[2]["name"], instruments[2]["deals"], instruments[2]["dividends"]) == (
            "Switzerland 20", 0, 3.0)


def test_the_api_serves_the_trading_places(tmp_path, monkeypatch):
    database = tmp_path / "api.db"
    monkeypatch.setattr("backend.api.load_config", lambda: AppConfig(tmp_path, database))
    with TestClient(app) as client:
        assert client.get("/trading/accounts").json() == {"places": []}
        load(app.state.repository)
        places = client.get("/trading/accounts").json()["places"]

    assert (places[0]["name"], places[0]["analytics"]["result"]) == ("Capital.com", -39.99)

