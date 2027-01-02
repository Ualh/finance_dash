from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
import requests
from freezegun import freeze_time

from backend.database import SQLiteRepository
from backend.history.__main__ import SOURCES
from backend.history.engine import date_to_ms
from backend.history.ibkr import (
    CURSOR,
    StatementUnavailable,
    deposits,
    fetch_history,
    flex_day,
    nav_days,
    statement_records,
)
from backend.sources import ibkr
from backend.sync import engine
from backend.tests.flex_reports import FakeIbkr, cash, close, nav, position, report, trade, transfer


@pytest.fixture
def repo():
    with TemporaryDirectory() as tmp:
        repo = SQLiteRepository(Path(tmp) / "test.db")
        repo.initialise_schema()
        yield repo


@pytest.fixture
def flex_token(monkeypatch):
    monkeypatch.setenv("IBKR_FLEX_TOKEN", "secret-flex-token")
    monkeypatch.setenv("IBKR_FLEX_QUERY_ID", "987654")


class MockFXClient:
    def fetch_rate(self, base, quote, valuation_date):
        return {("USD", "CHF"): 0.80}[(base, quote)]


class Resp:
    def __init__(self, body: str, status: int = 200):
        self.content, self.status_code = body.encode(), status


SEND_OK = """<FlexStatementResponse timestamp="04 November, 2026 06:00 AM EST">
<Status>Success</Status><ReferenceCode>5550001</ReferenceCode>
<Url>https://ndcdyn.interactivebrokers.com/AccountManagement/FlexWebService/GetStatement</Url>
</FlexStatementResponse>"""
IN_PROGRESS = """<FlexStatementResponse timestamp="04 November, 2026 06:00 AM EST">
<Status>Warn</Status><ErrorCode>1019</ErrorCode>
<ErrorMessage>Statement generation in progress. Please try again shortly.</ErrorMessage>
</FlexStatementResponse>"""
BAD_TOKEN = """<FlexStatementResponse timestamp="04 November, 2026 06:00 AM EST">
<Status>Fail</Status><ErrorCode>1012</ErrorCode><ErrorMessage>Token has expired.</ErrorMessage>
</FlexStatementResponse>"""
NAV_REPORT = """<FlexQueryResponse queryName="finance_dash" type="AF">
<FlexStatements count="1">
<FlexStatement accountId="U1234567" fromDate="20261102" toDate="20261103" period="LastBusinessDay">
<AccountInformation accountId="U1234567" currency="USD" />
<EquitySummaryInBase>
<EquitySummaryByReportDateInBase accountId="U1234567" currency="USD" reportDate="20261102" cash="100" stock="9800" total="9900" />
<EquitySummaryByReportDateInBase accountId="U1234567" currency="USD" reportDate="20261103" cash="100" stock="9900" total="10000" />
</EquitySummaryInBase>
</FlexStatement>
</FlexStatements>
</FlexQueryResponse>"""
CHANGE_IN_NAV_REPORT = """<FlexQueryResponse queryName="finance_dash" type="AF">
<FlexStatements count="1">
<FlexStatement accountId="U1234567" fromDate="20261103" toDate="20261103">
<ChangeInNAV accountId="U1234567" currency="USD" startingValue="9900" endingValue="12500" />
</FlexStatement>
</FlexStatements>
</FlexQueryResponse>"""


def flex_server(responses):
    """Answer SendRequest once, then GetStatement from `responses` in order."""
    calls = []
    queue = list(responses)

    def _get(url, params=None, headers=None, timeout=None):
        calls.append((url, params, headers))
        if url.endswith("/SendRequest"):
            return Resp(SEND_OK)
        return Resp(queue.pop(0))
    return _get, calls


TODAY = date(2026, 11, 4)


