"""Bitcoin wallets: each open wallet's confirmed balance from a public explorer, valued in CHF and stored with its date.

The explorer and the price are mocked, and every address is made up.
"""
from __future__ import annotations

import json
import logging
import traceback
from datetime import date, datetime, timezone

import pytest
import requests
from freezegun import freeze_time

from backend.database import SQLiteRepository
from backend.freshness import source_freshness
from backend.history import reconstruct
from backend.history.bitcoin import MOVEMENTS, balance_btc_on, stored_movements
from backend.overview import build_overview
from backend.snapshots import monthly_history
from backend.sources import bitcoin_wallets
from backend.sources.bitcoin_wallets import SOURCE
from backend.sync import engine

FIRST, SECOND, OTHER = "bc1qmadeupfirst", "bc1qmadeupsecond", "bc1qmadeupother"
CHF_PER_BTC = 100_000.0 * 0.8


def wallet(key="btc-hardware-wallet", name="Bitcoin hardware wallet", *addresses, **extra) -> dict:
    return {"key": key, "kind": "wallet", "name": name, "access": "open", "holding": "held_unmeasured",
            "addresses": [{"chain": "bitcoin", "address": a} for a in (addresses or (FIRST, SECOND))], **extra}


def transaction(txid: str, day: str, pays: dict[str, int] | None = None, spends: dict[str, int] | None = None) -> dict:
    """A confirmed transaction mined on `day`: outputs paying the given addresses, inputs spending theirs."""
    block_time = int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp())
    return {"txid": txid, "status": {"confirmed": True, "block_time": block_time},
            "vin": [{"prevout": {"scriptpubkey_address": a, "value": v}} for a, v in (spends or {}).items()]
                   + [{"prevout": {"scriptpubkey_address": "bc1qmadeupstranger", "value": 7}},
                      {"coinbase": True, "prevout": None}],
            "vout": [{"scriptpubkey_address": a, "value": v} for a, v in (pays or {}).items()]
                    + [{"scriptpubkey_address": "bc1qmadeupstranger"}, {"scriptpubkey_type": "op_return", "value": 0}]}


class Explorer:
    """A stand-in for mempool.space: confirmed sats funded and spent per address, and each address's confirmed
    transactions newest first, 25 to a page; or a failure for all of them."""

    def __init__(self, monkeypatch, chain: dict[str, tuple[int, int]], history: dict[str, list[dict]] | None = None):
        self.chain = chain
        self.history = history or {}
        self.requested: list[str] = []
        self.listed: list[str] = []
        self.failure: Exception | dict[str, Exception] | None = None
        self.listing_failure: Exception | None = None
        monkeypatch.setattr(bitcoin_wallets.requests, "get", self.get)

    def get(self, url, timeout):
        address, _, listing = url.removeprefix(f"{bitcoin_wallets.EXPLORER_API}/address/").partition("/")
        failure = self.failure.get(address) if isinstance(self.failure, dict) else self.failure
        if failure is not None:
            raise failure
        response = requests.Response()
        response.status_code = 200
        if listing:
            self.listed.append(address)
            if self.listing_failure is not None:
                raise self.listing_failure
            transactions = self.history.get(address, [])
            after = listing.removeprefix("txs/chain").removeprefix("/")
            start = [t["txid"] for t in transactions].index(after) + 1 if after else 0
            response._content = json.dumps(transactions[start:start + 25]).encode()
            return response
        self.requested.append(address)
        funded, spent = self.chain[address]
        response._content = (
            b'{"address": "' + address.encode() + b'", "chain_stats": {"funded_txo_sum": %d, "spent_txo_sum": %d, '
            b'"tx_count": 3}, "mempool_stats": {"funded_txo_sum": 999999999, "spent_txo_sum": 0}}' % (funded, spent))
        return response


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


@pytest.fixture(autouse=True)
def price(monkeypatch):
    monkeypatch.setattr(bitcoin_wallets, "get_btc_usdt_price", lambda: 100_000.0)
    monkeypatch.setattr(bitcoin_wallets, "get_fx_rate", lambda *_: {"rate": 0.8, "stale": False, "source": "cache"})


