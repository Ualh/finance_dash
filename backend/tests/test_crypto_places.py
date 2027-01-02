"""Confirmed wallets and exchange accounts: stored from the owner's answers file, never guessed."""
from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend import crypto_places
from backend.api import app
from backend.config import AppConfig
from backend.database import SQLiteRepository

WALLET = {
    "key": "btc-wallet", "kind": "wallet", "name": "Hardware wallet", "access": "open",
    "holding": "held_unmeasured", "note": "two addresses",
    "addresses": [{"chain": "bitcoin", "address": "bc1qexample1"}, {"chain": "bitcoin", "address": "bc1qexample2"}],
}
EXCHANGE = {
    "key": "bitget", "kind": "exchange", "name": "Bitget", "access": "open", "holding": "held_unmeasured",
    "credits": [{"transfer": "2024-03-26 193.72 USDT", "coin": "USDT", "amount": 193.72, "credited": True}],
}
EMPTY = {"key": "kraken", "kind": "exchange", "name": "Kraken", "access": "open", "holding": "empty"}


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


def write(tmp_path, places):
    path = tmp_path / "places.json"
    path.write_text(json.dumps(places), encoding="utf-8")
    return path


def test_places_are_stored_with_their_addresses_and_credits(repo, tmp_path):
    assert crypto_places.load_places(repo, write(tmp_path, [WALLET, EXCHANGE, EMPTY])) == 3

    stored = {p["key"]: p for p in repo.list_crypto_places()}
    assert stored["btc-wallet"]["holding"] == "held_unmeasured"
    assert [a["address"] for a in stored["btc-wallet"]["addresses"]] == ["bc1qexample1", "bc1qexample2"]
    assert stored["bitget"]["credits"] == [
        {"transfer": "2024-03-26 193.72 USDT", "coin": "USDT", "amount": 193.72, "credited": True}]
    assert stored["kraken"]["holding"] == "empty"
    assert stored["kraken"]["addresses"] == [] and stored["kraken"]["credits"] == []


def test_a_database_from_before_the_negligible_answer_takes_it_and_keeps_its_places(tmp_path):
    database = tmp_path / "older.db"
    older = SQLiteRepository(database)
    older.initialise_schema()
    older.close()
    connection = sqlite3.connect(database)
    connection.executescript("""
        DROP TABLE crypto_places;
        CREATE TABLE crypto_places (
            key TEXT PRIMARY KEY,
            kind TEXT NOT NULL CHECK (kind IN ('wallet', 'exchange')),
            name TEXT NOT NULL,
            access TEXT NOT NULL CHECK (access IN ('open', 'lost')),
            holding TEXT NOT NULL CHECK (holding IN ('held_unmeasured', 'empty')),
            note TEXT,
            confirmed_at TEXT NOT NULL
        );""")
    connection.close()
    older = SQLiteRepository(database)
    older.replace_crypto_places([WALLET, EXCHANGE, EMPTY])
    before = older.list_crypto_places()
    older.close()

    repo = SQLiteRepository(database)
    repo.initialise_schema()
    repo.initialise_schema()

    assert repo.list_crypto_places() == before
    crypto_places.load_places(repo, write(tmp_path, [{**WALLET, "holding": "negligible"}]))
    assert [(p["holding"], len(p["addresses"])) for p in repo.list_crypto_places()] == [("negligible", 2)]
    with pytest.raises(sqlite3.IntegrityError):
        repo.replace_crypto_places([{**WALLET, "addresses": [{"chain": None, "address": "bc1qexample1"}]}])
    repo.replace_crypto_places([])
    assert repo._connection.execute("SELECT COUNT(*) FROM crypto_place_addresses").fetchone()[0] == 0
    repo.close()


def test_loading_again_replaces_the_stored_set(repo, tmp_path):
    crypto_places.load_places(repo, write(tmp_path, [WALLET, EXCHANGE]))
    crypto_places.load_places(repo, write(tmp_path, [EMPTY]))

    assert [p["key"] for p in repo.list_crypto_places()] == ["kraken"]
    assert repo._connection.execute("SELECT COUNT(*) FROM crypto_place_addresses").fetchone()[0] == 0
    assert repo._connection.execute("SELECT COUNT(*) FROM crypto_place_credits").fetchone()[0] == 0


@pytest.mark.parametrize("broken, message", [
    ({**EMPTY, "holding": "zero"}, "holding must be one of"),
    ({**EMPTY, "kind": "bank"}, "kind must be one of"),
    ({**EMPTY, "access": "maybe"}, "access must be one of"),
    ({**EMPTY, "key": ""}, "needs a key"),
    ({**EMPTY, "name": ""}, "name is required"),
    ({**EMPTY, "addresses": [{"chain": "bitcoin"}]}, "needs its chain and address"),
    ({**EMPTY, "addresses": ["bc1qexample1"]}, "needs its chain and address"),
    ({**EMPTY, "credits": ["credited"]}, "needs transfer"),
    ({**EMPTY, "credits": [{"transfer": "t", "coin": "USDT", "amount": 1, "credited": "yes"}]}, "needs transfer"),
])
def test_an_invalid_place_stores_nothing(repo, tmp_path, broken, message):
    crypto_places.load_places(repo, write(tmp_path, [WALLET]))

    with pytest.raises(ValueError, match=message):
        crypto_places.load_places(repo, write(tmp_path, [EXCHANGE, broken]))

    assert [p["key"] for p in repo.list_crypto_places()] == ["btc-wallet"]


def test_a_place_listed_twice_or_a_non_list_is_refused(repo, tmp_path):
    with pytest.raises(ValueError, match="listed twice"):
        crypto_places.load_places(repo, write(tmp_path, [EMPTY, EMPTY]))
    with pytest.raises(ValueError, match="must be a list"):
        crypto_places.load_places(repo, write(tmp_path, {"key": "kraken"}))


def test_the_command_stores_the_file_in_the_app_database(tmp_path, monkeypatch, capsys):
    database = tmp_path / "app.db"
    monkeypatch.setattr(crypto_places, "load_config", lambda: AppConfig(tmp_path, database))

    assert crypto_places.main([str(write(tmp_path, [WALLET, EMPTY]))]) == 0
    assert "2 places stored" in capsys.readouterr().out

    check = SQLiteRepository(database)
    assert [p["key"] for p in check.list_crypto_places()] == ["kraken", "btc-wallet"]
    check.close()


def test_the_command_reports_a_bad_file_and_stores_nothing(tmp_path, monkeypatch, capsys):
    database = tmp_path / "app.db"
    monkeypatch.setattr(crypto_places, "load_config", lambda: AppConfig(tmp_path, database))

    assert crypto_places.main([str(write(tmp_path, [{**EMPTY, "holding": "zero"}]))]) == 1
    assert "not stored" in capsys.readouterr().err
    assert crypto_places.main([str(tmp_path / "missing.json")]) == 1

    check = SQLiteRepository(database)
    assert check.list_crypto_places() == []
    check.close()


def test_the_api_lists_the_confirmed_places(tmp_path, monkeypatch):
    database = tmp_path / "api.db"
    monkeypatch.setattr("backend.api.load_config", lambda: AppConfig(tmp_path, database))
    with TestClient(app) as client:
        assert client.get("/crypto/places").json() == {"places": []}
        app.state.repository.replace_crypto_places([WALLET])
        places = client.get("/crypto/places").json()["places"]

    assert places[0]["key"] == "btc-wallet" and places[0]["holding"] == "held_unmeasured"
