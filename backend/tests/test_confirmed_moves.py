"""The file of moves the owner confirmed: stored whole, or not at all."""
from __future__ import annotations

import json

import pytest

from backend import confirmed_moves
from backend.confirmed_moves import Account, Move
from backend.database import SQLiteRepository

GOOD = {"accounts": [{"key": "old", "name": "Old exchange", "assumed": "a guess"}, {"key": "shop", "name": "Shop"}],
        "moves": [{"account": "old", "day": "2018-04-01", "coin": "usdt", "amount": 70, "transaction": "tx"}],
        "values": [{"account": "shop", "day": "2018-04-02", "coin": "SOL", "amount": -1, "value_chf": 12.5}]}


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("FINANCE_DASH_DB_FILE", str(tmp_path / "test.db"))
    return tmp_path / "test.db"


def run(tmp_path, content) -> int:
    path = tmp_path / "moves.json"
    path.write_text(json.dumps(content))
    return confirmed_moves.main([str(path)])


def stored(database):
    repo = SQLiteRepository(database)
    try:
        return (confirmed_moves.stored_accounts(repo), confirmed_moves.stored_moves(repo), confirmed_moves.stored_values(repo))
    finally:
        repo.close()


def test_the_file_is_stored_and_a_later_one_replaces_it_whole(tmp_path, database, capsys):
    assert run(tmp_path, GOOD) == 0

    assert capsys.readouterr().out == "1 moves and 1 values stored\n"
    assert stored(database) == (
        [Account("old", "Old exchange", "a guess"), Account("shop", "Shop")],
        [Move("old", "2018-04-01", "USDT", 70.0, transaction="tx")],
        [Move("shop", "2018-04-02", "SOL", -1.0, value_chf=12.5)])

    assert run(tmp_path, {"accounts": [{"key": "shop", "name": "Shop"}], "moves": [], "values": []}) == 0
    assert stored(database) == ([Account("shop", "Shop")], [], [])


@pytest.mark.parametrize("part, rows, why", [
    ("accounts", None, "a list of accounts"),
    ("accounts", [{"key": "old"}], "a key and a name"),
    ("accounts", [*GOOD["accounts"], {"key": "old", "name": "Again"}], "listed twice"),
    ("moves", [{**GOOD["moves"][0], "account": "nobody"}], "move 1: its account"),
    ("moves", [GOOD["moves"][0], {**GOOD["moves"][0], "day": "1 April"}], "move 2: day must be a date"),
    ("moves", [{**GOOD["moves"][0], "amount": 0}], "move 1: it needs a coin and an amount"),
    ("moves", [{**GOOD["moves"][0], "amount": True}], "move 1: it needs a coin and an amount"),
    ("values", [{**GOOD["values"][0], "value_chf": -3}], "value 1: value_chf must be"),
    ("values", [{**GOOD["values"][0], "value_chf": None}], "value 1: value_chf is required"),
])
def test_a_file_with_anything_wrong_stores_nothing_and_says_what(tmp_path, database, capsys, part, rows, why):
    assert run(tmp_path, GOOD) == 0
    before = stored(database)

    assert run(tmp_path, {**GOOD, part: rows}) == 1

    assert why in capsys.readouterr().err
    assert stored(database) == before