class TestIbkrFlex:

    @pytest.fixture(autouse=True)
    def read_until_the_day_before(self, repo):
        """The history up to yesterday is stored, so a sync reads one report: the days since."""
        repo.move_history_cursor("ibkr.statements", "2026-11-03")

    def test_sync_reads_latest_nav_and_converts(self, repo, flex_token):
        server, calls = flex_server([NAV_REPORT])
        with patch("backend.sources.ibkr.requests.get", side_effect=server):
            assert ibkr.sync_ibkr(repo, fx_client=MockFXClient(), sleep=lambda s: None, today=TODAY) == 1

        (holding,) = repo.list_holdings()
        assert holding["label"] == "IBKR"
        assert holding["source"] == "ibkr" and holding["asset_class"] == "stock"
        assert holding["native_amount"] == 10_000.0 and holding["native_currency"] == "USD"
        assert holding["value_chf"] == 8_000.0

        send, get = calls
        assert send[0].endswith("/FlexWebService/SendRequest")
        assert send[1] == {"t": "secret-flex-token", "q": "987654", "v": "3", "fd": "20261027", "td": "20261104"}
        assert get[1] == {"t": "secret-flex-token", "q": "5550001", "v": "3"}
        assert send[2]["User-Agent"]

    def test_polls_while_statement_is_generating(self, repo, flex_token):
        server, calls = flex_server([IN_PROGRESS, IN_PROGRESS, NAV_REPORT])
        sleeps = []
        with patch("backend.sources.ibkr.requests.get", side_effect=server):
            ibkr.sync_ibkr(repo, fx_client=MockFXClient(), sleep=sleeps.append, today=TODAY)
        assert len(sleeps) == 2
        assert len(calls) == 4

    def test_falls_back_to_change_in_nav(self, repo, flex_token):
        server, _ = flex_server([CHANGE_IN_NAV_REPORT])
        with patch("backend.sources.ibkr.requests.get", side_effect=server):
            ibkr.sync_ibkr(repo, fx_client=MockFXClient(), sleep=lambda s: None, today=TODAY)
        assert repo.list_holdings()[0]["native_amount"] == 12_500.0

    def test_flex_error_is_reported_without_the_token(self, repo, flex_token):
        def server(url, params=None, headers=None, timeout=None):
            return Resp(BAD_TOKEN)

        with patch("backend.sources.ibkr.requests.get", side_effect=server):
            with pytest.raises(RuntimeError, match="1012") as err:
                ibkr.sync_ibkr(repo, fx_client=MockFXClient(), sleep=lambda s: None, today=TODAY)
        assert "secret-flex-token" not in str(err.value)

    def test_http_error_is_reported_without_the_token(self, repo, flex_token):
        with patch("backend.sources.ibkr.requests.get", return_value=Resp("", status=503)):
            with pytest.raises(RuntimeError, match="HTTP 503") as err:
                ibkr.sync_ibkr(repo, fx_client=MockFXClient(), sleep=lambda s: None, today=TODAY)
        assert "secret-flex-token" not in str(err.value)

    def test_network_error_keeps_its_kind_without_the_token(self, repo, flex_token):
        """The sync names an outage "could not connect" from the error's kind, so it must survive the re-raise."""
        offline = requests.ConnectionError("https://example/SendRequest?t=secret-flex-token")
        with patch("backend.sources.ibkr.requests.get", side_effect=offline):
            with pytest.raises(requests.ConnectionError, match="unreachable") as err:
                ibkr.sync_ibkr(repo, fx_client=MockFXClient(), sleep=lambda s: None, today=TODAY)
        assert "secret-flex-token" not in str(err.value)

    def test_report_without_nav_section_says_what_to_add(self, repo, flex_token):
        empty = '<FlexQueryResponse><FlexStatements count="1"><FlexStatement accountId="U1"/></FlexStatements></FlexQueryResponse>'
        server, _ = flex_server([empty])
        with patch("backend.sources.ibkr.requests.get", side_effect=server):
            with pytest.raises(RuntimeError, match="Net Asset Value"):
                ibkr.sync_ibkr(repo, fx_client=MockFXClient(), sleep=lambda s: None, today=TODAY)

    def test_configured_only_with_token_and_query_id(self, monkeypatch):
        assert ibkr.is_configured() is False
        monkeypatch.setenv("IBKR_FLEX_TOKEN", "x")
        assert ibkr.is_configured() is False
        monkeypatch.setenv("IBKR_FLEX_QUERY_ID", "1")
        assert ibkr.is_configured() is True