@pytest.fixture
def explorer(monkeypatch):
    return Explorer(monkeypatch, {FIRST: (150_000_000, 50_000_000), SECOND: (30_000_000, 0), OTHER: (10, 0)})


def wallet_holdings(repo) -> list[dict]:
    return [h for h in repo.list_holdings() if h["source"] == SOURCE]


def test_a_wallet_is_its_addresses_confirmed_received_less_spent(repo, explorer):
    repo.replace_crypto_places([wallet()])

    assert bitcoin_wallets.sync_bitcoin_wallets(repo) == 1

    [holding] = wallet_holdings(repo)
    assert holding["label"] == "Bitcoin hardware wallet"
    assert holding["native_amount"] == pytest.approx(1.3) and holding["native_currency"] == "BTC"
    assert holding["asset_class"] == "crypto"
    assert holding["value_chf"] == pytest.approx(1.3 * CHF_PER_BTC)
    assert sorted(explorer.requested) == [FIRST, SECOND]  # one request per address; unconfirmed money is not counted


def test_each_wallet_is_summed_apart(repo, explorer):
    repo.replace_crypto_places([wallet(), wallet("spare", "Spare wallet", OTHER)])

    assert bitcoin_wallets.sync_bitcoin_wallets(repo) == 2

    assert {h["label"]: h["native_amount"] for h in wallet_holdings(repo)} == {
        "Bitcoin hardware wallet": pytest.approx(1.3), "Spare wallet": pytest.approx(1e-7)}


def test_only_open_wallets_with_a_bitcoin_address_are_read(repo, explorer):
    repo.replace_crypto_places([
        wallet("lost", "Lost wallet", access="lost"),
        {"key": "bitget", "kind": "exchange", "name": "Bitget", "access": "open", "holding": "held_unmeasured",
         "addresses": [{"chain": "bitcoin", "address": OTHER}]},
        {**wallet("eth", "Ethereum wallet"), "addresses": [{"chain": "ethereum", "address": "0xmadeup"}]},
        {"key": "bare", "kind": "wallet", "name": "No address", "access": "open", "holding": "held_unmeasured"},
    ])

    assert bitcoin_wallets.is_configured(repo) is False
    assert bitcoin_wallets.sync_bitcoin_wallets(repo) == 0
    assert explorer.requested == [] and wallet_holdings(repo) == []


def test_a_wallet_with_nothing_on_the_chain_is_read_as_zero(repo, monkeypatch):
    Explorer(monkeypatch, {FIRST: (5, 5), SECOND: (0, 0)})
    repo.replace_crypto_places([wallet()])

    bitcoin_wallets.sync_bitcoin_wallets(repo)

    [holding] = wallet_holdings(repo)
    assert holding["native_amount"] == 0 and holding["value_chf"] == 0


@pytest.mark.parametrize("failure, reason", [
    (requests.ConnectionError("HTTPSConnectionPool(host='mempool.space'): /api/address/" + FIRST), engine.NO_CONNECTION),
    (requests.ReadTimeout("read timed out: /api/address/" + FIRST), engine.TIMED_OUT),
    (requests.HTTPError("503 for url: https://mempool.space/api/address/" + FIRST,
                        response=type("R", (), {"status_code": 503})()), engine.SERVICE_ERROR),
    (requests.HTTPError("429 for url: https://mempool.space/api/address/" + FIRST,
                        response=type("R", (), {"status_code": 429})()), engine.RATE_LIMITED),
])
def test_an_unreachable_explorer_keeps_the_last_reading_and_its_date(repo, explorer, failure, reason, caplog):
    repo.replace_crypto_places([wallet()])
    with freeze_time("2026-12-01 08:00:00"):
        bitcoin_wallets.sync_bitcoin_wallets(repo)
    explorer.failure = failure

    with freeze_time("2026-12-14 08:00:00"), caplog.at_level(logging.DEBUG), pytest.raises(requests.RequestException) as raised:
        bitcoin_wallets.sync_bitcoin_wallets(repo)

    [holding] = wallet_holdings(repo)
    assert holding["last_updated"].startswith("2026-12-01") and holding["native_amount"] == pytest.approx(1.3)
    assert engine.sync_failure_reason(raised.value) == reason
    leaked = "".join(traceback.format_exception(raised.value)) + caplog.text
    assert FIRST not in leaked and SECOND not in leaked


