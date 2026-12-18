"""Capital.com from its statement files: what is stored, what the ledger must hold, its worth, profit and past.

Every row here is made up, in the columns Capital.com's export uses.
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
from datetime import date

import pytest

from backend import capital_com, flows
from backend.database import SQLiteRepository
from backend.freshness import source_freshness
from backend.history import capital_com as history
from backend.history.reconstruct import Horizon, PriceUnavailable, capital_com_reconstruction, rebuild
from backend.place_profit import place_profits

USD_CHF = 0.8
TODAY = date(2026, 12, 18)

FUNDS_COLUMNS = ["Id", "Balance", "Amount", "Currency", "Type", "Quantity", "Status", "Modified (UTC)", "Trade Id",
                 "ISIN", "Instrument Symbol", "Instrument Name", "Commission", "Commission Currency",
                 "Regulatory fees", "Taxes", "Account type"]
TRADES_COLUMNS = ["Trade Id", "Exec Id", "Account Id", "Instrument Symbol", "Instrument Name", "Order Id", "Currency",
                  "Execution Type", "Quantity", "Price", "Take Profit", "Stop Loss", "gsl", "Source", "Status", "rpl",
                  "Rpl Converted", "Swap", "Swap Converted", "Fee", "Timestamp (UTC)", "Account type"]
ORDERS_COLUMNS = ["Account Id", "Order Id", "Client Order Id", "Exec Id", "Trade Id", "Instrument Symbol",
                  "Instrument Name", "Currency", "Order Quantity", "Order Price", "Exec Quantity", "Exec Price", "Type",
                  "Stop Limit Price", "Take Profit", "Take Profit Type", "Stop Loss", "Stop Loss Type", "gsl",
                  "Execution Type", "Expire Timestamp (UTC)", "Status", "Source", "Timestamp (UTC)", "Quantity",
                  "Regulatory Fees", "Taxes", "ISIN", "Account type"]


def csv_text(columns: list[str], rows: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, columns, quoting=csv.QUOTE_ALL, restval="")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def movement(id_: str, balance: str, amount: str, type_: str, at: str, status: str = "PROCESSED",
             currency: str = "USD") -> dict:
    return {"Id": id_, "Balance": balance, "Amount": amount, "Currency": currency, "Type": type_, "Status": status,
            "Modified (UTC)": f"{at}.123456 +00:00", "ISIN": "-", "Account type": "CFD"}


# Newest first, as Capital.com writes it: a declined deposit, a deposit of 100, a loss, a swap, a win, a rebate.
FUNDS = [
    movement("1006", "60.01", "0.01", "REBATE", "2023-03-01 10:00:00"),
    movement("1005", "60.00", "20.00", "TRADE", "2023-01-20 09:00:00"),
    movement("1004", "40.00", "-0.50", "SWAP", "2023-01-10 21:00:00"),
    movement("1003", "40.50", "-59.50", "TRADE", "2022-11-30 15:00:00"),
    movement("1002", "100.00", "100.00", "DEPOSIT", "2022-11-02 09:30:00"),
    movement("1001", "0.00", "2000.00", "DEPOSIT", "2022-11-01 16:00:00", status="DECLINED"),
]


def deal(exec_id: str, status: str, source: str, quantity: str, rpl: str, at: str) -> dict:
    return {"Trade Id": f"trade-{exec_id[:1]}", "Exec Id": exec_id, "Account Id": "1", "Instrument Symbol": "BTC/USD",
            "Currency": "USD", "Source": source, "Status": status, "Quantity": quantity, "rpl": rpl,
            "Rpl Converted": rpl, "Timestamp (UTC)": f"{at}.000000 +00:00", "gsl": "false", "Account type": "CFD"}


TRADES = [
    deal("a1", "OPENED", "USER", "0.01", "0.00", "2022-11-20 10:00:00"),
    deal("a2", "CLOSED", "CLOSE_OUT", "-0.01", "-59.50", "2022-11-30 15:00:00"),
    deal("b1", "OPENED", "USER", "0.02", "0.00", "2023-01-05 10:00:00"),
    deal("b2", "SWAP", "SYSTEM", "0.02", "", "2023-01-10 21:00:00"),
    deal("b3", "CLOSED", "TP", "-0.02", "20.00", "2023-01-20 09:00:00"),
]
ORDERS = [{"Account Id": "1", "Order Id": "o1", "Exec Id": "x1", "Status": "FILLED", "Order Price": "100",
           "Timestamp (UTC)": "2022-11-20 10:00:00.000000 +00:00", "Account type": "CFD"}]


def statement(funds=FUNDS, trades=TRADES, orders=ORDERS) -> list[str]:
    return [csv_text(FUNDS_COLUMNS, funds), csv_text(TRADES_COLUMNS, trades), csv_text(ORDERS_COLUMNS, orders)]


class FakePrices:
    def usd_price(self, asset: str, day: date):
        return 1.0 if asset == "USD" else None

    def chf_rate(self, currency: str, day: date):
        return {"USD": USD_CHF, "CHF": 1.0}.get(currency)


class NoRate(FakePrices):
    def chf_rate(self, currency, day):
        return None


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


def load(repo, texts=None, prices=None) -> list[str]:
    return capital_com.load(repo, statement() if texts is None else texts, prices or FakePrices(), TODAY)


class TestReadingTheFiles:

    def test_each_file_is_told_apart_by_its_columns(self):
        assert [history.read_statement(text).dataset for text in statement()] == ["funds", "trades", "orders"]

    def test_a_byte_order_mark_does_not_hide_the_columns(self):
        assert history.read_statement("\ufeff" + statement()[0]).dataset == "funds"

    def test_a_file_that_is_not_a_statement_is_refused(self):
        with pytest.raises(history.StatementError, match="not a Capital.com"):
            history.read_statement("Date,Amount\n2024-01-01,5\n")

    def test_a_row_without_its_id_is_refused(self):
        with pytest.raises(history.StatementError, match="line 2"):
            history.read_statement(csv_text(FUNDS_COLUMNS, [{**FUNDS[0], "Id": ""}]))

    def test_rows_are_kept_whole_under_capital_coms_id_at_their_time_in_utc(self):
        stored = history.records(history.read_statement(csv_text(FUNDS_COLUMNS, [
            {**FUNDS[0], "Modified (UTC)": "2023-03-01 11:00:00.5 +01:00"}])))

        assert stored[0]["record_id"] == "1006"
        assert stored[0]["occurred_at"] == "2023-03-01T10:00:00.500000+00:00"
        assert json.loads(stored[0]["payload"])["Type"] == "REBATE"

    @pytest.mark.parametrize("value", ["yesterday", "2023-03-01 10:00:00"])
    def test_a_time_that_is_not_one_or_has_no_zone_is_refused(self, value):
        with pytest.raises(history.StatementError, match="time"):
            history.records(history.read_statement(csv_text(FUNDS_COLUMNS, [{**FUNDS[0], "Modified (UTC)": value}])))


class TestTheLedger:

    def test_only_processed_movements_count_oldest_first(self):
        ledger = history.movements(FUNDS)

        assert [m.id for m in ledger] == ["1002", "1003", "1004", "1005", "1006"]
        assert (ledger[0].day, ledger[0].type, ledger[0].amount, ledger[0].balance) == ("2022-11-02", "DEPOSIT", 100.0, 100.0)

    def test_movements_of_one_second_follow_capital_coms_ids(self):
        same_time = [movement("20", "7.00", "-3.00", "TRADE", "2023-01-01 10:00:00"),
                     movement("9", "10.00", "10.00", "DEPOSIT", "2023-01-01 10:00:00")]

        assert [m.id for m in history.movements(same_time)] == ["9", "20"]

    def test_a_type_not_known_is_refused_rather_than_guessed(self):
        with pytest.raises(history.StatementError, match="type BONUS is not known"):
            history.movements([movement("1", "5.00", "5.00", "BONUS", "2023-01-01 10:00:00")])

    def test_an_amount_that_is_not_a_number_is_refused(self):
        with pytest.raises(history.StatementError, match="Amount 'n/a'"):
            history.movements([movement("1", "5.00", "n/a", "DEPOSIT", "2023-01-01 10:00:00")])

    def test_a_ledger_whose_movements_explain_each_balance_holds(self):
        history.check(history.movements(FUNDS))

    def test_a_missing_movement_is_found(self):
        with pytest.raises(history.StatementError, match="movement 1005 on 2023-01-20: \\+20.00 from a balance of 40.50"):
            history.check(history.movements([m for m in FUNDS if m["Id"] != "1004"]))

    def test_a_statement_that_starts_after_the_account_opened_is_found(self):
        with pytest.raises(history.StatementError, match="from an empty account"):
            history.check(history.movements([m for m in FUNDS if m["Id"] != "1002"]))

    def test_two_currencies_in_one_ledger_are_refused(self):
        mixed = [movement("1", "5.00", "5.00", "DEPOSIT", "2023-01-01 10:00:00"),
                 movement("2", "5.00", "5.00", "DEPOSIT", "2023-01-02 10:00:00", currency="EUR")]

        with pytest.raises(history.StatementError, match="EUR, USD"):
            history.check(history.movements(mixed))


class TestLoading:

    def test_every_row_is_stored_flagged_as_trading_and_a_second_load_stores_none_twice(self, repo):
        first = load(repo)
        again = load(repo)

        assert first[:3] == ["funds history: 6 rows stored, 6 new", "trades history: 5 rows stored, 5 new",
                             "orders history: 1 rows kept, not read, 1 new"]
        assert again[:3] == ["funds history: 6 rows stored, 0 new", "trades history: 5 rows stored, 0 new",
                             "orders history: 1 rows kept, not read, 0 new"]
        flagged = repo._connection.execute(
            "SELECT dataset, COUNT(*), MIN(trading) FROM history_records GROUP BY dataset ORDER BY dataset").fetchall()
        assert [tuple(r) for r in flagged] == [("funds", 6, 1), ("orders", 1, 1), ("trades", 5, 1)]
        assert repo.trading_sources() == {"capital_com"}

    def test_the_summary_says_what_went_in_what_the_trading_made_and_what_was_not_counted(self, repo):
        lines = load(repo)

        assert lines[3:] == [
            "Ledger: 5 movements from an empty account to 60.01 USD, each explaining its balance",
            "Put in: 100.00 USD deposited, 0.00 USD withdrawn",
            "What the trading made: -39.99 USD (REBATE +0.01, SWAP -0.50, TRADE -39.50)",
            "Not counted: DEPOSIT DECLINED 2000.00 USD on 2022-11-01 (only a processed movement moved money)",
            "Worth: 60.01 USD = 48.01 CHF",
            "capital_com: 49 months reconstructed, 2022-11-30 to 2026-11-30",
        ]

    def test_the_worth_is_the_last_balance_at_todays_rate_and_counts_today(self, repo):
        load(repo)

        holding = next(h for h in repo.list_holdings() if h["source"] == "capital_com")
        assert (holding["label"], holding["source_type"], holding["asset_class"]) == ("Capital.com", "statement", "crypto")
        assert (holding["value_chf"], holding["native_amount"], holding["native_currency"]) == (48.01, 60.01, "USD")
        recorded = [s for s in repo.list_snapshots() if s["source"] == "capital_com" and not s["reconstructed"]]
        assert [s["total_chf"] for s in recorded] == [48.01]

    def test_its_past_is_each_month_ends_balance(self, repo):
        load(repo)

        past = {s["snapshot_date"]: s["total_chf"] for s in repo.list_snapshots()
                if s["source"] == "capital_com" and s["reconstructed"]}
        assert (past["2022-11-30"], past["2022-12-31"], past["2023-01-31"], past["2023-02-28"], past["2026-11-30"]) == (
            round(40.50 * USD_CHF, 2), round(40.50 * USD_CHF, 2), 48.0, 48.0, round(60.01 * USD_CHF, 2))

    def test_a_later_statement_that_overlaps_adds_only_what_is_new(self, repo):
        load(repo, statement(funds=FUNDS[2:]))
        later = load(repo, statement(funds=FUNDS[:3]))

        assert later[0] == "funds history: 3 rows stored, 2 new"
        assert later[3].startswith("Ledger: 5 movements")

    def test_nothing_is_stored_when_the_ledger_does_not_hold_together(self, repo):
        with pytest.raises(history.StatementError, match="a movement is missing"):
            load(repo, statement(funds=[m for m in FUNDS if m["Id"] != "1004"]))

        assert repo.list_history_records("capital_com", "trades") == []
        assert repo.list_holdings() == []

    def test_nothing_is_stored_when_a_time_does_not_read(self, repo):
        with pytest.raises(history.StatementError):
            load(repo, statement(orders=[{**ORDERS[0], "Timestamp (UTC)": "soon"}]))

        assert repo.list_history_records("capital_com", "funds") == []

    def test_without_a_processed_movement_the_worth_would_be_unknown_so_nothing_is_stored(self, repo):
        with pytest.raises(history.StatementError, match="no processed movement"):
            load(repo, statement()[1:])

        assert repo.list_history_records("capital_com", "trades") == []

    def test_without_todays_rate_nothing_is_stored(self, repo):
        with pytest.raises(PriceUnavailable, match="USD/CHF"):
            load(repo, prices=NoRate())

        assert repo.list_history_records("capital_com", "funds") == []


class TestProfit:

    def test_capital_com_deposits_and_withdrawals_are_its_flows(self, repo):
        withdrawn = movement("1007", "10.01", "-50.00", "WITHDRAWAL", "2023-04-01 10:00:00")
        load(repo, statement(funds=[withdrawn, *FUNDS]))

        assert flows.place_flows(repo) == {"capital_com": [
            flows.Flow("capital_com", "2022-11-02", "USD", 100.0), flows.Flow("capital_com", "2023-04-01", "USD", -50.0)]}

    def test_its_profit_holds_every_realised_loss_and_gain_and_it_is_marked_trading(self, repo):
        load(repo)

        place = place_profits(repo, FakePrices())["places"][0]

        assert (place["name"], place["trading"]) == ("Capital.com", True)
        assert (place["put_in_chf"], place["worth_chf"], place["profit_chf"]) == (80.0, 48.01, -31.99)
        assert place["explanation"] == {
            "realised_pnl_chf": round(-39.50 * USD_CHF, 2), "trading_fees_chf": round(0.01 * USD_CHF, 2),
            "funding_fees_chf": round(-0.50 * USD_CHF, 2), "fills": 4, "closed_positions": 2,
            "liquidated_positions": 1, "unexplained_chf": 0.0}

    def test_an_exchange_without_trading_records_is_not_marked_trading(self, repo):
        repo.save_history_batch("okx", "deposits", [{"record_id": "a", "occurred_at": "2024-02-27T12:00:00+00:00",
                                                     "payload": json.dumps({"ccy": "USDT", "amt": "9", "state": "2"})}])

        assert place_profits(repo, FakePrices())["places"][0]["trading"] is False

    def test_with_only_deposits_stored_there_is_no_trading_to_explain(self, repo):
        load(repo, statement(funds=[FUNDS[4]], trades=[], orders=[]))

        assert flows.capital_com_explanation(repo, FakePrices()) is None


class TestPast:

    def test_no_ledger_no_past(self):
        assert capital_com_reconstruction([], FakePrices(), Horizon(None, TODAY)).values == {}

    def test_a_month_end_no_rate_reaches_stops_the_rebuild(self):
        with pytest.raises(PriceUnavailable, match="USD/CHF"):
            capital_com_reconstruction(history.movements(FUNDS), NoRate(), Horizon(None, TODAY))

    def test_the_whole_rebuild_includes_capital_com(self, repo):
        load(repo)

        lines = rebuild(repo, FakePrices(), TODAY)

        assert "capital_com: 49 months reconstructed, 2022-11-30 to 2026-11-30" in lines


class TestFreshnessAndCommandLine:

    def test_a_stale_statement_asks_for_a_new_statement_not_an_update(self, repo):
        load(repo)

        entry = next(e for e in source_freshness(repo, date(2099, 1, 1)) if e["source"] == "capital_com")

        assert (entry["label"], entry["kind"], entry["stale"]) == ("Capital.com", "statement", True)
        assert "new Capital.com statement" in entry["action"]

    def test_the_command_loads_the_files_and_prints_the_summary(self, tmp_path, monkeypatch, capsys):
        paths = []
        for name, text in zip(("funds.csv", "trades.csv", "orders.csv"), statement()):
            (tmp_path / name).write_text(text, encoding="utf-8")
            paths.append(str(tmp_path / name))
        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(tmp_path / "cli.db"))
        monkeypatch.setattr(capital_com, "MarketPrices", lambda repo: FakePrices())

        assert capital_com.main(paths) == 0
        assert "Worth: 60.01 USD = 48.01 CHF" in capsys.readouterr().out

    def test_the_command_says_why_nothing_was_loaded(self, tmp_path, monkeypatch, capsys):
        (tmp_path / "other.csv").write_text("Date,Amount\n", encoding="utf-8")
        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(tmp_path / "cli.db"))
        monkeypatch.setattr(capital_com, "MarketPrices", lambda repo: FakePrices())

        assert capital_com.main([str(tmp_path / "other.csv"), str(tmp_path / "missing.csv")]) == 1
        assert capsys.readouterr().err.startswith("not loaded:")

    def test_the_command_says_when_a_rate_was_missing(self, tmp_path, monkeypatch, capsys):
        (tmp_path / "funds.csv").write_text(statement()[0], encoding="utf-8")
        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(tmp_path / "cli.db"))
        monkeypatch.setattr(capital_com, "MarketPrices", lambda repo: NoRate())

        assert capital_com.main([str(tmp_path / "funds.csv")]) == 1
        assert capsys.readouterr().err.startswith("not loaded: no USD/CHF rate")


def test_a_database_from_before_the_trading_flag_gains_it(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as old:
        old.execute("""CREATE TABLE history_records (id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL,
                       dataset TEXT NOT NULL, record_id TEXT NOT NULL, occurred_at TEXT, payload TEXT NOT NULL,
                       fetched_at TEXT NOT NULL, UNIQUE(source, dataset, record_id))""")
        old.execute("INSERT INTO history_records (source, dataset, record_id, payload, fetched_at) "
                    "VALUES ('okx', 'deposits', 'a', '{}', 'now')")
    repo = SQLiteRepository(path)
    repo.initialise_schema()

    assert repo.list_history_records("okx", "deposits")[0]["trading"] == 0
    assert repo.trading_sources() == set()
    repo.close()


def test_a_record_once_flagged_as_trading_stays_flagged(repo):
    record = {"record_id": "1", "occurred_at": "2023-01-01T10:00:00+00:00", "payload": "{}"}
    repo.save_history_batch("capital_com", "funds", [record], trading=True)
    repo.save_history_batch("capital_com", "funds", [record])

    assert repo.list_history_records("capital_com", "funds")[0]["trading"] == 1