class TestFlexRequests:

    def test_a_range_is_asked_for_by_its_first_and_last_day(self, flex_token):
        server, calls = flex_server([NAV_REPORT])
        with patch("backend.sources.ibkr.requests.get", side_effect=server):
            ibkr.fetch_statement(lambda s: None, (date(2025, 2, 1), date(2026, 1, 31)))
        assert calls[0][1]["fd"] == "20250201" and calls[0][1]["td"] == "20260131"

    def test_no_statement_for_the_days_asked_is_its_own_error(self, flex_token):
        with patch("backend.sources.ibkr.requests.get", return_value=Resp(NOT_AVAILABLE)):
            with pytest.raises(StatementUnavailable, match="1003"):
                ibkr.fetch_statement(lambda s: None, (date(2019, 1, 1), date(2019, 12, 31)))

    def test_too_many_requests_waits_and_asks_again(self, flex_token):
        answers = [Resp(TOO_MANY), Resp(SEND_OK), Resp(TOO_MANY), Resp(NAV_REPORT)]
        sleeps = []
        with patch("backend.sources.ibkr.requests.get", side_effect=answers):
            report = ibkr.fetch_statement(sleeps.append)
        assert report.tag == "FlexQueryResponse"
        assert sleeps == [ibkr.SLOW_DOWN_SECONDS, ibkr.SLOW_DOWN_SECONDS]

    def test_a_token_that_keeps_making_too_many_requests_gives_up(self, flex_token):
        with patch("backend.sources.ibkr.requests.get", return_value=Resp(TOO_MANY)):
            with pytest.raises(RuntimeError, match="too many requests"):
                ibkr.fetch_statement(lambda s: None)


class TestAStatementThatIsIncomplete:
    """IBKR answers 1004 while it is still putting the day's statement together."""

    @pytest.fixture(autouse=True)
    def read_until_the_day_before(self, repo):
        repo.move_history_cursor(CURSOR, "2026-11-03")

    def test_the_sync_waits_and_asks_again(self, repo, flex_token):
        answers = [Resp(INCOMPLETE), Resp(INCOMPLETE), Resp(SEND_OK), Resp(NAV_REPORT)]
        waits = []
        with patch("backend.sources.ibkr.requests.get", side_effect=answers):
            ibkr.sync_ibkr(repo, fx_client=MockFXClient(), sleep=waits.append, today=TODAY)

        assert repo.list_holdings()[0]["value_chf"] == 8_000.0
        assert waits == [30.0, 30.0]

    def test_a_statement_found_incomplete_when_fetched_is_requested_anew(self, repo, flex_token):
        answers = [Resp(SEND_OK), Resp(INCOMPLETE), Resp(SEND_OK), Resp(NAV_REPORT)]
        with patch("backend.sources.ibkr.requests.get", side_effect=answers) as get:
            ibkr.sync_ibkr(repo, fx_client=MockFXClient(), sleep=lambda s: None, today=TODAY)

        assert [call.args[0].rsplit("/", 1)[-1] for call in get.call_args_list] == [
            "SendRequest", "GetStatement", "SendRequest", "GetStatement"]

    def test_it_gives_up_after_three_more_tries_and_the_account_keeps_its_last_value_and_its_day(
            self, repo, flex_token, monkeypatch):
        waits = []
        monkeypatch.setattr(engine, "AUTOMATIC_SOURCES", [
            engine.AutomaticSource("ibkr", lambda repo: True, lambda repo: ibkr.sync_ibkr(repo, sleep=waits.append)),
            engine.AutomaticSource("other", lambda repo: True, lambda repo: None),
        ])
        with freeze_time("2026-11-03 06:00:00"):
            repo.upsert_holding("ibkr", "api", "stock", 7_900.0, "IBKR")
        before = repo.list_holdings()

        with freeze_time("2026-11-04 06:00:00"), \
                patch("backend.sources.ibkr.requests.get", return_value=Resp(INCOMPLETE)) as get:
            result = engine.run_sync_all(repo)

        assert result == {"ok": ["other"], "error": ["ibkr"]}
        assert (get.call_count, waits) == (4, [30.0, 30.0, 30.0])
        assert repo.list_holdings() == before
        reason = repo.get_last_sync_log("ibkr")["message"]
        assert reason == "did not have its statement ready yet"
        assert engine.shown_failure_reason(reason) == reason

    def test_another_refusal_is_not_asked_again(self, repo, flex_token):
        with patch("backend.sources.ibkr.requests.get", return_value=Resp(BAD_TOKEN)) as get:
            with pytest.raises(RuntimeError, match="1012") as err:
                ibkr.sync_ibkr(repo, fx_client=MockFXClient(), sleep=lambda s: None, today=TODAY)

        assert get.call_count == 1
        assert engine.sync_failure_reason(err.value) == "failed unexpectedly (see the app log)"


