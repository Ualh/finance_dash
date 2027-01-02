"""The accounts read from a file, valued by every sync at today's prices from what their last import stored.

Every amount here is made up.
"""
from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import patch

import pytest
import requests
from freezegun import freeze_time

from backend import coinex, crypto_com, swissborg
from backend.database import SQLiteRepository
from backend.freshness import source_freshness
from backend.sources import coingecko
from backend.sync import engine
from backend.tests import test_capital_com, test_coinex, test_crypto_com, test_swissborg
from backend.tests.test_coingecko import FakeResponse, client

IMPORTED, MORNING = "2025-04-20 09:00:00", "2025-04-24 05:00:00"
BORG_AND_BTC = [
    *test_swissborg.BORG_MOVES,
    test_swissborg.row("2025-01-07 10:00:00", "Sell", "USDT", 400.0, 0.0, 400.0, "Exchanged to 0.01 BTC"),
    test_swissborg.row("2025-01-07 10:00:00", "Buy", "BTC", 0.01, 0.0, 0.01, "Exchanged from 400 USDT"),
]


class FX:
    def __init__(self, rate):
        self.rate = rate

    def fetch_rate(self, base, quote, valuation_date):
        return self.rate


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "AUTOMATIC_SOURCES", [])
    monkeypatch.setattr(engine, "refresh_coin_months", lambda repo: None)
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


@contextmanager
def market(binance=None, borg=None, usd_chf=0.9):
    """What Binance, CoinGecko and the ECB answer: nothing at all for each one not given."""
    answer = FakeResponse({"swissborg": {"usd": borg}}) if borg else FakeResponse({}, status=429)
    tickers = {"return_value": binance} if binance is not None else {"side_effect": requests.ConnectionError("down")}
    with patch("backend.sources.binance.latest_tickers", **tickers), \
         patch("backend.fx.service.FrankfurterClient", return_value=FX(usd_chf)), \
         patch.object(coingecko, "CoinGecko", return_value=client(answer)[0]):
        yield


def import_swissborg(repo, tmp_path):
    gecko = client(FakeResponse({"swissborg": {"usd": 0.4}}), FakeResponse(test_swissborg.BORG_CHART))[0]
    with freeze_time(IMPORTED):
        test_swissborg.imported(repo, tmp_path, gecko, moves=BORG_AND_BTC, binance={"BTCUSDT": 60000.0})


def values(repo, source: str) -> dict[str, float]:
    return {h["native_currency"]: h["value_chf"] for h in repo.list_holdings() if h["source"] == source}


def priced_on(repo, source: str) -> dict[str, str]:
    return {h["native_currency"]: h["last_updated"][:10] for h in repo.list_holdings() if h["source"] == source}


def freshness(repo, source: str) -> dict:
    return next(e for e in source_freshness(repo) if e["source"] == source)


@freeze_time(MORNING)
class TestTheMorningSync:

    def test_swissborgs_stored_coins_count_at_todays_prices(self, repo, tmp_path):
        import_swissborg(repo, tmp_path)
        assert values(repo, "swissborg") == {"BTC": 480.0, "BORG": 160.0, "USDT": 400.0}

        with market(binance={"BTCUSDT": 70000.0}, borg=0.5):
            engine.run_sync_all(repo)

        assert values(repo, "swissborg") == {"BTC": 630.0, "BORG": 225.0, "USDT": 450.0}
        today = [s["total_chf"] for s in repo.list_snapshots()
                 if (s["source"], s["snapshot_date"]) == ("swissborg", "2025-04-24")]
        assert today == [1305.0]

    def test_the_past_the_costs_and_the_stored_statement_are_left_as_they_were(self, repo, tmp_path):
        import_swissborg(repo, tmp_path)

        def kept():
            return ([s for s in repo.list_snapshots() if s["snapshot_date"] < "2025-04-24"],
                    repo.place_costs("swissborg"), repo.list_history_records("swissborg", "account_statement"))
        before = kept()

        with market(binance={"BTCUSDT": 70000.0}, borg=0.5):
            engine.run_sync_all(repo)

        assert kept() == before

    def test_coinex_and_a_coin_still_at_crypto_com_are_priced_again_too(self, repo, tmp_path):
        with freeze_time(IMPORTED):
            coinex.import_export(repo, test_coinex.export(tmp_path, test_coinex.MOVES), test_coinex.FakeFX(),
                                 test_coinex.tickers({"SOLUSDT": 150.0}), test_coinex.FakePrices())
            crypto_com.import_export(repo, test_crypto_com.export(tmp_path, [test_crypto_com.BTC]),
                                     test_crypto_com.FakeFX(), lambda: {"BTCUSDT": 20000.0}, test_crypto_com.Prices())

        with market(binance={"SOLUSDT": 200.0, "BTCUSDT": 70000.0}):
            engine.run_sync_all(repo)

        assert values(repo, "coinex") == {"SOL": 900.0, "USDT": 72.0}
        assert values(repo, "crypto-com") == {"BTC": 630.0}

    def test_an_emptied_account_keeps_its_zero_line(self, repo, tmp_path):
        with freeze_time(IMPORTED):
            test_crypto_com.load(repo, tmp_path, test_crypto_com.MOVES)

        with market():
            engine.run_sync_all(repo)

        assert values(repo, "crypto-com") == {"USDT": 0.0}

    def test_capital_coms_dollars_count_at_todays_rate(self, repo):
        with freeze_time(IMPORTED):
            test_capital_com.load(repo)
        [dollars] = [h["native_amount"] for h in repo.list_holdings()]

        with market(usd_chf=0.5):
            engine.run_sync_all(repo)

        assert values(repo, "capital_com") == {"USD": round(dollars * 0.5, 2)}
        assert freshness(repo, "capital_com")["as_of"] == "2025-04-20"