def test_a_wallet_that_was_never_read_stays_unmeasured_when_the_explorer_is_down(repo, explorer):
    repo.replace_crypto_places([wallet()])
    explorer.failure = requests.ConnectionError("down")

    with pytest.raises(requests.ConnectionError):
        bitcoin_wallets.sync_bitcoin_wallets(repo)

    assert wallet_holdings(repo) == []
    unread = {"label": "Bitcoin wallets", "total_chf": None, "asset_class": "crypto", "as_of": None, "stale": True}
    overview = build_overview(repo, {SOURCE: unread}, 0.0, date(2026, 12, 14))
    assert overview["assets"] == []
    assert "Bitcoin hardware wallet" in [row["label"] for row in overview["not_connected"]]


def test_a_failure_for_one_wallet_still_stores_the_others(repo, explorer):
    repo.replace_crypto_places([wallet(), wallet("spare", "Spare wallet", OTHER)])
    explorer.failure = {OTHER: requests.ConnectionError("down")}

    with pytest.raises(requests.ConnectionError):
        bitcoin_wallets.sync_bitcoin_wallets(repo)

    assert [h["label"] for h in wallet_holdings(repo)] == ["Bitcoin hardware wallet"]


def test_an_unreadable_answer_is_a_failure_that_names_no_address(repo, monkeypatch):
    def garbled(url, timeout):
        response = requests.Response()
        response.status_code = 200
        response._content = b"<html>maintenance</html>"
        return response

    monkeypatch.setattr(bitcoin_wallets.requests, "get", garbled)
    repo.replace_crypto_places([wallet()])

    with pytest.raises(requests.RequestException) as raised:
        bitcoin_wallets.sync_bitcoin_wallets(repo)

    assert FIRST not in "".join(traceback.format_exception(raised.value))


def test_a_wallet_removed_from_the_places_loses_its_reading(repo, explorer):
    repo.replace_crypto_places([wallet(), wallet("spare", "Spare wallet", OTHER)])
    bitcoin_wallets.sync_bitcoin_wallets(repo)

    repo.replace_crypto_places([wallet("spare", "Spare wallet", OTHER)])
    assert bitcoin_wallets.is_configured(repo) is True
    bitcoin_wallets.sync_bitcoin_wallets(repo)
    assert [h["label"] for h in wallet_holdings(repo)] == ["Spare wallet"]

    repo.replace_crypto_places([])
    assert bitcoin_wallets.is_configured(repo) is True  # a reading is left to clear
    bitcoin_wallets.sync_bitcoin_wallets(repo)
    assert wallet_holdings(repo) == [] and bitcoin_wallets.is_configured(repo) is False


def test_the_daily_sync_reads_the_wallet_and_counts_it_in_the_crypto_total(repo, explorer):
    repo.replace_crypto_places([wallet()])

    with freeze_time("2026-12-14 08:00:00"):
        assert engine.run_sync_all(repo) == {"ok": [SOURCE], "error": []}

    assert repo.get_last_sync_log(SOURCE)["status"] == "ok"
    assert repo.source_classes()[SOURCE] == "crypto"
    assert repo.get_aggregate_holdings()["total_chf"] == pytest.approx(1.3 * CHF_PER_BTC)
    [entry] = [e for e in source_freshness(repo, date(2026, 12, 14)) if e["source"] == SOURCE]
    assert (entry["label"], entry["kind"], entry["as_of"], entry["stale"]) == ("Bitcoin wallets", "automatic", "2026-12-14", False)