INCOMPLETE = """<FlexStatementResponse timestamp="04 November, 2026 06:00 AM EST">
<Status>Warn</Status><ErrorCode>1004</ErrorCode>
<ErrorMessage>Statement is incomplete at this time. Please try again shortly.</ErrorMessage>
</FlexStatementResponse>"""
NOT_AVAILABLE = """<FlexStatementResponse timestamp="04 November, 2026 06:00 AM EST">
<Status>Fail</Status><ErrorCode>1003</ErrorCode><ErrorMessage>Statement is not available.</ErrorMessage>
</FlexStatementResponse>"""
TOO_MANY = """<FlexStatementResponse timestamp="04 November, 2026 06:00 AM EST">
<Status>Warn</Status><ErrorCode>1018</ErrorCode>
<ErrorMessage>Too many requests have been made from this token. Please try again shortly.</ErrorMessage>
</FlexStatementResponse>"""


def periods(*pairs: tuple[str, str]) -> list[tuple[date, date]]:
    return [(date.fromisoformat(a), date.fromisoformat(b)) for a, b in pairs]


class TestHistory:

    def test_the_first_read_walks_back_a_year_at_a_time_to_the_report_the_account_opened_in(self, repo):
        bank = FakeIbkr(opened=date(2024, 3, 4))
        run = fetch_history(repo, bank, today=date(2026, 11, 4))

        assert bank.asked == periods(("2025-11-05", "2026-11-04"), ("2024-11-05", "2025-11-04"),
                                     ("2023-11-06", "2024-11-04"))
        assert run.latest is not None and run.latest.find(".//FlexStatement").get("toDate") == "20261104"
        assert run.result.batches == 3
        stored = [json.loads(r["payload"]) for r in repo.list_history_records("ibkr", "nav")]
        assert min(r["reportDate"] for r in stored if float(r["total"])) == "20240304"
        assert repo.get_history_cursor(CURSOR)["position"] == "2026-11-04"

    def test_a_range_ending_on_a_day_without_a_statement_ends_a_day_earlier(self, repo):
        bank = FakeIbkr(opened=date(2023, 1, 9))
        fetch_history(repo, bank, today=date(2026, 11, 9))  # 2025-11-09 is a Sunday

        assert bank.asked[1:4] == periods(("2024-11-10", "2025-11-09"), ("2024-11-10", "2025-11-08"),
                                          ("2024-11-10", "2025-11-07"))
        assert bank.asked[4][1] == date(2024, 11, 9)  # the next one ends the day before that one started

    def test_the_walk_ends_where_ibkr_has_no_statement_left(self, repo):
        bank = FakeIbkr(opened=date(2025, 11, 5))
        run = fetch_history(repo, bank, today=date(2026, 11, 4))

        assert run.result.batches == 1
        assert len(bank.asked) == 1 + 7  # the range before it, ending on each of the seven days before
        assert repo.get_history_cursor(CURSOR)["position"] == "2026-11-04"

    def test_a_first_read_ibkr_has_no_statement_for_at_all_fails(self, repo):
        with pytest.raises(StatementUnavailable):
            fetch_history(repo, FakeIbkr(opened=date(2027, 1, 1)), today=date(2026, 11, 4))
        assert repo.get_history_cursor(CURSOR) is None

    def test_the_first_read_goes_no_further_back_than_asked(self, repo):
        bank = FakeIbkr(opened=date(2020, 1, 6))
        fetch_history(repo, bank, today=date(2026, 11, 4), since=date(2025, 6, 2))
        assert bank.asked == periods(("2025-11-05", "2026-11-04"), ("2025-06-02", "2025-11-04"))

    def test_later_reads_start_a_week_before_the_last_day_read(self, repo):
        repo.move_history_cursor(CURSOR, "2026-11-01")
        bank = FakeIbkr(opened=date(2020, 1, 6))
        fetch_history(repo, bank, today=date(2026, 11, 4))
        assert bank.asked == periods(("2026-10-25", "2026-11-04"))

    def test_a_second_read_the_day_after_a_holiday_monday_still_finds_a_statement(self, repo):
        repo.move_history_cursor(CURSOR, "2026-11-10")
        bank = FakeIbkr(opened=date(2020, 1, 6), last_statement=date(2026, 11, 6))  # Monday 9th a holiday
        run = fetch_history(repo, bank, today=date(2026, 11, 10))
        assert run.latest.find(".//FlexStatement").get("toDate") == "20261106"

    def test_a_later_read_stops_at_days_with_no_statement_yet(self, repo):
        repo.move_history_cursor(CURSOR, "2026-11-04")
        bank = FakeIbkr(opened=date(2020, 1, 6))
        run = fetch_history(repo, bank, today=date(2026, 11, 8))  # a Sunday
        assert run.result.batches == 1
        assert run.latest.find(".//FlexStatement").get("toDate") == "20261106"
        assert repo.get_history_cursor(CURSOR)["position"] == "2026-11-08"

    def test_a_later_read_that_gets_no_statement_at_all_fails(self, repo):
        repo.move_history_cursor(CURSOR, "2026-11-04")
        with pytest.raises(StatementUnavailable):
            fetch_history(repo, FakeIbkr(opened=date(2027, 1, 1)), today=date(2026, 11, 4))

    def test_a_later_read_after_a_long_pause_reads_a_year_at_a_time_from_where_asked(self, repo):
        repo.move_history_cursor(CURSOR, "2024-11-04")
        bank = FakeIbkr(opened=date(2020, 1, 6))
        fetch_history(repo, bank, today=date(2026, 1, 9), since=date(2025, 1, 6))
        assert bank.asked == periods(("2025-01-06", "2026-01-05"), ("2026-01-06", "2026-01-09"))

    def test_reading_the_same_days_again_stores_nothing_twice(self, repo):
        bank = FakeIbkr(opened=date(2025, 3, 3))
        first = fetch_history(repo, bank, today=date(2026, 11, 4))
        again = fetch_history(repo, bank, today=date(2026, 11, 4), restart=True)
        assert first.result.new > 0 and again.result.new == 0

    def test_each_section_keeps_its_own_rows_at_one_level_of_detail(self):
        records = statement_records(ET.fromstring(report([
            nav("2026-01-30", 900.0),
            cash("2026-01-05", 1000.0, tid="1"), cash("2026-01-05", 1000.0, tid="2", level="SUMMARY"),
            trade("2026-01-06", "VTI", 2, 300.0), trade("2026-01-06", "VTI", 2, 300.0, level="ORDER"),
            close("2026-01-30", "VTI", 310.0),
            transfer("2026-01-07"),
        ])))
        assert {k: len(v) for k, v in records.items()} == {
            "nav": 1, "cash_transactions": 1, "trades": 1, "prior_positions": 1, "transfers": 1}
        assert records["nav"][0]["record_id"] == "U1:20260130"
        assert records["prior_positions"][0]["record_id"] == "U1:VTI:20260130"
        assert records["cash_transactions"][0]["occurred_at"] == "2026-01-05"

    @pytest.mark.parametrize("value, day", [
        ("20220209", "2022-02-09"), ("20220209;214233", "2022-02-09"), ("2022-02-09", "2022-02-09"),
        ("2022-02-09, 21:42:33", "2022-02-09"), ("", None), (None, None),
    ])
    def test_flex_dates_read_as_days(self, value, day):
        assert flex_day(value) == day

    def test_a_row_without_an_ibkr_id_is_keyed_by_its_content(self):
        row = trade("2026-01-06", "VTI", 2, 300.0).replace('transactionID="t2026-01-06VTI2EXECUTION"', "")
        (record,) = statement_records(ET.fromstring(report([row])))["trades"]
        again = statement_records(ET.fromstring(report([row])))["trades"][0]
        assert len(record["record_id"]) == 40 and record["record_id"] == again["record_id"]

    def test_rows_without_a_day_are_left_out(self):
        undated = {"reportDate": "", "total": "10", "currency": "CHF"}
        assert nav_days([undated]) == []
        assert deposits([{"type": "Deposits/Withdrawals", "amount": "10", "dateTime": "", "reportDate": ""}]) == []

    def test_the_account_value_adds_up_accounts_and_skips_days_it_held_nothing(self):
        rows = [json.loads(json.dumps(e.attrib)) for e in ET.fromstring(report([
            nav("2026-01-02", 0.0), nav("2026-01-05", 100.0), nav("2026-01-05", 50.0, account="U2"),
            nav("2026-01-06", 160.0),
        ])).iter("EquitySummaryByReportDateInBase")]
        assert [(n.day, n.value) for n in nav_days(rows)] == [("2026-01-05", 150.0), ("2026-01-06", 160.0)]

    def test_money_in_and_out_is_read_in_the_base_currency_and_nothing_else_counts(self):
        rows = [dict(e.attrib) for e in ET.fromstring(report([
            cash("2026-02-01", 500.0, currency="USD", fx=0.9), cash("2026-01-05", 1000.0),
            cash("2026-03-01", -200.0), cash("2026-03-02", 12.0, kind="Dividends"),
        ])).iter("CashTransaction")]
        assert [(d.day, d.amount) for d in deposits(rows)] == [
            ("2026-01-05", 1000.0), ("2026-02-01", 450.0), ("2026-03-01", -200.0)]