@freeze_time(MORNING)
class TestWhenAPriceCannotBeHad:

    def test_an_account_binance_does_not_answer_for_keeps_its_values_and_their_date(self, repo, tmp_path):
        import_swissborg(repo, tmp_path)

        with market(binance=None, borg=0.5):
            result = engine.run_sync_all(repo)

        assert values(repo, "swissborg") == {"BTC": 480.0, "BORG": 160.0, "USDT": 400.0}
        assert set(priced_on(repo, "swissborg").values()) == {"2025-04-20"}
        assert result == {"ok": [], "error": []}

    @pytest.mark.parametrize("binance", [{"ETHUSDT": 2000.0}, {"BTCUSDT": 0.0}])
    def test_one_coin_without_a_price_keeps_its_value_while_the_others_move(self, repo, tmp_path, binance):
        import_swissborg(repo, tmp_path)

        with market(binance=binance, borg=0.5):
            engine.run_sync_all(repo)

        assert values(repo, "swissborg") == {"BTC": 480.0, "BORG": 225.0, "USDT": 450.0}
        assert priced_on(repo, "swissborg") == {"BTC": "2025-04-20", "BORG": "2025-04-24", "USDT": "2025-04-24"}
        assert "BTC counts at its last price, of 20 April 2025, as Binance gave none." in swissborg.note(repo)

    def test_a_coin_coingecko_does_not_answer_for_keeps_its_value_and_the_page_says_its_day(self, repo, tmp_path):
        import_swissborg(repo, tmp_path)

        with market(binance={"BTCUSDT": 70000.0}):
            engine.run_sync_all(repo)

        assert values(repo, "swissborg") == {"BTC": 630.0, "BORG": 160.0, "USDT": 450.0}
        assert "BORG counts at CoinGecko's last price, of 20 April 2025, as it did not answer." in swissborg.note(repo)

    def test_capital_com_keeps_its_value_when_todays_rate_is_not_known(self, repo):
        with freeze_time(IMPORTED):
            test_capital_com.load(repo)
        repo.put_fx_rate("USD", "CHF", "2025-04-21", 0.5)
        before = repo.list_holdings()

        with market(usd_chf=None):
            engine.run_sync_all(repo)

        assert repo.list_holdings() == before

    def test_one_account_failing_does_not_stop_the_next(self, repo, tmp_path):
        import_swissborg(repo, tmp_path)
        with freeze_time(IMPORTED):
            coinex.import_export(repo, test_coinex.export(tmp_path, test_coinex.MOVES[:2]), test_coinex.FakeFX(),
                                 test_coinex.tickers({}), test_coinex.FakePrices())
            test_capital_com.load(repo)

        with market(binance=None, usd_chf=0.5):
            engine.run_sync_all(repo)

        assert set(priced_on(repo, "swissborg").values()) == {"2025-04-20"}
        assert set(priced_on(repo, "coinex").values()) == {"2025-04-24"}  # dollars only: Binance is not asked
        assert set(priced_on(repo, "capital_com").values()) == {"2025-04-24"}


class TestWhatTheAppSaysAboutFreshness:

    def test_the_coins_date_from_the_import_and_the_prices_from_this_morning(self, repo, tmp_path):
        import_swissborg(repo, tmp_path)
        with freeze_time(MORNING), market(binance={"BTCUSDT": 70000.0}, borg=0.5):
            engine.run_sync_all(repo)

        assert ("Its coins are those of the import of 20 April 2025, at the prices of 24 April 2025."
                in swissborg.note(repo))
        with freeze_time("2025-05-30 09:00:00"):
            entry = freshness(repo, "swissborg")
        assert (entry["as_of"], entry["age_days"], entry["stale"]) == ("2025-04-20", 40, True)

    def test_valuing_the_stored_statement_by_hand_does_not_make_its_coins_newer(self, repo, tmp_path):
        import_swissborg(repo, tmp_path)
        gecko = client(FakeResponse({"swissborg": {"usd": 0.5}}), FakeResponse(test_swissborg.BORG_CHART))[0]

        with freeze_time(MORNING):
            swissborg.revalue(repo, FX(0.9), lambda: {"BTCUSDT": 70000.0}, test_swissborg.FakePrices(), gecko)
            entry = freshness(repo, "swissborg")

        assert values(repo, "swissborg")["BTC"] == 630.0
        assert entry["as_of"] == "2025-04-20"
