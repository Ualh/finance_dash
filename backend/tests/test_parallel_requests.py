"""Several parts of a page load at once: every request answers, and the database stays whole."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.api import app
from backend.database import SQLiteRepository
from backend.tests.test_flows import FakePrices, blofin, blofin_deposit

PAGE_PATHS = ("/returns", "/overview", "/crypto/holdings", "/settings/theme", "/dashboard")
ROUNDS = 8


@pytest.fixture
def client(monkeypatch):
    with TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "test.db"
        monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(db_path))
        app.state.repository = SQLiteRepository(db_path)
        app.state.repository.initialise_schema()
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c


@pytest.fixture
def repo(client):
    return app.state.repository


def in_parallel(calls) -> list:
    with ThreadPoolExecutor(max_workers=len(PAGE_PATHS)) as pool:
        return [f.result() for f in [pool.submit(call) for call in calls]]


class TestAPageLoadingManyPartsAtOnce:

    def test_every_part_answers_the_first_time(self, client, repo):
        blofin(repo, deposits=[blofin_deposit(f"d{i}", "USDT", "4321.0987", f"2019-03-{i + 10}") for i in range(8)])
        repo.upsert_holding("blofin", "api", "crypto", 8765.4321, "blofin line")
        repo.upsert_holding("wise", "api", "cash", 3456.789, "wise line")
        repo.set_setting("theme", "dark")

        with patch("backend.api.MarketPrices", return_value=FakePrices()):
            statuses = in_parallel(lambda path=path: client.get(path).status_code
                                   for _ in range(ROUNDS) for path in PAGE_PATHS)

        assert statuses == [200] * (ROUNDS * len(PAGE_PATHS))


def places(generation: int, count: int = 4) -> list[dict]:
    return [{"key": f"wallet-{n}", "kind": "wallet", "name": f"Wallet {n} v{generation}", "access": "open",
             "holding": "held_unmeasured", "addresses": [{"chain": "bitcoin", "address": f"bc1-{n}-{generation}"}],
             "credits": []} for n in range(count)]


class TestWritesAndReadsAtOnce:

    def test_no_write_is_lost_and_no_read_sees_half_a_write(self, repo):
        repo.replace_crypto_places(places(0))

        def write(n: int) -> dict:
            repo.replace_crypto_places(places(n))
            return repo.add_fixed_cost(f"cost {n}", 900 + n / 1000)

        def read() -> tuple[int, int]:
            seen = repo.list_crypto_places()
            return len(seen), sum(len(place["addresses"]) for place in seen)

        with ThreadPoolExecutor(max_workers=4) as pool:
            writes, reads = zip(*[(pool.submit(write, n), pool.submit(read)) for n in range(1, 31)])
            added = [w.result() for w in writes]
            shapes = {r.result() for r in reads}

        assert sorted(cost["id"] for cost in added) == list(range(1, 31))
        assert sorted((c["name"], c["per_month_chf"]) for c in repo.list_fixed_costs()) == sorted(
            (f"cost {n}", 900 + n / 1000) for n in range(1, 31))
        assert shapes == {(4, 4)}