FIRST_REPORT = report([
    nav("2026-09-30", 0.0), nav("2026-10-01", 1000.0), nav("2026-10-30", 1100.0), nav("2026-11-03", 1150.0),
    cash("2026-10-01", 1000.0),
    trade("2026-10-01", "VTI", 3, 300.0, fx=0.8, conid="111"),
    position("VTI", 3, 400.0, fx=0.8, sub="ETF", name="VANGUARD TOTAL"),
    position("GOOG", 1, 250.0, fx=0.8),
])


class TestSync:

    def test_the_first_sync_reads_the_history_stores_each_stock_held_and_rebuilds_the_past(self, repo, flex_token):
        server, _ = flex_server([FIRST_REPORT])
        with patch("backend.sources.ibkr.requests.get", side_effect=server):
            ibkr.sync_ibkr(repo, fx_client=MockFXClient(), sleep=lambda s: None, today=TODAY)

        assert repo.list_holdings()[0]["value_chf"] == 1150.0
        assert [(p["symbol"], p["category"], p["quantity"], p["worth_chf"]) for p in repo.list_stock_positions()] == [
            ("VTI", "ETF", 3.0, 320.0), ("GOOG", "Stock", 1.0, 200.0)]
        assert repo.list_stock_positions()[0]["name"] == "VANGUARD TOTAL"
        rebuilt = [(s["snapshot_date"], s["total_chf"], s["asset_class"]) for s in repo.list_snapshots()
                   if s["source"] == "ibkr" and s["reconstructed"]]
        assert rebuilt == [("2026-10-31", 1100.0, "stock")]
        assert len(repo.list_history_records("ibkr", "trades")) == 1

    def test_stocks_are_valued_in_chf_from_a_foreign_base_currency(self, repo, flex_token):
        usd_base = report([nav("2026-11-02", 0.0, currency="USD"), nav("2026-11-03", 1000.0, currency="USD"),
                           position("VTI", 2, 600.0)])
        server, _ = flex_server([usd_base])
        with patch("backend.sources.ibkr.requests.get", side_effect=server):
            ibkr.sync_ibkr(repo, fx_client=MockFXClient(), sleep=lambda s: None, today=TODAY)
        assert repo.list_stock_positions()[0]["worth_chf"] == 480.0

    def test_the_history_cli_reads_ibkr_from_the_day_asked(self, repo, flex_token):
        server, calls = flex_server([report([nav("2026-11-03", 10.0)])])
        with patch("backend.sources.ibkr.requests.get", side_effect=server):
            results = ibkr.backfill_ibkr(repo, since_ms=date_to_ms("2026-11-01"), sleep=lambda s: None, today=TODAY)
        assert results[0].key == CURSOR and results[0].batches == 1
        assert calls[0][1]["fd"] == "20261101"

    def test_a_read_position_after_today_reads_nothing_and_says_so(self, repo, flex_token):
        repo.move_history_cursor(CURSOR, "2026-12-01")
        with pytest.raises(RuntimeError, match="no report"):
            ibkr.sync_ibkr(repo, fx_client=MockFXClient(), sleep=lambda s: None, today=TODAY)

    def test_only_the_summary_of_each_open_position_counts(self):
        lots = report([position("VTI", 3, 400.0), position("VTI", 1, 130.0).replace('"SUMMARY"', '"LOT"')])
        assert [p["quantity"] for p in ibkr.parse_positions(ET.fromstring(lots))] == [3.0]

    def test_the_history_cli_knows_ibkr(self):
        assert SOURCES["ibkr"] == (ibkr.is_configured, ibkr.backfill_ibkr)
