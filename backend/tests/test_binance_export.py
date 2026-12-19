"""Binance from its Transaction History export: read, checked, stored, and its past rebuilt from every movement.

Every row here is made up, in the layout Binance exports (times in the offset the file name gives).
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from freezegun import freeze_time

from backend import binance_export as command
from backend.api import app
from backend.config import AppConfig
from backend.database import SQLiteRepository
from backend.history import binance_export as export
from backend.history import reconstruct
from backend.history.reconstruct import Horizon, PARTLY_UNEXPLAINED, UNKNOWN, binance_reconstruction
from backend.snapshots import monthly_history

NAME = "Binance-Transaction-History-202204060000(UTC+1)-part1-of1.csv"
HEADER = "User ID,Time,Account,Operation,Coin,Change,Remark"
# Oldest first, in UTC+1: 500 USDT in, 100 of it moved to Funding, 300 into Simple Earn; 50 USDT bought over P2P;
# 0.01 BTC bought by card; Earn pays back 330 (30 of rewards it never listed), and 580 USDT leave.
MOVES = [
    '"7","2022-01-10 10:00:00","Spot","Deposit","USDT","500",""',
    '"7","2022-01-10 10:05:00","Spot","Transfer Between Spot and Funding","USDT","-100",""',
    '"7","2022-01-10 10:05:00","Funding","Transfer Between Spot and Funding","USDT","100",""',
    '"7","2022-01-15 09:00:00","Spot","Simple Earn Flexible Subscription","USDT","-300","Binance Earn"',
    '"7","2022-02-03 08:00:00","Funding","P2P Trading","USDT","50","123"',
    '"7","2022-02-20 18:00:00","Spot","Buy Crypto With Card","BTC","0.01","Ref - N1"',
    '"7","2022-04-05 09:00:00","Spot","Simple Earn Flexible Redemption","USDT","330","Binance Earn"',
    '"7","2022-04-05 10:00:00","Spot","Withdraw","USDT","-480","Withdraw fee is included"',
    '"7","2022-04-05 10:01:00","Funding","Withdraw","USDT","-100","Withdraw fee is included"',
]
USD_CHF = 0.8


class FakePrices:
    """BTC at 40,000 USD every month of 2022, XRP at 0.5; USD/CHF at 0.8."""

    def usd_price(self, asset, day):
        if asset in reconstruct.USD_STABLECOINS:
            return 1.0
        return {"BTC": 40_000.0, "XRP": 0.5}.get(asset)

    def chf_rate(self, currency, day):
        return {"USD": USD_CHF, "CHF": 1.0}.get(currency)


class NoUsdRate(FakePrices):
    def chf_rate(self, currency, day):
        return None


def csv_text(*rows: str, header: str = HEADER) -> str:
    return "\n".join([header, *rows]) + "\n"


def api_record(dataset: str, at: str, payload: dict) -> dict:
    return {"record_id": f"{dataset}:{at}", "occurred_at": at, "payload": json.dumps(payload)}


def store_api(repo: SQLiteRepository, dataset: str, *records: dict) -> None:
    repo.save_history_batch("binance", dataset, list(records))


# What the read-only API holds of the same account: the deposit and the card buy again, seconds apart from the
# export's rows, and a reward after the export's last day.
API_DEPOSIT = api_record("deposits", "2022-01-10T09:00:03+00:00", {"coin": "USDT", "amount": "500", "status": 1})
API_CARD_BUY = api_record("fiat_buys", "2022-02-20T17:00:01+00:00", {
    "cryptoCurrency": "BTC", "obtainAmount": "0.01", "fiatCurrency": "CHF", "sourceAmount": "400",
    "status": "Completed", "paymentMethod": "Card"})
API_REWARD = api_record("dividends", "2022-04-20T01:00:00+00:00", {"asset": "BTC", "amount": "0.001", "enInfo": "Flexible"})


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


def rows() -> list[export.Row]:
    return export.read_exports([(NAME, csv_text(*MOVES))])


class TestRead:

    def test_rows_come_in_utc_oldest_first_with_exact_changes(self):
        read = rows()
        assert read[0] == export.Row("2022-01-10T09:00:00+00:00", "Spot", "Deposit", "USDT", Decimal("500"))
        assert [r.at for r in read] == sorted(r.at for r in read)
        assert read[5].change == Decimal("0.01")

    @pytest.mark.parametrize("name, offset", [
        ("History(UTC+1)-part1-of1.csv", timedelta(hours=1)),
        ("History(UTC-05:30).csv", -timedelta(hours=5, minutes=30)),
        ("History(UTC+0530).csv", timedelta(hours=5, minutes=30)),
        ("History(UTC).csv", timedelta(0)),
    ])
    def test_the_file_name_gives_the_offset_of_its_times(self, name, offset):
        assert export.utc_offset(name) == offset

    def test_a_name_without_an_offset_is_refused_unless_one_is_given(self):
        with pytest.raises(export.ExportError, match="--utc-offset"):
            export.read_exports([("history.csv", csv_text(*MOVES))])
        read = export.read_exports([("history.csv", csv_text(*MOVES))], timedelta(hours=2))
        assert read[0].at == "2022-01-10T08:00:00+00:00"

    def test_the_parts_of_one_export_are_read_as_one(self):
        first = export.read_exports([(NAME, csv_text(*MOVES[:4]))])
        both = export.read_exports([("b(UTC+1).csv", csv_text(*MOVES[4:])), (NAME, csv_text(*MOVES[:4]))])
        assert both[:4] == first and len(both) == len(MOVES)

    def test_a_byte_order_mark_and_blank_lines_are_not_rows(self):
        read = export.read_exports([(NAME, "\ufeff" + csv_text(MOVES[0], "", ",,,,,,", MOVES[1]))])
        assert len(read) == 2

    @pytest.mark.parametrize("row, message", [
        ('"7","10.01.2022","Spot","Deposit","USDT","5",""', "line 2: '10.01.2022' is not a time"),
        ('"7","2022-01-10 10:00:00","Spot","Deposit","USDT","five",""', "line 2: Change 'five' is not a number"),
        ('"7","2022-01-10 10:00:00","Spot","Deposit","USDT","NaN",""', "line 2: Change 'NaN' is not a number"),
        ('"7","2022-01-10 10:00:00","Spot","Deposit","","5",""', "line 2: the account, the operation and the coin"),
    ])
    def test_a_row_that_cannot_be_read_is_named(self, row, message):
        with pytest.raises(export.ExportError, match=message):
            export.read_exports([(NAME, csv_text(row))])

    def test_another_csv_is_not_taken_for_an_export(self):
        with pytest.raises(export.ExportError, match="not a Binance Transaction History export"):
            export.read_exports([(NAME, csv_text(*MOVES, header="Date,Amount"))])

    def test_an_export_with_no_row_is_refused(self):
        with pytest.raises(export.ExportError, match="no movement"):
            export.read_exports([(NAME, csv_text())])

    def test_one_file_or_several_must_hold_one_account(self):
        other = MOVES[1].replace('"7"', '"8"', 1)
        with pytest.raises(export.ExportError, match="mixes several Binance accounts"):
            export.read_exports([(NAME, csv_text(MOVES[0], other))])
        with pytest.raises(export.ExportError, match="different Binance accounts"):
            export.read_exports([(NAME, csv_text(MOVES[0])), (NAME, csv_text(other))])

    def test_an_export_that_starts_after_the_first_recorded_movement_is_refused(self):
        with pytest.raises(export.ExportError, match="starts on 2022-01-10, but Binance's records start on 2022-01-09"):
            export.check_reaches_start(rows(), "2022-01-09")
        export.check_reaches_start(rows(), "2022-01-10")
        export.check_reaches_start(rows(), None)

    def test_the_stored_export_keeps_no_account_id_nor_remark_and_reads_back_as_it_was_read(self, repo):
        export.store(repo, rows())
        assert export.stored_rows(repo) == rows()
        payloads = " ".join(r["payload"] for r in repo.list_history_records("binance", export.DATASET))
        assert '"7"' not in payloads and "Ref - N1" not in payloads

    def test_an_import_replaces_the_export_stored_before_whole(self, repo):
        export.store(repo, rows())
        export.store(repo, rows()[:2])
        assert export.stored_rows(repo) == rows()[:2]


class TestLedger:

    def test_moves_between_wallets_and_into_earn_change_nothing_held(self):
        changes = export.ledger(rows()).changes
        operations = [deltas for _, deltas in changes]
        assert operations[:3] == [{"USDT": 500.0}, {"USDT": 50.0}, {"BTC": 0.01}]
        assert sum(d.get("USDT", 0.0) for d in operations) == pytest.approx(0.0)

    def test_earn_paying_back_more_than_went_in_counts_the_rest_from_the_redemption(self):
        ledger = export.ledger(rows())
        assert ("2022-04-05T08:00:00+00:00", {"USDT": 30.0}) in ledger.changes
        assert ledger.undated == [export.UndatedReward(export.STABLECOINS, 30.0, "2022-01-15T08:00:00+00:00",
                                                       "2022-04-05T08:00:00+00:00")]
        assert ledger.last_day == "2022-04-05"

    def test_stablecoins_count_as_one_inside_earn_and_a_position_reopens_after_emptying(self):
        ledger = export.ledger(export.read_exports([(NAME, csv_text(
            '"7","2022-01-01 10:00:00","Spot","Simple Earn Flexible Subscription","BUSD","-100",""',
            '"7","2022-03-01 10:00:00","Spot","Simple Earn Flexible Redemption","USDT","100",""',
            '"7","2022-05-01 10:00:00","Spot","Staking Purchase","XRP","-10",""',
            '"7","2022-06-01 10:00:00","Spot","Staking Redemption","XRP","10",""',
            '"7","2022-07-01 10:00:00","Spot","Simple Earn Locked Subscription","XRP","-10",""',
            '"7","2022-09-01 10:00:00","Spot","Simple Earn Locked Redemption","XRP","12",""',
        ))]))
        assert ledger.undated == [export.UndatedReward("XRP", 2.0, "2022-07-01T09:00:00+00:00",
                                                       "2022-09-01T09:00:00+00:00")]

    def test_an_export_of_moves_only_has_no_last_day(self):
        assert export.ledger(rows()[1:3]).last_day is None


class TestReconstruction:

    def records(self, repo, *api: tuple[str, dict]) -> dict[str, list[dict]]:
        for dataset, record in api:
            store_api(repo, dataset, record)
        return reconstruct.binance_history(repo)

    def test_every_month_is_replayed_from_the_export_and_the_api_only_after_its_last_day(self, repo):
        records = self.records(repo, ("deposits", API_DEPOSIT), ("fiat_buys", API_CARD_BUY), ("dividends", API_REWARD))
        r = binance_reconstruction(records, FakePrices(), Horizon(None, date(2022, 5, 20)), export.ledger(rows()))
        assert r.values == {
            "2022-01-31": 400.0,   # 500 USDT, wherever it sits
            "2022-02-28": 760.0,   # 550 USDT and 0.01 BTC
            "2022-03-31": 760.0,
            "2022-04-30": 352.0,   # the USDT gone, 0.011 BTC with the reward the API recorded after the export
        }

    def test_months_earn_rewards_may_be_missing_from_are_marked_partly_unexplained(self, repo):
        r = binance_reconstruction({}, FakePrices(), Horizon(None, date(2022, 5, 20)), export.ledger(rows()))
        assert r.gaps == [reconstruct.Gap("binance", "2022-01-31", "2022-03-31", reconstruct.BINANCE_UNDATED.format(
            amount=30 * USD_CHF), PARTLY_UNEXPLAINED)]
        assert "up to CHF 24 of Simple Earn rewards" in r.gaps[0].reason
        assert r.line() == "binance: 4 months reconstructed, 2022-01-31 to 2022-04-30; partly unexplained 2022-01-31 to 2022-03-31"

    def test_earn_rewards_worth_a_dollar_or_less_mark_nothing(self, repo):
        small = export.read_exports([(NAME, csv_text(
            '"7","2022-01-10 10:00:00","Spot","Deposit","XRP","10",""',
            '"7","2022-01-15 10:00:00","Spot","Simple Earn Flexible Subscription","XRP","-10",""',
            '"7","2022-03-01 10:00:00","Spot","Simple Earn Flexible Redemption","XRP","12",""',
        ))])
        r = binance_reconstruction({}, FakePrices(), Horizon(None, date(2022, 4, 20)), export.ledger(small))
        assert r.values == {"2022-01-31": 4.0, "2022-02-28": 4.0, "2022-03-31": 4.8}
        assert r.gaps == []

    def test_from_the_first_snapshot_on_the_snapshot_counts_and_the_export_before_it(self, repo):
        snapshot = api_record("spot_snapshots", "2022-04-25T23:59:59+00:00",
                              {"data": {"balances": [{"asset": "LDBTC", "free": "0.012", "locked": "0"}]}})
        records = self.records(repo, ("spot_snapshots", snapshot), ("dividends", API_REWARD))
        r = binance_reconstruction(records, FakePrices(), Horizon(None, date(2022, 5, 20)), export.ledger(rows()))
        # Walking back from the snapshot would carry 0.001 BTC no row explains into February; the export does not.
        assert r.values["2022-02-28"] == 760.0
        assert r.values["2022-04-30"] == 384.0

    def test_an_export_that_cannot_explain_a_withdrawal_still_ends_in_a_gap(self, repo):
        short = export.read_exports([(NAME, csv_text(
            '"7","2022-01-10 10:00:00","Spot","Deposit","USDT","100",""',
            '"7","2022-03-10 10:00:00","Spot","Withdraw","USDT","-300",""',
        ))])
        r = binance_reconstruction({}, FakePrices(), Horizon("2022-05-02", date(2022, 6, 20)), export.ledger(short))
        assert r.values == {"2022-01-31": 80.0, "2022-02-28": 80.0}
        assert [(g.start, g.end, g.kind) for g in r.gaps] == [("2022-03-10", "2022-05-01", UNKNOWN)]

    def test_the_full_rebuild_and_the_binance_rebuild_read_the_stored_export(self, repo):
        export.store(repo, rows())
        rebuilt = reconstruct.rebuild(repo, FakePrices(), date(2022, 5, 20))
        assert rebuilt[1].startswith("binance: 4 months reconstructed")
        assert reconstruct.rebuild_binance(repo, FakePrices(), date(2022, 5, 20)) == rebuilt[1]
        assert [(g["source"], g["kind"]) for g in repo.list_history_gaps()] == [("binance", PARTLY_UNEXPLAINED)]


class TestCurve:

    def test_a_partly_unexplained_month_counts_its_account_and_names_it(self, repo):
        export.store(repo, rows())
        reconstruct.rebuild_binance(repo, FakePrices(), date(2022, 5, 20))
        history = monthly_history(repo, 352.0, date(2022, 5, 20))
        assert [(m["month"], m["total_chf"], m["missing"], m["partly_unexplained"]) for m in history["months"]] == [
            ("2022-01", 400.0, [], ["binance"]),
            ("2022-02", 760.0, [], ["binance"]),
            ("2022-03", 760.0, [], ["binance"]),
            ("2022-04", 320.0, [], []),
            ("2022-05", 352.0, [], []),
        ]
        assert [g["kind"] for g in history["gaps"]] == [PARTLY_UNEXPLAINED]

    def test_the_dashboard_lists_the_stretch_with_its_kind(self, tmp_path, monkeypatch):
        database = tmp_path / "app.db"
        monkeypatch.setattr("backend.api.load_config", lambda: AppConfig(tmp_path, database))
        with TestClient(app) as client:
            repo = app.state.repository
            export.store(repo, rows())
            reconstruct.rebuild_binance(repo, FakePrices(), date(2022, 5, 20))
            with freeze_time("2022-05-20 08:00:00"):
                d = client.get("/dashboard").json()
        assert [(g["label"], g["start"], g["end"], g["kind"]) for g in d["history_gaps"]] == [
            ("Binance", "2022-01-31", "2022-03-31", PARTLY_UNEXPLAINED)]
        assert d["history"][0]["partly_unexplained"] == ["binance"]


class TestSchema:

    def test_gaps_stored_before_kinds_existed_read_as_unknown(self, tmp_path):
        repo = SQLiteRepository(tmp_path / "old.db")
        repo._connection.executescript("""
            CREATE TABLE history_gaps (id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL,
                                       start_date TEXT, end_date TEXT, reason TEXT NOT NULL);
            INSERT INTO history_gaps (source, start_date, end_date, reason) VALUES ('wise', NULL, '2026-01-31', 'x');
        """)
        repo.initialise_schema()
        assert repo.list_history_gaps() == [{"source": "wise", "start": None, "end": "2026-01-31", "reason": "x",
                                             "kind": UNKNOWN}]
        repo.close()


class TestImport:

    def test_the_export_is_stored_and_binance_rebuilt_from_it(self, repo):
        store_api(repo, "deposits", API_DEPOSIT)
        with freeze_time("2022-05-20 08:00:00"):
            lines, rebuilt = command.import_export(repo, [(NAME, csv_text(*MOVES))], prices=FakePrices())
        assert rebuilt
        assert lines == [
            "9 rows stored, 2022-01-10 to 2022-04-05",
            "Earn paid out more than went in, with no row saying when it was earned: USD stablecoins",
            "past: binance: 4 months reconstructed, 2022-01-31 to 2022-04-30; partly unexplained 2022-01-31 to 2022-03-31",
        ]
        assert len(export.stored_rows(repo)) == 9

    def test_an_export_earn_never_overpaid_says_nothing_of_it(self, repo):
        with freeze_time("2022-05-20 08:00:00"):
            lines, _ = command.import_export(repo, [(NAME, csv_text(MOVES[0]))], prices=FakePrices())
        assert lines == ["1 rows stored, 2022-01-10 to 2022-01-10",
                         "past: binance: 4 months reconstructed, 2022-01-31 to 2022-04-30"]

    def test_the_offset_can_be_given_for_a_renamed_file(self, repo):
        with freeze_time("2022-05-20 08:00:00"):
            command.import_export(repo, [("history.csv", csv_text(*MOVES))], "+03:00", FakePrices())
        assert export.stored_rows(repo)[0].at == "2022-01-10T07:00:00+00:00"

    def test_nothing_is_stored_from_an_export_that_starts_late(self, repo):
        store_api(repo, "deposits", api_record("deposits", "2021-12-01T10:00:00+00:00",
                                               {"coin": "BTC", "amount": "1", "status": 1}))
        with pytest.raises(export.ExportError, match="export from the day the account opened"):
            command.import_export(repo, [(NAME, csv_text(*MOVES))], prices=FakePrices())
        assert export.stored_rows(repo) == []

    def test_a_past_that_cannot_be_rebuilt_keeps_the_export(self, repo):
        lines, rebuilt = command.import_export(repo, [(NAME, csv_text(*MOVES))], prices=NoUsdRate())
        assert not rebuilt
        assert lines[-1].startswith("past: not rebuilt (no USD/CHF rate for")
        assert lines[-1].endswith("run python -m backend.history --reconstruct-only")
        assert len(export.stored_rows(repo)) == 9


class TestCommand:

    def test_the_command_imports_into_the_app_database(self, tmp_path, monkeypatch, capsys):
        database = tmp_path / "app.db"
        file = tmp_path / NAME
        file.write_text(csv_text(*MOVES), encoding="utf-8")
        monkeypatch.setattr(command, "load_config", lambda: AppConfig(tmp_path, database))
        real = command.import_export
        monkeypatch.setattr(command, "import_export",
                            lambda repo, files, offset: real(repo, files, offset, FakePrices()))

        assert command.main([str(file)]) == 0
        assert "9 rows stored" in capsys.readouterr().out
        check = SQLiteRepository(database)
        assert len(export.stored_rows(check)) == 9
        check.close()

    def test_the_command_says_when_the_past_waits(self, tmp_path, monkeypatch, capsys):
        file = tmp_path / NAME
        file.write_text(csv_text(*MOVES), encoding="utf-8")
        monkeypatch.setattr(command, "load_config", lambda: AppConfig(tmp_path, tmp_path / "app.db"))
        real = command.import_export
        monkeypatch.setattr(command, "import_export",
                            lambda repo, files, offset: real(repo, files, offset, NoUsdRate()))

        assert command.main([str(file), "--utc-offset", "+01:00"]) == 1
        assert "past: not rebuilt" in capsys.readouterr().out

    @pytest.mark.parametrize("content", [None, "Date,Amount\n"])
    def test_the_command_stores_nothing_from_a_bad_or_missing_file(self, tmp_path, monkeypatch, capsys, content):
        database = tmp_path / "app.db"
        file = tmp_path / NAME
        if content is not None:
            file.write_text(content, encoding="utf-8")
        monkeypatch.setattr(command, "load_config", lambda: AppConfig(tmp_path, database))

        assert command.main([str(file)]) == 1
        assert "not stored" in capsys.readouterr().err
        check = SQLiteRepository(database)
        assert export.stored_rows(check) == []
        check.close()
