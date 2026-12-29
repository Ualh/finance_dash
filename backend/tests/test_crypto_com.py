"""Crypto.com from its app export: read, checked, stored, and its cost handed to the Binance deposits it became.

Every row here is made up, in the layout the app exports (newest first).
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import requests

from backend import crypto_com, flows
from backend.crypto_com import __main__ as command
from backend.config import AppConfig
from backend.database import SQLiteRepository
from backend.freshness import source_freshness
from backend.history import crypto_com as history
from backend.history import reconstruct
from backend.returns import account_returns

USD_CHF = 0.5
HEADER = ("Timestamp (UTC),Transaction Description,Currency,Amount,To Currency,To Amount,Native Currency,Native Amount,"
          "Native Amount (in USD),Transaction Kind,Transaction Hash")


def bought(at: str, coin: str, amount: str, chf: str, currency: str = "CHF") -> str:
    return f"{at},Bought {coin},{coin},{amount},,,{currency},{chf},1,crypto_purchase,"


def withdrew(at: str, coin: str, amount: str, tx: str = "") -> str:
    return f"{at},Withdraw {coin} (BSC),{coin},-{amount},,,CHF,1,1,crypto_withdrawal,{tx}"


# Oldest first: 100 USDT for CHF 60 and 100 for CHF 80, half of them sent on, then the rest; 0.01 BTC never sent.
MOVES = [
    bought("2020-02-01 10:00:00", "USDT", "100", "60"),
    bought("2020-02-02 10:00:00", "USDT", "100", "80"),
    withdrew("2020-02-03 10:00:00", "USDT", "100", "0xaa"),
    withdrew("2020-02-04 10:00:00", "USDT", "100", "0xbb"),
]
BTC = bought("2020-02-05 10:00:00", "BTC", "0.01", "45")


class Prices:
    def usd_price(self, asset: str, day: date):
        return 1.0 if asset in reconstruct.USD_STABLECOINS else {"BTC": 10_000.0}.get(asset)

    def chf_rate(self, currency: str, day: date):
        return {"CHF": 1.0, "USD": USD_CHF}.get(currency)


class FakeFX:
    def fetch_rate(self, base, quote, valuation_date):
        return USD_CHF


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


def export(folder: Path, rows: list[str], header: str = HEADER) -> Path:
    path = folder / "crypto_transactions_record.csv"
    path.write_text("\n".join([header, *reversed(rows)]) + "\n", encoding="utf-8")
    return path


def deposit(repo, id_: str, coin: str, amount: str, day: str, tx: str) -> None:
    row = {"id": id_, "coin": coin, "amount": amount, "status": 1, "txId": tx}
    repo.save_history_batch("binance", "deposits", [
        {"record_id": id_, "occurred_at": f"{day}T10:05:00+00:00", "payload": json.dumps(row)}])


def load(repo, folder: Path, rows: list[str]):
    return crypto_com.import_export(repo, export(folder, rows), FakeFX(), lambda: {"BTCUSDT": 20_000.0}, Prices())


def binance_coin(repo, asset: str) -> dict:
    return next(c for c in repo.list_coin_history() if c["asset"] == asset)


class TestReadExport:

    def test_rows_come_oldest_first_with_the_balance_they_add_up_to(self, tmp_path):
        moves = history.read_export(export(tmp_path, MOVES))

        assert [m.change for m in moves] == [Decimal(100), Decimal(100), Decimal(-100), Decimal(-100)]
        assert [m.balance for m in moves] == [Decimal(100), Decimal(200), Decimal(100), Decimal(0)]
        assert moves[0].paid_chf == Decimal(60) and moves[0].transaction is None
        assert moves[2].paid_chf is None and moves[2].transaction == "0xaa"

    @pytest.mark.parametrize("row, message", [
        (bought("1 Feb 2020", "USDT", "1", "1"), "row 2: '1 Feb 2020' is not a time"),
        (bought("2020-02-01 10:00:00", "USDT", "one", "1"), "row 2: Amount 'one' is not a number"),
        (bought("2020-02-01 10:00:00", "USDT", "1", "NaN"), "row 2: Native Amount 'NaN' is not a number"),
        (bought("2020-02-01 10:00:00", "", "1", "1"), "row 2: the coin is required"),
        (bought("2020-02-01 10:00:00", "USDT", "1", "1", "EUR"), "row 2: a purchase paid in 'EUR', not CHF"),
        ("2020-02-01 10:00:00,Card Cashback,CRO,5,,,CHF,1,1,referral_card_cashback,",
         "row 2: a 'referral_card_cashback' row of \\+5.000000 CRO is not one"),
    ])
    def test_a_row_the_reader_cannot_explain_is_named(self, tmp_path, row, message):
        with pytest.raises(ValueError, match=message):
            history.read_export(export(tmp_path, [row]))

    def test_an_export_that_starts_late_is_refused(self, tmp_path):
        with pytest.raises(ValueError, match="below zero; export again from the account's first day"):
            history.read_export(export(tmp_path, MOVES[1:]))

    def test_another_csv_is_not_taken_for_an_export(self, tmp_path):
        with pytest.raises(ValueError, match="is not a Crypto.com app export"):
            history.read_export(export(tmp_path, [], header="Date,Amount"))

    def test_the_stored_export_reads_back_as_it_was_read(self, tmp_path, repo):
        moves = history.read_export(export(tmp_path, [*MOVES, BTC]))
        history.store(repo, moves)

        assert history.stored_movements(repo) == moves


class TestCostHandedToBinance:

    def test_each_withdrawal_takes_its_share_of_the_average_cost(self, tmp_path):
        moves = history.read_export(export(tmp_path, MOVES))

        assert history.withdrawn_costs(moves) == {("0xaa", "USDT"): 70.0, ("0xbb", "USDT"): 70.0}

    def test_the_deposit_with_the_same_transaction_costs_what_was_paid_fee_included(self, tmp_path, repo):
        deposit(repo, "d1", "USDT", "99", "2020-02-03", "0xaa")
        load(repo, tmp_path, MOVES)

        assert binance_coin(repo, "USDT")["cost_chf"] == 70.0

    def test_a_deposit_of_another_transaction_keeps_its_market_value(self, tmp_path, repo):
        deposit(repo, "d1", "USDT", "99", "2020-02-03", "0xother")
        load(repo, tmp_path, MOVES)

        assert binance_coin(repo, "USDT")["cost_chf"] == 49.5

    def test_importing_twice_changes_nothing(self, tmp_path, repo):
        deposit(repo, "d1", "USDT", "99", "2020-02-03", "0xaa")
        load(repo, tmp_path, MOVES)
        load(repo, tmp_path, MOVES)

        assert binance_coin(repo, "USDT")["cost_chf"] == 70.0
        assert len(history.stored_movements(repo)) == 4


class TestMoneyPutIn:

    def test_the_francs_paid_come_from_outside_and_the_transfer_does_not(self, tmp_path, repo):
        deposit(repo, "d1", "USDT", "99", "2020-02-03", "0xaa")
        deposit(repo, "d2", "USDT", "98", "2020-02-04", "0xbb")
        load(repo, tmp_path, MOVES)

        found = flows.account_flows(repo)["crypto-com"]
        assert [(f.coin, f.amount) for f in flows.external(found)] == [("CHF", 60.0), ("CHF", 80.0)]
        assert [(f.amount, f.fee, f.counterparty) for f in found if f.coin == "USDT"] == [
            (-99.0, 1.0, "binance"), (-98.0, 2.0, "binance")]

    def test_the_return_is_what_the_purchases_lost_on_the_way(self, tmp_path, repo):
        deposit(repo, "d1", "USDT", "99", "2020-02-03", "0xaa")
        load(repo, tmp_path, MOVES)
        info = {"label": "Crypto.com", "total_chf": 0.0, "asset_class": "crypto", "kind": "statement"}

        row = account_returns(repo, {"crypto-com": info}, Prices(), date(2021, 1, 1))["accounts"][0]
        assert row["deposited_chf"] == 140.0
        assert row["withdrawn_chf"] == 99.5  # 99 USDT that arrived, and 100 that no deposit records
        assert row["gain_chf"] == -40.5


class TestImport:

    def test_a_coin_still_held_is_valued_and_an_emptied_account_stays_at_zero(self, tmp_path, repo):
        load(repo, tmp_path, [*MOVES, BTC])
        assert [(h["native_currency"], h["value_chf"]) for h in repo.list_holdings()] == [("BTC", 100.0)]

        load(repo, tmp_path, MOVES)
        assert [(h["source"], h["value_chf"]) for h in repo.list_holdings()] == [("crypto-com", 0.0)]

    def test_costs_that_cannot_be_rebuilt_leave_the_export_stored_and_say_so(self, tmp_path, repo, monkeypatch):
        def offline(*_):
            raise requests.ConnectionError("offline")
        monkeypatch.setattr(crypto_com, "rebuild_coins", offline)

        imported = load(repo, tmp_path, MOVES)
        assert imported.past_rebuilt and "costs not rebuilt (offline)" in imported.past
        assert len(history.stored_movements(repo)) == 4

    def test_the_whole_rebuild_carries_its_past(self, tmp_path, repo):
        load(repo, tmp_path, [*MOVES, BTC])
        assert any(line.startswith("crypto-com: ") for line in reconstruct.rebuild(repo, Prices(), date(2020, 6, 1)))

    @pytest.mark.parametrize("holding, stale", [("empty", False), ("held_unmeasured", True)])
    def test_an_account_confirmed_empty_never_asks_for_a_new_export(self, tmp_path, repo, holding, stale):
        load(repo, tmp_path, MOVES)
        repo.replace_crypto_places([{"key": "crypto-com", "kind": "exchange", "name": "Crypto.com", "access": "open",
                                     "holding": holding}])

        entry = next(e for e in source_freshness(repo, date(2100, 1, 1)) if e["source"] == "crypto-com")
        assert entry["stale"] is stale


class TestCommand:

    def test_it_says_what_was_imported_or_why_not(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(command, "load_config", lambda: AppConfig(tmp_path, tmp_path / "app.db"))
        monkeypatch.setattr(command, "import_export", lambda repo, path: load(repo, tmp_path, MOVES))
        assert command.main([str(tmp_path / "any.csv")]) == 0
        assert "4 rows imported; counted: nothing held" in capsys.readouterr().out

        monkeypatch.setattr(command, "import_export", crypto_com.import_export)
        assert command.main([str(tmp_path / "missing.csv")]) == 1
        assert "not stored" in capsys.readouterr().err