def test_a_failed_wallet_read_is_logged_as_a_plain_reason(repo, explorer):
    repo.replace_crypto_places([wallet()])
    explorer.failure = requests.ConnectionError("down")

    assert engine.run_sync_all(repo) == {"ok": [], "error": [SOURCE]}

    assert repo.get_last_sync_log(SOURCE)["message"] == engine.NO_CONNECTION
    [entry] = [e for e in source_freshness(repo, date(2026, 12, 14)) if e["source"] == SOURCE]
    assert entry["action"] == "Check the Bitcoin wallets sync (sync log)"


def test_nothing_is_synced_without_a_wallet_to_read(repo):
    assert [s.name for s in engine.get_syncable_sources(repo) if s.name == SOURCE] == []
    assert [e["source"] for e in source_freshness(repo, date(2026, 12, 14))] == []


class TestOverview:

    def overview(self, repo) -> dict:
        info = {"label": "Bitcoin wallets", "total_chf": sum(h["value_chf"] for h in wallet_holdings(repo)),
                "asset_class": "crypto", "as_of": "2026-12-14", "stale": False}
        return build_overview(repo, {SOURCE: info}, info["total_chf"], date(2026, 12, 14))

    def test_a_read_wallet_is_an_asset_with_its_amount_and_leaves_not_connected(self, repo, explorer):
        repo.replace_crypto_places([wallet(), wallet("spare", "Spare wallet", OTHER, holding="empty"),
                                    {"key": "bitget", "kind": "exchange", "name": "Bitget", "access": "open",
                                     "holding": "held_unmeasured"}])
        assert "Bitcoin hardware wallet" in [r["label"] for r in build_overview(repo, {}, 0.0, date(2026, 12, 14))["not_connected"]]
        bitcoin_wallets.sync_bitcoin_wallets(repo)

        overview = self.overview(repo)

        [asset] = overview["assets"]
        assert asset["label"] == "Bitcoin wallets" and asset["asset_class"] == "crypto"
        assert asset["value_chf"] == pytest.approx(1.3 * CHF_PER_BTC + 1e-7 * CHF_PER_BTC, abs=0.01)
        assert asset["holdings"] == [
            {"label": "Bitcoin hardware wallet", "amount": pytest.approx(1.3), "currency": "BTC"},
            {"label": "Spare wallet", "amount": pytest.approx(1e-7), "currency": "BTC"}]
        assert asset["income"] is None and asset["income_note"] == "Bitcoin in a wallet pays no income the app reads."
        assert [row["label"] for row in overview["not_connected"]] == ["Interactive Brokers", "Frankly pillar 3a", "UBS fund", "Bitget"]
        assert "Bitcoin wallets" in overview["passive_income"]["left_out"]

    def test_other_assets_list_no_wallets(self, repo):
        info = {"label": "Wise", "total_chf": 10.0, "asset_class": "cash", "as_of": "2026-12-14", "stale": False}

        assert build_overview(repo, {"wise": info}, 10.0, date(2026, 12, 14))["assets"][0]["holdings"] == []


FIRST_ARRIVAL = transaction("tx-arrival", "2023-03-10", pays={FIRST: 100_000_000})
SPLIT_ARRIVAL = transaction("tx-both", "2023-09-05", pays={FIRST: 50_000_000, SECOND: 30_000_000})
DEPARTURE = transaction("tx-out", "2024-06-20", spends={FIRST: 50_000_000})
PAST = {FIRST: [DEPARTURE, SPLIT_ARRIVAL, FIRST_ARRIVAL], SECOND: [SPLIT_ARRIVAL]}


class UsdPerBtc:
    """Month-end prices: BTC at a flat 100 000 USD and CHF 0.8 to the dollar, as the live price in these tests."""

    def __init__(self, repo):
        pass

    def usd_price(self, asset, day):
        return 100_000.0

    def chf_rate(self, currency, day):
        return 0.8 if currency == "USD" else None


@pytest.fixture
def past(monkeypatch, repo):
    monkeypatch.setattr(reconstruct, "MarketPrices", UsdPerBtc)
    Explorer(monkeypatch, {FIRST: (150_000_000, 50_000_000), SECOND: (30_000_000, 0)}, PAST)
    repo.replace_crypto_places([wallet()])


class TestPast:

    def test_each_confirmed_transaction_is_stored_once_with_what_it_added_and_its_block_day(self, repo, past):
        bitcoin_wallets.sync_bitcoin_wallets(repo)

        moves = stored_movements(repo)
        assert [(m.day, m.sats) for m in moves] == [("2023-03-10", 100_000_000), ("2023-09-05", 80_000_000),
                                                    ("2024-06-20", -50_000_000)]
        assert balance_btc_on(moves, "2023-03-09") == 0 and balance_btc_on(moves, "2023-12-31") == pytest.approx(1.8)
        assert balance_btc_on(moves, "2026-12-14") == pytest.approx(1.3)

    def test_no_address_is_stored_with_the_movements(self, repo, past):
        bitcoin_wallets.sync_bitcoin_wallets(repo)

        stored = json.dumps(repo.list_history_records(SOURCE, MOVEMENTS))
        assert FIRST not in stored and SECOND not in stored and "bc1q" not in stored

    def test_every_page_of_a_long_history_is_read(self, repo, monkeypatch):
        many = [transaction(f"tx-{n:03d}", "2023-01-01", pays={FIRST: 1_000}) for n in range(60, 0, -1)]
        explorer = Explorer(monkeypatch, {FIRST: (60_000, 0)}, {FIRST: many})
        repo.replace_crypto_places([wallet("btc-hardware-wallet", "Bitcoin hardware wallet", FIRST)])

        bitcoin_wallets.sync_bitcoin_wallets(repo)

        assert len(stored_movements(repo)) == 60
        assert explorer.listed == [FIRST] * 3

    def test_a_second_sync_adds_no_movement_twice(self, repo, past):
        bitcoin_wallets.sync_bitcoin_wallets(repo)
        bitcoin_wallets.sync_bitcoin_wallets(repo)

        assert len(stored_movements(repo)) == 3

    def test_a_wallet_that_cannot_be_read_keeps_its_movements(self, repo, monkeypatch, past):
        bitcoin_wallets.sync_bitcoin_wallets(repo)
        Explorer(monkeypatch, {}, {}).failure = requests.ConnectionError("down")

        with pytest.raises(requests.ConnectionError):
            bitcoin_wallets.sync_bitcoin_wallets(repo)

        assert len(stored_movements(repo)) == 3

    def test_a_transaction_list_that_cannot_be_read_still_updates_the_balance_and_fails_the_sync(self, repo, monkeypatch, past):
        bitcoin_wallets.sync_bitcoin_wallets(repo)
        explorer = Explorer(monkeypatch, {FIRST: (250_000_000, 50_000_000), SECOND: (30_000_000, 0)}, PAST)
        explorer.listing_failure = requests.ReadTimeout("slow")

        with pytest.raises(requests.Timeout):
            bitcoin_wallets.sync_bitcoin_wallets(repo)

        [holding] = wallet_holdings(repo)
        assert holding["native_amount"] == pytest.approx(2.3)
        assert len(stored_movements(repo)) == 3

    def test_a_wallet_removed_from_the_places_loses_its_movements(self, repo, monkeypatch, past):
        bitcoin_wallets.sync_bitcoin_wallets(repo)
        repo.replace_crypto_places([])

        bitcoin_wallets.sync_bitcoin_wallets(repo)

        assert stored_movements(repo) == []
        assert [p for p in repo.list_snapshots() if p["source"] == SOURCE] == []

    def test_the_sync_values_each_month_end_from_the_day_the_coins_arrived(self, repo, past):
        with freeze_time("2026-12-14 08:00:00"):
            assert engine.run_sync_all(repo) == {"ok": [SOURCE], "error": []}

        month_ends = {p["snapshot_date"]: p["total_chf"] for p in repo.list_snapshots()
                      if p["source"] == SOURCE and p["reconstructed"]}
        assert min(month_ends) == "2023-03-31" and max(month_ends) == "2026-11-30"
        assert month_ends["2023-03-31"] == pytest.approx(1.0 * CHF_PER_BTC)
        assert month_ends["2023-09-30"] == pytest.approx(1.8 * CHF_PER_BTC)
        assert month_ends["2024-06-30"] == pytest.approx(1.3 * CHF_PER_BTC)
        assert len(month_ends) == 45

    def test_the_net_worth_carries_the_wallet_up_to_today_without_a_jump(self, repo, past):
        with freeze_time("2026-12-14 08:00:00"):
            engine.run_sync_all(repo)
            history = monthly_history(repo, repo.get_aggregate_holdings()["total_chf"], date(2026, 12, 14))
            crypto = monthly_history(repo, repo.get_aggregate_holdings()["total_chf"], date(2026, 12, 14), "crypto")

        november = next(m for m in history["months"] if m["month"] == "2026-11")
        assert november["total_chf"] == pytest.approx(1.3 * CHF_PER_BTC) and november["reconstructed"]
        assert history["change_since_last_month"]["amount_chf"] == pytest.approx(0.0)
        assert crypto["months"][0]["month"] == "2023-03"
        assert crypto["change_since_last_month"]["amount_chf"] == pytest.approx(0.0)

    def test_a_failed_valuation_of_the_past_does_not_fail_the_sync(self, repo, past, monkeypatch, caplog):
        monkeypatch.setattr(reconstruct, "MarketPrices", lambda repo: (_ for _ in ()).throw(requests.ConnectionError("down")))

        with freeze_time("2026-12-14 08:00:00"), caplog.at_level(logging.INFO):
            assert engine.run_sync_all(repo) == {"ok": [SOURCE], "error": []}

        assert [h["label"] for h in wallet_holdings(repo)] == ["Bitcoin hardware wallet"]
        assert "the last rebuild is kept" in caplog.text
        assert FIRST not in caplog.text and SECOND not in caplog.text

    def test_the_full_rebuild_values_the_wallet_too(self, repo, past):
        bitcoin_wallets.sync_bitcoin_wallets(repo)

        lines = reconstruct.rebuild(repo, UsdPerBtc(repo), today=date(2026, 12, 14))

        assert "bitcoin_wallets: 45 months reconstructed, 2023-03-31 to 2026-11-30" in lines

    def test_a_missing_usd_rate_stops_the_rebuild(self, repo, past):
        bitcoin_wallets.sync_bitcoin_wallets(repo)
        no_rate = UsdPerBtc(repo)
        no_rate.chf_rate = lambda currency, day: None

        with pytest.raises(reconstruct.PriceUnavailable):
            reconstruct.rebuild_bitcoin_wallets(repo, no_rate, today=date(2026, 12, 14))

    def test_a_wallet_with_no_confirmed_movement_has_no_past(self, repo, monkeypatch):
        Explorer(monkeypatch, {FIRST: (0, 0), SECOND: (0, 0)})
        repo.replace_crypto_places([wallet()])
        bitcoin_wallets.sync_bitcoin_wallets(repo)

        assert reconstruct.rebuild_bitcoin_wallets(repo, UsdPerBtc(repo), today=date(2026, 12, 14)) == (
            "bitcoin_wallets: nothing reconstructed")

    def test_the_past_stops_where_the_app_first_recorded_the_wallet(self, repo, past):
        bitcoin_wallets.sync_bitcoin_wallets(repo)
        repo.upsert_snapshot("2024-02-10", SOURCE, 1.0, 0.0, 1.0, 0.0, asset_class="crypto")

        line = reconstruct.rebuild_bitcoin_wallets(repo, UsdPerBtc(repo), today=date(2026, 12, 14))

        assert line == "bitcoin_wallets: 11 months reconstructed, 2023-03-31 to 2024-01-31"
